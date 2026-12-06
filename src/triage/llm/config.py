"""Typed loader for `config/llm.yaml`: providers, per-model rate limits, and role profiles.

See spec §6.5 and §6.7.

This module only parses and validates configuration. `ratelimit.py` enforces the limits and
`registry.py` builds clients from a profile.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from triage.llm.base import Capabilities, GenerationParams

DEFAULT_CONFIG_PATH = Path("config/llm.yaml")
CONFIG_PATH_ENV = "TRIAGE_LLM_CONFIG"
PROFILE_ENV = "TRIAGE_LLM_PROFILE"
DEFAULT_PROFILE = "gemini-dev"


class _Strict(BaseModel):
    """Base model that rejects unknown keys, so config typos fail loudly."""

    model_config = ConfigDict(extra="forbid")


class RateLimits(_Strict):
    """Per-model quota; `None` = unlimited. Minute limits are waited on; daily limits fail fast."""

    rpm: int | None = Field(default=None, gt=0, description="Requests per minute")
    tpm: int | None = Field(default=None, gt=0, description="Tokens per minute")
    rpd: int | None = Field(default=None, gt=0, description="Requests per day")
    tpd: int | None = Field(default=None, gt=0, description="Tokens per day")

    @property
    def is_unlimited(self) -> bool:
        """Return True if no limit of any kind is configured."""
        return all(v is None for v in (self.rpm, self.tpm, self.rpd, self.tpd))


class ModelConfig(_Strict):
    """Settings for one model offered by a provider."""

    limits: RateLimits = Field(default_factory=RateLimits)
    capabilities: Capabilities = Field(
        default_factory=Capabilities,
        description="What the model supports; default none (schema in prompt + JSON extraction)",
    )
    extra_body: dict[str, Any] = Field(
        default_factory=dict,
        description="Provider-specific fields merged into every request (e.g. reasoning_effort)",
    )


class ProviderConfig(_Strict):
    """Connection settings and model catalogue for one provider."""

    kind: Literal["openai_compatible"]
    base_url: str | None = None
    base_url_env: str | None = Field(
        default=None, description="Env var that overrides base_url if set"
    )
    api_key_env: str | None = Field(
        default=None, description="Name of the env var holding the API key"
    )
    quota_reset_timezone: str = "UTC"
    timeout_s: float = Field(default=60.0, gt=0)
    models: dict[str, ModelConfig]

    @field_validator("quota_reset_timezone")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        """Reject timezone names that the system tz database does not know."""
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown timezone: {value}") from exc
        return value

    @model_validator(mode="after")
    def _has_base_url(self) -> Self:
        """Require at least one way to determine the base URL."""
        if not self.base_url and not self.base_url_env:
            raise ValueError("provider needs base_url or base_url_env")
        return self

    def resolved_base_url(self) -> str:
        """Return the base URL, preferring the env override when it is set and non-empty."""
        if self.base_url_env and os.environ.get(self.base_url_env):
            return os.environ[self.base_url_env]
        if not self.base_url:
            raise RuntimeError(f"Env var {self.base_url_env} is not set and no default base_url")
        return self.base_url

    def api_key(self) -> str | None:
        """Return the API key from the environment, or raise if one is required but missing."""
        if self.api_key_env is None:
            return None
        key = os.environ.get(self.api_key_env)
        if not key:
            raise RuntimeError(
                f"Missing API key: set {self.api_key_env} in .env (see .env.example)"
            )
        return key


class RoleConfig(_Strict):
    """Which provider/model an agent role uses, and how."""

    provider: str
    model: str
    tool_mode: Literal["agentic", "prefetch"] = "prefetch"
    max_tool_steps: int = Field(default=4, ge=1, description="Model turns allowed in agentic mode")
    params: GenerationParams = Field(default_factory=GenerationParams)


class ProfileConfig(_Strict):
    """One complete role → model assignment."""

    router: RoleConfig
    policy: RoleConfig


class RateLimitingConfig(_Strict):
    """Global rate-limiter settings."""

    state_path: Path = Path(".cache/llm_quota.sqlite3")
    safety_margin: float = Field(default=0.9, gt=0, le=1)
    max_retries: int = Field(
        default=3, ge=0, description="Retries on 429 / transient provider errors"
    )
    backoff_base_s: float = Field(
        default=2.0, gt=0, description="Exponential backoff base when no Retry-After"
    )
    max_backoff_s: float = Field(
        default=60.0, gt=0, description="Longer provider waits fail as quota exhausted"
    )


class StructuredOutputConfig(_Strict):
    """Global structured-output settings."""

    max_retries: int = Field(default=2, ge=0)


class LLMConfig(_Strict):
    """Root of `config/llm.yaml`."""

    rate_limiting: RateLimitingConfig = Field(default_factory=RateLimitingConfig)
    structured_output: StructuredOutputConfig = Field(default_factory=StructuredOutputConfig)
    providers: dict[str, ProviderConfig]
    profiles: dict[str, ProfileConfig]

    @model_validator(mode="after")
    def _roles_reference_known_models(self) -> Self:
        """Ensure every profile role points at a declared provider and one of its models."""
        for profile_name, profile in self.profiles.items():
            for role_name in ProfileConfig.model_fields:
                role: RoleConfig = getattr(profile, role_name)
                provider = self.providers.get(role.provider)
                if provider is None:
                    raise ValueError(
                        f"profile {profile_name!r}.{role_name}: unknown provider {role.provider!r}"
                    )
                if role.model not in provider.models:
                    raise ValueError(
                        f"profile {profile_name!r}.{role_name}: model {role.model!r} "
                        f"is not declared under provider {role.provider!r}"
                    )
        return self

    @staticmethod
    def resolve_profile_name(name: str | None = None) -> str:
        """Return `name`, else TRIAGE_LLM_PROFILE, else the default profile name."""
        return name or os.environ.get(PROFILE_ENV) or DEFAULT_PROFILE

    def profile(self, name: str | None = None) -> ProfileConfig:
        """Return the named profile, else the one in TRIAGE_LLM_PROFILE, else the default."""
        name = self.resolve_profile_name(name)
        try:
            return self.profiles[name]
        except KeyError:
            raise KeyError(
                f"Unknown LLM profile {name!r}; available: {sorted(self.profiles)}"
            ) from None

    def limits_for(self, role: RoleConfig) -> RateLimits:
        """Return the rate limits that apply to a role's provider/model."""
        return self.model_for(role).limits

    def model_for(self, role: RoleConfig) -> ModelConfig:
        """Return the model settings for a role's provider/model."""
        return self.providers[role.provider].models[role.model]


def load_llm_config(path: str | Path | None = None) -> LLMConfig:
    """Load and validate the LLM config from `path`, TRIAGE_LLM_CONFIG, or `config/llm.yaml`."""
    config_path = Path(path or os.environ.get(CONFIG_PATH_ENV) or DEFAULT_CONFIG_PATH)
    with config_path.open(encoding="utf-8") as fh:
        return LLMConfig.model_validate(yaml.safe_load(fh))
