"""Tests for refund-amount safety: proposal validation, model re-ask, and G-AMOUNT-CAP.

Regression for a live finding: Gemini proposed `primary_action=refund` with `proposed_amount=null`.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from tests.conftest import BUSINESS_DATE
from triage import guardrails, tools
from triage.llm import Message
from triage.llm.adapters.scripted import ScriptedLLMClient
from triage.llm.structured import generate_structured_result
from triage.state import (
    Action,
    Eligibility,
    GuardrailOutcome,
    PolicyProposal,
    ReasonCode,
    TicketState,
)

BASE = {
    "eligibility": "eligible",
    "fallback_action": "store_credit",
    "reason_code": "defective_in_window",
    "policy_citations": ["RET-30D", "DEF-01"],
    "rationale": "Defective, in window.",
}


@pytest.mark.parametrize("amount", [None, "0", "-5.00"])
def test_refund_without_positive_amount_is_invalid(amount):
    """A refund proposal must carry a positive amount."""
    with pytest.raises(ValidationError, match="proposed_amount is required"):
        PolicyProposal.model_validate(
            {**BASE, "primary_action": "refund", "proposed_amount": amount}
        )


def test_non_refund_action_needs_no_amount():
    """Non-refund actions are valid without an amount."""
    proposal = PolicyProposal.model_validate({**BASE, "primary_action": "replacement"})
    assert proposal.proposed_amount is None


def test_missing_amount_triggers_reask_with_feedback():
    """The engine re-asks the model with the validation error, and the corrected answer is used."""
    llm = ScriptedLLMClient(
        [
            {**BASE, "primary_action": "refund", "proposed_amount": None},
            {**BASE, "primary_action": "refund", "proposed_amount": "149.99"},
        ]
    )
    result = generate_structured_result(llm, [Message(role="user", content="t")], PolicyProposal)
    assert result.attempts == 2
    assert result.value.proposed_amount == Decimal("149.99")
    assert "proposed_amount is required" in llm.calls[1].messages[-1].content


def _state(conn, proposal: PolicyProposal) -> TicketState:
    """Build a post-assessment state for ORD-1042 (total 149.99) with the given proposal."""
    return TicketState(
        ticket_id="TKT-AMT",
        customer_id="C-001",
        customer_message="refund please",
        submitted_on=BUSINESS_DATE,
        order=tools.get_order(conn, "ORD-1042"),
        proposal=proposal,
    )


def _refund(amount: str | None) -> PolicyProposal:
    """Return a refund proposal, bypassing validation so the guardrail can be tested on its own."""
    return PolicyProposal.model_construct(
        eligibility=Eligibility.ELIGIBLE,
        primary_action=Action.REFUND,
        proposed_amount=Decimal(amount) if amount is not None else None,
        fallback_action=Action.STORE_CREDIT,
        reason_code=ReasonCode.DEFECTIVE_IN_WINDOW,
        policy_citations=[],
        rationale="",
    )


@pytest.mark.parametrize("amount", ["150.00", "999.99"])
def test_guardrail_blocks_amount_above_order_total(conn, amount):
    """A refund above the order total is blocked."""
    decision = guardrails.evaluate(_state(conn, _refund(amount)))
    assert decision.outcome == GuardrailOutcome.BLOCKED
    assert "G-AMOUNT-CAP" in decision.triggered_rules


def test_guardrail_blocks_missing_amount_as_defense_in_depth(conn):
    """Even if an amount-less refund slipped past validation, the guardrail blocks it."""
    state = _state(conn, _refund("1.00"))
    object.__setattr__(state.proposal, "proposed_amount", None)
    decision = guardrails.evaluate(state)
    assert decision.outcome == GuardrailOutcome.BLOCKED
    assert "G-AMOUNT-CAP" in decision.triggered_rules


def test_guardrail_allows_amount_up_to_order_total(conn):
    """A refund of exactly the order total is not blocked by the amount cap."""
    decision = guardrails.evaluate(_state(conn, _refund("149.99")))
    assert "G-AMOUNT-CAP" not in decision.triggered_rules
    assert decision.outcome == GuardrailOutcome.NEEDS_APPROVAL
