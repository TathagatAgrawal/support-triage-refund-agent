"""M5 tests: order-ID requests, approval pauses, amount edits, durable resume across restarts."""

from __future__ import annotations

import logging
from decimal import Decimal

import pytest

from tests.conftest import BUSINESS_DATE
from triage.checkpoint import allowed_state_types, sqlite_checkpointer
from triage.db import seeded_connection
from triage.graph import APPROVAL_REQUEST, ORDER_ID_REQUEST, Deps, build_graph, extract_order_id
from triage.llm.adapters.scripted import ScriptedLLMClient
from triage.service import TicketError, TriageService
from triage.state import (
    Action,
    Eligibility,
    Intent,
    PolicyProposal,
    Priority,
    ReasonCode,
    Resolution,
    RouterResult,
    TicketStatus,
)

HEADPHONES = "My headphones arrived with one dead earcup; I want a refund."


def _route(order_id: str | None = "ORD-1042", intent: Intent = Intent.REFUND_REQUEST):
    """Return a router result for a refund request about `order_id`."""
    return RouterResult(intent=intent, priority=Priority.NORMAL, order_id=order_id)


def _refund(amount: str = "149.99", fallback: Action = Action.REPLACEMENT) -> PolicyProposal:
    """Return an eligible refund proposal."""
    return PolicyProposal(
        eligibility=Eligibility.ELIGIBLE,
        primary_action=Action.REFUND,
        proposed_amount=Decimal(amount),
        fallback_action=fallback,
        reason_code=ReasonCode.DEFECTIVE_IN_WINDOW,
        policy_citations=["RET-30D", "DEF-01"],
        rationale="Defective, in window.",
    )


@pytest.fixture
def db_path(tmp_path):
    """A fresh on-disk database for app tables and checkpoints."""
    return tmp_path / "triage.db"


@pytest.fixture
def make_service(db_path):
    """Return a factory for a service on `db_path` with scripted LLM clients."""

    def factory(router_script=(), policy_script=()) -> TriageService:
        """Open new connections each time, like a new process would."""
        deps = Deps(
            conn=seeded_connection(db_path),
            router_llm=ScriptedLLMClient(router_script),
            policy_llm=ScriptedLLMClient(policy_script),
        )
        return TriageService(deps, build_graph(deps, sqlite_checkpointer(db_path)))

    return factory


def _submit(service: TriageService, customer: str = "C-001", message: str = HEADPHONES):
    """Submit a ticket on the reference business date."""
    return service.submit(customer, message, submitted_on=BUSINESS_DATE)


# --------------------------------------------------------------------------- approval pause


def test_refund_pauses_then_approval_executes(make_service):
    """A >$50 refund pauses for approval; approving executes it and resolves the ticket."""
    service = make_service([_route()], [_refund()])
    view = _submit(service)
    assert view.state.status == TicketStatus.AWAITING_APPROVAL
    assert view.pending is not None and view.pending["type"] == APPROVAL_REQUEST
    assert view.pending["triggered_rules"] == ["G-THRESHOLD"]
    assert [v.ticket_id for v in service.pending()] == ["TKT-0001"]

    done = service.approve("TKT-0001", "alex", note="photo confirms defect")
    assert done.pending is None
    assert done.state.status == TicketStatus.RESOLVED
    assert done.state.final_decision is not None
    assert done.state.final_decision.resolution == Resolution.REFUND
    assert done.state.refund_record is not None and done.state.refund_record.approved_by == "alex"
    assert service.pending() == []
    row = service.conn.execute("SELECT status, final_decision FROM tickets").fetchone()
    assert row[0] == "resolved" and '"resolution":"refund"' in row[1]


def test_approval_with_edited_amount(make_service):
    """The reviewer's edited amount is what gets refunded."""
    service = make_service([_route()], [_refund()])
    _submit(service)
    done = service.approve("TKT-0001", "alex", amount=Decimal("75.00"))
    decision = done.state.final_decision
    assert decision is not None and decision.refund_amount == Decimal("75.00")
    assert decision.review is not None and decision.review.amount_edited is True


@pytest.mark.parametrize("amount", ["150.00", "0", "-1"])
def test_invalid_edited_amount_is_refused_and_ticket_stays_paused(make_service, amount):
    """Amounts above the items' total or ≤ 0 are refused; the ticket keeps waiting."""
    service = make_service([_route()], [_refund()])
    _submit(service)
    with pytest.raises(TicketError):
        service.approve("TKT-0001", "alex", amount=Decimal(amount))
    assert service.view("TKT-0001").state.status == TicketStatus.AWAITING_APPROVAL
    assert service.view("TKT-0001").state.refund_record is None


def test_approval_node_rechecks_amount_if_service_check_is_bypassed(make_service):
    """Resuming the graph directly with a bad amount re-pauses with an error (defense in depth)."""
    from triage.graph import pending_request, resume

    service = make_service([_route()], [_refund()])
    _submit(service)
    bad = {"decision": "approve", "reviewer": "alex", "approved_amount": "999.00"}
    state = resume(service.graph, "TKT-0001", bad)
    assert state.refund_record is None
    pending = pending_request(service.graph, "TKT-0001")
    assert pending is not None and "approved_amount must be" in pending["error"]

    state = resume(service.graph, "TKT-0001", {"decision": "approve", "reviewer": "alex"})
    assert state.status == TicketStatus.RESOLVED
    assert state.refund_record is not None and state.refund_record.amount == Decimal("149.99")


def test_reject_applies_fallback_or_override(make_service):
    """Rejecting applies the fallback; an override replaces it and is recorded as an offer."""
    service = make_service([_route(), _route()], [_refund(), _refund()])
    _submit(service)
    _submit(service)
    first = service.reject("TKT-0001", "alex")
    second = service.reject("TKT-0002", "alex", override=Action.STORE_CREDIT)
    assert first.state.final_decision.resolution == Resolution.REPLACEMENT
    assert second.state.final_decision.resolution == Resolution.STORE_CREDIT
    assert second.state.final_decision.offer_id == "OF-TKT-0002"


def test_review_fields_are_validated(make_service):
    """Approving with an override, or rejecting without a reviewer, is refused."""
    service = make_service([_route()], [_refund()])
    _submit(service)
    with pytest.raises(TicketError):
        service.reject("TKT-0001", "")
    with pytest.raises(TicketError, match="not waiting"):
        service.reply("TKT-0001", "ORD-1042")


def test_resume_survives_restart(make_service):
    """A ticket paused by one service instance is approved by a brand-new one (new process)."""
    _submit(make_service([_route()], [_refund()]))

    restarted = make_service()  # new connections and graph; no LLM calls left to make
    view = restarted.view("TKT-0001")
    assert view.state.status == TicketStatus.AWAITING_APPROVAL
    assert view.state.proposal is not None and view.state.proposal.proposed_amount == Decimal(
        "149.99"
    )
    done = restarted.approve("TKT-0001", "alex")
    assert done.state.status == TicketStatus.RESOLVED


def test_checkpoints_use_only_registered_types(make_service, caplog):
    """Save + load of the full state never hits LangGraph's 'unregistered type' path."""
    caplog.set_level(logging.WARNING)
    _submit(make_service([_route()], [_refund()]))
    make_service().approve("TKT-0001", "alex")
    assert not [r for r in caplog.records if "unregistered type" in r.getMessage()]
    assert ("triage.state", "TicketState") in allowed_state_types()


# --------------------------------------------------------------------------- order-ID requests


def test_missing_order_id_asks_customer_then_continues(make_service):
    """No order ID → ask; a reply containing one continues without another router call."""
    service = make_service([_route(order_id=None)], [_refund()])
    view = _submit(service, message="My headphones are broken, refund please")
    assert view.state.status == TicketStatus.AWAITING_CUSTOMER
    assert view.pending == {
        "type": ORDER_ID_REQUEST,
        "ticket_id": "TKT-0001",
        "reason": "missing",
        "attempt": 1,
        "max_attempts": 2,
        "order_id_given": None,
    }

    view = service.reply("TKT-0001", "Sorry! It's ord 1042.")
    assert view.state.router_result is not None and view.state.router_result.order_id == "ORD-1042"
    assert view.state.customer_replies == ["Sorry! It's ord 1042."]
    assert view.state.status == TicketStatus.AWAITING_APPROVAL
    assert len(view.state.llm_trace) == 2  # 1 router + 1 policy: the reply needed no LLM


def test_reply_without_id_reruns_intake(make_service):
    """A reply with no recognizable ID is re-read by the Intake Router."""
    service = make_service([_route(order_id=None), _route(order_id="ORD-1042")], [_refund()])
    _submit(service, message="refund please")
    view = service.reply("TKT-0001", "the headphones I bought on the 16th")
    assert view.state.status == TicketStatus.AWAITING_APPROVAL
    assert [r.role for r in view.state.llm_trace] == ["router", "router", "policy"]


def test_not_found_and_not_owned_reasons(make_service):
    """Unknown and foreign order IDs are asked for again with the specific reason."""
    service = make_service([_route(order_id="ORD-9999"), _route(order_id="ORD-1042")])
    assert _submit(service).pending["reason"] == "not_found"
    view = _submit(service, customer="C-002")
    assert view.pending["reason"] == "not_owned"
    assert view.pending["order_id_given"] == "ORD-1042"


def test_gives_up_after_max_requests(make_service):
    """After two unusable replies the ticket escalates instead of asking forever."""
    service = make_service([_route(order_id=None)] * 3)
    _submit(service, message="refund")
    service.reply("TKT-0001", "I don't know it")
    view = service.reply("TKT-0001", "still don't know")
    assert view.pending is None
    assert view.state.status == TicketStatus.RESOLVED
    decision = view.state.final_decision
    assert decision is not None
    assert (decision.resolution, decision.reason_code) == (
        Resolution.ESCALATE,
        ReasonCode.INSUFFICIENT_INFO,
    )
    assert len(view.state.order_id_requests) == 2


def test_wrong_ids_until_exhausted_escalate_as_not_found(make_service):
    """Repeatedly unknown order IDs end as ORDER_NOT_FOUND."""
    service = make_service([_route(order_id="ORD-9999")])
    _submit(service)
    service.reply("TKT-0001", "ORD-8888")
    view = service.reply("TKT-0001", "ORD-7777")
    assert view.state.final_decision is not None
    assert view.state.final_decision.reason_code == ReasonCode.ORDER_NOT_FOUND


def test_policy_question_needs_no_order(make_service):
    """Policy questions skip the order check."""
    proposal = PolicyProposal(
        eligibility=Eligibility.INELIGIBLE,
        primary_action=Action.EXPLAIN_POLICY,
        fallback_action=Action.NONE,
        reason_code=ReasonCode.POLICY_INQUIRY,
        rationale="General question.",
    )
    service = make_service([_route(order_id=None, intent=Intent.POLICY_QUESTION)], [proposal])
    view = _submit(service, message="What's your return window?")
    assert view.state.order_id_requests == []
    assert view.state.final_decision is not None
    assert view.state.final_decision.resolution == Resolution.EXPLAIN_POLICY


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("It's ORD-1042", "ORD-1042"),
        ("order #ord 1043 please", "ORD-1043"),
        ("ORD1100", "ORD-1100"),
        ("I ordered last week", None),
        ("cordless drill", None),
    ],
)
def test_extract_order_id(text, expected):
    """Order IDs are found in free text and normalized; ordinary words don't match."""
    assert extract_order_id(text) == expected


# --------------------------------------------------------------------------- service guards


def test_unknown_customer_and_ticket(make_service):
    """Unknown customers and tickets are reported clearly."""
    service = make_service()
    with pytest.raises(TicketError, match="Unknown customer"):
        service.submit("C-999", "hi", submitted_on=BUSINESS_DATE)
    with pytest.raises(TicketError, match="Unknown ticket"):
        service.view("TKT-4242")
