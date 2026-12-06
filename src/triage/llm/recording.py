"""Per-call LLM tracing for the audit log (spec §6.6).

`RecordingClient` wraps any `LLMClient` and keeps an `LLMCallRecord` for every `generate` call:
which role and model, a hash of the prompt, token usage, latency, finish reason, requested tool
calls, and the error if the call failed. Graph nodes drain the records after each agent run.
"""

from __future__ import annotations

import hashlib
import json

from pydantic import BaseModel, Field

from triage.llm.base import (
    GenerationParams,
    LLMClient,
    LLMError,
    LLMResponse,
    Message,
    ToolSpec,
)


class LLMCallRecord(BaseModel):
    """One model call, as stored in `TicketState.llm_trace` and the audit log."""

    role: str
    model: str
    prompt_hash: str = Field(description="First 16 hex chars of sha256 over the request")
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0
    finish_reason: str | None = None
    structured: bool = Field(description="True if structured output was requested")
    tool_calls: list[str] = Field(default_factory=list, description="Names of requested tools")
    error: str | None = None


def prompt_hash(
    messages: list[Message],
    tools: list[ToolSpec] | None,
    response_format: type[BaseModel] | None,
) -> str:
    """Return a short, stable hash identifying a request (for dedup and record/replay)."""
    payload = {
        "messages": [m.model_dump(mode="json") for m in messages],
        "tools": [t.model_dump(mode="json") for t in tools or []],
        "response_format": response_format.__name__ if response_format else None,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return digest[:16]


class RecordingClient:
    """`LLMClient` wrapper that records every call; drain the records with `drain()`."""

    def __init__(self, inner: LLMClient, *, role: str, model: str) -> None:
        """Wrap `inner`, labelling its records with `role` and `model`."""
        self.inner = inner
        self.role = role
        self.model = model
        self.capabilities = inner.capabilities
        self._records: list[LLMCallRecord] = []

    def generate(
        self,
        messages: list[Message],
        *,
        tools: list[ToolSpec] | None = None,
        response_format: type[BaseModel] | None = None,
        params: GenerationParams | None = None,
    ) -> LLMResponse:
        """Call the inner client and record the outcome, re-raising any LLM error."""
        base = {
            "role": self.role,
            "model": self.model,
            "prompt_hash": prompt_hash(messages, tools, response_format),
            "structured": response_format is not None,
        }
        try:
            response = self.inner.generate(
                messages, tools=tools, response_format=response_format, params=params
            )
        except LLMError as exc:
            self._records.append(LLMCallRecord(**base, error=f"{type(exc).__name__}: {exc}"))
            raise
        self._records.append(
            LLMCallRecord(
                **base,
                input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens,
                latency_ms=round(response.latency_ms, 1),
                finish_reason=response.finish_reason,
                tool_calls=[call.name for call in response.tool_calls],
            )
        )
        return response

    def drain(self) -> list[LLMCallRecord]:
        """Return and clear the records collected so far."""
        records, self._records = self._records, []
        return records
