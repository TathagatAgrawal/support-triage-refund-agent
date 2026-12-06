"""Refund Executor: issue an approved refund exactly once (spec §9.3).

Exactly-once is enforced by the database, not by control flow:

- `refunds.idempotency_key` is UNIQUE; the key is sha256(ticket_id | order_id | amount).
- A unique index on `refunds.ticket_id` allows at most one refund per ticket.
- The insert is `ON CONFLICT DO NOTHING`, followed by reading the ticket's refund back. A repeated
  call (double approval, or a resume that re-runs this step after a crash) returns the original
  ledger entry instead of creating a new one.

A refund executes only after a human approval or a guardrail `auto_ok` (G-AUTO-REFUND); the executor
checks this itself rather than trusting the graph's routing.
"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal

from triage.state import (
    Action,
    GuardrailOutcome,
    RefundRecord,
    ReviewDecision,
    TicketState,
)

AUTO_APPROVER = "auto:G-AUTO-REFUND"


class RefundConflictError(RuntimeError):
    """Raised if the ticket already has a refund with a different key (should never happen)."""


def idempotency_key(ticket_id: str, order_id: str, amount: Decimal) -> str:
    """Return the deterministic idempotency key for a refund."""
    raw = f"{ticket_id}|{order_id}|{amount.quantize(Decimal('0.01'))}"
    return hashlib.sha256(raw.encode()).hexdigest()


def _authorized_by(state: TicketState) -> str | None:
    """Return who authorized the refund (reviewer or auto rule), or None if nobody did."""
    if state.review is not None:
        return state.review.reviewer if state.review.decision == ReviewDecision.APPROVE else None
    decision = state.guardrail_decision
    if decision is not None and decision.outcome == GuardrailOutcome.AUTO_OK:
        return AUTO_APPROVER
    return None


def _amount(state: TicketState) -> Decimal | None:
    """Return the amount to refund: the reviewer's edit if any, else the proposal's."""
    if state.review is not None and state.review.approved_amount is not None:
        return state.review.approved_amount
    return state.proposal.proposed_amount if state.proposal else None


def ledger_entry(conn: sqlite3.Connection, ticket_id: str) -> RefundRecord | None:
    """Return the ticket's refund from the ledger, or None."""
    row = conn.execute(
        "SELECT refund_id, idempotency_key, order_id, ticket_id, amount, approved_by "
        "FROM refunds WHERE ticket_id = ?",
        (ticket_id,),
    ).fetchone()
    if row is None:
        return None
    return RefundRecord(
        refund_id=row[0],
        idempotency_key=row[1],
        order_id=row[2],
        ticket_id=row[3],
        amount=Decimal(row[4]),
        approved_by=row[5],
    )


def execute_refund(conn: sqlite3.Connection, state: TicketState) -> RefundRecord | None:
    """Record the ticket's refund in the ledger exactly once; return the (new or existing) entry.

    Returns None if the state does not authorize a refund (no approved / auto-approved refund
    proposal, no order, or no amount).
    """
    proposal, order = state.proposal, state.order
    if proposal is None or order is None or proposal.primary_action != Action.REFUND:
        return None
    approver = _authorized_by(state)
    amount = _amount(state)
    if approver is None or amount is None:
        return None

    key = idempotency_key(state.ticket_id, order.order_id, amount)
    conn.execute(
        """
        INSERT INTO refunds
            (refund_id, idempotency_key, order_id, ticket_id, amount, approved_by, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT DO NOTHING
        """,
        (
            f"RF-{key[:10].upper()}",
            key,
            order.order_id,
            state.ticket_id,
            str(amount.quantize(Decimal("0.01"))),
            approver,
            datetime.now(UTC).isoformat(),
        ),
    )
    conn.commit()
    entry = ledger_entry(conn, state.ticket_id)
    if entry is None or entry.idempotency_key != key:
        raise RefundConflictError(
            f"Ticket {state.ticket_id} already has refund "
            f"{entry.refund_id if entry else '?'} with a different amount or order"
        )
    return entry
