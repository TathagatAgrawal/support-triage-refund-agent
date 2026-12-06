"""Application service: the one entry point the CLI and the HTTP API use (spec §13).

Wraps the compiled graph with a checkpointer and the `tickets` table:

- `submit` starts a ticket; `reply` answers an order-ID request; `approve` / `reject` answer an
  approval request. Each runs the graph until it finishes or pauses again.
- Reviewer input is validated *before* resuming, so a bad amount is reported immediately and the
  ticket stays paused (the approval node re-checks it anyway).
- Read-only operations (`view`, `pending`, `audit`, customers, orders, ticket lists) need no LLM:
  `TriageService.open(..., need_llm=False)` uses placeholder clients that refuse to be called.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from langgraph.graph.state import CompiledStateGraph
from pydantic import BaseModel, Field, ValidationError

from triage import audit, graph, tools
from triage.checkpoint import sqlite_checkpointer
from triage.db import seeded_connection
from triage.llm import Capabilities, GenerationParams, LLMError, LLMResponse, Message, ToolSpec
from triage.state import (
    Action,
    CustomerInfo,
    CustomerPreferences,
    OrderInfo,
    Resolution,
    Review,
    ReviewDecision,
    TicketState,
    TicketStatus,
    form_stands_alone,
)

DEFAULT_DB_PATH = Path("triage.db")


class TicketError(Exception):
    """A request that can't be applied to the ticket in its current state."""


class NotFoundError(TicketError):
    """The customer, order, or ticket does not exist (or is not visible to this customer)."""


class ItemReturnInfo(BaseModel):
    """Return eligibility of one order item, as a customer-facing UI would show it."""

    item_id: str
    returnable: bool = Field(description="False for non-returnable categories (e.g. gift cards)")
    return_window_days: int | None
    return_by: date | None = Field(description="Last day to return; None if not delivered yet")
    within_window: bool


class OrderSummary(BaseModel):
    """An order plus per-item return information."""

    order: OrderInfo
    items: list[ItemReturnInfo]


class TicketRow(BaseModel):
    """One line of a ticket list."""

    ticket_id: str
    customer_id: str
    order_id: str | None
    status: TicketStatus
    waiting_for: str | None = Field(description="'customer', 'reviewer', or None")
    resolution: Resolution | None
    message: str
    created_at: datetime | None


class _NoLLM:
    """Placeholder client for read-only service use; any model call is a programming error."""

    capabilities = Capabilities()

    def generate(
        self,
        messages: list[Message],
        *,
        tools: list[ToolSpec] | None = None,
        response_format: type[BaseModel] | None = None,
        params: GenerationParams | None = None,
    ) -> LLMResponse:
        """Refuse to call a model."""
        raise LLMError("This service was opened read-only (need_llm=False)")


@dataclass
class TicketView:
    """A ticket's current state plus the request it is paused on, if any."""

    state: TicketState
    pending: dict[str, Any] | None

    @property
    def ticket_id(self) -> str:
        """Return the ticket ID."""
        return self.state.ticket_id


class TriageService:
    """Submit, resume, and inspect tickets."""

    def __init__(self, deps: graph.Deps, compiled: CompiledStateGraph) -> None:
        """Use `deps.conn` for app tables and `compiled` (with a checkpointer) for runs."""
        self.deps = deps
        self.conn = deps.conn
        self.graph = compiled

    @classmethod
    def open(
        cls,
        db_path: str | Path = DEFAULT_DB_PATH,
        *,
        profile: str | None = None,
        need_llm: bool = True,
    ) -> TriageService:
        """Open the app DB and checkpoints at `db_path`; build LLM clients only if `need_llm`."""
        conn = seeded_connection(db_path)
        if need_llm:
            deps = graph.Deps.from_profile(conn, profile)
        else:
            deps = graph.Deps(conn=conn, router_llm=_NoLLM(), policy_llm=_NoLLM())
        return cls(deps, graph.build_graph(deps, sqlite_checkpointer(db_path)))

    # ------------------------------------------------------------------ commands

    def submit(
        self,
        customer_id: str,
        message: str,
        *,
        submitted_on: date | None = None,
        ticket_id: str | None = None,
        order_id: str | None = None,
        preferences: CustomerPreferences | None = None,
    ) -> TicketView:
        """Create a ticket and run it until it finishes or pauses.

        `order_id` is the order the customer picked in a UI; it must be one of their orders. It is
        used when the message itself names no order. `preferences` are the help form's structured
        choices (items, problem, preferred outcome); `item_ids` must belong to `order_id`. The
        message may be empty when the form stands alone (an order and a specific problem).
        """
        if not message.strip():
            if not form_stands_alone(order_id, preferences):
                raise TicketError(
                    "The ticket message is empty; describe the problem, or pick an order and a "
                    "problem other than 'other'"
                )
            message = ""
        self.customer(customer_id)  # raises NotFoundError
        order = self._customer_order(customer_id, order_id) if order_id is not None else None
        if preferences is not None and preferences.item_ids:
            if order is None:
                raise TicketError("item_ids need an order_id (the order the items belong to)")
            unknown = set(preferences.item_ids) - {item.item_id for item in order.items}
            if unknown:
                raise NotFoundError(f"Items {sorted(unknown)} are not on order {order_id}")
        if preferences is not None and preferences.is_empty:
            preferences = None
        ticket_id = ticket_id or self._next_ticket_id()
        if self._row(ticket_id) is not None:
            raise TicketError(f"Ticket {ticket_id} already exists")
        state = TicketState(
            ticket_id=ticket_id,
            customer_id=customer_id,
            customer_message=message,
            selected_order_id=order_id,
            preferences=preferences,
            submitted_on=submitted_on or date.today(),
        )
        self.conn.execute(
            "INSERT INTO tickets (ticket_id, customer_id, message, status, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (ticket_id, customer_id, message, state.status.value, datetime.now(UTC).isoformat()),
        )
        self.conn.commit()
        return self._sync(graph.run_ticket(self.graph, state))

    def reply(self, ticket_id: str, text: str) -> TicketView:
        """Answer the ticket's order-ID request with the customer's reply."""
        self._require_pending(ticket_id, graph.ORDER_ID_REQUEST)
        if not text.strip():
            raise TicketError("The reply is empty")
        return self._sync(graph.resume(self.graph, ticket_id, text))

    def approve(
        self,
        ticket_id: str,
        reviewer: str,
        *,
        amount: Decimal | None = None,
        note: str = "",
    ) -> TicketView:
        """Approve the proposal, optionally with an edited refund amount."""
        review = self._review(
            reviewer=reviewer, decision=ReviewDecision.APPROVE, approved_amount=amount, note=note
        )
        return self._resume_review(ticket_id, review)

    def reject(
        self,
        ticket_id: str,
        reviewer: str,
        *,
        override: Action | None = None,
        note: str = "",
    ) -> TicketView:
        """Reject the proposal; apply `override` instead of the proposed fallback if given."""
        review = self._review(
            reviewer=reviewer, decision=ReviewDecision.REJECT, override_action=override, note=note
        )
        return self._resume_review(ticket_id, review)

    def retry(self, ticket_id: str) -> TicketView:
        """Re-run a ticket that stopped on an error (not a pause) from its last checkpoint.

        Steps that completed are not repeated; the failed step runs again. Refunds are idempotent,
        so retrying after a crash in the refund step cannot refund twice.
        """
        view = self.view(ticket_id)
        snapshot = self.graph.get_state(graph.config_for(ticket_id))
        if view.pending is not None:
            raise TicketError(f"Ticket {ticket_id} is paused, not failed; answer its request")
        if not snapshot.next:
            raise TicketError(f"Ticket {ticket_id} has nothing left to run")
        self.graph.invoke(None, graph.config_for(ticket_id))
        return self._sync(graph.current_state(self.graph, ticket_id))

    # ------------------------------------------------------------------ queries

    def view(self, ticket_id: str) -> TicketView:
        """Return a ticket's current state and pending request."""
        if self._row(ticket_id) is None:
            raise NotFoundError(f"Unknown ticket {ticket_id!r}")
        return TicketView(
            state=graph.current_state(self.graph, ticket_id),
            pending=graph.pending_request(self.graph, ticket_id),
        )

    def pending(self) -> list[TicketView]:
        """Return every ticket paused on a customer reply or a reviewer decision."""
        rows = self.conn.execute(
            "SELECT ticket_id FROM tickets WHERE status IN (?, ?) ORDER BY ticket_id",
            (TicketStatus.AWAITING_CUSTOMER.value, TicketStatus.AWAITING_APPROVAL.value),
        ).fetchall()
        views = [self.view(row[0]) for row in rows]
        return [v for v in views if v.pending is not None]

    def audit(self, ticket_id: str) -> list[audit.AuditEvent]:
        """Return the ticket's audit events in order."""
        if self._row(ticket_id) is None:
            raise NotFoundError(f"Unknown ticket {ticket_id!r}")
        return audit.events_for(self.conn, ticket_id)

    def customer(self, customer_id: str) -> CustomerInfo:
        """Return a customer's profile (refund count over the configured lookback)."""
        lookback = self.deps.workflow.guardrails.repeat_refund_lookback_days
        info = tools.get_customer(
            self.conn, customer_id, as_of=date.today(), lookback_days=lookback
        )
        if info is None:
            raise NotFoundError(f"Unknown customer {customer_id!r}")
        return info

    def orders(self, customer_id: str, *, as_of: date | None = None) -> list[OrderSummary]:
        """Return the customer's orders, newest first, with per-item return information."""
        self.customer(customer_id)
        rows = self.conn.execute(
            "SELECT order_id FROM orders WHERE customer_id = ? ORDER BY ordered_at DESC, order_id",
            (customer_id,),
        ).fetchall()
        return [self.order(customer_id, row[0], as_of=as_of) for row in rows]

    def order(self, customer_id: str, order_id: str, *, as_of: date | None = None) -> OrderSummary:
        """Return one of the customer's orders with per-item return information."""
        order = self._customer_order(customer_id, order_id)
        as_of = as_of or date.today()
        policy = tools.get_return_policy(self.conn, order.categories)
        items = []
        for item in order.items:
            window = policy.return_window_days(item.category)
            return_by = (
                order.delivered_at + timedelta(days=window)
                if order.delivered_at is not None and window is not None
                else None
            )
            returnable = policy.is_returnable(item.category)
            items.append(
                ItemReturnInfo(
                    item_id=item.item_id,
                    returnable=returnable,
                    return_window_days=window,
                    return_by=return_by,
                    within_window=returnable and return_by is not None and as_of <= return_by,
                )
            )
        return OrderSummary(order=order, items=items)

    def tickets(
        self, *, customer_id: str | None = None, status: TicketStatus | None = None
    ) -> list[TicketRow]:
        """Return tickets, newest first, optionally filtered by customer and status."""
        query = "SELECT * FROM tickets WHERE 1 = 1"
        params: list[Any] = []
        if customer_id is not None:
            query += " AND customer_id = ?"
            params.append(customer_id)
        if status is not None:
            query += " AND status = ?"
            params.append(status.value)
        rows = self.conn.execute(query + " ORDER BY created_at DESC, ticket_id DESC", params)
        waiting = {
            TicketStatus.AWAITING_CUSTOMER.value: "customer",
            TicketStatus.AWAITING_APPROVAL.value: "reviewer",
        }
        result = []
        for row in rows.fetchall():
            decision = json.loads(row["final_decision"]) if row["final_decision"] else None
            result.append(
                TicketRow(
                    ticket_id=row["ticket_id"],
                    customer_id=row["customer_id"],
                    order_id=row["order_id"],
                    status=TicketStatus(row["status"]),
                    waiting_for=waiting.get(row["status"]),
                    resolution=decision["resolution"] if decision else None,
                    message=row["message"],
                    created_at=datetime.fromisoformat(row["created_at"])
                    if row["created_at"]
                    else None,
                )
            )
        return result

    # ------------------------------------------------------------------ internals

    def _customer_order(self, customer_id: str, order_id: str) -> OrderInfo:
        """Return the order if it belongs to the customer; otherwise raise `NotFoundError`."""
        order = tools.get_order(self.conn, order_id)
        if order is None or order.customer_id != customer_id:
            raise NotFoundError(f"No order {order_id!r} for customer {customer_id!r}")
        return order

    def _review(self, **fields: Any) -> Review:
        """Build a `Review`, turning validation errors into `TicketError`."""
        try:
            return Review(**fields)
        except ValidationError as exc:
            raise TicketError(exc.errors()[0]["msg"]) from exc

    def _resume_review(self, ticket_id: str, review: Review) -> TicketView:
        """Validate a review against the ticket, then resume the approval pause with it."""
        self._require_pending(ticket_id, graph.APPROVAL_REQUEST)
        state = graph.current_state(self.graph, ticket_id)
        error = graph.review_error(state, review, self.deps.workflow)
        if error is not None:
            raise TicketError(error)
        return self._sync(graph.resume(self.graph, ticket_id, review.model_dump(mode="json")))

    def _require_pending(self, ticket_id: str, kind: str) -> None:
        """Raise unless the ticket is paused on a request of type `kind`."""
        current = self.view(ticket_id).pending
        if current is None or current.get("type") != kind:
            waiting = current.get("type") if current else "nothing"
            raise TicketError(
                f"Ticket {ticket_id} is not waiting for this (it waits for {waiting})"
            )

    def _sync(self, state: TicketState) -> TicketView:
        """Mirror the latest state into the `tickets` table and return the view."""
        decision = state.final_decision.model_dump_json() if state.final_decision else None
        order_id = state.order.order_id if state.order else None
        self.conn.execute(
            "UPDATE tickets SET status = ?, order_id = ?, final_decision = ? WHERE ticket_id = ?",
            (state.status.value, order_id, decision, state.ticket_id),
        )
        self.conn.commit()
        return TicketView(state=state, pending=graph.pending_request(self.graph, state.ticket_id))

    def _row(self, ticket_id: str) -> sqlite3.Row | None:
        """Return the ticket's row, or None."""
        return self.conn.execute(
            "SELECT * FROM tickets WHERE ticket_id = ?", (ticket_id,)
        ).fetchone()

    def _next_ticket_id(self) -> str:
        """Return the next sequential ticket ID (TKT-0001, TKT-0002, ...)."""
        count = self.conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0]
        return f"TKT-{count + 1:04d}"


def decision_json(view: TicketView) -> str:
    """Return the ticket's FinalDecision as indented JSON (or `null`)."""
    decision = view.state.final_decision
    return decision.model_dump_json(indent=2) if decision else json.dumps(None)
