"""Tests for customer preferences from the help form: validation, prompts, API, CLI, persistence."""

from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from triage import cli
from triage.agents.order_policy import ToolExecutor, assess_agentic, assess_prefetch, prefetch
from triage.api.app import AppServices, create_app
from triage.checkpoint import sqlite_checkpointer
from triage.db import seeded_connection
from triage.graph import Deps, build_graph
from triage.llm import LLMResponse
from triage.llm.adapters.scripted import ScriptedLLMClient
from triage.service import NotFoundError, TicketError, TriageService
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
)

BUSINESS_DATE = date(2026, 12, 1)
ROUTE = RouterResult(intent=Intent.REFUND_REQUEST, order_id=None)
REPLACEMENT = PolicyProposal(
    eligibility=Eligibility.ELIGIBLE,
    primary_action=Action.REPLACEMENT,
    item_ids=["IT-1100-2"],
    fallback_action=Action.REFUND,
    reason_code=ReasonCode.DEFECTIVE_IN_WINDOW,
    rationale="Customer prefers a replacement; scarf is in window.",
)
PREFS = CustomerPreferences(
    item_ids=["IT-1100-2"],
    problem=ProblemType.DAMAGED_OR_DEFECTIVE,
    preferred_outcome=PreferredOutcome.REPLACEMENT,
)


# --------------------------------------------------------------------------- prompt


def _route_1100() -> RouterResult:
    """A router result for Grace's mixed order."""
    return ROUTE.model_copy(update={"order_id": "ORD-1100"})


def test_prefetch_prompt_includes_preferences(conn):
    """The policy agent sees the form choices in a labeled block, and is told how to use them."""
    llm = ScriptedLLMClient([REPLACEMENT])
    facts = prefetch(conn, _route_1100(), "C-007", BUSINESS_DATE)
    assess_prefetch(llm, "Scarf has holes", _route_1100(), facts, BUSINESS_DATE, preferences=PREFS)
    system, user = llm.calls[0].messages
    assert "<customer_preferences>" in user.content
    assert '"preferred_outcome":"replacement"' in user.content
    assert '"item_ids":["IT-1100-2"]' in user.content
    assert "Preferences never override the policy" in system.content


def test_agentic_proposal_call_includes_preferences(conn):
    """In agentic mode both the tool loop and the proposal call see the preferences."""
    llm = ScriptedLLMClient([LLMResponse(text="done"), REPLACEMENT])
    executor = ToolExecutor(conn, "C-007", BUSINESS_DATE)
    assess_agentic(llm, "Scarf", _route_1100(), executor, BUSINESS_DATE, preferences=PREFS)
    assert all("<customer_preferences>" in c.messages[-1].content for c in llm.calls)


def test_no_preferences_no_block(conn):
    """Without form choices (or with empty ones) the prompt has no preferences block."""
    for prefs in (None, CustomerPreferences()):
        llm = ScriptedLLMClient([REPLACEMENT])
        facts = prefetch(conn, _route_1100(), "C-007", BUSINESS_DATE)
        assess_prefetch(llm, "Scarf", _route_1100(), facts, BUSINESS_DATE, preferences=prefs)
        assert "<customer_preferences>" not in llm.calls[0].messages[-1].content


# --------------------------------------------------------------------------- service


@pytest.fixture
def make_service(tmp_path):
    """Return a factory for a service on a temp DB with scripted clients."""

    def factory(router_script=(), policy_script=()) -> TriageService:
        """Build the service."""
        db = tmp_path / "prefs.db"
        deps = Deps(
            conn=seeded_connection(db),
            router_llm=ScriptedLLMClient(router_script),
            policy_llm=ScriptedLLMClient(policy_script),
        )
        return TriageService(deps, build_graph(deps, sqlite_checkpointer(db)))

    return factory


def test_preferences_are_stored_and_reach_the_policy_agent(make_service):
    """Preferences persist in the checkpoint and the agent receives them."""
    service = make_service([ROUTE], [REPLACEMENT])
    view = service.submit(
        "C-007",
        "My scarf has moth holes",
        submitted_on=BUSINESS_DATE,
        order_id="ORD-1100",
        preferences=PREFS,
    )
    assert view.state.preferences == PREFS
    prompt = service.deps.policy_llm.calls[0].messages[-1].content
    assert "<customer_preferences>" in prompt
    reloaded = make_service().view(view.ticket_id).state  # fresh connections → from checkpoint
    assert reloaded.preferences == PREFS


def test_item_validation(make_service):
    """Items must come with their order and belong to it; empty preferences are dropped."""
    service = make_service([ROUTE], [REPLACEMENT])
    with pytest.raises(TicketError, match="need an order_id"):
        service.submit("C-007", "x", submitted_on=BUSINESS_DATE, preferences=PREFS)
    wrong = CustomerPreferences(item_ids=["IT-1042-1"])
    with pytest.raises(NotFoundError, match="not on order ORD-1100"):
        service.submit(
            "C-007", "x", submitted_on=BUSINESS_DATE, order_id="ORD-1100", preferences=wrong
        )
    view = service.submit(
        "C-007",
        "x",
        submitted_on=BUSINESS_DATE,
        order_id="ORD-1100",
        preferences=CustomerPreferences(),
    )
    assert view.state.preferences is None


# --------------------------------------------------------------------------- API


@pytest.fixture
def client(tmp_path):
    """An API client whose scripted agent proposes a replacement."""
    db = tmp_path / "api.db"
    router, policy = ScriptedLLMClient([ROUTE] * 3), ScriptedLLMClient([REPLACEMENT] * 3)

    def service() -> TriageService:
        """Service with shared scripted clients."""
        deps = Deps(conn=seeded_connection(db), router_llm=router, policy_llm=policy)
        return TriageService(deps, build_graph(deps, sqlite_checkpointer(db)))

    services = AppServices(read=service, write=service)
    return TestClient(create_app(services, business_date=BUSINESS_DATE))


def test_api_accepts_and_echoes_preferences(client):
    """The help form's fields are accepted and shown back to the customer and the reviewer."""
    body = {
        "customer_id": "C-007",
        "message": "The scarf has moth holes.",
        "order_id": "ORD-1100",
        "item_ids": ["IT-1100-2"],
        "problem": "damaged_or_defective",
        "preferred_outcome": "replacement",
    }
    created = client.post("/tickets", json=body)
    assert created.status_code == 201, created.text
    expected = {
        "item_ids": ["IT-1100-2"],
        "problem": "damaged_or_defective",
        "preferred_outcome": "replacement",
    }
    assert created.json()["preferences"] == expected
    detail = client.get(f"/tickets/{created.json()['ticket_id']}").json()
    assert detail["preferences"] == expected
    assert detail["proposal"]["primary_action"] == "replacement"


@pytest.mark.parametrize(
    ("extra", "status"),
    [
        ({"item_ids": ["IT-1100-2"]}, 422),  # items without an order
        ({"order_id": "ORD-1100", "problem": "broken"}, 422),  # not a ProblemType
        ({"order_id": "ORD-1100", "preferred_outcome": "cash"}, 422),
        ({"order_id": "ORD-1100", "item_ids": ["IT-1042-1"]}, 404),  # item not on this order
    ],
)
def test_api_rejects_invalid_preferences(client, extra, status):
    """Malformed preferences are 422; items that aren't on the order are 404."""
    body = {"customer_id": "C-007", "message": "help", **extra}
    assert client.post("/tickets", json=body).status_code == status


# --------------------------------------------------------------------------- CLI


def test_cli_flags_pass_preferences(tmp_path, monkeypatch):
    """`triage submit --order --item --problem --prefer` sends the same preferences."""
    db = tmp_path / "cli.db"
    router, policy = ScriptedLLMClient([ROUTE]), ScriptedLLMClient([REPLACEMENT])
    captured = {}

    def factory(path, profile, need_llm):
        """Build a scripted service and remember it."""
        deps = Deps(conn=seeded_connection(path), router_llm=router, policy_llm=policy)
        captured["service"] = TriageService(deps, build_graph(deps, sqlite_checkpointer(path)))
        return captured["service"]

    monkeypatch.setattr(cli, "service_factory", factory)
    args = [
        "--db",
        str(db),
        "submit",
        "Scarf has holes",
        "--customer",
        "C-007",
        "--date",
        "2026-12-01",
        "--order",
        "ORD-1100",
        "--item",
        "IT-1100-2",
        "--problem",
        "damaged_or_defective",
        "--prefer",
        "replacement",
    ]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    state = captured["service"].view("TKT-0001").state
    assert state.preferences == PREFS
    assert state.proposal is not None and state.proposal.proposed_amount is None
