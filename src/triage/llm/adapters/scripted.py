"""Deterministic fake `LLMClient` for tests and CI: replays scripted responses, never touches a network."""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from triage.llm.base import (
    Capabilities,
    GenerationParams,
    LLMOutputError,
    LLMResponse,
    Message,
    ToolSpec,
)

ScriptItem = BaseModel | dict[str, Any] | str | LLMResponse | Callable[..., Any]


@dataclass
class RecordedCall:
    """One call received by the scripted client, kept for assertions in tests."""

    messages: list[Message]
    tools: list[ToolSpec] | None
    response_format: type[BaseModel] | None


@dataclass
class ScriptedLLMClient:
    """Replays a queue of scripted responses in order, one per `generate` call.

    Each script item may be:
    - a Pydantic model instance → returned as `parsed` (and as JSON `text`)
    - a dict → returned as JSON `text`, so it goes through normal validation
    - a str → returned verbatim as `text` (useful to simulate malformed output)
    - an `LLMResponse` → returned as-is (e.g. to script tool calls)
    - a callable `(messages, response_format) -> any of the above` → evaluated lazily
    """

    script: Iterable[ScriptItem] = ()
    capabilities: Capabilities = field(
        default_factory=lambda: Capabilities(
            supports_tools=True, supports_json_schema=True, supports_json_mode=True
        )
    )
    calls: list[RecordedCall] = field(default_factory=list)

    def __post_init__(self) -> None:
        """Turn the provided script into a consumable queue."""
        self._queue: deque[ScriptItem] = deque(self.script)

    @property
    def remaining(self) -> int:
        """Return how many scripted responses have not been consumed yet."""
        return len(self._queue)

    def generate(
        self,
        messages: list[Message],
        *,
        tools: list[ToolSpec] | None = None,
        response_format: type[BaseModel] | None = None,
        params: GenerationParams | None = None,
    ) -> LLMResponse:
        """Record the call and return the next scripted response."""
        self.calls.append(RecordedCall(list(messages), tools, response_format))
        if not self._queue:
            raise LLMOutputError("ScriptedLLMClient: script exhausted")
        item = self._queue.popleft()
        if callable(item) and not isinstance(item, BaseModel):
            item = item(messages, response_format)
        return self._to_response(item)

    @staticmethod
    def _to_response(item: ScriptItem) -> LLMResponse:
        """Convert one script item into an `LLMResponse`."""
        if isinstance(item, LLMResponse):
            return item
        if isinstance(item, BaseModel):
            return LLMResponse(text=item.model_dump_json(), parsed=item)
        if isinstance(item, dict):
            return LLMResponse(text=json.dumps(item))
        if isinstance(item, str):
            return LLMResponse(text=item)
        raise TypeError(f"Unsupported script item: {type(item).__name__}")
