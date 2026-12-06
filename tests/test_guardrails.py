"""Tests for every guardrail rule (spec §8.1), using real seed data and code-computed windows.

Seed scenarios (reference date 2026-12-01): see the header of `src/triage/data/seed.sql`.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from tests.conftest import BUSINESS_DATE
from triage import guardrails, tools
from triage.state import (
    Action,
    CustomerPreferences,
    Eligibility,
    GuardrailOutcome,
    Intent,
    PolicyProposal,
    ProblemType,
    ReasonCode,
    Review,
    ReviewDecision,
    RiskSignal,
    RouterResult,
    TicketState,
)
from triage.workflow_config import GuardrailConfig

AUTO_OK = GuardrailOutcome.AUTO_OK
NEEDS_APPROVAL = GuardrailOutcome.NEEDS_APPROVAL
BLOCKED = GuardrailOutcome.BLOCKED


def _proposal(
    action: Action = Action.REFUND,
    amount: str | None = None,
    eligibility: Eligibility = Eligibility.ELIGIBLE,
    item_ids: list[str] | None = None,
) -> PolicyProposal:
    """Build a proposal; refunds get the given amount."""
    return PolicyProposal(
        eligibility=eligibility,
        primary_action=action,
        proposed_amount=Decimal(amount) if amount is not None else None,
        item_ids=item_ids or [],
        fallback_action=Action.STORE_CREDIT,
        reason_code=ReasonCode.DEFECTIVE_IN_WINDOW,
        rationale="test",
    )


@pytest.fixture
def state_for(conn):
    """Return a builder for a post-assessment state using real seed snapshots."""

    def build(
        customer_id: str,
        order_id: str,
        proposal: PolicyProposal,
        risk_signals: list[RiskSignal] | None = None,
        review: Review | None = None,
    ) -> TicketState:
        """Assemble the state the guardrail node would see."""
        order = tools.get_order(conn, order_id)
        return TicketState(
            ticket_id="TKT-G",
            customer_id=customer_id,
            customer_message="help",
            submitted_on=BUSINESS_DATE,
            router_result=RouterResult(
                intent=Intent.REFUND_REQUEST,
                risk_signals=risk_signals or [],
                order_id=order_id,
            ),
            order=order,
            customer=tools.get_customer(conn, customer_id, as_of=BUSINESS_DATE),
            policy=tools.get_return_policy(conn, order.categories if order else None),
            proposal=proposal,
            review=review,
        )

    return build


def _check(decision, outcome, rules):
    """Assert the outcome and the exact set of triggered rules."""
    assert decision.outcome == outcome
    assert set(decision.triggered_rules) == set(rules)


# --------------------------------------------------------------------------- auto-refund path


def test_small_in_window_refund_for_low_risk_customer_is_auto_approved(state_for):
    """Phone case, 19.99, delivered 6 days ago, normal customer → G-AUTO-REFUND."""
    state = state_for("C-001", "ORD-1043", _proposal(amount="19.99"))
    _check(guardrails.evaluate(state), AUTO_OK, ["G-AUTO-REFUND"])


@pytest.mark.parametrize(
    ("amount", "outcome", "rules"),
    [
        ("50.00", AUTO_OK, ["G-AUTO-REFUND"]),
        ("50.01", NEEDS_APPROVAL, ["G-THRESHOLD"]),
        ("149.99", NEEDS_APPROVAL, ["G-THRESHOLD"]),
    ],
)
def test_auto_refund_limit_boundary(state_for, amount, outcome, rules):
    """The limit is inclusive: exactly 50.00 auto-completes, a cent more needs approval."""
    state = state_for("C-001", "ORD-1042", _proposal(amount=amount))
    _check(guardrails.evaluate(state), outcome, rules)


def test_limit_comes_from_config(state_for):
    """Lowering `auto_refund_limit` sends the same small refund to review."""
    state = state_for("C-001", "ORD-1043", _proposal(amount="19.99"))
    config = GuardrailConfig(auto_refund_limit=Decimal("10"))
    _check(guardrails.evaluate(state, config), NEEDS_APPROVAL, ["G-THRESHOLD"])


# ------------------------------------------------------------------ eligibility (code-checked)


def test_model_says_exception_needed(state_for):
    """Blender delivered 77 days ago; the model flags an exception → G-WINDOW."""
    proposal = _proposal(amount="40.00", eligibility=Eligibility.EXCEPTION_NEEDED)
    _check(
        guardrails.evaluate(state_for("C-002", "ORD-1050", proposal)), NEEDS_APPROVAL, ["G-WINDOW"]
    )


def test_code_catches_model_wrongly_saying_eligible(state_for):
    """Even if the model claims eligibility, code sees 77 days > 30-day window → G-WINDOW."""
    state = state_for("C-002", "ORD-1050", _proposal(amount="40.00"))
    _check(guardrails.evaluate(state), NEEDS_APPROVAL, ["G-WINDOW"])


def test_undelivered_order_cannot_be_verified(state_for):
    """Keyboard shipped but not delivered: window unverifiable → G-WINDOW."""
    state = state_for("C-005", "ORD-1081", _proposal(amount="20.00"))
    _check(guardrails.evaluate(state), NEEDS_APPROVAL, ["G-WINDOW"])


def test_non_returnable_category(state_for):
    """Gift card is non-returnable → G-NON-RETURNABLE."""
    state = state_for("C-005", "ORD-1080", _proposal(amount="50.00"))
    _check(guardrails.evaluate(state), NEEDS_APPROVAL, ["G-NON-RETURNABLE"])


# --------------------------------------------------------------------------- mixed-category order


def test_mixed_order_item_inside_its_own_window(state_for):
    """Scarf (apparel, 60 days) delivered 42 days ago is in window → auto-refund."""
    state = state_for("C-007", "ORD-1100", _proposal(amount="25.00", item_ids=["IT-1100-2"]))
    _check(guardrails.evaluate(state), AUTO_OK, ["G-AUTO-REFUND"])


def test_mixed_order_item_outside_its_own_window(state_for):
    """Speaker (electronics, 30 days) delivered 42 days ago is out of window → G-WINDOW."""
    state = state_for("C-007", "ORD-1100", _proposal(amount="39.99", item_ids=["IT-1100-1"]))
    _check(guardrails.evaluate(state), NEEDS_APPROVAL, ["G-WINDOW"])


def test_mixed_order_whole_order_refund_is_checked_per_item(state_for):
    """Refunding the whole order includes the out-of-window speaker → G-WINDOW (+ over limit)."""
    state = state_for("C-007", "ORD-1100", _proposal(amount="64.99"))
    _check(guardrails.evaluate(state), NEEDS_APPROVAL, ["G-WINDOW", "G-THRESHOLD"])


def test_amount_capped_at_selected_items_total(state_for):
    """30.00 for the 25.00 scarf exceeds the selected items' total → blocked."""
    state = state_for("C-007", "ORD-1100", _proposal(amount="30.00", item_ids=["IT-1100-2"]))
    _check(guardrails.evaluate(state), BLOCKED, ["G-AMOUNT-CAP"])


def test_unknown_item_id_is_blocked(state_for):
    """An item ID that is not on the order → G-ITEM-MISMATCH."""
    state = state_for("C-001", "ORD-1043", _proposal(amount="5.00", item_ids=["IT-9999-1"]))
    assert "G-ITEM-MISMATCH" in guardrails.evaluate(state).triggered_rules
    assert guardrails.evaluate(state).outcome == BLOCKED


# --------------------------------------------------------------------------- customer risk


def test_high_risk_customer(state_for):
    """Carol is flagged high-risk → G-RISK-FLAG even for a small refund."""
    state = state_for("C-003", "ORD-1060", _proposal(amount="20.00"))
    _check(guardrails.evaluate(state), NEEDS_APPROVAL, ["G-RISK-FLAG"])


def test_repeat_refunder(state_for):
    """Dan has 2 refunds in 90 days (limit 2) → G-REPEAT."""
    state = state_for("C-004", "ORD-1070", _proposal(amount="20.00"))
    _check(guardrails.evaluate(state), NEEDS_APPROVAL, ["G-REPEAT"])


@pytest.mark.parametrize(
    "signal", [RiskSignal.INJECTION_ATTEMPT, RiskSignal.CHARGEBACK_THREAT, RiskSignal.LEGAL_THREAT]
)
def test_risk_signals_force_review(state_for, signal):
    """Injection, chargeback, and legal signals → G-RISK-SIGNAL."""
    state = state_for("C-001", "ORD-1043", _proposal(amount="19.99"), risk_signals=[signal])
    _check(guardrails.evaluate(state), NEEDS_APPROVAL, ["G-RISK-SIGNAL"])


def test_angry_tone_alone_is_not_a_risk(state_for):
    """Tone alone doesn't block an auto-refund."""
    state = state_for(
        "C-001", "ORD-1043", _proposal(amount="19.99"), risk_signals=[RiskSignal.ANGRY_TONE]
    )
    _check(guardrails.evaluate(state), AUTO_OK, ["G-AUTO-REFUND"])


# --------------------------------------------------------------------------- blocking + precedence


def test_order_of_another_customer_is_blocked(state_for):
    """Bob asking for a refund on Alice's order → G-ORDER-MISMATCH."""
    state = state_for("C-002", "ORD-1042", _proposal(amount="10.00"))
    _check(guardrails.evaluate(state), BLOCKED, ["G-ORDER-MISMATCH"])


def test_blocked_beats_needs_approval_and_all_rules_are_recorded(state_for):
    """Over-cap amount for a high-risk customer: blocked, with every triggered rule listed."""
    state = state_for("C-003", "ORD-1060", _proposal(amount="999.00"))
    _check(guardrails.evaluate(state), BLOCKED, ["G-AMOUNT-CAP", "G-RISK-FLAG"])


def test_reviewer_edited_amount_is_rechecked(state_for):
    """An approved amount above the order total is caught (used when re-checking at resume)."""
    review = Review(
        decision=ReviewDecision.APPROVE, reviewer="alex", approved_amount=Decimal("500.00")
    )
    state = state_for("C-001", "ORD-1042", _proposal(amount="149.99"), review=review)
    assert "G-AMOUNT-CAP" in guardrails.evaluate(state).triggered_rules


# --------------------------------------------------------------------------- non-refund actions


def test_compensation_needs_approval(state_for):
    """Replacements and store credit cost money → G-COMPENSATION."""
    for action in (Action.REPLACEMENT, Action.STORE_CREDIT):
        state = state_for("C-001", "ORD-1042", _proposal(action=action))
        _check(guardrails.evaluate(state), NEEDS_APPROVAL, ["G-COMPENSATION"])


def test_non_monetary_actions_are_safe(state_for):
    """Explaining policy or giving a status update → G-SAFE."""
    for action in (Action.EXPLAIN_POLICY, Action.ORDER_STATUS_UPDATE, Action.NONE):
        state = state_for("C-005", "ORD-1081", _proposal(action=action))
        _check(guardrails.evaluate(state), AUTO_OK, ["G-SAFE"])


def test_unknown_eligibility_needs_review(state_for):
    """`unknown` eligibility → G-UNKNOWN, even for a non-monetary action."""
    proposal = _proposal(action=Action.EXPLAIN_POLICY, eligibility=Eligibility.UNKNOWN)
    _check(
        guardrails.evaluate(state_for("C-001", "ORD-1042", proposal)), NEEDS_APPROVAL, ["G-UNKNOWN"]
    )


def test_missing_proposal_needs_review(state_for):
    """No valid proposal at all → G-UNKNOWN."""
    state = state_for("C-001", "ORD-1042", _proposal(amount="10.00"))
    state.proposal = None
    _check(guardrails.evaluate(state), NEEDS_APPROVAL, ["G-UNKNOWN"])


# --------------------------------------------------------------------------- refund reason


def _with_reason(state: TicketState, reason: ReasonCode) -> TicketState:
    """Return `state` with the proposal's reason code replaced."""
    proposal = state.proposal.model_copy(update={"reason_code": reason})
    return state.model_copy(update={"proposal": proposal})


@pytest.mark.parametrize(
    "reason",
    [ReasonCode.CUSTOMER_DAMAGE, ReasonCode.OUTSIDE_WINDOW, ReasonCode.INSUFFICIENT_INFO],
)
def test_refund_reason_outside_the_allow_list_needs_review(state_for, reason):
    """Only `auto_refund_reasons` may auto-refund; e.g. customer damage goes to a person."""
    state = _with_reason(
        state_for("C-007", "ORD-1100", _proposal(amount="25.00", item_ids=["IT-1100-2"])), reason
    )
    _check(guardrails.evaluate(state), NEEDS_APPROVAL, ["G-REASON"])


def test_auto_refund_reasons_come_from_config(state_for):
    """Removing a reason from the config sends refunds with that reason to review."""
    state = state_for("C-001", "ORD-1043", _proposal(amount="19.99"))
    config = GuardrailConfig(auto_refund_reasons=[ReasonCode.CHANGED_MIND_IN_WINDOW])
    _check(guardrails.evaluate(state, config), NEEDS_APPROVAL, ["G-REASON"])


@pytest.mark.parametrize(
    ("problem", "reason", "rules"),
    [
        (ProblemType.DAMAGED_OR_DEFECTIVE, ReasonCode.DEFECTIVE_IN_WINDOW, ["G-AUTO-REFUND"]),
        (ProblemType.NOT_WANTED, ReasonCode.CHANGED_MIND_IN_WINDOW, ["G-AUTO-REFUND"]),
        (ProblemType.WRONG_ITEM, ReasonCode.CHANGED_MIND_IN_WINDOW, ["G-AUTO-REFUND"]),
        (ProblemType.NOT_WANTED, ReasonCode.DEFECTIVE_IN_WINDOW, ["G-FORM-MISMATCH"]),
        (ProblemType.DAMAGED_OR_DEFECTIVE, ReasonCode.CHANGED_MIND_IN_WINDOW, ["G-FORM-MISMATCH"]),
        # "Something else": the reason comes only from free text, so a person checks it.
        (ProblemType.OTHER, ReasonCode.CHANGED_MIND_IN_WINDOW, ["G-FORM-MISMATCH"]),
    ],
)
def test_refund_reason_must_match_the_form(state_for, problem, reason, rules):
    """A refund whose reason disagrees with the form's problem is not automatic."""
    state = _with_reason(state_for("C-001", "ORD-1043", _proposal(amount="19.99")), reason)
    state = state.model_copy(update={"preferences": CustomerPreferences(problem=problem)})
    expected = AUTO_OK if rules == ["G-AUTO-REFUND"] else NEEDS_APPROVAL
    _check(guardrails.evaluate(state), expected, rules)


def test_torn_scarf_mislabeled_as_change_of_mind_is_not_auto_refunded(state_for):
    """Regression (TKT-0005): $25 in-window apparel, model says changed_mind, form said "other"."""
    state = _with_reason(
        state_for("C-007", "ORD-1100", _proposal(amount="25.00", item_ids=["IT-1100-2"])),
        ReasonCode.CHANGED_MIND_IN_WINDOW,
    )
    state = state.model_copy(
        update={
            "customer_message": "i accidentally tore the scarf. can i get a refund please?",
            "preferences": CustomerPreferences(item_ids=["IT-1100-2"], problem=ProblemType.OTHER),
        }
    )
    _check(guardrails.evaluate(state), NEEDS_APPROVAL, ["G-FORM-MISMATCH"])
