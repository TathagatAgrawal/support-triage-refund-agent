"""Provider-agnostic LLM interface, neutral message/tool types, and LLM-layer errors (spec §6.2).

Agents depend only on these types. Each adapter translates them to and from a provider's wire
format.
"""

from __future__ import annotations

from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field


class ToolCall(BaseModel):
    """A tool invocation requested by the model."""

    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    provider_extra: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Opaque provider fields on the wire tool call (e.g. Gemini's "
            "extra_content.google.thought_signature), echoed back unchanged in the next request"
        ),
    )


class Message(BaseModel):
    """One chat message in a provider-neutral format."""

    role: Literal["system", "user", "assistant", "tool"]
    content: str
    tool_call_id: str | None = Field(
        default=None, description="For role=tool: the call being answered"
    )
    tool_calls: list[ToolCall] = Field(default_factory=list, description="For role=assistant")


class ToolSpec(BaseModel):
    """A tool the model may call, described by a JSON Schema for its arguments."""

    name: str
    description: str
    parameters: dict[str, Any] = Field(default_factory=dict)


class Usage(BaseModel):
    """Token usage reported for one call."""

    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total(self) -> int:
        """Return input plus output tokens."""
        return self.input_tokens + self.output_tokens


class GenerationParams(BaseModel):
    """Sampling parameters for one call."""

    temperature: float = 0.0
    max_tokens: int = 1024
    seed: int | None = None


class Capabilities(BaseModel):
    """What an adapter's model supports; drives the structured-output strategy (spec §6.3)."""

    supports_tools: bool = False
    supports_json_schema: bool = False
    supports_json_mode: bool = False


class LLMResponse(BaseModel):
    """Normalized response from any adapter."""

    text: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    parsed: BaseModel | None = None
    usage: Usage = Field(default_factory=Usage)
    latency_ms: float = 0.0
    finish_reason: str | None = None


@runtime_checkable
class LLMClient(Protocol):
    """Provider-agnostic interface every adapter implements."""

    capabilities: Capabilities

    def generate(
        self,
        messages: list[Message],
        *,
        tools: list[ToolSpec] | None = None,
        response_format: type[BaseModel] | None = None,
        params: GenerationParams | None = None,
    ) -> LLMResponse:
        """Run one model call and return a normalized response."""
        ...


# --------------------------------------------------------------------------- errors


class LLMError(RuntimeError):
    """Base class for all LLM-layer errors."""


class LLMOutputError(LLMError):
    """Raised when a model response cannot be turned into the requested structured output."""


class ProviderError(LLMError):
    """Raised when a provider returns an error response or cannot be reached."""

    def __init__(self, message: str, *, status: int | None = None, retryable: bool = False) -> None:
        """Store the HTTP status (if any) and whether retrying may succeed."""
        super().__init__(message)
        self.status = status
        self.retryable = retryable


class RateLimitedError(ProviderError):
    """Raised on HTTP 429; `retry_after` is the provider's suggested wait in seconds, if given."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        """Store the suggested wait."""
        super().__init__(message, status=429, retryable=True)
        self.retry_after = retry_after


class QuotaExhaustedError(LLMError):
    """Raised by the local rate limiter when a daily quota (rpd/tpd) would be exceeded."""
