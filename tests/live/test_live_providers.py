"""Live smoke tests against real hosted providers (Gemini, Groq). They spend real free-tier quota.

Excluded from the default run and from CI. Run with:

    uv run pytest -m live                      # all live profiles with keys present
    uv run pytest -m live -k gemini            # just Gemini

Each profile is skipped if its API key is not set in `.env` / the environment. Calls go through the
real rate limiter, so they are counted in `.cache/llm_quota.sqlite3`. One full run uses about
4-8 requests per profile.
"""

from __future__ import annotations

import os
from datetime import date

import pytest

from triage.agents.router import route
from triage.db import seeded_connection
from triage.graph import Deps, build_graph, run_ticket
from triage.llm import Message, ToolSpec
from triage.llm.config import load_llm_config
from triage.llm.registry import build_role_clients, load_env
from triage.state import Action, GuardrailOutcome, Intent, TicketState, TicketStatus

pytestmark = pytest.mark.live

HEADPHONES = "My headphones arrived with one dead earcup on Order #ORD-1042; I want a refund."
PROFILES = ["gemini-dev", "groq"]  # default (prefetch) profiles
AGENTIC_PROFILES = ["gemini-dev-agentic", "groq-agentic"]
BUSINESS_DATE = date(2026, 12, 1)  # reference date of the seed data (see seed.sql)


def _print_state(profile: str, state: TicketState) -> None:
    """Print what each stage produced (visible with `pytest -s`)."""
    sections = {
        "router_result": state.router_result,
        "proposal": state.proposal,
        "guardrail_decision": state.guardrail_decision,
        "final_decision": state.final_decision,
    }
    print(f"\n===== {profile}: {state.ticket_id} → status={state.status.value} =====")
    for name, value in sections.items():
        rendered = value.model_dump_json(indent=2) if value is not None else "null"
        print(f"--- {name} ---\n{rendered}")
    print("--- tool_calls ---")
    for call in state.tool_calls:
        print(f"  {call.name}({call.arguments}) ok={call.ok}")
    print("--- llm_trace ---")
    for r in state.llm_trace:
        kind = (
            f"tools={r.tool_calls}" if r.tool_calls else ("structured" if r.structured else "text")
        )
        print(
            f"  {r.role:<6} {r.model:<36} {kind:<34} "
            f"in={r.input_tokens:<5} out={r.output_tokens:<4} {r.latency_ms:>7.0f}ms"
            + (f" ERROR {r.error}" if r.error else "")
        )


def _require_key(profile: str) -> None:
    """Skip the test unless every provider used by `profile` has its API key set."""
    load_env()
    config = load_llm_config()
    selected = config.profile(profile)
    for role in (selected.router, selected.policy):
        env = config.providers[role.provider].api_key_env
        if env and not os.environ.get(env):
            pytest.skip(f"{env} not set; add it to .env to run the {profile!r} live tests")


@pytest.mark.parametrize("profile", PROFILES)
def test_router_classifies_refund_request(profile):
    """The router returns a valid RouterResult with the right intent and order ID."""
    _require_key(profile)
    clients = build_role_clients(profile)
    result = route(
        clients.router,
        HEADPHONES,
        params=clients.router_role.params,
        max_retries=clients.max_output_retries,
    )
    assert result.intent == Intent.REFUND_REQUEST
    assert result.order_id == "ORD-1042"


@pytest.mark.parametrize("profile", PROFILES + AGENTIC_PROFILES)
def test_full_graph_pauses_refund_for_approval(profile):
    """A refund ticket runs through both real agents and stops at the approval gate."""
    _require_key(profile)
    conn = seeded_connection()
    graph = build_graph(Deps.from_profile(conn, profile))
    ticket = TicketState(
        ticket_id="TKT-LIVE-1",
        customer_id="C-001",
        customer_message=HEADPHONES,
        submitted_on=BUSINESS_DATE,
    )
    state = run_ticket(graph, ticket)
    _print_state(profile, state)

    assert state.router_result is not None, "router output never validated"
    assert state.proposal is not None, "policy output never validated"
    assert state.order is not None and state.order.order_id == "ORD-1042"
    assert state.guardrail_decision is not None
    assert state.guardrail_decision.outcome != GuardrailOutcome.BLOCKED
    if state.proposal.primary_action == Action.REFUND:
        assert state.status == TicketStatus.AWAITING_APPROVAL
        assert state.refund_record is None
    policy_calls = [r for r in state.llm_trace if r.role == "policy"]
    if profile in AGENTIC_PROFILES:
        assert state.tool_calls, "agentic mode should look facts up with tools"
    else:
        assert state.tool_calls == [] and len(policy_calls) == 1, "prefetch = one policy call"


@pytest.mark.parametrize("profile", PROFILES)
def test_tool_calling_round_trip(profile):
    """The policy model can request a tool call through the adapter (needed for agentic mode)."""
    _require_key(profile)
    clients = build_role_clients(profile)
    if not clients.policy.capabilities.supports_tools:
        pytest.skip("policy model is not configured with tool support")
    tool = ToolSpec(
        name="get_order",
        description="Look up an order by its ID.",
        parameters={
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": ["order_id"],
        },
    )
    response = clients.policy.generate(
        [
            Message(
                role="system", content="Use the get_order tool to look up orders before answering."
            ),
            Message(role="user", content="What is the status of order ORD-1042?"),
        ],
        tools=[tool],
        params=clients.policy_role.params,
    )
    assert response.tool_calls, f"expected a tool call, got text: {response.text!r}"
    assert response.tool_calls[0].name == "get_order"
    assert response.tool_calls[0].arguments.get("order_id") == "ORD-1042"
