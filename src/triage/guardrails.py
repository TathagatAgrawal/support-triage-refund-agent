"""Deterministic guardrail engine: decide auto_ok / needs_approval / blocked (spec §8).

M1 version: a minimal, safe subset of the rules (G-UNKNOWN, G-ORDER-MISMATCH, G-ANY-REFUND, G-SAFE).
M4 implements the full rule set from config with complete tests. Pure function: no I/O, no LLM.
"""

from __future__ import annotations

from triage.state import (
    Action,
    Eligibility,
    GuardrailDecision,
    GuardrailOutcome,
    TicketState,
)

_SEVERITY = {
    GuardrailOutcome.AUTO_OK: 0,
    GuardrailOutcome.NEEDS_APPROVAL: 1,
    GuardrailOutcome.BLOCKED: 2,
}


def evaluate(state: TicketState) -> GuardrailDecision:
    """Apply the guardrail rules to the state and return the most severe outcome with all triggered rules."""
    triggered: list[tuple[str, GuardrailOutcome]] = []
    proposal = state.proposal

    if proposal is None or proposal.eligibility == Eligibility.UNKNOWN:
        triggered.append(("G-UNKNOWN", GuardrailOutcome.NEEDS_APPROVAL))

    if proposal is not None and proposal.primary_action == Action.REFUND:
        if state.order is None or state.order.customer_id != state.customer_id:
            triggered.append(("G-ORDER-MISMATCH", GuardrailOutcome.BLOCKED))
        triggered.append(("G-ANY-REFUND", GuardrailOutcome.NEEDS_APPROVAL))

    if not triggered:
        return GuardrailDecision(outcome=GuardrailOutcome.AUTO_OK, triggered_rules=["G-SAFE"])

    outcome = max((o for _, o in triggered), key=_SEVERITY.__getitem__)
    return GuardrailDecision(outcome=outcome, triggered_rules=[rule for rule, _ in triggered])
