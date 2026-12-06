"""LangGraph wiring of the triage workflow (spec §3, §7).

Guardrail thresholds come from `config/workflow.yaml`; small low-risk refunds that pass every
guardrail (`auto_ok`) go straight to the Refund Executor. Every node writes an audit event
(spec §4.2) and every LLM call is recorded in `TicketState.llm_trace` (spec §6.6).

The approval node is still the M1 stub: it consumes a review already present in the state, or
otherwise ends the run with status `awaiting_approval`. M5 replaces it with a real `interrupt()`
and a durable SQLite checkpointer.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from triage import audit, finalizer, guardrails, refunds, tools
from triage.agents import order_policy, router
from triage.llm import GenerationParams, LLMClient, LLMOutputError
from triage.llm.recording import RecordingClient
from triage.llm.registry import build_role_clients
from triage.llm.structured import DEFAULT_MAX_RETRIES
from triage.state import (
    Action,
    GuardrailOutcome,
    Intent,
    Resolution,
    ReviewDecision,
    TicketState,
    TicketStatus,
)
from triage.workflow_config import WorkflowConfig, load_workflow_config

Update = dict[str, Any]
NodeFn = Callable[[TicketState], tuple[Update, dict[str, Any]]]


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
        clients = build_role_clients(profile)
        return cls(
            conn=conn,
            router_llm=clients.router,
            policy_llm=clients.policy,
            router_params=clients.router_role.params,
            policy_params=clients.policy_role.params,
            max_output_retries=clients.max_output_retries,
            policy_tool_mode=clients.policy_role.tool_mode,
            max_tool_steps=clients.policy_role.max_tool_steps,
            router_model=clients.router_model,
            policy_model=clients.policy_model,
            workflow=load_workflow_config(),
        )


# --------------------------------------------------------------------------- nodes


def _router_node(deps: Deps, llm: RecordingClient) -> NodeFn:
    """Build the Intake Router node: classify the ticket; leave `router_result` empty on failure."""

    def node(state: TicketState) -> tuple[Update, dict[str, Any]]:
        """Run the Intake Router Agent."""
        try:
            outcome = router.route_result(
                llm,
                state.customer_message,
                customer_replies=state.customer_replies,
                params=deps.router_params,
                max_retries=deps.max_output_retries,
            )
            result, summary = outcome.value, {"outcome": "valid", "attempts": outcome.attempts}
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
        executor = order_policy.ToolExecutor(
            deps.conn, state.customer_id, state.submitted_on, lookback_days=lookback
        )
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


def _guardrail_node(deps: Deps) -> NodeFn:
    """Build the guardrail node with the configured thresholds."""

    def node(state: TicketState) -> tuple[Update, dict[str, Any]]:
        """Run the deterministic guardrail engine."""
        update = {
            "guardrail_decision": guardrails.evaluate(state, deps.workflow.guardrails),
            "status": TicketStatus.GUARDRAIL_CHECKED,
        }
        return update, {}

    return node


def _approval_node(state: TicketState) -> tuple[Update, dict[str, Any]]:
    """Stub approval gate: pass through if a review is present, else mark awaiting approval."""
    if state.review is None:
        return {"status": TicketStatus.AWAITING_APPROVAL}, {}
    return {}, {"review": state.review}


def _refund_node(state: TicketState) -> tuple[Update, dict[str, Any]]:
    """Execute the approved refund."""
    update = {"refund_record": refunds.execute_refund(state), "status": TicketStatus.REFUNDING}
    return update, {}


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
    """Wrap a node so it writes one audit event with its output, then returns its state update."""

    def node(state: TicketState) -> Update:
        """Run the node and log it."""
        update, extra = fn(state)
        logged = {k: v for k, v in update.items() if k not in ("llm_trace", "tool_calls")}
        if "tool_calls" in update:
            logged["tool_calls"] = update["tool_calls"][len(state.tool_calls) :]
        audit.record_event(conn, state.ticket_id, name, {**logged, **extra})
        return update

    return node


# --------------------------------------------------------------------------- routing


def _after_router(state: TicketState) -> str:
    """Skip the policy step when routing failed or the ticket is out of scope."""
    if state.router_result is None or state.router_result.intent == Intent.OTHER:
        return "finalize"
    return "order_policy"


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
    """End the run if still awaiting review; execute a refund only if a refund was approved."""
    if state.review is None:
        return END
    approved_refund = (
        state.review.decision == ReviewDecision.APPROVE
        and state.proposal is not None
        and state.proposal.primary_action == Action.REFUND
    )
    return "refund" if approved_refund else "finalize"


# --------------------------------------------------------------------------- build / run


def build_graph(deps: Deps) -> CompiledStateGraph:
    """Wire all nodes and edges and return the compiled workflow graph."""
    router_llm = RecordingClient(deps.router_llm, role="router", model=deps.router_model)
    policy_llm = RecordingClient(deps.policy_llm, role="policy", model=deps.policy_model)
    nodes: dict[str, NodeFn] = {
        "router": _router_node(deps, router_llm),
        "order_policy": _order_policy_node(deps, policy_llm),
        "guardrail": _guardrail_node(deps),
        "approval": _approval_node,
        "refund": _refund_node,
        "finalize": _finalize_node(deps),
    }
    graph = StateGraph(TicketState)
    for name, fn in nodes.items():
        graph.add_node(name, _audited(deps.conn, name, fn))

    graph.add_edge(START, "router")
    graph.add_conditional_edges("router", _after_router, ["order_policy", "finalize"])
    graph.add_edge("order_policy", "guardrail")
    graph.add_conditional_edges("guardrail", _after_guardrail, ["approval", "refund", "finalize"])
    graph.add_conditional_edges("approval", _after_approval, ["refund", "finalize", END])
    graph.add_edge("refund", "finalize")
    graph.add_edge("finalize", END)
    return graph.compile()


def run_ticket(graph: CompiledStateGraph, state: TicketState) -> TicketState:
    """Run a ticket through the graph and return the resulting state."""
    return TicketState.model_validate(graph.invoke(state))
