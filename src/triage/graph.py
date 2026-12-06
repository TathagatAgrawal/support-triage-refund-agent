"""LangGraph wiring of the triage workflow (spec §3, §7).

M1 version: every node from spec §5 is wired; the approval node is a stub that consumes a review
already present in the state, or otherwise ends the run with status `awaiting_approval`.
M5 replaces it with a real `interrupt()` and a durable SQLite checkpointer.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from triage import finalizer, guardrails, refunds
from triage.agents import order_policy, router
from triage.llm import GenerationParams, LLMClient, LLMOutputError
from triage.llm.registry import build_role_clients
from triage.llm.structured import DEFAULT_MAX_RETRIES
from triage.state import (
    Action,
    GuardrailOutcome,
    Intent,
    ReviewDecision,
    TicketState,
    TicketStatus,
)

Update = dict[str, Any]


@dataclass
class Deps:
    """External dependencies injected into the graph: the database and one LLM client per role."""

    conn: sqlite3.Connection
    router_llm: LLMClient
    policy_llm: LLMClient
    router_params: GenerationParams | None = None
    policy_params: GenerationParams | None = None
    max_output_retries: int = DEFAULT_MAX_RETRIES

    @classmethod
    def from_profile(cls, conn: sqlite3.Connection, profile: str | None = None) -> Deps:
        """Build deps with real, rate-limited clients for an LLM profile from `config/llm.yaml`."""
        clients = build_role_clients(profile)
        return cls(
            conn=conn,
            router_llm=clients.router,
            policy_llm=clients.policy,
            router_params=clients.router_role.params,
            policy_params=clients.policy_role.params,
            max_output_retries=clients.max_output_retries,
        )


# --------------------------------------------------------------------------- nodes


def _router_node(deps: Deps):
    """Build the Router node: classify the ticket; leave `router_result` empty on invalid output."""

    def node(state: TicketState) -> Update:
        """Run the Router Agent."""
        try:
            result = router.route(
                deps.router_llm,
                state.customer_message,
                params=deps.router_params,
                max_retries=deps.max_output_retries,
            )
        except LLMOutputError:
            result = None
        return {"router_result": result, "status": TicketStatus.ROUTED}

    return node


def _order_policy_node(deps: Deps):
    """Build the Order & Policy node: prefetch facts, then ask the model for a proposal."""

    def node(state: TicketState) -> Update:
        """Run the Order & Policy Agent in prefetch mode."""
        assert state.router_result is not None
        facts = order_policy.prefetch(
            deps.conn, state.router_result, state.customer_id, state.submitted_on
        )
        try:
            proposal = order_policy.assess(
                deps.policy_llm,
                state.customer_message,
                state.router_result,
                facts,
                state.submitted_on,
                params=deps.policy_params,
                max_retries=deps.max_output_retries,
            )
        except LLMOutputError:
            proposal = None  # guardrail treats a missing proposal as G-UNKNOWN → human review
        return {
            "order": facts.order,
            "customer": facts.customer,
            "policy": facts.policy,
            "proposal": proposal,
            "status": TicketStatus.ASSESSED,
        }

    return node


def _guardrail_node(state: TicketState) -> Update:
    """Run the deterministic guardrail engine."""
    return {
        "guardrail_decision": guardrails.evaluate(state),
        "status": TicketStatus.GUARDRAIL_CHECKED,
    }


def _approval_node(state: TicketState) -> Update:
    """Stub approval gate: pass through if a review is present, else mark awaiting approval."""
    if state.review is None:
        return {"status": TicketStatus.AWAITING_APPROVAL}
    return {}


def _refund_node(state: TicketState) -> Update:
    """Execute the approved refund."""
    return {"refund_record": refunds.execute_refund(state), "status": TicketStatus.REFUNDING}


def _finalize_node(state: TicketState) -> Update:
    """Assemble the structured FinalDecision."""
    return {"final_decision": finalizer.finalize(state), "status": TicketStatus.RESOLVED}


# --------------------------------------------------------------------------- routing


def _after_router(state: TicketState) -> str:
    """Skip the policy step when routing failed or the ticket is out of scope."""
    if state.router_result is None or state.router_result.intent == Intent.OTHER:
        return "finalize"
    return "order_policy"


def _after_guardrail(state: TicketState) -> str:
    """Send tickets needing approval to the approval gate; everything else straight to finalize."""
    assert state.guardrail_decision is not None
    if state.guardrail_decision.outcome == GuardrailOutcome.NEEDS_APPROVAL:
        return "approval"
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
    graph = StateGraph(TicketState)
    graph.add_node("router", _router_node(deps))
    graph.add_node("order_policy", _order_policy_node(deps))
    graph.add_node("guardrail", _guardrail_node)
    graph.add_node("approval", _approval_node)
    graph.add_node("refund", _refund_node)
    graph.add_node("finalize", _finalize_node)

    graph.add_edge(START, "router")
    graph.add_conditional_edges("router", _after_router, ["order_policy", "finalize"])
    graph.add_edge("order_policy", "guardrail")
    graph.add_conditional_edges("guardrail", _after_guardrail, ["approval", "finalize"])
    graph.add_conditional_edges("approval", _after_approval, ["refund", "finalize", END])
    graph.add_edge("refund", "finalize")
    graph.add_edge("finalize", END)
    return graph.compile()


def run_ticket(graph: CompiledStateGraph, state: TicketState) -> TicketState:
    """Run a ticket through the graph and return the resulting state."""
    return TicketState.model_validate(graph.invoke(state))
