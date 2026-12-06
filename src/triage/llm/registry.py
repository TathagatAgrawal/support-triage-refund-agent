"""Build rate-limited LLM clients for each agent role from `config/llm.yaml` (spec §6.5).

Loads `.env` (without overriding variables already set), picks the active profile, creates one
adapter per role, and wraps it in a `RateLimitedClient`. Roles on the same provider/model share
one `RateLimiter`, so they draw from the same quota.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx
from dotenv import load_dotenv

from triage.llm.adapters.openai_compatible import OpenAICompatibleClient
from triage.llm.base import LLMClient
from triage.llm.config import LLMConfig, RoleConfig, load_llm_config
from triage.llm.ratelimit import QuotaStore, RateLimitedClient, RateLimiter


@dataclass
class RoleClients:
    """The clients and settings for every agent role in one profile."""

    profile: str
    router: LLMClient
    policy: LLMClient
    router_role: RoleConfig
    policy_role: RoleConfig
    max_output_retries: int

    @property
    def router_model(self) -> str:
        """Return the router's model label, e.g. "gemini/gemini-flash-lite-latest"."""
        return f"{self.router_role.provider}/{self.router_role.model}"

    @property
    def policy_model(self) -> str:
        """Return the policy agent's model label."""
        return f"{self.policy_role.provider}/{self.policy_role.model}"


@dataclass
class ClientFactory:
    """Creates rate-limited clients from a config, sharing limiters per provider/model."""

    config: LLMConfig
    store: QuotaStore
    transport: httpx.BaseTransport | None = None
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    _limiters: dict[tuple[str, str], RateLimiter] = field(default_factory=dict)

    def limiter(self, role: RoleConfig) -> RateLimiter:
        """Return the shared limiter for a role's provider/model, creating it on first use."""
        key = (role.provider, role.model)
        if key not in self._limiters:
            provider = self.config.providers[role.provider]
            self._limiters[key] = RateLimiter(
                provider=role.provider,
                model=role.model,
                limits=self.config.limits_for(role),
                store=self.store,
                timezone=provider.quota_reset_timezone,
                safety_margin=self.config.rate_limiting.safety_margin,
                clock=self.clock,
                sleep=self.sleep,
            )
        return self._limiters[key]

    def client(self, role: RoleConfig) -> RateLimitedClient:
        """Build the adapter for a role and wrap it with rate limiting and retries."""
        provider = self.config.providers[role.provider]
        model = self.config.model_for(role)
        adapter = OpenAICompatibleClient(
            base_url=provider.resolved_base_url(),
            model=role.model,
            api_key=provider.api_key(),
            capabilities=model.capabilities,
            extra_body=model.extra_body,
            timeout_s=provider.timeout_s,
            transport=self.transport,
        )
        settings = self.config.rate_limiting
        return RateLimitedClient(
            adapter,
            self.limiter(role),
            max_retries=settings.max_retries,
            backoff_base_s=settings.backoff_base_s,
            max_backoff_s=settings.max_backoff_s,
            sleep=self.sleep,
        )


def load_env() -> None:
    """Load `.env` from the current directory (or a parent) without overriding set variables."""
    load_dotenv(override=False)


def build_role_clients(
    profile: str | None = None,
    *,
    config: LLMConfig | None = None,
    store: QuotaStore | None = None,
    transport: httpx.BaseTransport | None = None,
) -> RoleClients:
    """Return rate-limited clients for every role in `profile` (or TRIAGE_LLM_PROFILE / default)."""
    load_env()
    config = config or load_llm_config()
    store = store or QuotaStore(config.rate_limiting.state_path)
    factory = ClientFactory(config=config, store=store, transport=transport)
    selected = config.profile(profile)
    return RoleClients(
        profile=profile or config.resolve_profile_name(),
        router=factory.client(selected.router),
        policy=factory.client(selected.policy),
        router_role=selected.router,
        policy_role=selected.policy,
        max_output_retries=config.structured_output.max_retries,
    )
