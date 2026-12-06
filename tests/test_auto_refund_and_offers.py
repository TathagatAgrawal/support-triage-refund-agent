"""Graph-level M4 tests: auto-refunds, recorded offers, mixed-category policy, workflow config."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from triage import tools
from triage.graph import Deps, build_graph, resume, run_ticket
from triage.llm.adapters.scripted import ScriptedLLMClient
from triage.refunds import AUTO_APPROVER
from triage.state import (
    Action,
    Eligibility,
    GuardrailOutcome,
    Intent,
    PolicyProposal,
    Priority,
    ReasonCode,
    Resolution,
    RouterResult,
    TicketStatus,
)
from triage.workflow_config import WorkflowConfig, load_workflow_config

REPO_WORKFLOW_CONFIG = Path(__file__).resolve().parents[1] / "config" / "workflow.yaml"


def _run(conn, make_ticket, route, proposal, customer_id="C-001", workflow=None):
    """Run one ticket with scripted router/policy outputs; return the final state."""
    deps = Deps(
        conn=conn,
        router_llm=ScriptedLLMClient([route]),
        policy_llm=ScriptedLLMClient([proposal]),
        workflow=workflow or WorkflowConfig(),
    )
    return run_ticket(build_graph(deps), make_ticket("msg", customer_id=customer_id))


def test_small_refund_completes_without_review(conn, make_ticket):
    """A 19.99 in-window refund for a low-risk customer executes automatically."""
    route = RouterResult(intent=Intent.REFUND_REQUEST, priority=Priority.LOW, order_id="ORD-1043")
    proposal = PolicyProposal(
        eligibility=Eligibility.ELIGIBLE,
        primary_action=Action.REFUND,
        proposed_amount=Decimal("19.99"),
        fallback_action=Action.STORE_CREDIT,
        reason_code=ReasonCode.CHANGED_MIND_IN_WINDOW,
        rationale="In window.",
    )
    state = _run(conn, make_ticket, route, proposal)

    assert state.status == TicketStatus.RESOLVED
    assert state.review is None
    assert state.guardrail_decision is not None
    assert state.guardrail_decision.triggered_rules == ["G-AUTO-REFUND"]
    assert state.refund_record is not None and state.refund_record.approved_by == AUTO_APPROVER
    decision = state.final_decision
    assert decision is not None
    assert decision.resolution == Resolution.REFUND
    assert decision.refund_amount == Decimal("19.99")
    assert decision.guardrail_outcome == GuardrailOutcome.AUTO_OK


def test_lower_configured_limit_sends_same_refund_to_review(conn, make_ticket):
    """With `auto_refund_limit` lowered to 10, the same ticket pauses for approval."""
    route = RouterResult(intent=Intent.REFUND_REQUEST, priority=Priority.LOW, order_id="ORD-1043")
    proposal = PolicyProposal(
        eligibility=Eligibility.ELIGIBLE,
        primary_action=Action.REFUND,
        proposed_amount=Decimal("19.99"),
        fallback_action=Action.STORE_CREDIT,
        reason_code=ReasonCode.CHANGED_MIND_IN_WINDOW,
        rationale="In window.",
    )
    workflow = WorkflowConfig.model_validate({"guardrails": {"auto_refund_limit": "10"}})
    state = _run(conn, make_ticket, route, proposal, workflow=workflow)
    assert state.status == TicketStatus.AWAITING_APPROVAL
    assert state.refund_record is None


def test_rejected_refund_records_replacement_offer(conn, make_ticket):
    """A rejected refund with a replacement fallback records one offer and links it."""
    from triage.state import Review, ReviewDecision

    route = RouterResult(
        intent=Intent.REFUND_REQUEST, priority=Priority.NORMAL, order_id="ORD-1042"
    )
    proposal = PolicyProposal(
        eligibility=Eligibility.ELIGIBLE,
        primary_action=Action.REFUND,
        proposed_amount=Decimal("149.99"),
        fallback_action=Action.REPLACEMENT,
        reason_code=ReasonCode.DEFECTIVE_IN_WINDOW,
        rationale="Defective.",
    )
    deps = Deps(
        conn=conn,
        router_llm=ScriptedLLMClient([route]),
        policy_llm=ScriptedLLMClient([proposal]),
    )
    graph = build_graph(deps)
    run_ticket(graph, make_ticket("msg"))
    review = Review(decision=ReviewDecision.REJECT, reviewer="alex")
    state = resume(graph, "TKT-0001", review.model_dump(mode="json"))

    decision = state.final_decision
    assert decision is not None and decision.resolution == Resolution.REPLACEMENT
    assert decision.offer_id == "OF-TKT-0001"
    row = conn.execute("SELECT offer_type, order_id FROM offers").fetchall()
    assert [tuple(r) for r in row] == [("replacement", "ORD-1042")]


def test_offer_recording_is_idempotent(conn):
    """Recording an offer twice for the same ticket keeps one row and returns the same ID."""
    first = tools.offer_alternative(
        conn, ticket_id="T1", order_id="ORD-1042", offer_type="replacement"
    )
    second = tools.offer_alternative(
        conn, ticket_id="T1", order_id="ORD-1042", offer_type="replacement"
    )
    assert first == second
    assert conn.execute("SELECT COUNT(*) FROM offers").fetchone()[0] == 1


def test_prefetch_includes_policy_for_every_category(conn, make_ticket):
    """A mixed electronics + apparel order gets both categories' clauses in the policy snapshot."""
    route = RouterResult(
        intent=Intent.REFUND_REQUEST, priority=Priority.NORMAL, order_id="ORD-1100"
    )
    proposal = PolicyProposal(
        eligibility=Eligibility.ELIGIBLE,
        primary_action=Action.EXPLAIN_POLICY,
        fallback_action=Action.NONE,
        reason_code=ReasonCode.POLICY_INQUIRY,
        rationale="r",
    )
    state = _run(conn, make_ticket, route, proposal, customer_id="C-007")
    assert state.policy is not None
    assert state.policy.categories == ["electronics", "apparel"]
    assert state.policy.return_window_days("electronics") == 30
    assert state.policy.return_window_days("apparel") == 60


def test_repo_workflow_config_loads():
    """The checked-in workflow config parses with the documented defaults."""
    config = load_workflow_config(REPO_WORKFLOW_CONFIG)
    assert config.guardrails.auto_refund_limit == Decimal("50.00")
    assert config.intake.max_order_id_requests == 2


def test_workflow_config_rejects_unknown_keys():
    """A typo in the workflow config fails loudly."""
    with pytest.raises(ValidationError):
        WorkflowConfig.model_validate({"guardrails": {"auto_refund_limt": 10}})
