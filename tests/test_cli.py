"""CLI tests: run the real Typer commands against a temp DB with scripted LLM clients."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest
from typer.testing import CliRunner

from triage import cli
from triage.checkpoint import sqlite_checkpointer
from triage.db import seeded_connection
from triage.graph import Deps, build_graph
from triage.llm.adapters.scripted import ScriptedLLMClient
from triage.service import TriageService
from triage.state import (
    Action,
    Eligibility,
    Intent,
    PolicyProposal,
    ReasonCode,
    RouterResult,
)

runner = CliRunner()
ROUTE_NO_ID = RouterResult(intent=Intent.REFUND_REQUEST, order_id=None)
PROPOSAL = PolicyProposal(
    eligibility=Eligibility.ELIGIBLE,
    primary_action=Action.REFUND,
    proposed_amount=Decimal("149.99"),
    fallback_action=Action.REPLACEMENT,
    reason_code=ReasonCode.DEFECTIVE_IN_WINDOW,
    policy_citations=["RET-30D", "DEF-01"],
    rationale="Defective, in window.",
)


@pytest.fixture
def scripted_cli(tmp_path, monkeypatch):
    """Point the CLI at a temp DB and a service whose LLM clients replay one shared script."""
    router = ScriptedLLMClient([ROUTE_NO_ID])
    policy = ScriptedLLMClient([PROPOSAL])

    def factory(db, profile, need_llm):
        """Build a service with the shared scripted clients (ignores the profile)."""
        deps = Deps(conn=seeded_connection(db), router_llm=router, policy_llm=policy)
        return TriageService(deps, build_graph(deps, sqlite_checkpointer(db)))

    monkeypatch.setattr(cli, "service_factory", factory)
    db = tmp_path / "cli.db"
    return lambda *args: runner.invoke(cli.app, ["--db", str(db), *args])


def test_full_flow_through_cli(scripted_cli):
    """Full flow: submit → reply → pending → approve with edited amount → decision → audit."""
    result = scripted_cli("submit", "Headphones broken, refund please", "--date", "2026-12-01")
    assert result.exit_code == 0, result.output
    assert "awaiting_customer" in result.output and "triage reply TKT-0001" in result.output

    result = scripted_cli("reply", "TKT-0001", "It's ORD-1042")
    assert result.exit_code == 0, result.output
    assert "awaiting_approval" in result.output and "G-THRESHOLD" in result.output

    result = scripted_cli("pending")
    assert "TKT-0001" in result.output and "reviewer" in result.output

    result = scripted_cli("approve", "TKT-0001", "--amount", "200")
    assert result.exit_code == 1 and "approved_amount must be" in result.output

    result = scripted_cli("approve", "TKT-0001", "--amount", "75.00", "--reviewer", "alex")
    assert result.exit_code == 0, result.output
    assert "decision: refund 75.00" in result.output

    decision = json.loads(scripted_cli("decision", "TKT-0001").output)
    assert decision["resolution"] == "refund"
    assert decision["refund_amount"] == "75.00"
    assert decision["review"]["amount_edited"] is True

    audit = scripted_cli("audit", "TKT-0001").output
    for node in ("router", "order_check", "ask_customer", "order_policy", "approval", "refund"):
        assert node in audit


def test_errors_exit_nonzero(scripted_cli):
    """Unknown tickets, bad dates, and unknown customers fail with a message and exit code 1."""
    assert scripted_cli("show", "TKT-9999").exit_code == 1
    bad_date = scripted_cli("submit", "hi", "--date", "12/01/2026")
    assert bad_date.exit_code == 1 and "Invalid --date" in bad_date.output
    unknown = scripted_cli("submit", "hi", "--customer", "C-999")
    assert unknown.exit_code == 1 and "Unknown customer" in unknown.output


def test_pending_when_empty(scripted_cli):
    """With no paused tickets, `pending` says so."""
    assert "No paused tickets" in scripted_cli("pending").output


def test_brief_audit_omits_fact_snapshots(scripted_cli):
    """`audit --brief` keeps every event and LLM call but drops the large fact snapshots."""
    scripted_cli("submit", "Headphones broken, refund please", "--date", "2026-12-01")
    scripted_cli("reply", "TKT-0001", "It's ORD-1042")
    full = scripted_cli("audit", "TKT-0001").output
    brief = scripted_cli("audit", "TKT-0001", "--brief").output
    assert '"clauses"' in full and '"clauses"' not in brief
    assert "<snapshot omitted>" in brief and len(brief) < len(full)
    for node in ("router", "order_check", "ask_customer", "order_policy", "guardrail", "approval"):
        assert node in brief
    assert brief.count("llm: ") == full.count("llm: ")
