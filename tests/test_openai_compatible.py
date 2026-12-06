"""Tests for the OpenAI-compatible adapter using a mocked HTTP transport (no network)."""

from __future__ import annotations

import json

import httpx
import pytest

from triage.llm import (
    Capabilities,
    GenerationParams,
    Message,
    ProviderError,
    RateLimitedError,
    ToolCall,
    ToolSpec,
)
from triage.llm.adapters.openai_compatible import OpenAICompatibleClient, inline_json_schema
from triage.state import PolicyProposal, RouterResult

ALL_CAPS = Capabilities(supports_tools=True, supports_json_schema=True, supports_json_mode=True)


def _ok(content=None, tool_calls=None, usage=None, finish_reason="stop"):
    """Return a successful Chat Completions response body."""
    message = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    return {
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": usage or {"prompt_tokens": 11, "completion_tokens": 7},
    }


def _client(handler, capabilities=ALL_CAPS, **kwargs):
    """Build a client whose HTTP calls go to `handler`."""
    return OpenAICompatibleClient(
        base_url="https://example.test/v1",
        model="m-1",
        api_key="secret",
        capabilities=capabilities,
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


@pytest.fixture
def captured():
    """Collect requests seen by the mock transport."""
    return []


def _recording_handler(captured, body):
    """Return a handler that records each request and replies with `body`."""

    def handler(request: httpx.Request) -> httpx.Response:
        """Record the request and return the canned response."""
        captured.append(request)
        return httpx.Response(200, json=body)

    return handler


def test_request_shape_auth_and_response_parsing(captured):
    """Posts to /chat/completions with auth and params; parses text, usage, and finish reason."""
    client = _client(_recording_handler(captured, _ok(content="hi")))
    response = client.generate(
        [Message(role="system", content="s"), Message(role="user", content="u")],
        params=GenerationParams(temperature=0.2, max_tokens=50, seed=7),
    )
    request = captured[0]
    body = json.loads(request.content)
    assert request.url == "https://example.test/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer secret"
    assert body["model"] == "m-1"
    assert body["messages"] == [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
    ]
    assert (body["temperature"], body["max_tokens"], body["seed"]) == (0.2, 50, 7)
    assert response.text == "hi"
    assert response.usage.total == 18
    assert response.finish_reason == "stop"


def test_json_schema_response_format_is_inlined(captured):
    """With JSON-schema support, the schema is sent with `$ref`s inlined."""
    client = _client(_recording_handler(captured, _ok(content="{}")))
    client.generate([Message(role="user", content="u")], response_format=PolicyProposal)
    fmt = json.loads(captured[0].content)["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["name"] == "PolicyProposal"
    assert "$ref" not in json.dumps(fmt) and "$defs" not in json.dumps(fmt)


def test_json_mode_fallback(captured):
    """With only JSON mode, `response_format` is `json_object`."""
    caps = Capabilities(supports_json_mode=True)
    client = _client(_recording_handler(captured, _ok(content="{}")), capabilities=caps)
    client.generate([Message(role="user", content="u")], response_format=RouterResult)
    assert json.loads(captured[0].content)["response_format"] == {"type": "json_object"}


def test_no_structured_capability_sends_no_response_format(captured):
    """Without any structured capability, no `response_format` is sent."""
    client = _client(_recording_handler(captured, _ok(content="{}")), capabilities=Capabilities())
    client.generate([Message(role="user", content="u")], response_format=RouterResult)
    assert "response_format" not in json.loads(captured[0].content)


def test_extra_body_is_merged(captured):
    """Provider-specific fields from config are merged into the request."""
    client = _client(
        _recording_handler(captured, _ok(content="x")), extra_body={"reasoning_effort": "low"}
    )
    client.generate([Message(role="user", content="u")])
    assert json.loads(captured[0].content)["reasoning_effort"] == "low"


def test_tools_and_tool_call_round_trip(captured):
    """Tools are sent in OpenAI format; tool calls are parsed; tool messages translate back."""
    raw_call = {
        "id": "c1",
        "type": "function",
        "function": {"name": "get_order", "arguments": '{"order_id": "ORD-1"}'},
    }
    client = _client(
        _recording_handler(captured, _ok(tool_calls=[raw_call], finish_reason="tool_calls"))
    )
    tool = ToolSpec(name="get_order", description="Look up an order", parameters={"type": "object"})
    response = client.generate([Message(role="user", content="u")], tools=[tool])

    body = json.loads(captured[0].content)
    assert body["tools"][0]["function"]["name"] == "get_order"
    assert body["tool_choice"] == "auto"
    assert response.tool_calls == [
        ToolCall(id="c1", name="get_order", arguments={"order_id": "ORD-1"})
    ]

    client.generate(
        [
            Message(role="assistant", content="", tool_calls=response.tool_calls),
            Message(role="tool", content='{"status": "shipped"}', tool_call_id="c1"),
        ]
    )
    sent = json.loads(captured[1].content)["messages"]
    assert sent[0]["tool_calls"][0]["function"]["arguments"] == '{"order_id": "ORD-1"}'
    assert sent[0]["content"] is None
    assert sent[1] == {"role": "tool", "tool_call_id": "c1", "content": '{"status": "shipped"}'}


def test_provider_extra_fields_round_trip(captured):
    """Opaque per-call fields (Gemini thought signatures) are kept and echoed back unchanged."""
    signature = {"google": {"thought_signature": "sig-abc"}}
    raw_call = {
        "id": "c1",
        "type": "function",
        "index": 0,
        "function": {"name": "get_order", "arguments": "{}"},
        "extra_content": signature,
    }
    client = _client(_recording_handler(captured, _ok(tool_calls=[raw_call])))
    response = client.generate([Message(role="user", content="u")])
    assert response.tool_calls[0].provider_extra == {"extra_content": signature}

    client.generate([Message(role="assistant", content="", tool_calls=response.tool_calls)])
    sent_call = json.loads(captured[1].content)["messages"][0]["tool_calls"][0]
    assert sent_call["extra_content"] == signature
    assert "index" not in sent_call


def test_429_with_retry_after_header():
    """HTTP 429 raises `RateLimitedError` carrying the Retry-After header value."""
    client = _client(lambda r: httpx.Response(429, headers={"Retry-After": "12"}, text="slow down"))
    with pytest.raises(RateLimitedError) as info:
        client.generate([Message(role="user", content="u")])
    assert info.value.retry_after == 12.0
    assert info.value.retryable is True


def test_429_with_gemini_retry_delay_in_body():
    """Gemini puts the suggested wait in the error body as `retryDelay`."""
    body = {"error": {"code": 429, "details": [{"@type": "RetryInfo", "retryDelay": "37s"}]}}
    client = _client(lambda r: httpx.Response(429, json=body))
    with pytest.raises(RateLimitedError) as info:
        client.generate([Message(role="user", content="u")])
    assert info.value.retry_after == 37.0


def test_5xx_is_retryable_and_4xx_is_not():
    """Server errors are retryable; client errors are not and include the status."""
    with pytest.raises(ProviderError) as server:
        _client(lambda r: httpx.Response(503, text="busy")).generate(
            [Message(role="user", content="u")]
        )
    with pytest.raises(ProviderError) as bad:
        _client(lambda r: httpx.Response(400, text="bad schema")).generate(
            [Message(role="user", content="u")]
        )
    assert server.value.retryable is True
    assert (bad.value.retryable, bad.value.status) == (False, 400)
    assert "bad schema" in str(bad.value)


def test_timeout_is_retryable():
    """Network timeouts surface as retryable provider errors."""

    def handler(request):
        """Simulate a timeout."""
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(ProviderError) as info:
        _client(handler).generate([Message(role="user", content="u")])
    assert info.value.retryable is True


def test_inline_json_schema_resolves_nested_refs():
    """Nested `$ref`s are replaced by their definitions and `$defs` is dropped."""
    schema = {
        "type": "object",
        "properties": {"a": {"$ref": "#/$defs/A"}},
        "$defs": {
            "A": {"type": "object", "properties": {"b": {"$ref": "#/$defs/B"}}},
            "B": {"type": "string"},
        },
    }
    assert inline_json_schema(schema) == {
        "type": "object",
        "properties": {"a": {"type": "object", "properties": {"b": {"type": "string"}}}},
    }
