"""M6 tests: refunds are written to the ledger exactly once (spec §9.3).

Covers repeated execution, crashes before and after the refund step's checkpoint, double approval,
two processes racing to approve, and a second ticket trying to refund the same order again.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from tests.conftest import BUSINESS_DATE
from triage import audit, finalizer, guardrails, refunds, tools
from triage.checkpoint import sqlite_checkpointer
from triage.db import seeded_connection
from triage.graph import Deps, build_graph, resume
from triage.llm.adapters.scripted import ScriptedLLMClient
from triage.service import TicketError, TriageService
from triage.state import (
    Action,
    Eligibility,
    GuardrailDecision,
    GuardrailOutcome,
    Intent,
    PolicyProposal,
    Priority,
    ReasonCode,
    Resolution,
    Review,
    ReviewDecision,
    RouterResult,
    TicketState,
    TicketStatus,
)

ROUTE = RouterResult(intent=Intent.REFUND_REQUEST, priority=Priority.NORMAL, order_id="ORD-1042")


def _proposal(amount: str = "149.99") -> PolicyProposal:
    """Return an eligible refund proposal for the headphones."""
    return PolicyProposal(
        eligibility=Eligibility.ELIGIBLE,
        primary_action=Action.REFUND,
        proposed_amount=Decimal(amount),
        fallback_action=Action.REPLACEMENT,
        reason_code=ReasonCode.DEFECTIVE_IN_WINDOW,
        rationale="Defective.",
    )


def _ledger_rows(conn, ticket_id: str = "TKT-0001") -> int:
    """Return how many ledger rows the ticket has."""
    return conn.execute(
        "SELECT COUNT(*) FROM refunds WHERE ticket_id = ?", (ticket_id,)
    ).fetchone()[0]


@pytest.fixture
def db_path(tmp_path):
    """A fresh on-disk database."""
    return tmp_path / "ledger.db"


@pytest.fixture
def make_service(db_path):
    """Return a factory for a service with scripted clients and new connections each time."""

    def factory(router_script=(), policy_script=()) -> TriageService:
        """Open the service like a new process would."""
        deps = Deps(
            conn=seeded_connection(db_path),
            router_llm=ScriptedLLMClient(router_script),
            policy_llm=ScriptedLLMClient(policy_script),
        )
        return TriageService(deps, build_graph(deps, sqlite_checkpointer(db_path)))

    return factory


def _approved_state(conn, amount: str = "149.99", review: Review | None = None) -> TicketState:
    """Return a state ready for the refund step (approved by a reviewer)."""
    return TicketState(
        ticket_id="TKT-0001",
        customer_id="C-001",
        customer_message="m",
        submitted_on=BUSINESS_DATE,
        order=tools.get_order(conn, "ORD-1042"),
        proposal=_proposal(amount),
        guardrail_decision=GuardrailDecision(
            outcome=GuardrailOutcome.NEEDS_APPROVAL, triggered_rules=["G-THRESHOLD"]
        ),
        review=review or Review(decision=ReviewDecision.APPROVE, reviewer="alex"),
    )


# --------------------------------------------------------------------------- executor


def test_repeated_execution_returns_the_same_entry(conn):
    """Running the refund step again returns the original entry and writes nothing new."""
    state = _approved_state(conn)
    first = refunds.execute_refund(conn, state)
    second = refunds.execute_refund(conn, state)
    assert first is not None and first == second
    assert _ledger_rows(conn) == 1
    assert first.amount == Decimal("149.99") and first.approved_by == "alex"


def test_second_refund_with_different_amount_on_same_ticket_is_refused(conn):
    """A ticket can never get two different refunds."""
    refunds.execute_refund(conn, _approved_state(conn, "149.99"))
    with pytest.raises(refunds.RefundConflictError):
        refunds.execute_refund(conn, _approved_state(conn, "100.00"))
    assert _ledger_rows(conn) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"review": Review(decision=ReviewDecision.REJECT, reviewer="alex")},
        {"review": None},  # needs_approval but nobody approved
        {"proposal": _proposal().model_copy(update={"primary_action": Action.REPLACEMENT})},
    ],
)
def test_unauthorized_states_write_nothing(conn, change):
    """No approval, a rejection, or a non-refund action → no ledger write."""
    state = _approved_state(conn).model_copy(update=change)
    assert refunds.execute_refund(conn, state) is None
    assert _ledger_rows(conn) == 0


def test_auto_approved_refund_is_recorded(conn):
    """An auto_ok refund is written with the auto approver."""
    state = _approved_state(conn, "19.99").model_copy(
        update={
            "review": None,
            "guardrail_decision": GuardrailDecision(
                outcome=GuardrailOutcome.AUTO_OK, triggered_rules=["G-AUTO-REFUND"]
            ),
        }
    )
    entry = refunds.execute_refund(conn, state)
    assert entry is not None and entry.approved_by == refunds.AUTO_APPROVER


# --------------------------------------------------------------------------- crashes + replays


def test_crash_after_ledger_write_before_checkpoint(make_service, monkeypatch):
    """The refund step writes the ledger, then crashes before its result is checkpointed.

    Resuming re-runs the step; the ledger write is idempotent, so there is still exactly one row.
    """
    service = make_service([ROUTE], [_proposal()])
    service.submit("C-001", "refund", submitted_on=BUSINESS_DATE)

    real_record = audit.record_event
    crashed = []

    def crash_once_after_refund(conn, ticket_id, node, payload):
        """Simulate a process crash right after the refund step did its work."""
        if node == "refund" and not crashed:
            crashed.append(True)
            raise RuntimeError("simulated crash")
        return real_record(conn, ticket_id, node, payload)

    monkeypatch.setattr(audit, "record_event", crash_once_after_refund)
    with pytest.raises(RuntimeError, match="simulated crash"):
        service.approve("TKT-0001", "alex")
    assert _ledger_rows(service.conn) == 1  # the refund happened before the crash

    restarted = make_service()
    state = restarted.retry("TKT-0001").state  # re-runs the refund step, then finalizes
    assert state.status == TicketStatus.RESOLVED
    assert _ledger_rows(restarted.conn) == 1
    assert state.final_decision is not None
    assert (
        state.final_decision.refund_id == refunds.ledger_entry(restarted.conn, "TKT-0001").refund_id
    )


def test_crash_after_refund_checkpoint_does_not_rerun_refund(make_service, monkeypatch):
    """A crash in the final step resumes from the checkpoint after the refund: no second refund."""
    service = make_service([ROUTE], [_proposal()])
    service.submit("C-001", "refund", submitted_on=BUSINESS_DATE)

    real_finalize = finalizer.finalize
    calls = []

    def crash_once(state):
        """Fail the first finalize call."""
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("simulated crash in finalize")
        return real_finalize(state)

    monkeypatch.setattr(finalizer, "finalize", crash_once)
    with pytest.raises(RuntimeError):
        service.approve("TKT-0001", "alex")

    refund_runs = []
    real_execute = refunds.execute_refund
    monkeypatch.setattr(
        refunds, "execute_refund", lambda c, s: refund_runs.append(1) or real_execute(c, s)
    )
    make_service().retry("TKT-0001")
    assert refund_runs == []  # the refund step was already checkpointed
    assert _ledger_rows(service.conn) == 1


def test_retry_refuses_paused_and_finished_tickets(make_service):
    """`retry` is only for tickets stopped by an error."""
    service = make_service([ROUTE], [_proposal()])
    service.submit("C-001", "refund", submitted_on=BUSINESS_DATE)
    with pytest.raises(TicketError, match="paused"):
        service.retry("TKT-0001")
    service.approve("TKT-0001", "alex")
    with pytest.raises(TicketError, match="nothing left"):
        service.retry("TKT-0001")


def test_double_approval_is_refused(make_service):
    """Approving an already-resolved ticket is refused and changes nothing."""
    service = make_service([ROUTE], [_proposal()])
    service.submit("C-001", "refund", submitted_on=BUSINESS_DATE)
    service.approve("TKT-0001", "alex")
    with pytest.raises(TicketError, match="not waiting"):
        service.approve("TKT-0001", "alex")
    assert _ledger_rows(service.conn) == 1


def test_two_processes_racing_to_approve(make_service):
    """Two service instances both see the pending ticket; only one refund is ever recorded."""
    first = make_service([ROUTE], [_proposal()])
    first.submit("C-001", "refund", submitted_on=BUSINESS_DATE)
    second = make_service()
    assert second.view("TKT-0001").pending is not None  # both see it pending

    first.approve("TKT-0001", "alex")
    # The second process bypasses the service check (as a racing process could) and resumes anyway.
    state = resume(second.graph, "TKT-0001", {"decision": "approve", "reviewer": "sam"})
    assert _ledger_rows(second.conn) == 1
    assert refunds.ledger_entry(second.conn, "TKT-0001").approved_by == "alex"
    assert state.final_decision is not None and state.final_decision.resolution == Resolution.REFUND


# --------------------------------------------------------------------------- across tickets


def test_second_ticket_for_an_already_refunded_order(make_service):
    """After a refund, another ticket on the same order needs approval and is capped."""
    service = make_service([ROUTE, ROUTE], [_proposal("100.00"), _proposal("100.00")])
    service.submit("C-001", "refund", submitted_on=BUSINESS_DATE)
    service.approve("TKT-0001", "alex")

    view = service.submit("C-001", "refund again", submitted_on=BUSINESS_DATE)
    order = view.state.order
    assert order is not None and order.refunded_total == Decimal("100.00")
    rules = view.state.guardrail_decision.triggered_rules
    # 100.00 > the 49.99 left on the 149.99 order → blocked, and the prior refund is flagged.
    assert "G-AMOUNT-CAP" in rules and "G-PRIOR-REFUND" in rules
    assert view.state.final_decision.resolution == Resolution.ESCALATE
    assert (
        service.conn.execute("SELECT COUNT(*) FROM refunds WHERE order_id = 'ORD-1042'").fetchone()[
            0
        ]
        == 1
    )


def test_refund_cap_accounts_for_earlier_refunds(conn):
    """The cap is the selected items' total, limited by what is left on the order."""
    order = tools.get_order(conn, "ORD-1042").model_copy(update={"refunded_total": Decimal("100")})
    assert guardrails.refund_cap(order, []) == Decimal("49.99")


def test_new_refunds_count_toward_repeat_limit(make_service):
    """Ledger writes feed the customer's recent-refund count used by G-REPEAT."""
    service = make_service([ROUTE], [_proposal()])
    service.submit("C-001", "refund", submitted_on=BUSINESS_DATE)
    service.approve("TKT-0001", "alex")
    customer = tools.get_customer(service.conn, "C-001", as_of=BUSINESS_DATE)
    assert customer is not None and customer.recent_refunds == 1
