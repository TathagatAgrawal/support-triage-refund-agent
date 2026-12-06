"""Tests for the structured-output engine: strategies, JSON extraction, and retry with feedback."""

from __future__ import annotations

import pytest

from triage.llm import Capabilities, LLMOutputError, LLMResponse, Message, Usage
from triage.llm.adapters.scripted import ScriptedLLMClient
from triage.llm.structured import extract_json, generate_structured, generate_structured_result
from triage.state import Intent, RouterResult

MSGS = [
    Message(role="system", content="You route tickets."),
    Message(role="user", content="ticket"),
]
VALID = '{"intent": "order_status", "priority": "low"}'


def _client(script, **caps) -> ScriptedLLMClient:
    """Return a scripted client with the given capabilities."""
    return ScriptedLLMClient(script, capabilities=Capabilities(**caps))


@pytest.mark.parametrize(
    "text",
    [
        VALID,
        f"```json\n{VALID}\n```",
        f"Sure! Here you go:\n{VALID}\nAnything else?",
        f"```\n{VALID}\n```",
    ],
)
def test_extract_json_tolerates_fences_and_prose(text):
    """JSON is recovered from fenced or chatty responses."""
    assert RouterResult.model_validate_json(extract_json(text)).intent == Intent.ORDER_STATUS


def test_schema_added_to_prompt_without_json_schema_support():
    """Models without JSON-schema support get the schema in the system prompt."""
    llm = _client([VALID], supports_json_mode=True)
    generate_structured(llm, MSGS, RouterResult)
    system = llm.calls[0].messages[0]
    assert system.role == "system"
    assert system.content.startswith("You route tickets.")
    assert '"intent"' in system.content and "JSON Schema" in system.content


def test_schema_not_added_with_json_schema_support():
    """With native JSON-schema support the prompt is left unchanged."""
    llm = _client([VALID], supports_json_schema=True)
    generate_structured(llm, MSGS, RouterResult)
    assert llm.calls[0].messages == MSGS


def test_schema_system_message_prepended_when_missing():
    """If there is no system message, one carrying the schema is prepended."""
    llm = _client([VALID])
    generate_structured(llm, [Message(role="user", content="ticket")], RouterResult)
    assert llm.calls[0].messages[0].role == "system"


def test_retry_feeds_back_error_and_succeeds():
    """An invalid answer is sent back with the validation error, and the retry succeeds."""
    llm = _client(['{"intent": "maybe"}', VALID])
    result = generate_structured_result(llm, MSGS, RouterResult, max_retries=2)
    assert result.value.intent == Intent.ORDER_STATUS
    assert result.attempts == 2
    retry_messages = llm.calls[1].messages
    assert retry_messages[-2] == Message(role="assistant", content='{"intent": "maybe"}')
    assert retry_messages[-1].role == "user" and "invalid" in retry_messages[-1].content


def test_gives_up_after_max_retries():
    """After max_retries + 1 invalid answers, `LLMOutputError` is raised."""
    llm = _client(["nope", "still nope", "never"])
    with pytest.raises(LLMOutputError, match="after 3 attempts"):
        generate_structured(llm, MSGS, RouterResult, max_retries=2)
    assert llm.remaining == 0


def test_empty_response_reports_finish_reason():
    """An empty answer (e.g. output budget spent on reasoning) names the finish reason."""
    llm = _client([LLMResponse(text=None, finish_reason="length")])
    with pytest.raises(LLMOutputError, match="finish_reason=length"):
        generate_structured(llm, MSGS, RouterResult, max_retries=0)


def test_result_accumulates_usage_across_attempts():
    """Token usage and latency are summed over all attempts."""
    llm = _client(
        [
            LLMResponse(text="bad", usage=Usage(input_tokens=10, output_tokens=1), latency_ms=5),
            LLMResponse(text=VALID, usage=Usage(input_tokens=20, output_tokens=2), latency_ms=7),
        ]
    )
    result = generate_structured_result(llm, MSGS, RouterResult)
    assert (result.usage.input_tokens, result.usage.output_tokens, result.latency_ms) == (30, 3, 12)
