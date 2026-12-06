"""Refund Executor: issue an approved refund exactly once (spec §9.3).

M1 version: computes the idempotency key and returns a `RefundRecord` without writing to the ledger.
M6 adds the ledger insert-or-return-existing transaction and replay tests.
"""

from __future__ import annotations

import hashlib
from decimal import Decimal

from triage.state import GuardrailOutcome, RefundRecord, TicketState

AUTO_APPROVER = "auto:G-AUTO-REFUND"


def idempotency_key(ticket_id: str, order_id: str, amount: Decimal) -> str:
    """Return the deterministic idempotency key for a refund."""
    raw = f"{ticket_id}|{order_id}|{amount.quantize(Decimal('0.01'))}"
    return hashlib.sha256(raw.encode()).hexdigest()


def execute_refund(state: TicketState) -> RefundRecord | None:
    """Return the refund record for an approved or auto-approved refund, or None if not executable.

    A refund executes only after a human approval (`review`) or a guardrail `auto_ok`
    (G-AUTO-REFUND). M1 stub: does not touch the ledger yet (see module docstring).
    """
    proposal, order, review = state.proposal, state.order, state.review
    if proposal is None or order is None:
        return None
    auto_approved = (
        state.guardrail_decision is not None
        and state.guardrail_decision.outcome == GuardrailOutcome.AUTO_OK
    )
    if review is None and not auto_approved:
        return None
    amount = proposal.proposed_amount
    if review is not None and review.approved_amount is not None:
        amount = review.approved_amount
    if amount is None:
        return None
    key = idempotency_key(state.ticket_id, order.order_id, amount)
    return RefundRecord(
        refund_id=f"RF-{key[:10].upper()}",
        idempotency_key=key,
        order_id=order.order_id,
        ticket_id=state.ticket_id,
        amount=amount,
        approved_by=review.reviewer if review is not None else AUTO_APPROVER,
    )
