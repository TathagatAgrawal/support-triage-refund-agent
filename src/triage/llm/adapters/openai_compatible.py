"""Adapter for any OpenAI-compatible Chat Completions endpoint (Gemini, Groq, OpenRouter, Ollama).

Translates the project's neutral message/tool types to the `/chat/completions` wire format and back.
It performs exactly one HTTP request per `generate` call; retries and rate limiting are handled by
`triage.llm.ratelimit.RateLimitedClient`, so every attempt is counted against the quota.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx
from pydantic import BaseModel

from triage.llm.base import (
    Capabilities,
    GenerationParams,
    LLMOutputError,
    LLMResponse,
    Message,
    ProviderError,
    RateLimitedError,
    ToolCall,
    ToolSpec,
    Usage,
)

_RETRY_DELAY_IN_BODY = re.compile(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"')
_ERROR_SNIPPET_CHARS = 500


def inline_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Return `schema` with local `$ref`s to `$defs` inlined; some providers reject `$ref`."""
    defs = schema.get("$defs", {})

    def resolve(node: Any) -> Any:
        """Recursively replace `$ref` nodes with their definitions."""
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                target = resolve(defs[ref.removeprefix("#/$defs/")])
                extras = {k: resolve(v) for k, v in node.items() if k != "$ref"}
                return {**target, **extras}
            return {k: resolve(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [resolve(item) for item in node]
        return node

    return resolve(schema)


def _message_to_wire(message: Message) -> dict[str, Any]:
    """Translate one neutral message to the OpenAI wire format."""
    if message.role == "tool":
        return {"role": "tool", "tool_call_id": message.tool_call_id, "content": message.content}
    wire: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.role == "assistant" and message.tool_calls:
        wire["content"] = message.content or None
        wire["tool_calls"] = [
            {
                **call.provider_extra,
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
            }
            for call in message.tool_calls
        ]
    return wire


def _tool_to_wire(tool: ToolSpec) -> dict[str, Any]:
    """Translate one neutral tool spec to the OpenAI wire format."""
    parameters = tool.parameters or {"type": "object", "properties": {}}
    return {
        "type": "function",
        "function": {"name": tool.name, "description": tool.description, "parameters": parameters},
    }


def _parse_tool_call(raw: dict[str, Any]) -> ToolCall:
    """Translate a wire tool call to a neutral `ToolCall`; fail loudly on unparseable arguments."""
    function = raw.get("function", {})
    arguments = function.get("arguments") or "{}"
    try:
        parsed = json.loads(arguments) if isinstance(arguments, str) else arguments
    except json.JSONDecodeError as exc:
        raise LLMOutputError(
            f"Tool call {function.get('name')!r} has invalid JSON arguments"
        ) from exc
    extra = {k: v for k, v in raw.items() if k not in ("id", "type", "function", "index")}
    return ToolCall(
        id=raw.get("id", ""),
        name=function.get("name", ""),
        arguments=parsed or {},
        provider_extra=extra,
    )


def _retry_after(response: httpx.Response) -> float | None:
    """Return a 429's suggested wait: `Retry-After` header, else Gemini's body `retryDelay`."""
    header = response.headers.get("retry-after")
    if header:
        try:
            return float(header)
        except ValueError:
            pass
    match = _RETRY_DELAY_IN_BODY.search(response.text)
    return float(match.group(1)) if match else None


class OpenAICompatibleClient:
    """`LLMClient` for one model on an OpenAI-compatible endpoint."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None = None,
        capabilities: Capabilities | None = None,
        extra_body: dict[str, Any] | None = None,
        timeout_s: float = 60.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Create an HTTP client for `model` at `base_url`; `transport` is injectable for tests."""
        self.model = model
        self.capabilities = capabilities or Capabilities()
        self.extra_body = dict(extra_body or {})
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = httpx.Client(
            base_url=base_url.rstrip("/") + "/",
            headers=headers,
            timeout=timeout_s,
            transport=transport,
        )

    def close(self) -> None:
        """Close the underlying HTTP connection pool."""
        self._http.close()

    def build_request_body(
        self,
        messages: list[Message],
        *,
        tools: list[ToolSpec] | None = None,
        response_format: type[BaseModel] | None = None,
        params: GenerationParams | None = None,
    ) -> dict[str, Any]:
        """Build the JSON body for `/chat/completions` (public so it can be unit-tested)."""
        params = params or GenerationParams()
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [_message_to_wire(m) for m in messages],
            "temperature": params.temperature,
            "max_tokens": params.max_tokens,
        }
        if params.seed is not None:
            body["seed"] = params.seed
        if tools:
            body["tools"] = [_tool_to_wire(t) for t in tools]
            body["tool_choice"] = "auto"
        if response_format is not None:
            if self.capabilities.supports_json_schema:
                body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": response_format.__name__,
                        "schema": inline_json_schema(response_format.model_json_schema()),
                    },
                }
            elif self.capabilities.supports_json_mode:
                body["response_format"] = {"type": "json_object"}
        body.update(self.extra_body)
        return body

    def generate(
        self,
        messages: list[Message],
        *,
        tools: list[ToolSpec] | None = None,
        response_format: type[BaseModel] | None = None,
        params: GenerationParams | None = None,
    ) -> LLMResponse:
        """Send one Chat Completions request and return the normalized response."""
        body = self.build_request_body(
            messages, tools=tools, response_format=response_format, params=params
        )
        started = time.perf_counter()
        try:
            response = self._http.post("chat/completions", json=body)
        except httpx.TimeoutException as exc:
            raise ProviderError(f"{self.model}: request timed out", retryable=True) from exc
        except httpx.TransportError as exc:
            raise ProviderError(f"{self.model}: connection failed: {exc}", retryable=True) from exc
        latency_ms = (time.perf_counter() - started) * 1000
        self._raise_for_status(response)
        return self._parse_response(response.json(), latency_ms)

    def _raise_for_status(self, response: httpx.Response) -> None:
        """Map HTTP error statuses to LLM-layer errors."""
        if response.is_success:
            return
        snippet = response.text[:_ERROR_SNIPPET_CHARS]
        if response.status_code == 429:
            raise RateLimitedError(
                f"{self.model}: rate limited by provider: {snippet}",
                retry_after=_retry_after(response),
            )
        retryable = response.status_code >= 500
        raise ProviderError(
            f"{self.model}: HTTP {response.status_code}: {snippet}",
            status=response.status_code,
            retryable=retryable,
        )

    def _parse_response(self, data: dict[str, Any], latency_ms: float) -> LLMResponse:
        """Translate a Chat Completions response body to an `LLMResponse`."""
        choices = data.get("choices") or []
        if not choices:
            raise ProviderError(
                f"{self.model}: response has no choices: {str(data)[:_ERROR_SNIPPET_CHARS]}"
            )
        choice = choices[0]
        message = choice.get("message") or {}
        usage = data.get("usage") or {}
        return LLMResponse(
            text=message.get("content"),
            tool_calls=[_parse_tool_call(tc) for tc in message.get("tool_calls") or []],
            usage=Usage(
                input_tokens=usage.get("prompt_tokens") or 0,
                output_tokens=usage.get("completion_tokens") or 0,
            ),
            latency_ms=latency_ms,
            finish_reason=choice.get("finish_reason"),
        )
