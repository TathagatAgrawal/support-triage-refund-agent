"""Tests for building rate-limited role clients from config (mocked HTTP, fake keys)."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from triage.llm.config import load_llm_config
from triage.llm.ratelimit import QuotaStore, RateLimitedClient
from triage.llm.registry import build_role_clients
from triage.state import RouterResult

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config" / "llm.yaml"


@pytest.fixture
def config():
    """Load the repository's real LLM config."""
    return load_llm_config(REPO_CONFIG)


def test_gemini_dev_clients_are_rate_limited_and_share_a_limiter(config, monkeypatch):
    """Both roles on the same model are wrapped and draw from one shared limiter."""
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    clients = build_role_clients("gemini-dev", config=config, store=QuotaStore())
    assert isinstance(clients.router, RateLimitedClient)
    assert clients.router.limiter is clients.policy.limiter
    assert clients.router.limiter.rpd == 450  # 500 * 0.9 safety margin
    assert clients.router.capabilities.supports_json_schema is True
    assert clients.max_output_retries == config.structured_output.max_retries


def test_gemini_profile_uses_separate_limiters_per_model(config, monkeypatch):
    """Roles on different models get different limiters."""
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    clients = build_role_clients("gemini", config=config, store=QuotaStore())
    assert clients.router.limiter is not clients.policy.limiter


def test_missing_key_fails_with_pointer_to_env(config, monkeypatch):
    """Building a hosted profile without its key fails clearly."""
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr("triage.llm.registry.load_env", lambda: None)
    with pytest.raises(RuntimeError, match="GROQ_API_KEY"):
        build_role_clients("groq", config=config, store=QuotaStore())


def test_end_to_end_request_through_registry(config, monkeypatch):
    """A role client sends a Gemini-shaped request and counts it against the quota."""
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Record the request and answer with a valid RouterResult."""
        seen.append(request)
        content = json.dumps({"intent": "order_status", "priority": "low"})
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}], "usage": {}}
        )

    from triage.agents.router import route

    clients = build_role_clients(
        "gemini-dev", config=config, store=QuotaStore(), transport=httpx.MockTransport(handler)
    )
    result = route(clients.router, "Where is my order?", params=clients.router_role.params)
    assert isinstance(result, RouterResult)
    assert str(seen[0].url).startswith("https://generativelanguage.googleapis.com/v1beta/openai/")
    assert seen[0].headers["authorization"] == "Bearer test-key"
    assert clients.router.limiter.usage_today()[0] == 1


def test_deps_from_profile_wires_llm_and_workflow_config(monkeypatch, tmp_path):
    """`Deps.from_profile` builds real (unused) clients and loads config/workflow.yaml."""
    from triage.db import seeded_connection
    from triage.graph import Deps

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("TRIAGE_LLM_CONFIG", str(REPO_CONFIG))
    deps = Deps.from_profile(seeded_connection(), "gemini-dev")
    assert isinstance(deps.router_llm, RateLimitedClient)
    assert deps.policy_tool_mode == "prefetch"
    assert deps.router_model == "gemini/gemini-flash-lite-latest"
    assert deps.workflow.guardrails.auto_refund_limit == Decimal("50")
