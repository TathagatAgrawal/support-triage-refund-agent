"""Tests for the scripted fake LLM adapter and the structured-output helper."""

from __future__ import annotations

import pytest

from triage.llm import LLMClient, LLMOutputError, LLMResponse, Message
from triage.llm.adapters.scripted import ScriptedLLMClient
from triage.llm.structured import generate_structured
from triage.state import Intent, Priority, RouterResult

MESSAGES = [Message(role="user", content="hello")]


def test_scripted_client_satisfies_protocol():
    """The scripted client is a structural `LLMClient`."""
    assert isinstance(ScriptedLLMClient(), LLMClient)


def test_model_item_is_returned_as_parsed():
    """A scripted model instance is returned already parsed."""
    expected = RouterResult(intent=Intent.ORDER_STATUS, priority=Priority.LOW)
    llm = ScriptedLLMClient([expected])
    assert generate_structured(llm, MESSAGES, RouterResult) == expected


def test_dict_item_is_validated():
    """A scripted dict goes through JSON validation into the schema."""
    llm = ScriptedLLMClient([{"intent": "refund_request", "priority": "high", "order_id": "ORD-1"}])
    result = generate_structured(llm, MESSAGES, RouterResult)
    assert result.intent == Intent.REFUND_REQUEST
    assert result.order_id == "ORD-1"


def test_malformed_text_raises_output_error():
    """Unparseable text surfaces as `LLMOutputError`, not a raw validation error."""
    llm = ScriptedLLMClient(["not json"])
    with pytest.raises(LLMOutputError, match="after 1 attempts"):
        generate_structured(llm, MESSAGES, RouterResult, max_retries=0)


def test_empty_response_raises_output_error():
    """A response with neither text nor parsed object raises `LLMOutputError`."""
    llm = ScriptedLLMClient([LLMResponse()])
    with pytest.raises(LLMOutputError):
        generate_structured(llm, MESSAGES, RouterResult, max_retries=0)


def test_callable_item_and_call_recording():
    """Callable items are evaluated lazily and every call is recorded."""
    llm = ScriptedLLMClient([lambda messages, fmt: {"intent": "other", "priority": "low"}])
    generate_structured(llm, MESSAGES, RouterResult)
    assert llm.remaining == 0
    assert llm.calls[0].response_format is RouterResult
    assert llm.calls[0].messages == MESSAGES


def test_exhausted_script_raises():
    """Calling past the end of the script raises `LLMOutputError`."""
    with pytest.raises(LLMOutputError):
        ScriptedLLMClient().generate(MESSAGES)
