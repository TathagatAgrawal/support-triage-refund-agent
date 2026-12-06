"""End-to-end tests of the graph with the scripted fake LLM adapter (incl. approval resume)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from triage.graph import Deps, build_graph, resume, run_ticket
from triage.llm.adapters.scripted import ScriptedLLMClient
from triage.state import (
    Action,
    Eligibility,
    GuardrailOutcome,
    Intent,
    PolicyProposal,
    Priority,
    ReasonCode,
    Resolution,
    Review,
    ReviewDecision,
    RouterResult,
    TicketStatus,
)

HEADPHONES = "My headphones arrived with one dead earcup on Order #ORD-1042; I want a refund."

REFUND_ROUTE = RouterResult(
    intent=Intent.REFUND_REQUEST, priority=Priority.NORMAL, order_id="ORD-1042"
)
REFUND_PROPOSAL = PolicyProposal(
    eligibility=Eligibility.ELIGIBLE,
    primary_action=Action.REFUND,
    proposed_amount=Decimal("149.99"),
    fallback_action=Action.REPLACEMENT,
    reason_code=ReasonCode.DEFECTIVE_IN_WINDOW,
    policy_citations=["RET-30D", "DEF-01"],
    rationale="Defective on arrival, delivered 11 days ago.",
)


@pytest.fixture
def run(conn):
    """Return a helper that runs a ticket through a graph built with the given scripts."""

    def runner(ticket, router_script, policy_script=(), review=None):
        """Run the ticket with scripted clients; if `review` is given, resume the approval pause."""
        router_llm = ScriptedLLMClient(router_script)
        policy_llm = ScriptedLLMClient(policy_script)
        graph = build_graph(Deps(conn=conn, router_llm=router_llm, policy_llm=policy_llm))
        state = run_ticket(graph, ticket)
        if review is not None:
            assert state.status == TicketStatus.AWAITING_APPROVAL
            state = resume(graph, ticket.ticket_id, review.model_dump(mode="json"))
        return state, router_llm, policy_llm

    return runner


def test_refund_request_pauses_for_approval(run, make_ticket):
    """A refund proposal stops at the approval gate without executing a refund."""
    state, router_llm, policy_llm = run(make_ticket(HEADPHONES), [REFUND_ROUTE], [REFUND_PROPOSAL])

    assert state.status == TicketStatus.AWAITING_APPROVAL
    assert state.order is not None and state.order.order_id == "ORD-1042"
    assert state.customer is not None and state.customer.customer_id == "C-001"
    assert state.guardrail_decision is not None
    assert state.guardrail_decision.outcome == GuardrailOutcome.NEEDS_APPROVAL
    assert state.guardrail_decision.triggered_rules == ["G-THRESHOLD"]  # 149.99 > 50.00 limit
    assert state.refund_record is None
    assert state.final_decision is None
    assert router_llm.remaining == 0 and policy_llm.remaining == 0


def test_approved_refund_executes_and_resolves(run, make_ticket):
    """With an approving review present, the refund executes and the decision records it."""
    ticket = make_ticket(HEADPHONES)
    review = Review(decision=ReviewDecision.APPROVE, reviewer="alex")
    state, _, _ = run(ticket, [REFUND_ROUTE], [REFUND_PROPOSAL], review=review)

    decision = state.final_decision
    assert state.status == TicketStatus.RESOLVED
    assert decision is not None
    assert decision.resolution == Resolution.REFUND
    assert decision.refund_amount == Decimal("149.99")
    assert decision.refund_id is not None and decision.refund_id == state.refund_record.refund_id
    assert decision.review is not None and decision.review.decision == ReviewDecision.APPROVE


def test_approved_refund_with_edited_amount(run, make_ticket):
    """A reviewer-edited amount is what gets refunded, and the edit is recorded."""
    ticket = make_ticket(HEADPHONES)
    review = Review(
        decision=ReviewDecision.APPROVE, reviewer="alex", approved_amount=Decimal("75.00")
    )
    state, _, _ = run(ticket, [REFUND_ROUTE], [REFUND_PROPOSAL], review=review)

    decision = state.final_decision
    assert decision is not None
    assert decision.refund_amount == Decimal("75.00")
    assert state.refund_record is not None and state.refund_record.amount == Decimal("75.00")
    assert decision.review is not None and decision.review.amount_edited is True


def test_rejected_refund_applies_fallback(run, make_ticket):
    """A rejecting review skips the refund and applies the proposal's fallback action."""
    ticket = make_ticket(HEADPHONES)
    review = Review(decision=ReviewDecision.REJECT, reviewer="alex")
    state, _, _ = run(ticket, [REFUND_ROUTE], [REFUND_PROPOSAL], review=review)

    assert state.refund_record is None
    assert state.final_decision is not None
    assert state.final_decision.resolution == Resolution.REPLACEMENT
    assert state.final_decision.refund_id is None


def test_rejected_refund_with_override(run, make_ticket):
    """A reviewer override takes precedence over the proposed fallback."""
    ticket = make_ticket(HEADPHONES)
    review = Review(
        decision=ReviewDecision.REJECT, reviewer="alex", override_action=Action.STORE_CREDIT
    )
    state, _, _ = run(ticket, [REFUND_ROUTE], [REFUND_PROPOSAL], review=review)

    assert state.final_decision is not None
    assert state.final_decision.resolution == Resolution.STORE_CREDIT
    assert state.final_decision.review is not None
    assert state.final_decision.review.override_applied is True


def test_order_status_auto_resolves(run, make_ticket):
    """A non-monetary order-status request resolves without human review."""
    route = RouterResult(intent=Intent.ORDER_STATUS, priority=Priority.LOW, order_id="ORD-1081")
    proposal = PolicyProposal(
        eligibility=Eligibility.INELIGIBLE,
        primary_action=Action.ORDER_STATUS_UPDATE,
        fallback_action=Action.NONE,
        reason_code=ReasonCode.ORDER_STATUS_INQUIRY,
        rationale="Order is shipped, not yet delivered.",
    )
    state, _, _ = run(make_ticket("Where is ORD-1081?", customer_id="C-005"), [route], [proposal])

    assert state.final_decision is not None
    assert state.final_decision.resolution == Resolution.ORDER_STATUS_UPDATE
    assert state.final_decision.guardrail_outcome == GuardrailOutcome.AUTO_OK
    assert state.final_decision.triggered_rules == ["G-SAFE"]


def test_out_of_scope_ticket_escalates_without_policy_call(run, make_ticket):
    """Intent `other` skips the policy agent and escalates."""
    route = RouterResult(intent=Intent.OTHER, priority=Priority.LOW)
    state, _, policy_llm = run(make_ticket("Do you sell bikes?"), [route])

    assert policy_llm.calls == []
    assert state.final_decision is not None
    assert state.final_decision.resolution == Resolution.ESCALATE
    assert state.final_decision.reason_code == ReasonCode.OUT_OF_SCOPE


def test_invalid_router_output_escalates(run, make_ticket):
    """Router output that stays unparseable through all retries fails safe to escalation."""
    state, router_llm, policy_llm = run(make_ticket(HEADPHONES), ["garbage"] * 3)

    assert router_llm.remaining == 0  # 1 attempt + 2 retries

    assert state.router_result is None
    assert policy_llm.calls == []
    assert state.final_decision is not None
    assert state.final_decision.resolution == Resolution.ESCALATE
    assert state.final_decision.intent is None


def test_invalid_policy_output_requires_approval(run, make_ticket):
    """Policy output that stays invalid through all retries goes to human review (G-UNKNOWN)."""
    state, _, _ = run(make_ticket(HEADPHONES), [REFUND_ROUTE], ['{"eligibility": "maybe"}'] * 3)

    assert state.proposal is None
    assert state.status == TicketStatus.AWAITING_APPROVAL
    assert state.guardrail_decision is not None
    assert state.guardrail_decision.triggered_rules == ["G-UNKNOWN"]


def test_order_of_another_customer_triggers_order_id_request(run, make_ticket):
    """A ticket citing someone else's order pauses to ask for the customer's own order ID."""
    ticket = make_ticket(HEADPHONES, customer_id="C-002")
    state, _, policy_llm = run(ticket, [REFUND_ROUTE], [REFUND_PROPOSAL])

    assert state.status == TicketStatus.AWAITING_CUSTOMER
    assert [r.reason for r in state.order_id_requests] == ["not_owned"]
    assert state.order is None  # the other customer's order is never loaded into the state
    assert policy_llm.calls == []
