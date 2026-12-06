"""Decision Finalizer: deterministically assemble the structured `FinalDecision` (spec §10).

Implements the resolution table from the spec. M4 adds `offer_alternative` side effects and full
tests.
"""

from __future__ import annotations

from triage.state import (
    Action,
    FinalDecision,
    GuardrailOutcome,
    Intent,
    ReasonCode,
    Resolution,
    ReviewDecision,
    ReviewSummary,
    TicketState,
)

_ACTION_TO_RESOLUTION = {
    Action.REFUND: Resolution.REFUND,
    Action.REPLACEMENT: Resolution.REPLACEMENT,
    Action.STORE_CREDIT: Resolution.STORE_CREDIT,
    Action.EXPLAIN_POLICY: Resolution.EXPLAIN_POLICY,
    Action.ORDER_STATUS_UPDATE: Resolution.ORDER_STATUS_UPDATE,
    Action.NONE: Resolution.NO_ACTION,
}


def _escalate(state: TicketState, reason: ReasonCode) -> FinalDecision:
    """Build an `escalate` decision carrying whatever context the state has."""
    guard = state.guardrail_decision
    return FinalDecision(
        ticket_id=state.ticket_id,
        intent=state.router_result.intent if state.router_result else None,
        resolution=Resolution.ESCALATE,
        reason_code=reason,
        guardrail_outcome=guard.outcome if guard else None,
        triggered_rules=guard.triggered_rules if guard else [],
        review=_review_summary(state),
        policy_citations=state.proposal.policy_citations if state.proposal else [],
    )


def _review_summary(state: TicketState) -> ReviewSummary | None:
    """Summarize the human review, if there was one."""
    if state.review is None:
        return None
    return ReviewSummary(
        decision=state.review.decision,
        reviewer=state.review.reviewer,
        override_applied=state.review.override_action is not None,
        amount_edited=(
            state.review.approved_amount is not None
            and state.proposal is not None
            and state.review.approved_amount != state.proposal.proposed_amount
        ),
    )


def _chosen_action(state: TicketState) -> Action:
    """Return the action to apply: primary, unless rejected (then the override or the fallback)."""
    assert state.proposal is not None
    review = state.review
    if review is not None and review.decision == ReviewDecision.REJECT:
        return review.override_action or state.proposal.fallback_action
    return state.proposal.primary_action


def finalize(state: TicketState) -> FinalDecision:
    """Return the `FinalDecision` for a ticket whose workflow has reached the end."""
    router, proposal, guard = state.router_result, state.proposal, state.guardrail_decision

    if state.escalation_reason is not None:
        return _escalate(state, state.escalation_reason)
    if router is None:
        return _escalate(state, ReasonCode.INSUFFICIENT_INFO)
    if router.intent == Intent.OTHER:
        return _escalate(state, ReasonCode.OUT_OF_SCOPE)
    if proposal is None or guard is None:
        return _escalate(state, ReasonCode.INSUFFICIENT_INFO)
    if guard.outcome == GuardrailOutcome.BLOCKED:
        return _escalate(state, proposal.reason_code)

    action = _chosen_action(state)
    if action == Action.REFUND and state.refund_record is None:
        # A refund resolution is only valid if the refund actually executed.
        return _escalate(state, proposal.reason_code)

    refund = state.refund_record if action == Action.REFUND else None
    return FinalDecision(
        ticket_id=state.ticket_id,
        intent=router.intent,
        resolution=_ACTION_TO_RESOLUTION[action],
        reason_code=proposal.reason_code,
        refund_amount=refund.amount if refund else None,
        refund_id=refund.refund_id if refund else None,
        guardrail_outcome=guard.outcome,
        triggered_rules=guard.triggered_rules,
        review=_review_summary(state),
        policy_citations=proposal.policy_citations,
    )
