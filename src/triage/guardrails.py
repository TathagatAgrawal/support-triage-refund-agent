"""Deterministic guardrail engine: decide auto_ok / needs_approval / blocked (spec §8).

A pure function of the ticket state and `GuardrailConfig`: no I/O, no LLM. It never trusts the model
on facts it can check itself. Return windows and returnability are recomputed here from the order's
delivery date and the policy clauses, so an auto-refund needs both the model and the code to agree
the refund is in policy.

Precedence: blocked > needs_approval > auto_ok. Every triggered rule is recorded.
"""

from __future__ import annotations

from decimal import Decimal

from triage.state import (
    Action,
    Eligibility,
    GuardrailDecision,
    GuardrailOutcome,
    OrderInfo,
    PolicyProposal,
    ProblemType,
    ReasonCode,
    TicketState,
)
from triage.workflow_config import GuardrailConfig

BLOCKED = GuardrailOutcome.BLOCKED
NEEDS_APPROVAL = GuardrailOutcome.NEEDS_APPROVAL
AUTO_OK = GuardrailOutcome.AUTO_OK

_SEVERITY = {AUTO_OK: 0, NEEDS_APPROVAL: 1, BLOCKED: 2}
_COMPENSATION = {Action.REPLACEMENT, Action.STORE_CREDIT}

# Reason codes that agree with what the customer picked in the help form. "Something else" agrees
# with none: the reason then comes from free text only, so a person checks it.
_FORM_REASONS: dict[ProblemType, set[ReasonCode]] = {
    ProblemType.DAMAGED_OR_DEFECTIVE: {ReasonCode.DEFECTIVE_IN_WINDOW},
    ProblemType.NOT_WANTED: {ReasonCode.CHANGED_MIND_IN_WINDOW},
    ProblemType.WRONG_ITEM: {ReasonCode.DEFECTIVE_IN_WINDOW, ReasonCode.CHANGED_MIND_IN_WINDOW},
    ProblemType.OTHER: set(),
}

Triggered = list[tuple[str, GuardrailOutcome]]


def refund_amount(state: TicketState) -> Decimal | None:
    """Return the amount that would be refunded: the reviewer's edit if any, else the proposal's."""
    if state.review is not None and state.review.approved_amount is not None:
        return state.review.approved_amount
    return state.proposal.proposed_amount if state.proposal else None


def refund_cap(order: OrderInfo, item_ids: list[str]) -> Decimal:
    """Return the most that may be refunded: items' total, capped by what the order has left."""
    items_total = sum((item.price for item in order.items_for(item_ids)), Decimal("0"))
    remaining = order.total - order.refunded_total
    return max(min(items_total, remaining), Decimal("0"))


def _outside_window_or_unverifiable(state: TicketState, proposal: PolicyProposal) -> bool:
    """Return True unless code can confirm every refunded item is within its return window."""
    order, policy = state.order, state.policy
    if order is None or policy is None or order.delivered_at is None:
        return True
    days_since_delivery = (state.submitted_on - order.delivered_at).days
    for item in order.items_for(proposal.item_ids):
        window = policy.return_window_days(item.category)
        if window is None or days_since_delivery > window:
            return True
    return False


def _refund_rules(
    state: TicketState, proposal: PolicyProposal, config: GuardrailConfig
) -> Triggered:
    """Apply the refund-specific rules (spec §8.1)."""
    order = state.order
    if order is None or order.customer_id != state.customer_id:
        return [("G-ORDER-MISMATCH", BLOCKED)]

    triggered: Triggered = []
    items = order.items_for(proposal.item_ids)
    if proposal.item_ids and len(items) != len(set(proposal.item_ids)):
        triggered.append(("G-ITEM-MISMATCH", BLOCKED))

    amount = refund_amount(state)
    if amount is None or amount <= 0 or amount > refund_cap(order, proposal.item_ids):
        triggered.append(("G-AMOUNT-CAP", BLOCKED))
    elif amount > config.auto_refund_limit:
        triggered.append(("G-THRESHOLD", NEEDS_APPROVAL))
    if order.refunded_total > 0:
        triggered.append(("G-PRIOR-REFUND", NEEDS_APPROVAL))

    if proposal.eligibility != Eligibility.ELIGIBLE or _outside_window_or_unverifiable(
        state, proposal
    ):
        triggered.append(("G-WINDOW", NEEDS_APPROVAL))
    if state.policy is None or any(not state.policy.is_returnable(i.category) for i in items):
        triggered.append(("G-NON-RETURNABLE", NEEDS_APPROVAL))

    customer = state.customer
    if customer is None or customer.high_risk:
        triggered.append(("G-RISK-FLAG", NEEDS_APPROVAL))
    if customer is not None and customer.recent_refunds >= config.repeat_refund_limit:
        triggered.append(("G-REPEAT", NEEDS_APPROVAL))
    signals = set(state.router_result.risk_signals) if state.router_result else set()
    if signals & set(config.risk_signals_requiring_review):
        triggered.append(("G-RISK-SIGNAL", NEEDS_APPROVAL))

    if proposal.reason_code not in config.auto_refund_reasons:
        triggered.append(("G-REASON", NEEDS_APPROVAL))
    problem = state.preferences.problem if state.preferences else None
    if problem is not None and proposal.reason_code not in _FORM_REASONS[problem]:
        triggered.append(("G-FORM-MISMATCH", NEEDS_APPROVAL))
    return triggered


def evaluate(state: TicketState, config: GuardrailConfig | None = None) -> GuardrailDecision:
    """Apply every rule; return the most severe outcome along with every triggered rule."""
    config = config or GuardrailConfig()
    proposal = state.proposal
    triggered: Triggered = []

    if proposal is None or proposal.eligibility == Eligibility.UNKNOWN:
        triggered.append(("G-UNKNOWN", NEEDS_APPROVAL))
    if proposal is not None:
        if proposal.primary_action == Action.REFUND:
            triggered += _refund_rules(state, proposal, config)
        elif proposal.primary_action in _COMPENSATION:
            triggered.append(("G-COMPENSATION", NEEDS_APPROVAL))

    if not triggered:
        assert proposal is not None
        rule = "G-AUTO-REFUND" if proposal.primary_action == Action.REFUND else "G-SAFE"
        return GuardrailDecision(outcome=AUTO_OK, triggered_rules=[rule])

    outcome = max((o for _, o in triggered), key=_SEVERITY.__getitem__)
    return GuardrailDecision(outcome=outcome, triggered_rules=[rule for rule, _ in triggered])
