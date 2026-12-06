"""Tests for the Order & Policy Agent's agentic (native tool-calling) mode and its tool executor."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from tests.conftest import BUSINESS_DATE
from triage.agents.order_policy import TOOL_SPECS, ToolExecutor, assess_agentic
from triage.llm import LLMResponse, ToolCall
from triage.llm.adapters.scripted import ScriptedLLMClient
from triage.state import (
    Action,
    Eligibility,
    Intent,
    PolicyProposal,
    ReasonCode,
    RouterResult,
)

ROUTE = RouterResult(intent=Intent.REFUND_REQUEST, order_id="ORD-1042")
PROPOSAL = PolicyProposal(
    eligibility=Eligibility.ELIGIBLE,
    primary_action=Action.REFUND,
    proposed_amount=Decimal("149.99"),
    fallback_action=Action.REPLACEMENT,
    reason_code=ReasonCode.DEFECTIVE_IN_WINDOW,
    policy_citations=["RET-30D", "DEF-01"],
    rationale="Defective within window.",
)


def _call(name: str, call_id: str = "c1", **arguments) -> LLMResponse:
    """Return a scripted response requesting one tool call."""
    return LLMResponse(tool_calls=[ToolCall(id=call_id, name=name, arguments=arguments)])


@pytest.fixture
def executor(conn) -> ToolExecutor:
    """A tool executor scoped to customer C-001 on the reference date."""
    return ToolExecutor(conn, "C-001", BUSINESS_DATE)


def test_tool_loop_gathers_facts_then_proposes(executor):
    """The model calls each tool, stops, and the proposal call sees every tool result."""
    llm = ScriptedLLMClient(
        [
            _call("get_order", order_id="ORD-1042"),
            _call("get_return_policy", call_id="c2", category="electronics"),
            LLMResponse(text="I have what I need."),
            PROPOSAL,
        ]
    )
    result = assess_agentic(llm, "dead earcup", ROUTE, executor, BUSINESS_DATE)

    assert result.proposal.value == PROPOSAL
    assert result.tool_steps == 3
    assert [c.name for c in result.tool_calls] == ["get_order", "get_return_policy"]
    assert all(c.ok for c in result.tool_calls)

    loop_calls, proposal_call = llm.calls[:3], llm.calls[3]
    assert all(c.tools == TOOL_SPECS and c.response_format is None for c in loop_calls)
    assert proposal_call.tools is None and proposal_call.response_format is PolicyProposal
    facts = proposal_call.messages[-1].content
    assert "HP-200" in facts and "DEF-01" in facts


def test_tool_messages_follow_openai_protocol(executor):
    """Each tool result is sent back as a `tool` message answering the assistant's call ID."""
    llm = ScriptedLLMClient(
        [_call("get_order", order_id="ORD-1042"), LLMResponse(text="ok"), PROPOSAL]
    )
    assess_agentic(llm, "t", ROUTE, executor, BUSINESS_DATE)
    second_turn = llm.calls[1].messages
    assert second_turn[-2].role == "assistant" and second_turn[-2].tool_calls[0].id == "c1"
    assert second_turn[-1].role == "tool" and second_turn[-1].tool_call_id == "c1"
    assert json.loads(second_turn[-1].content)["order_id"] == "ORD-1042"


def test_step_limit_bounds_the_tool_loop(executor):
    """A model that never stops calling tools is cut off after `max_tool_steps` turns."""
    looping = [_call("get_order", call_id=f"c{i}", order_id="ORD-1042") for i in range(2)]
    llm = ScriptedLLMClient([*looping, PROPOSAL])
    result = assess_agentic(llm, "t", ROUTE, executor, BUSINESS_DATE, max_tool_steps=2)
    assert result.tool_steps == 2
    assert len(llm.calls) == 3
    assert llm.calls[2].response_format is PolicyProposal


def test_no_tool_calls_still_produces_a_proposal(executor):
    """If the model calls no tools, the proposal call is told so and still runs."""
    llm = ScriptedLLMClient([LLMResponse(text="no lookup needed"), PROPOSAL])
    result = assess_agentic(llm, "t", ROUTE, executor, BUSINESS_DATE)
    assert result.tool_calls == []
    assert "no tools were called" in llm.calls[1].messages[-1].content


# --------------------------------------------------------------------------- tool executor


def test_get_order_is_scoped_to_ticket_customer(executor):
    """Another customer's order looks exactly like a missing one (no data leak)."""
    other = json.loads(
        executor.run(ToolCall(id="1", name="get_order", arguments={"order_id": "ORD-1050"}))
    )
    missing = json.loads(
        executor.run(ToolCall(id="2", name="get_order", arguments={"order_id": "ORD-9"}))
    )
    assert "No order" in other["error"] and "No order" in missing["error"]
    assert [c.ok for c in executor.calls] == [False, False]


def test_get_order_normalizes_id(executor):
    """Order IDs in loose formats are normalized before lookup."""
    result = json.loads(
        executor.run(ToolCall(id="1", name="get_order", arguments={"order_id": "#ord 1042"}))
    )
    assert result["order_id"] == "ORD-1042"


def test_agent_has_no_customer_risk_tool(executor):
    """Customer risk data is for the guardrails only: the agent has no tool that returns it."""
    assert "get_customer" not in {t.name for t in TOOL_SPECS}
    result = json.loads(executor.run(ToolCall(id="1", name="get_customer", arguments={})))
    assert "Unknown tool" in result["error"]


def test_prompts_contain_no_risk_information(conn):
    """Neither mode's prompt carries intake risk signals or the customer's risk data."""
    from triage.agents.order_policy import assess_prefetch, prefetch
    from triage.state import RiskSignal

    risky = ROUTE.model_copy(update={"risk_signals": [RiskSignal.CHARGEBACK_THREAT]})
    facts = prefetch(conn, risky, "C-003", BUSINESS_DATE)  # Carol: high-risk account
    assert facts.customer is not None and facts.customer.high_risk  # still fetched for guardrails

    prefetch_llm = ScriptedLLMClient([PROPOSAL])
    assess_prefetch(prefetch_llm, "refund or I dispute it", risky, facts, BUSINESS_DATE)
    agentic_llm = ScriptedLLMClient([LLMResponse(text="done"), PROPOSAL])
    executor = ToolExecutor(conn, "C-003", BUSINESS_DATE)
    assess_agentic(agentic_llm, "refund or I dispute it", risky, executor, BUSINESS_DATE)

    for call in [*prefetch_llm.calls, *agentic_llm.calls]:
        text = " ".join(m.content for m in call.messages)
        for leaked in (
            "risk_signals",
            "chargeback_threat",
            "high_risk",
            "recent_refunds",
            "<customer>",
        ):
            assert leaked not in text, leaked


@pytest.mark.parametrize(
    ("name", "arguments", "message"),
    [
        ("get_order", {}, "order_id (string) is required"),
        ("delete_order", {"order_id": "ORD-1042"}, "Unknown tool"),
    ],
)
def test_bad_tool_calls_return_errors_to_the_model(executor, name, arguments, message):
    """Invalid calls produce an error result for the model instead of crashing the run."""
    result = json.loads(executor.run(ToolCall(id="1", name=name, arguments=arguments)))
    assert message in result["error"]
    assert executor.calls[-1].ok is False


def test_proposal_prompt_covers_customer_damage(conn):
    """The prompt asks for the return's cause and the policy facts include the condition clause."""
    from triage.agents.order_policy import PROPOSAL_PROMPT, assess_prefetch, prefetch

    assert "customer_damage" in PROPOSAL_PROMPT and "COND-01" in PROPOSAL_PROMPT
    route = ROUTE.model_copy(update={"order_id": "ORD-1100"})
    llm = ScriptedLLMClient([PROPOSAL])
    facts = prefetch(conn, route, "C-007", BUSINESS_DATE)
    assess_prefetch(llm, "i accidentally tore the scarf", route, facts, BUSINESS_DATE)
    facts_text = llm.calls[0].messages[-1].content
    assert "COND-01" in facts_text and "not covered" in facts_text
