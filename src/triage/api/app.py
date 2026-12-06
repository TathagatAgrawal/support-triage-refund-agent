"""FastAPI app over `TriageService` (spec §13.2), shaped for a portal UI (spec §13.3).

Two audiences, two sets of routes:

- **Customer portal** (`/customers/{customer_id}/...`): profile, orders with item IDs and return-by
  dates, ticket history, and a plain-language view of each ticket (progress timeline, the
  question to answer, the outcome). New tickets can name the order the customer picked.
- **Reviewer console** (`/reviews/...`, `/tickets/...`): the approval queue, full ticket detail
  (proposal, triggered rules, customer risk), review submission, audit log, and retry.

There is no authentication (out of scope, spec §2): a UI picks the customer to act as. Customer
routes only ever return that customer's data.

Configuration (env): `TRIAGE_DB` (default `triage.db`), `TRIAGE_LLM_PROFILE`,
`TRIAGE_BUSINESS_DATE` (YYYY-MM-DD; use 2026-12-01 to match the seed data), `TRIAGE_CORS_ORIGINS`
(comma-separated; default the usual local dev-server ports).

Run with `uv run triage serve`; interactive docs at `/docs`.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from datetime import date
from typing import Annotated, Any

from fastapi import FastAPI, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from triage import guardrails
from triage.api import schemas as s
from triage.audit import AuditEvent
from triage.service import (
    DEFAULT_DB_PATH,
    NotFoundError,
    OrderSummary,
    TicketError,
    TicketView,
    TriageService,
)
from triage.state import Action, CustomerPreferences, Resolution, TicketState, TicketStatus

DEFAULT_CORS_ORIGINS = "http://localhost:5173,http://localhost:3000"
_WAITING = {
    TicketStatus.AWAITING_CUSTOMER: "customer",
    TicketStatus.AWAITING_APPROVAL: "reviewer",
}
_OVERRIDES = [Action.REPLACEMENT, Action.STORE_CREDIT, Action.EXPLAIN_POLICY, Action.NONE]


class ServiceUnavailable(Exception):
    """Ticket processing needs an LLM, and none could be configured (e.g. missing API key)."""


class AppServices:
    """Holds the services: read-only always; the LLM-backed one is built on first write."""

    def __init__(
        self,
        read: Callable[[], TriageService],
        write: Callable[[], TriageService],
    ) -> None:
        """Store factories; build lazily so the app starts without LLM keys."""
        self._read_factory, self._write_factory = read, write
        self._read: TriageService | None = None
        self._write: TriageService | None = None
        self.write_error: str | None = None
        self.lock = threading.RLock()  # one SQLite connection per service: serialize access

    def read(self) -> TriageService:
        """Return the service for queries (no LLM needed)."""
        if self._write is not None:
            return self._write
        if self._read is None:
            self._read = self._read_factory()
        return self._read

    def write(self) -> TriageService:
        """Return the LLM-backed service, building it on first use."""
        if self._write is None:
            try:
                self._write = self._write_factory()
            except Exception as exc:  # missing key, bad config, ...
                self.write_error = str(exc)
                raise ServiceUnavailable(f"Ticket processing is unavailable: {exc}") from exc
        return self._write

    def llm_available(self) -> bool:
        """Return True if the LLM-backed service can be built."""
        try:
            self.write()
        except ServiceUnavailable:
            return False
        return True


# --------------------------------------------------------------------------- mapping


def _preferences_out(state: TicketState) -> s.PreferencesOut | None:
    """Map the ticket's form preferences, if any."""
    p = state.preferences
    if p is None:
        return None
    return s.PreferencesOut(
        item_ids=p.item_ids, problem=p.problem, preferred_outcome=p.preferred_outcome
    )


def _order_out(summary: OrderSummary) -> s.OrderOut:
    """Map a service order summary to the API shape."""
    info = {i.item_id: i for i in summary.items}
    o = summary.order
    return s.OrderOut(
        order_id=o.order_id,
        status=o.status,
        ordered_at=o.ordered_at,
        delivered_at=o.delivered_at,
        total=o.total,
        refunded_total=o.refunded_total,
        items=[
            s.OrderItemOut(
                item_id=item.item_id,
                sku=item.sku,
                name=item.name,
                category=item.category,
                price=item.price,
                returnable=info[item.item_id].returnable,
                return_window_days=info[item.item_id].return_window_days,
                return_by=info[item.item_id].return_by,
                within_window=info[item.item_id].within_window,
            )
            for item in o.items
        ],
    )


def _pending_out(state: TicketState, pending: dict[str, Any] | None) -> s.PendingOut | None:
    """Map a raw interrupt payload to the typed `PendingOut`."""
    if pending is None:
        return None
    if pending["type"] == "order_id_request":
        return s.PendingOut(
            type="order_id_request",
            reason=pending["reason"],
            attempt=pending["attempt"],
            max_attempts=pending["max_attempts"],
            order_id_given=pending.get("order_id_given"),
        )
    proposal = state.proposal
    max_refund = (
        guardrails.refund_cap(state.order, proposal.item_ids)
        if state.order is not None and proposal is not None
        else None
    )
    return s.PendingOut(
        type="approval_request",
        proposal=s.ProposalOut(**proposal.model_dump()) if proposal else None,
        triggered_rules=pending.get("triggered_rules", []),
        max_refund=max_refund,
        error=pending.get("error"),
    )


def _detail(view: TicketView, service: TriageService, business_date: date) -> s.TicketDetailOut:
    """Map a ticket view to the reviewer-facing detail shape."""
    st = view.state
    router, proposal, guard, final = (
        st.router_result,
        st.proposal,
        st.guardrail_decision,
        st.final_decision,
    )
    order = None
    if st.order is not None:
        order = _order_out(service.order(st.customer_id, st.order.order_id, as_of=business_date))
    customer = (
        s.CustomerRiskOut(**st.customer.model_dump(include=set(s.CustomerRiskOut.model_fields)))
        if st.customer
        else None
    )
    return s.TicketDetailOut(
        ticket_id=st.ticket_id,
        customer_id=st.customer_id,
        message=st.customer_message,
        customer_replies=st.customer_replies,
        preferences=_preferences_out(st),
        status=st.status,
        waiting_for=_WAITING.get(st.status),
        intent=router.intent if router else None,
        risk_signals=router.risk_signals if router else [],
        order_id=router.order_id if router else st.selected_order_id,
        order=order,
        customer=customer,
        proposal=s.ProposalOut(**proposal.model_dump()) if proposal else None,
        guardrail_outcome=guard.outcome if guard else None,
        triggered_rules=guard.triggered_rules if guard else [],
        pending=_pending_out(st, view.pending),
        refund=(
            s.RefundOut(
                **st.refund_record.model_dump(include={"refund_id", "amount", "approved_by"})
            )
            if st.refund_record
            else None
        ),
        resolution=final.resolution if final else None,
        final_reason_code=final.reason_code if final else None,
        offer_id=final.offer_id if final else None,
        llm_calls=len(st.llm_trace),
    )


def _question(pending: dict[str, Any] | None) -> str | None:
    """Return the plain-language question a paused ticket asks the customer, if any."""
    if not pending or pending["type"] != "order_id_request":
        return None
    given = pending.get("order_id_given")
    lead = {
        "missing": "Which order is this about?",
        "not_found": f"We couldn't find order {given}.",
        "not_owned": f"Order {given} isn't on your account.",
    }[pending["reason"]]
    return f"{lead} Please reply with the order ID (for example ORD-1042) from Your orders."


_RESOLUTION_TEXT = {
    Resolution.REFUND: "Refund issued",
    Resolution.REPLACEMENT: "A replacement is on its way",
    Resolution.STORE_CREDIT: "Store credit issued",
    Resolution.EXPLAIN_POLICY: "We've explained the relevant return policy",
    Resolution.ORDER_STATUS_UPDATE: "Order status shared",
    Resolution.ESCALATE: "Passed to a support specialist",
    Resolution.NO_ACTION: "No action needed",
}


def _timeline(events: list[AuditEvent]) -> list[s.TimelineEntry]:
    """Turn the audit log into customer-visible milestones (no internal details)."""
    entries: list[s.TimelineEntry] = []

    def add(event: AuditEvent, kind: str, text: str) -> None:
        """Append a milestone unless the previous one is the same kind."""
        if not entries or entries[-1].kind != kind:
            entries.append(s.TimelineEntry(at=event.at, kind=kind, text=text))

    for e in events:
        p = e.payload
        if e.node == "router" and not entries:
            add(e, "received", "We received your request")
        elif e.node == "order_check" and p.get("result") == "ask_customer":
            add(e, "order_id_requested", "We asked which order this is about")
        elif e.node == "ask_customer" and not p.get("paused"):
            add(e, "customer_replied", "You replied")
        elif e.node == "guardrail" and p.get("status") == TicketStatus.AWAITING_APPROVAL.value:
            add(e, "in_review", "A member of our team is reviewing your request")
        elif e.node == "refund" and p.get("refund_record"):
            amount = p["refund_record"]["amount"]
            add(e, "refunded", f"Refund of {amount} issued")
        elif e.node == "finalize" and p.get("final_decision"):
            resolution = Resolution(p["final_decision"]["resolution"])
            add(e, "resolved", _RESOLUTION_TEXT[resolution])
    return entries


def _customer_ticket(view: TicketView, service: TriageService) -> s.CustomerTicketOut:
    """Map a ticket to the customer-facing shape."""
    st = view.state
    final = st.final_decision
    outcome = None
    if final is not None:
        offer = final.resolution.value if final.offer_id else None
        outcome = s.CustomerOutcome(
            resolution=final.resolution, refund_amount=final.refund_amount, offer=offer
        )
    row = next(
        t for t in service.tickets(customer_id=st.customer_id) if t.ticket_id == st.ticket_id
    )
    return s.CustomerTicketOut(
        ticket_id=st.ticket_id,
        order_id=st.router_result.order_id if st.router_result else st.selected_order_id,
        message=st.customer_message,
        status=st.status,
        waiting_for=_WAITING.get(st.status),
        preferences=_preferences_out(st),
        question=_question(view.pending),
        outcome=outcome,
        timeline=_timeline(service.audit(st.ticket_id)),
        created_at=row.created_at,
    )


def _ticket_out(row) -> s.TicketOut:
    """Map a service ticket row to the API list shape."""
    return s.TicketOut(**row.model_dump())


# --------------------------------------------------------------------------- app


def create_app(
    services: AppServices | None = None,
    *,
    business_date: date | None = None,
    cors_origins: list[str] | None = None,
) -> FastAPI:
    """Build the FastAPI app. Tests pass `services`; by default they come from the environment."""
    if services is None:
        db = os.environ.get("TRIAGE_DB", str(DEFAULT_DB_PATH))
        profile = os.environ.get("TRIAGE_LLM_PROFILE") or None
        services = AppServices(
            read=lambda: TriageService.open(db, need_llm=False),
            write=lambda: TriageService.open(db, profile=profile),
        )
    if business_date is None:
        env_date = os.environ.get("TRIAGE_BUSINESS_DATE")
        business_date = date.fromisoformat(env_date) if env_date else date.today()
    if cors_origins is None:
        origins = os.environ.get("TRIAGE_CORS_ORIGINS", DEFAULT_CORS_ORIGINS)
        cors_origins = [o.strip() for o in origins.split(",") if o.strip()]

    app = FastAPI(
        title="Support Triage & Refund Guardrail API",
        version="0.1.0",
        description="Customer portal and reviewer console endpoints over the triage workflow.",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.services = services

    @app.exception_handler(NotFoundError)
    def _not_found(request: Request, exc: NotFoundError) -> JSONResponse:
        """Unknown customer / order / ticket → 404."""
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(TicketError)
    def _conflict(request: Request, exc: TicketError) -> JSONResponse:
        """Request not valid for the ticket's current state → 409."""
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(ServiceUnavailable)
    def _unavailable(request: Request, exc: ServiceUnavailable) -> JSONResponse:
        """No LLM configured → 503."""
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    errors = {
        404: {"model": s.ErrorOut, "description": "Not found"},
        409: {"model": s.ErrorOut, "description": "Not valid in the ticket's current state"},
        503: {"model": s.ErrorOut, "description": "Ticket processing unavailable (no LLM)"},
    }

    # ------------------------------------------------------------------ shared

    @app.get("/health", tags=["meta"])
    def health() -> dict[str, str]:
        """Liveness check."""
        return {"status": "ok"}

    @app.get("/meta", response_model=s.MetaOut, tags=["meta"])
    def meta() -> s.MetaOut:
        """Enums and settings for building UI forms."""
        with services.lock:
            workflow = services.read().deps.workflow
            available = services.llm_available()
        return s.MetaOut(
            business_date=business_date,
            auto_refund_limit=workflow.guardrails.auto_refund_limit,
            max_order_id_requests=workflow.intake.max_order_id_requests,
            actions=list(Action),
            override_actions=_OVERRIDES,
            resolutions=list(Resolution),
            statuses=list(TicketStatus),
            llm_available=available,
        )

    # ------------------------------------------------------------------ customer portal

    @app.get("/customers", response_model=list[s.CustomerOut], tags=["customer portal"])
    def list_customers() -> list[s.CustomerOut]:
        """List customers (demo: lets a UI pick who to act as; there is no auth)."""
        with services.lock:
            rows = services.read().conn.execute(
                "SELECT customer_id, name, created_at FROM customers ORDER BY customer_id"
            )
            return [
                s.CustomerOut(customer_id=r[0], name=r[1], member_since=date.fromisoformat(r[2]))
                for r in rows.fetchall()
            ]

    @app.get(
        "/customers/{customer_id}",
        response_model=s.CustomerOut,
        responses=errors,
        tags=["customer portal"],
    )
    def get_customer(customer_id: str) -> s.CustomerOut:
        """A customer's profile."""
        with services.lock:
            c = services.read().customer(customer_id)
        return s.CustomerOut(customer_id=c.customer_id, name=c.name, member_since=c.created_at)

    @app.get(
        "/customers/{customer_id}/orders",
        response_model=list[s.OrderOut],
        responses=errors,
        tags=["customer portal"],
    )
    def list_orders(customer_id: str) -> list[s.OrderOut]:
        """The customer's orders (newest first) with item IDs and return-by dates."""
        with services.lock:
            return [_order_out(o) for o in services.read().orders(customer_id, as_of=business_date)]

    @app.get(
        "/customers/{customer_id}/orders/{order_id}",
        response_model=s.OrderOut,
        responses=errors,
        tags=["customer portal"],
    )
    def get_order(customer_id: str, order_id: str) -> s.OrderOut:
        """One of the customer's orders."""
        with services.lock:
            return _order_out(services.read().order(customer_id, order_id, as_of=business_date))

    @app.get(
        "/customers/{customer_id}/tickets",
        response_model=list[s.TicketOut],
        responses=errors,
        tags=["customer portal"],
    )
    def list_customer_tickets(customer_id: str) -> list[s.TicketOut]:
        """The customer's tickets, newest first."""
        with services.lock:
            service = services.read()
            service.customer(customer_id)
            return [_ticket_out(t) for t in service.tickets(customer_id=customer_id)]

    @app.get(
        "/customers/{customer_id}/tickets/{ticket_id}",
        response_model=s.CustomerTicketOut,
        responses=errors,
        tags=["customer portal"],
    )
    def get_customer_ticket(customer_id: str, ticket_id: str) -> s.CustomerTicketOut:
        """A ticket as the customer sees it: timeline, any question for them, and the outcome."""
        with services.lock:
            service = services.read()
            view = service.view(ticket_id)
            if view.state.customer_id != customer_id:
                raise NotFoundError(f"Unknown ticket {ticket_id!r}")
            return _customer_ticket(view, service)

    @app.post(
        "/tickets",
        response_model=s.CustomerTicketOut,
        status_code=status.HTTP_201_CREATED,
        responses=errors,
        tags=["customer portal"],
    )
    def create_ticket(body: s.TicketCreate) -> s.CustomerTicketOut:
        """Submit a help-form ticket; run it until it finishes or pauses.

        Optional `order_id`, `item_ids`, `problem`, and `preferred_outcome` are passed to the policy
        agent as the customer's preferences.
        """
        with services.lock:
            service = services.write()
            preferences = CustomerPreferences(
                item_ids=body.item_ids,
                problem=body.problem,
                preferred_outcome=body.preferred_outcome,
            )
            view = service.submit(
                body.customer_id,
                body.message,
                submitted_on=business_date,
                order_id=body.order_id,
                preferences=preferences,
            )
            return _customer_ticket(view, service)

    @app.post(
        "/tickets/{ticket_id}/reply",
        response_model=s.CustomerTicketOut,
        responses=errors,
        tags=["customer portal"],
    )
    def reply(ticket_id: str, body: s.ReplyIn) -> s.CustomerTicketOut:
        """Answer the ticket's order-ID question."""
        with services.lock:
            service = services.write()
            return _customer_ticket(service.reply(ticket_id, body.reply), service)

    # ------------------------------------------------------------------ reviewer console

    @app.get("/reviews/pending", response_model=list[s.TicketOut], tags=["reviewer console"])
    def pending_reviews() -> list[s.TicketOut]:
        """Tickets waiting for a reviewer, newest first."""
        with services.lock:
            rows = services.read().tickets(status=TicketStatus.AWAITING_APPROVAL)
            return [_ticket_out(t) for t in rows]

    @app.post(
        "/reviews/{ticket_id}",
        response_model=s.TicketDetailOut,
        responses=errors,
        tags=["reviewer console"],
    )
    def submit_review(ticket_id: str, body: s.ReviewIn) -> s.TicketDetailOut:
        """Approve (optionally with an edited amount) or reject (optionally with an override)."""
        with services.lock:
            service = services.write()
            if body.decision.value == "approve":
                if body.override_action is not None:
                    raise TicketError("override_action is only allowed when rejecting")
                view = service.approve(
                    ticket_id, body.reviewer, amount=body.approved_amount, note=body.note
                )
            else:
                if body.approved_amount is not None:
                    raise TicketError("approved_amount is only allowed when approving")
                view = service.reject(
                    ticket_id, body.reviewer, override=body.override_action, note=body.note
                )
            return _detail(view, service, business_date)

    @app.get("/tickets", response_model=list[s.TicketOut], tags=["reviewer console"])
    def list_tickets(
        status_filter: Annotated[TicketStatus | None, Query(alias="status")] = None,
        customer_id: str | None = None,
    ) -> list[s.TicketOut]:
        """All tickets, newest first, optionally filtered."""
        with services.lock:
            rows = services.read().tickets(customer_id=customer_id, status=status_filter)
            return [_ticket_out(t) for t in rows]

    @app.get(
        "/tickets/{ticket_id}",
        response_model=s.TicketDetailOut,
        responses=errors,
        tags=["reviewer console"],
    )
    def get_ticket(ticket_id: str) -> s.TicketDetailOut:
        """Full ticket detail: proposal, triggered rules, customer risk, pending request."""
        with services.lock:
            service = services.read()
            return _detail(service.view(ticket_id), service, business_date)

    @app.get(
        "/tickets/{ticket_id}/audit",
        response_model=list[s.AuditEventOut],
        responses=errors,
        tags=["reviewer console"],
    )
    def get_audit(ticket_id: str) -> list[s.AuditEventOut]:
        """The ticket's node-by-node audit log, including LLM calls."""
        with services.lock:
            events = services.read().audit(ticket_id)
        return [s.AuditEventOut(id=e.id, node=e.node, at=e.at, payload=e.payload) for e in events]

    @app.post(
        "/tickets/{ticket_id}/retry",
        response_model=s.TicketDetailOut,
        responses=errors,
        tags=["reviewer console"],
    )
    def retry(ticket_id: str) -> s.TicketDetailOut:
        """Re-run a ticket that stopped on an error, from its last checkpoint."""
        with services.lock:
            service = services.write()
            return _detail(service.retry(ticket_id), service, business_date)

    return app
