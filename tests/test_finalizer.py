"""Tests for every row of the finalizer's resolution table (spec §10)."""

from __future__ import annotations

from decimal import Decimal

from tests.conftest import BUSINESS_DATE
from triage.finalizer import finalize
from triage.state import (
    Action,
    Eligibility,
    GuardrailDecision,
    GuardrailOutcome,
    Intent,
    PolicyProposal,
    Priority,
    ReasonCode,
    RefundRecord,
    Resolution,
    Review,
    ReviewDecision,
    RouterResult,
    TicketState,
)

REFUND = PolicyProposal(
    eligibility=Eligibility.ELIGIBLE,
    primary_action=Action.REFUND,
    proposed_amount=Decimal("149.99"),
    fallback_action=Action.REPLACEMENT,
    reason_code=ReasonCode.DEFECTIVE_IN_WINDOW,
    policy_citations=["RET-30D"],
    rationale="r",
)
RECORD = RefundRecord(
    refund_id="RF-1",
    idempotency_key="k",
    order_id="ORD-1042",
    ticket_id="TKT-F",
    amount=Decimal("149.99"),
    approved_by="alex",
)


def _state(
    intent: Intent | None = Intent.REFUND_REQUEST,
    proposal: PolicyProposal | None = REFUND,
    outcome: GuardrailOutcome | None = GuardrailOutcome.NEEDS_APPROVAL,
    review: Review | None = None,
    record: RefundRecord | None = None,
) -> TicketState:
    """Build an end-of-workflow state."""
    return TicketState(
        ticket_id="TKT-F",
        customer_id="C-001",
        customer_message="m",
        submitted_on=BUSINESS_DATE,
        router_result=RouterResult(intent=intent, priority=Priority.NORMAL) if intent else None,
        proposal=proposal,
        guardrail_decision=GuardrailDecision(outcome=outcome, triggered_rules=["G-X"])
        if outcome
        else None,
        review=review,
        refund_record=record,
    )


def _review(decision: ReviewDecision, **kwargs) -> Review:
    """Build a review by `alex`."""
    return Review(decision=decision, reviewer="alex", **kwargs)


def test_routing_failed_escalates():
    """No router result → escalate, insufficient info, no intent."""
    decision = finalize(_state(intent=None, proposal=None, outcome=None))
    assert (decision.resolution, decision.reason_code, decision.intent) == (
        Resolution.ESCALATE,
        ReasonCode.INSUFFICIENT_INFO,
        None,
    )


def test_out_of_scope_escalates():
    """Intent `other` → escalate, out of scope."""
    decision = finalize(_state(intent=Intent.OTHER, proposal=None, outcome=None))
    assert (decision.resolution, decision.reason_code) == (
        Resolution.ESCALATE,
        ReasonCode.OUT_OF_SCOPE,
    )


def test_invalid_proposal_escalates():
    """No valid proposal → escalate."""
    assert finalize(_state(proposal=None)).resolution == Resolution.ESCALATE


def test_blocked_escalates_with_proposal_reason():
    """Guardrail `blocked` → escalate, keeping the proposal's reason and the rules."""
    decision = finalize(_state(outcome=GuardrailOutcome.BLOCKED))
    assert decision.resolution == Resolution.ESCALATE
    assert decision.reason_code == ReasonCode.DEFECTIVE_IN_WINDOW
    assert decision.triggered_rules == ["G-X"]


def test_auto_ok_non_monetary_applies_primary_action():
    """`auto_ok` explain-policy → explain_policy."""
    proposal = REFUND.model_copy(
        update={"primary_action": Action.EXPLAIN_POLICY, "proposed_amount": None}
    )
    decision = finalize(_state(proposal=proposal, outcome=GuardrailOutcome.AUTO_OK))
    assert decision.resolution == Resolution.EXPLAIN_POLICY
    assert decision.refund_id is None


def test_auto_refund_with_record():
    """`auto_ok` refund that executed → refund, with no review."""
    decision = finalize(_state(outcome=GuardrailOutcome.AUTO_OK, record=RECORD))
    assert decision.resolution == Resolution.REFUND
    assert (decision.refund_id, decision.refund_amount) == ("RF-1", Decimal("149.99"))
    assert decision.review is None


def test_approved_refund_with_record():
    """Approved refund that executed → refund, review summary recorded."""
    decision = finalize(_state(review=_review(ReviewDecision.APPROVE), record=RECORD))
    assert decision.resolution == Resolution.REFUND
    assert decision.review is not None and decision.review.decision == ReviewDecision.APPROVE


def test_refund_without_record_escalates():
    """A refund resolution is only valid if the refund executed."""
    decision = finalize(_state(review=_review(ReviewDecision.APPROVE)))
    assert decision.resolution == Resolution.ESCALATE


def test_rejected_applies_fallback():
    """Rejected → the proposal's fallback action."""
    decision = finalize(_state(review=_review(ReviewDecision.REJECT)))
    assert decision.resolution == Resolution.REPLACEMENT
    assert decision.review is not None and decision.review.override_applied is False


def test_rejected_with_override():
    """Rejected with an override → the override action."""
    review = _review(ReviewDecision.REJECT, override_action=Action.STORE_CREDIT)
    decision = finalize(_state(review=review))
    assert decision.resolution == Resolution.STORE_CREDIT
    assert decision.review is not None and decision.review.override_applied is True


def test_edited_amount_is_flagged():
    """An approved amount different from the proposal is flagged as edited."""
    record = RECORD.model_copy(update={"amount": Decimal("75.00")})
    review = _review(ReviewDecision.APPROVE, approved_amount=Decimal("75.00"))
    decision = finalize(_state(review=review, record=record))
    assert decision.refund_amount == Decimal("75.00")
    assert decision.review is not None and decision.review.amount_edited is True
