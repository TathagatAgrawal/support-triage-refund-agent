"""Tests for per-node audit events, LLM call traces, and the agentic mode wired into the graph."""

from __future__ import annotations

from decimal import Decimal

import pytest

from triage.audit import events_for
from triage.graph import Deps, build_graph, run_ticket
from triage.llm import LLMResponse, ProviderError, ToolCall
from triage.llm.adapters.scripted import ScriptedLLMClient
from triage.llm.recording import RecordingClient
from triage.state import (
    Action,
    Eligibility,
    Intent,
    PolicyProposal,
    Priority,
    ReasonCode,
    RouterResult,
    TicketStatus,
)

HEADPHONES = "My headphones arrived with one dead earcup on Order #ORD-1042; I want a refund."
ROUTE = RouterResult(intent=Intent.REFUND_REQUEST, priority=Priority.NORMAL, order_id="ORD-1042")
PROPOSAL = PolicyProposal(
    eligibility=Eligibility.ELIGIBLE,
    primary_action=Action.REFUND,
    proposed_amount=Decimal("149.99"),
    fallback_action=Action.REPLACEMENT,
    reason_code=ReasonCode.DEFECTIVE_IN_WINDOW,
    rationale="Defective within window.",
)


def _agentic_run(conn, make_ticket):
    """Run the headphones ticket with a scripted agentic policy agent; return the final state."""
    deps = Deps(
        conn=conn,
        router_llm=ScriptedLLMClient([ROUTE]),
        policy_llm=ScriptedLLMClient(
            [
                LLMResponse(
                    tool_calls=[
                        ToolCall(id="c1", name="get_order", arguments={"order_id": "ORD-1042"})
                    ]
                ),
                LLMResponse(text="done"),
                PROPOSAL,
            ]
        ),
        policy_tool_mode="agentic",
        router_model="fake/router-model",
        policy_model="fake/policy-model",
    )
    return run_ticket(build_graph(deps), make_ticket(HEADPHONES))


def test_agentic_mode_in_graph_records_tool_calls(conn, make_ticket):
    """In agentic mode the graph records the agent's tool calls and still pauses for approval."""
    state = _agentic_run(conn, make_ticket)
    assert state.status == TicketStatus.AWAITING_APPROVAL
    assert [(c.name, c.ok) for c in state.tool_calls] == [("get_order", True)]
    # Guardrail snapshots are prefetched regardless of which tools the model called:
    assert state.customer is not None and state.policy is not None


def test_llm_trace_has_one_record_per_call(conn, make_ticket):
    """Every model call is traced with role, model label, prompt hash, and tool names."""
    trace = _agentic_run(conn, make_ticket).llm_trace
    assert [(r.role, r.model) for r in trace] == [
        ("router", "fake/router-model"),
        ("policy", "fake/policy-model"),
        ("policy", "fake/policy-model"),
        ("policy", "fake/policy-model"),
    ]
    assert [r.tool_calls for r in trace] == [[], ["get_order"], [], []]
    assert [r.structured for r in trace] == [True, False, False, True]
    assert all(len(r.prompt_hash) == 16 for r in trace)


def test_every_node_writes_an_audit_event(conn, make_ticket):
    """Nodes log in execution order with their outputs and LLM call summaries."""
    _agentic_run(conn, make_ticket)
    events = events_for(conn, "TKT-0001")
    assert [e.node for e in events] == [
        "router",
        "order_check",
        "order_policy",
        "guardrail",
        "approval",
    ]

    router_event, check_event, policy_event, guardrail_event, approval_event = (
        e.payload for e in events
    )
    assert check_event["result"] == "ok"
    assert router_event["router_result"]["order_id"] == "ORD-1042"
    assert router_event["outcome"] == "valid" and router_event["attempts"] == 1
    assert len(router_event["llm_calls"]) == 1
    assert policy_event["tool_mode"] == "agentic" and policy_event["tool_steps"] == 2
    assert policy_event["tool_calls"] == [
        {"name": "get_order", "arguments": {"order_id": "ORD-1042"}, "ok": True}
    ]
    assert policy_event["proposal"]["proposed_amount"] == "149.99"
    assert guardrail_event["guardrail_decision"]["outcome"] == "needs_approval"
    assert guardrail_event["status"] == "awaiting_approval"
    assert approval_event["paused"] is True
    assert approval_event["requests"][0]["type"] == "approval_request"


def test_invalid_router_output_is_audited(conn, make_ticket):
    """A router that never produces valid output is logged as invalid with the error."""
    deps = Deps(
        conn=conn,
        router_llm=ScriptedLLMClient(["nope"] * 3),
        policy_llm=ScriptedLLMClient(),
    )
    run_ticket(build_graph(deps), make_ticket("hi"))
    router_event = events_for(conn, "TKT-0001")[0].payload
    assert router_event["outcome"] == "invalid"
    assert "after 3 attempts" in router_event["error"]
    assert len(router_event["llm_calls"]) == 3


def test_recording_client_records_failed_calls():
    """Provider errors are recorded on the trace and re-raised."""

    class Failing:
        """Inner client that always fails."""

        capabilities = ScriptedLLMClient().capabilities

        def generate(self, messages, **kwargs):
            """Raise a provider error."""
            raise ProviderError("boom", status=500)

    client = RecordingClient(Failing(), role="router", model="x/y")
    with pytest.raises(ProviderError):
        client.generate([])
    [record] = client.drain()
    assert record.error == "ProviderError: boom"
    assert client.drain() == []
