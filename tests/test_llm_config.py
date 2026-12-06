"""Tests for the LLM config loader and the checked-in `config/llm.yaml`."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from triage.llm.config import LLMConfig, load_llm_config

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config" / "llm.yaml"


@pytest.fixture
def config() -> LLMConfig:
    """Load the repository's real LLM config."""
    return load_llm_config(REPO_CONFIG)


def test_repo_config_is_valid(config):
    """The checked-in config parses and declares the expected profiles."""
    assert {"dev", "gemini-dev", "gemini"} <= set(config.profiles)


def test_hosted_models_have_rate_limits(config):
    """Every model on a provider that needs an API key has at least one rate limit configured."""
    for name, provider in config.providers.items():
        if provider.api_key_env is None:
            continue
        for model_name, model in provider.models.items():
            assert not model.limits.is_unlimited, f"{name}/{model_name} has no rate limits"


def test_gemini_profile_uses_gemini_with_daily_cap(config):
    """The primary Gemini profile targets the Gemini provider and has a daily request cap."""
    profile = config.profile("gemini")
    assert profile.policy.provider == "gemini"
    assert config.limits_for(profile.policy).rpd is not None


def test_profile_selected_from_env(config, monkeypatch):
    """TRIAGE_LLM_PROFILE selects the profile when no name is passed."""
    monkeypatch.setenv("TRIAGE_LLM_PROFILE", "gemini-dev")
    assert config.profile() == config.profiles["gemini-dev"]


def test_unknown_profile_raises(config):
    """Asking for an undeclared profile names the available ones."""
    with pytest.raises(KeyError, match="available"):
        config.profile("nope")


def test_missing_api_key_raises_helpful_error(config, monkeypatch):
    """A missing key points the user at .env."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match=r"GEMINI_API_KEY.*\.env"):
        config.providers["gemini"].api_key()


def test_base_url_env_override(config, monkeypatch):
    """A set base_url_env overrides the default base URL."""
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://gpu-box:11434/v1")
    assert config.providers["ollama"].resolved_base_url() == "http://gpu-box:11434/v1"


def _minimal(**overrides) -> dict:
    """Return a minimal valid config dict, with top-level overrides applied."""
    data = {
        "providers": {
            "p": {"kind": "openai_compatible", "base_url": "http://x", "models": {"m": {}}},
        },
        "profiles": {
            "dev": {
                "router": {"provider": "p", "model": "m"},
                "policy": {"provider": "p", "model": "m"},
            },
        },
    }
    data.update(overrides)
    return data


def test_profile_referencing_undeclared_model_is_rejected():
    """A profile pointing at a model not declared under its provider fails validation."""
    data = _minimal()
    data["profiles"]["dev"]["policy"]["model"] = "other"
    with pytest.raises(ValidationError, match="not declared"):
        LLMConfig.model_validate(data)


def test_unknown_keys_are_rejected():
    """Typos in config keys fail loudly instead of being silently ignored."""
    data = _minimal()
    data["providers"]["p"]["models"]["m"] = {"limits": {"rmp": 5}}
    with pytest.raises(ValidationError):
        LLMConfig.model_validate(data)


def test_invalid_timezone_is_rejected():
    """An unknown quota reset timezone fails validation."""
    data = _minimal()
    data["providers"]["p"]["quota_reset_timezone"] = "Mars/Olympus"
    with pytest.raises(ValidationError, match="timezone"):
        LLMConfig.model_validate(data)


def test_prefetch_is_default_and_agentic_profiles_opt_in(config):
    """Default profiles prefetch facts; `*-agentic` profiles use native tool calling."""
    for name, profile in config.profiles.items():
        expected = "agentic" if name.endswith("-agentic") else "prefetch"
        assert profile.policy.tool_mode == expected, name
    assert {"gemini-dev-agentic", "groq-agentic"} <= set(config.profiles)
