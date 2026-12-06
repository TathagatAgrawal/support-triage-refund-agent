"""Tests for form-only tickets: no text, routed in code from the help form (spec §13.2)."""

from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from triage import cli
from triage.agents.order_policy import NO_MESSAGE, assess_prefetch, prefetch
from triage.api.app import AppServices, create_app
from triage.checkpoint import sqlite_checkpointer
from triage.db import seeded_connection
from triage.graph import Deps, build_graph
from triage.llm.adapters.scripted import ScriptedLLMClient
from triage.service import TicketError, TriageService
from triage.state import (
    Action,
    CustomerPreferences,
    Eligibility,
    Intent,
    PolicyProposal,
    PreferredOutcome,
    ProblemType,
    ReasonCode,
    RouterResult,
    TicketStatus,
    form_stands_alone,
)

BUSINESS_DATE = date(2026, 12, 1)
DEFECTIVE = CustomerPreferences(
    item_ids=["IT-1042-1"],
    problem=ProblemType.DAMAGED_OR_DEFECTIVE,
    preferred_outcome=PreferredOutcome.REFUND,
)
REFUND = PolicyProposal(
    eligibility=Eligibility.ELIGIBLE,
    primary_action=Action.REFUND,
    proposed_amount="149.99",
    item_ids=["IT-1042-1"],
    fallback_action=Action.REPLACEMENT,
    reason_code=ReasonCode.DEFECTIVE_IN_WINDOW,
    rationale="Defective within the window.",
)


@pytest.mark.parametrize(
    ("order_id", "problem", "expected"),
    [
        ("ORD-1042", ProblemType.DAMAGED_OR_DEFECTIVE, True),
        ("ORD-1042", ProblemType.NOT_WANTED, True),
        ("ORD-1042", ProblemType.OTHER, False),  # "other" needs the customer's words
        ("ORD-1042", None, False),
        (None, ProblemType.WRONG_ITEM, False),
    ],
)
def test_form_stands_alone(order_id, problem, expected):
    """Text is optional only with a selected order and a specific problem."""
    assert form_stands_alone(order_id, CustomerPreferences(problem=problem)) is expected


@pytest.fixture
def make_service(tmp_path):
    """Return a factory for a service on a temp DB with scripted clients."""

    def factory(router_script=(), policy_script=()) -> TriageService:
        """Build the service."""
        db = tmp_path / "form.db"
        deps = Deps(
            conn=seeded_connection(db),
            router_llm=ScriptedLLMClient(router_script),
            policy_llm=ScriptedLLMClient(policy_script),
        )
        return TriageService(deps, build_graph(deps, sqlite_checkpointer(db)))

    return factory


@pytest.mark.parametrize("message", ["", "   \n"])
def test_form_only_ticket_skips_the_router(make_service, message):
    """No text: the router LLM is not called; routing comes from the form; the policy agent runs."""
    service = make_service(router_script=[], policy_script=[REFUND])
    view = service.submit(
        "C-001", message, submitted_on=BUSINESS_DATE, order_id="ORD-1042", preferences=DEFECTIVE
    )
    state = view.state
    assert service.deps.router_llm.calls == []
    assert state.customer_message == ""
    assert state.router_result == RouterResult(intent=Intent.REFUND_REQUEST, order_id="ORD-1042")
    assert state.router_result.risk_signals == []
    assert state.status == TicketStatus.AWAITING_APPROVAL  # 149.99 is above the auto limit
    prompt = service.deps.policy_llm.calls[0].messages[-1].content
    assert NO_MESSAGE in prompt and "<customer_preferences>" in prompt
    router_events = [e for e in service.audit(view.ticket_id) if e.node == "router"]
    assert router_events[0].payload["outcome"] == "from_form"


def test_text_still_goes_through_the_router(make_service):
    """With text, the Intake Router runs as usual (it may detect risk signals in it)."""
    route = RouterResult(intent=Intent.REFUND_REQUEST, order_id="ORD-1042")
    service = make_service(router_script=[route], policy_script=[REFUND])
    service.submit(
        "C-001", "dead", submitted_on=BUSINESS_DATE, order_id="ORD-1042", preferences=DEFECTIVE
    )
    assert len(service.deps.router_llm.calls) == 1


@pytest.mark.parametrize(
    ("order_id", "preferences"),
    [
        (None, None),
        ("ORD-1042", None),
        ("ORD-1042", CustomerPreferences(problem=ProblemType.OTHER)),
        (None, CustomerPreferences(problem=ProblemType.NOT_WANTED)),
    ],
)
def test_empty_text_without_a_complete_form_is_rejected(make_service, order_id, preferences):
    """Blank text needs an order and a specific problem; nothing is stored or called otherwise."""
    service = make_service()
    with pytest.raises(TicketError, match="message is empty"):
        service.submit(
            "C-001", " ", submitted_on=BUSINESS_DATE, order_id=order_id, preferences=preferences
        )
    assert service.tickets(customer_id="C-001") == []


def test_policy_prompt_placeholder_for_empty_text(conn):
    """The policy prompt shows a placeholder instead of an empty ticket block."""
    route = RouterResult(intent=Intent.REFUND_REQUEST, order_id="ORD-1042")
    llm = ScriptedLLMClient([REFUND])
    facts = prefetch(conn, route, "C-001", BUSINESS_DATE)
    assess_prefetch(llm, "", route, facts, BUSINESS_DATE, preferences=DEFECTIVE)
    assert f"<ticket>\n{NO_MESSAGE}\n</ticket>" in llm.calls[0].messages[-1].content


# --------------------------------------------------------------------------- API and CLI


@pytest.fixture
def client(tmp_path):
    """An API client whose scripted policy agent proposes a refund (router never scripted)."""
    db = tmp_path / "api.db"
    router, policy = ScriptedLLMClient([]), ScriptedLLMClient([REFUND] * 3)

    def service() -> TriageService:
        """Service with shared scripted clients."""
        deps = Deps(conn=seeded_connection(db), router_llm=router, policy_llm=policy)
        return TriageService(deps, build_graph(deps, sqlite_checkpointer(db)))

    services = AppServices(read=service, write=service)
    return TestClient(create_app(services, business_date=BUSINESS_DATE))


def test_api_accepts_form_without_message(client):
    """POST /tickets without `message` works when the form stands alone."""
    body = {"customer_id": "C-001", "order_id": "ORD-1042", "problem": "damaged_or_defective"}
    created = client.post("/tickets", json=body)
    assert created.status_code == 201, created.text
    assert created.json()["message"] == ""


@pytest.mark.parametrize(
    "body",
    [
        {"customer_id": "C-001"},
        {"customer_id": "C-001", "message": "   "},
        {"customer_id": "C-001", "message": "", "order_id": "ORD-1042"},
        {"customer_id": "C-001", "order_id": "ORD-1042", "problem": "other"},
        {"customer_id": "C-001", "problem": "not_wanted"},
    ],
)
def test_api_requires_text_or_complete_form(client, body):
    """Missing or blank text without an order and a specific problem is a 422."""
    assert client.post("/tickets", json=body).status_code == 422


def test_cli_submit_without_text(tmp_path, monkeypatch):
    """`triage submit --order --problem` works with no message argument."""
    policy = ScriptedLLMClient([REFUND])
    captured = {}

    def factory(path, profile, need_llm):
        """Build a scripted service and remember it."""
        deps = Deps(
            conn=seeded_connection(path), router_llm=ScriptedLLMClient([]), policy_llm=policy
        )
        captured["service"] = TriageService(deps, build_graph(deps, sqlite_checkpointer(path)))
        return captured["service"]

    monkeypatch.setattr(cli, "service_factory", factory)
    args = ["--db", str(tmp_path / "cli.db"), "submit", "--date", "2026-12-01"]
    args += ["--order", "ORD-1042", "--problem", "damaged_or_defective"]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert captured["service"].view("TKT-0001").state.router_result.order_id == "ORD-1042"
