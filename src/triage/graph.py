"""LangGraph wiring of the triage workflow (spec §3, §7, §9).

Flow: Intake Router → Order Check (asks the customer for a usable order ID, bounded) → Order &
Policy Agent → Guardrails → [auto-refund | human approval | finalize] → Finalize.

Two nodes pause with LangGraph `interrupt()`: `ask_customer` (waits for the customer's reply with
an order ID) and `approval` (waits for a reviewer's decision). Pausing requires a checkpointer; the
state is stored under `thread_id` = `ticket_id`, so a different process can resume the ticket.

Guardrail thresholds come from `config/workflow.yaml`. Every node writes an audit event (spec
§4.2), including a `paused` event when it interrupts, and every LLM call is recorded in
`TicketState.llm_trace` (spec §6.6).
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from triage import audit, finalizer, guardrails, refunds, tools
from triage.agents import order_policy, router
from triage.checkpoint import memory_checkpointer
from triage.llm import GenerationParams, LLMClient, LLMOutputError
from triage.llm.recording import RecordingClient
from triage.llm.registry import RoleClients, build_role_clients
from triage.llm.structured import DEFAULT_MAX_RETRIES
from triage.state import (
    Action,
    GuardrailOutcome,
    Intent,
    OrderIdRequest,
    ReasonCode,
    Resolution,
    Review,
    ReviewDecision,
    RouterResult,
    TicketState,
    TicketStatus,
)
from triage.workflow_config import WorkflowConfig, load_workflow_config

Update = dict[str, Any]
NodeFn = Callable[[TicketState], tuple[Update, dict[str, Any]]]

ORDER_ID_REQUEST = "order_id_request"
APPROVAL_REQUEST = "approval_request"
_NEEDS_ORDER = {Intent.REFUND_REQUEST, Intent.ORDER_STATUS}
_ORDER_ID_IN_TEXT = re.compile(r"\bORD\W{0,2}\d+\b", re.IGNORECASE)


@dataclass
class Deps:
    """External dependencies injected into the graph: the database and one LLM client per role."""

    conn: sqlite3.Connection
    router_llm: LLMClient
    policy_llm: LLMClient
    router_params: GenerationParams | None = None
    policy_params: GenerationParams | None = None
    max_output_retries: int = DEFAULT_MAX_RETRIES
    policy_tool_mode: Literal["agentic", "prefetch"] = "prefetch"
    max_tool_steps: int = order_policy.DEFAULT_MAX_TOOL_STEPS
    router_model: str = "unlabeled"
    policy_model: str = "unlabeled"
    workflow: WorkflowConfig = field(default_factory=WorkflowConfig)

    @classmethod
    def from_profile(cls, conn: sqlite3.Connection, profile: str | None = None) -> Deps:
        """Build deps from `config/llm.yaml` (LLM profile) and `config/workflow.yaml`."""
        return cls.from_clients(conn, build_role_clients(profile), load_workflow_config())

    @classmethod
    def from_clients(
        cls,
        conn: sqlite3.Connection,
        clients: RoleClients,
        workflow: WorkflowConfig,
        *,
        router_llm: LLMClient | None = None,
        policy_llm: LLMClient | None = None,
    ) -> Deps:
        """Build deps from already-built role clients (optionally wrapped, e.g. with a cache)."""
        return cls(
            conn=conn,
            router_llm=router_llm or clients.router,
            policy_llm=policy_llm or clients.policy,
            router_params=clients.router_role.params,
            policy_params=clients.policy_role.params,
            max_output_retries=clients.max_output_retries,
            policy_tool_mode=clients.policy_role.tool_mode,
            max_tool_steps=clients.policy_role.max_tool_steps,
            router_model=clients.router_model,
            policy_model=clients.policy_model,
            workflow=workflow,
        )


def extract_order_id(text: str) -> str | None:
    """Return the first order ID in `text`, normalized (e.g. "ORD-1042"), or None."""
    match = _ORDER_ID_IN_TEXT.search(text)
    if match is None:
        return None
    return f"ORD-{re.sub(r'\D', '', match.group(0))}"


# --------------------------------------------------------------------------- LLM nodes


def _router_node(deps: Deps, llm: RecordingClient) -> NodeFn:
    """Build the Intake Router node: classify the ticket; leave `router_result` empty on failure."""

    def node(state: TicketState) -> tuple[Update, dict[str, Any]]:
        """Run the Intake Router Agent (also re-run after a customer reply without an order ID)."""
        if not state.customer_message.strip() and not state.customer_replies:
            # A form-only ticket: nothing for the model to read, so route from the form in code.
            result = RouterResult(intent=Intent.REFUND_REQUEST, order_id=state.selected_order_id)
            update = {"router_result": result, "status": TicketStatus.ROUTED}
            return update, {"outcome": "from_form"}
        try:
            outcome = router.route_result(
                llm,
                state.customer_message,
                customer_replies=state.customer_replies,
                params=deps.router_params,
                max_retries=deps.max_output_retries,
            )
            result, summary = outcome.value, {"outcome": "valid", "attempts": outcome.attempts}
            if result.order_id is None and state.selected_order_id:
                # The customer picked the order in a UI and didn't repeat its ID in the text.
                result = result.model_copy(update={"order_id": state.selected_order_id})
                summary["order_id_from"] = "selected"
        except LLMOutputError as exc:
            result, summary = None, {"outcome": "invalid", "error": str(exc)}
        trace = llm.drain()
        update = {
            "router_result": result,
            "llm_trace": [*state.llm_trace, *trace],
            "status": TicketStatus.ROUTED,
        }
        return update, {**summary, "llm_calls": trace}

    return node


def _order_policy_node(deps: Deps, llm: RecordingClient) -> NodeFn:
    """Build the Order & Policy node (prefetch or agentic tool mode)."""

    def node(state: TicketState) -> tuple[Update, dict[str, Any]]:
        """Run the Order & Policy Agent; snapshots for the guardrail are always prefetched."""
        assert state.router_result is not None
        lookback = deps.workflow.guardrails.repeat_refund_lookback_days
        facts = order_policy.prefetch(
            deps.conn,
            state.router_result,
            state.customer_id,
            state.submitted_on,
            lookback_days=lookback,
        )
        executor = order_policy.ToolExecutor(deps.conn, state.customer_id, state.submitted_on)
        proposal = None
        summary: dict[str, Any] = {"tool_mode": deps.policy_tool_mode}
        try:
            if deps.policy_tool_mode == "agentic":
                assessment = order_policy.assess_agentic(
                    llm,
                    state.customer_message,
                    state.router_result,
                    executor,
                    state.submitted_on,
                    params=deps.policy_params,
                    max_retries=deps.max_output_retries,
                    max_tool_steps=deps.max_tool_steps,
                    preferences=state.preferences,
                )
            else:
                assessment = order_policy.assess_prefetch(
                    llm,
                    state.customer_message,
                    state.router_result,
                    facts,
                    state.submitted_on,
                    params=deps.policy_params,
                    max_retries=deps.max_output_retries,
                    preferences=state.preferences,
                )
            proposal = assessment.proposal.value
            summary |= {
                "outcome": "valid",
                "attempts": assessment.proposal.attempts,
                "tool_steps": assessment.tool_steps,
            }
        except LLMOutputError as exc:
            # A missing proposal is treated by the guardrail as G-UNKNOWN → human review.
            summary |= {"outcome": "invalid", "error": str(exc)}
        trace = llm.drain()
        update = {
            "order": facts.order,
            "customer": facts.customer,
            "policy": facts.policy,
            "proposal": proposal,
            "tool_calls": [*state.tool_calls, *executor.calls],
            "llm_trace": [*state.llm_trace, *trace],
            "status": TicketStatus.ASSESSED,
        }
        return update, {**summary, "llm_calls": trace}

    return node


# --------------------------------------------------------------------------- intake: order ID


def _order_check_node(deps: Deps) -> NodeFn:
    """Build the Order Check node: require a usable order ID for refund / status tickets."""

    def node(state: TicketState) -> tuple[Update, dict[str, Any]]:
        """Pass, request an order ID from the customer, or give up after the configured asks."""
        assert state.router_result is not None
        order_id = state.router_result.order_id
        order = tools.get_order(deps.conn, order_id) if order_id else None
        if order is not None and order.customer_id == state.customer_id:
            return {"status": TicketStatus.ROUTED}, {"result": "ok", "order_id": order_id}

        reason = "missing" if not order_id else ("not_found" if order is None else "not_owned")
        asked = len(state.order_id_requests)
        if asked < deps.workflow.intake.max_order_id_requests:
            request = OrderIdRequest(reason=reason, attempt=asked + 1, order_id_given=order_id)
            update = {
                "order_id_requests": [*state.order_id_requests, request],
                "status": TicketStatus.AWAITING_CUSTOMER,
            }
            return update, {"result": "ask_customer", "request": request}

        escalation = (
            ReasonCode.INSUFFICIENT_INFO if reason == "missing" else ReasonCode.ORDER_NOT_FOUND
        )
        return {"escalation_reason": escalation}, {"result": "give_up", "reason": reason}

    return node


def _ask_customer_node(deps: Deps) -> NodeFn:
    """Build the Ask Customer node: pause until the customer replies to the order-ID request."""

    def node(state: TicketState) -> tuple[Update, dict[str, Any]]:
        """Interrupt with the request; on resume, store the reply and pick up an order ID in it."""
        request = state.order_id_requests[-1]
        reply = interrupt(
            {
                "type": ORDER_ID_REQUEST,
                "ticket_id": state.ticket_id,
                "reason": request.reason,
                "attempt": request.attempt,
                "max_attempts": deps.workflow.intake.max_order_id_requests,
                "order_id_given": request.order_id_given,
            }
        )
        reply = str(reply).strip()
        update: Update = {
            "customer_replies": [*state.customer_replies, reply],
            "status": TicketStatus.ROUTED,
        }
        found = extract_order_id(reply)
        if found and state.router_result is not None:
            # Fast path: an explicit order ID in the reply needs no LLM call.
            update["router_result"] = state.router_result.model_copy(update={"order_id": found})
        return update, {"reply": reply, "order_id_found": found}

    return node


# --------------------------------------------------------------------------- deterministic nodes


def _guardrail_node(deps: Deps) -> NodeFn:
    """Build the guardrail node with the configured thresholds."""

    def node(state: TicketState) -> tuple[Update, dict[str, Any]]:
        """Run the deterministic guardrail engine."""
        decision = guardrails.evaluate(state, deps.workflow.guardrails)
        status = (
            TicketStatus.AWAITING_APPROVAL
            if decision.outcome == GuardrailOutcome.NEEDS_APPROVAL
            else TicketStatus.GUARDRAIL_CHECKED
        )
        return {"guardrail_decision": decision, "status": status}, {}

    return node


def review_error(state: TicketState, review: Review, deps_workflow: WorkflowConfig) -> str | None:
    """Return why `review` can't be accepted for this ticket, or None if it is acceptable."""
    if review.approved_amount is not None:
        proposal = state.proposal
        if proposal is None or proposal.primary_action != Action.REFUND:
            return "approved_amount only applies to refund proposals"
        recheck = guardrails.evaluate(
            state.model_copy(update={"review": review}), deps_workflow.guardrails
        )
        if "G-AMOUNT-CAP" in recheck.triggered_rules:
            cap = guardrails.refund_cap(state.order, proposal.item_ids) if state.order else 0
            return f"approved_amount must be > 0 and ≤ {cap} (refundable amount)"
    return None


def _approval_node(deps: Deps) -> NodeFn:
    """Build the approval node: pause until a reviewer approves or rejects."""

    def node(state: TicketState) -> tuple[Update, dict[str, Any]]:
        """Interrupt with the proposal; re-interrupt with an error until the review is valid."""
        error: str | None = None
        while True:
            raw = interrupt(
                {
                    "type": APPROVAL_REQUEST,
                    "ticket_id": state.ticket_id,
                    "proposal": state.proposal.model_dump(mode="json") if state.proposal else None,
                    "triggered_rules": (
                        state.guardrail_decision.triggered_rules if state.guardrail_decision else []
                    ),
                    "error": error,
                }
            )
            try:
                review = Review.model_validate(raw)
            except ValidationError as exc:
                error = f"invalid review: {exc.errors()[0]['msg']}"
                continue
            error = review_error(state, review, deps.workflow)
            if error is None:
                break
        if review.reviewed_at is None:
            review = review.model_copy(update={"reviewed_at": datetime.now(UTC)})
        return {"review": review}, {"review": review}

    return node


def _refund_node(deps: Deps) -> NodeFn:
    """Build the refund node: write the refund to the ledger exactly once."""

    def node(state: TicketState) -> tuple[Update, dict[str, Any]]:
        """Execute the approved (or auto-approved) refund; a re-run returns the same entry."""
        record = refunds.execute_refund(deps.conn, state)
        return {"refund_record": record, "status": TicketStatus.REFUNDING}, {}

    return node


def _finalize_node(deps: Deps) -> NodeFn:
    """Build the finalize node: assemble the FinalDecision and record any alternative offer."""

    def node(state: TicketState) -> tuple[Update, dict[str, Any]]:
        """Assemble the structured FinalDecision; record replacement / store-credit offers."""
        decision = finalizer.finalize(state)
        if decision.resolution in (Resolution.REPLACEMENT, Resolution.STORE_CREDIT):
            offer_id = tools.offer_alternative(
                deps.conn,
                ticket_id=state.ticket_id,
                order_id=state.order.order_id if state.order else None,
                offer_type=decision.resolution.value,
            )
            decision = decision.model_copy(update={"offer_id": offer_id})
        return {"final_decision": decision, "status": TicketStatus.RESOLVED}, {}

    return node


def _audited(conn: sqlite3.Connection, name: str, fn: NodeFn) -> Callable[[TicketState], Update]:
    """Wrap a node so it writes one audit event with its output (or a `paused` event)."""

    def node(state: TicketState) -> Update:
        """Run the node and log it; log pauses and re-raise them to LangGraph."""
        try:
            update, extra = fn(state)
        except GraphInterrupt as pause:
            payloads = [i.value for i in pause.args[0]] if pause.args else []
            audit.record_event(conn, state.ticket_id, name, {"paused": True, "requests": payloads})
            raise
        logged = {k: v for k, v in update.items() if k not in ("llm_trace", "tool_calls")}
        if "tool_calls" in update:
            logged["tool_calls"] = update["tool_calls"][len(state.tool_calls) :]
        audit.record_event(conn, state.ticket_id, name, {**logged, **extra})
        return update

    return node


# --------------------------------------------------------------------------- routing


def _after_router(state: TicketState) -> str:
    """Out-of-scope or failed routing → finalize; refund/status → order check; else → policy."""
    if state.router_result is None or state.router_result.intent == Intent.OTHER:
        return "finalize"
    if state.router_result.intent in _NEEDS_ORDER:
        return "order_check"
    return "order_policy"


def _after_order_check(state: TicketState) -> str:
    """Continue to the policy agent, ask the customer, or give up."""
    if state.escalation_reason is not None:
        return "finalize"
    if state.status == TicketStatus.AWAITING_CUSTOMER:
        return "ask_customer"
    return "order_policy"


def _after_ask(state: TicketState) -> str:
    """A reply with an order ID goes straight to the order check; otherwise re-run intake."""
    if state.customer_replies and extract_order_id(state.customer_replies[-1]):
        return "order_check"
    return "router"


def _after_guardrail(state: TicketState) -> str:
    """Route to approval, straight to the refund (auto-approved), or to finalize."""
    assert state.guardrail_decision is not None
    outcome = state.guardrail_decision.outcome
    if outcome == GuardrailOutcome.NEEDS_APPROVAL:
        return "approval"
    if (
        outcome == GuardrailOutcome.AUTO_OK
        and state.proposal is not None
        and state.proposal.primary_action == Action.REFUND
    ):
        return "refund"
    return "finalize"


def _after_approval(state: TicketState) -> str:
    """Execute a refund only if a refund was approved."""
    assert state.review is not None
    approved_refund = (
        state.review.decision == ReviewDecision.APPROVE
        and state.proposal is not None
        and state.proposal.primary_action == Action.REFUND
    )
    return "refund" if approved_refund else "finalize"


# --------------------------------------------------------------------------- build / run


def build_graph(deps: Deps, checkpointer: BaseCheckpointSaver | None = None) -> CompiledStateGraph:
    """Wire all nodes and edges; compile with `checkpointer` (default: in-memory)."""
    router_llm = RecordingClient(deps.router_llm, role="router", model=deps.router_model)
    policy_llm = RecordingClient(deps.policy_llm, role="policy", model=deps.policy_model)
    nodes: dict[str, NodeFn] = {
        "router": _router_node(deps, router_llm),
        "order_check": _order_check_node(deps),
        "ask_customer": _ask_customer_node(deps),
        "order_policy": _order_policy_node(deps, policy_llm),
        "guardrail": _guardrail_node(deps),
        "approval": _approval_node(deps),
        "refund": _refund_node(deps),
        "finalize": _finalize_node(deps),
    }
    graph = StateGraph(TicketState)
    for name, fn in nodes.items():
        graph.add_node(name, _audited(deps.conn, name, fn))

    graph.add_edge(START, "router")
    graph.add_conditional_edges(
        "router", _after_router, ["order_check", "order_policy", "finalize"]
    )
    graph.add_conditional_edges(
        "order_check", _after_order_check, ["ask_customer", "order_policy", "finalize"]
    )
    graph.add_conditional_edges("ask_customer", _after_ask, ["order_check", "router"])
    graph.add_edge("order_policy", "guardrail")
    graph.add_conditional_edges("guardrail", _after_guardrail, ["approval", "refund", "finalize"])
    graph.add_conditional_edges("approval", _after_approval, ["refund", "finalize"])
    graph.add_edge("refund", "finalize")
    graph.add_edge("finalize", END)
    return graph.compile(checkpointer=checkpointer or memory_checkpointer())


def config_for(ticket_id: str) -> dict[str, Any]:
    """Return the LangGraph run config for a ticket's thread."""
    return {"configurable": {"thread_id": ticket_id}}


def current_state(graph: CompiledStateGraph, ticket_id: str) -> TicketState:
    """Return the latest checkpointed state of a ticket."""
    return TicketState.model_validate(graph.get_state(config_for(ticket_id)).values)


def pending_request(graph: CompiledStateGraph, ticket_id: str) -> dict[str, Any] | None:
    """Return the payload the ticket is paused on (order-ID or approval request), or None."""
    interrupts = graph.get_state(config_for(ticket_id)).interrupts
    return dict(interrupts[0].value) if interrupts else None


def run_ticket(graph: CompiledStateGraph, state: TicketState) -> TicketState:
    """Start a ticket; return its state when it finishes or pauses."""
    graph.invoke(state, config_for(state.ticket_id))
    return current_state(graph, state.ticket_id)


def resume(graph: CompiledStateGraph, ticket_id: str, value: Any) -> TicketState:
    """Resume a paused ticket with a customer reply (str) or a review (dict); return its state."""
    graph.invoke(Command(resume=value), config_for(ticket_id))
    return current_state(graph, ticket_id)
