"""Provider-agnostic LLM interface and neutral message/tool types (spec §6.2).

Agents depend only on these types. Each adapter translates them to and from a provider's wire format.
This is the minimal M1 version; M2 adds structured-output strategies and real adapters.
"""

from __future__ import annotations

from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field


class Message(BaseModel):
    """One chat message in a provider-neutral format."""

    role: Literal["system", "user", "assistant", "tool"]
    content: str
    tool_call_id: str | None = None


class ToolSpec(BaseModel):
    """A tool the model may call, described by a JSON Schema for its arguments."""

    name: str
    description: str
    parameters: dict[str, Any] = Field(default_factory=dict)


class ToolCall(BaseModel):
    """A tool invocation requested by the model."""

    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class Usage(BaseModel):
    """Token usage reported for one call."""

    input_tokens: int = 0
    output_tokens: int = 0


class GenerationParams(BaseModel):
    """Sampling parameters for one call."""

    temperature: float = 0.0
    max_tokens: int = 1024
    seed: int | None = None


class Capabilities(BaseModel):
    """What an adapter's backing model supports; drives the structured-output strategy."""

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


class LLMOutputError(RuntimeError):
    """Raised when a model response cannot be turned into the requested structured output."""
