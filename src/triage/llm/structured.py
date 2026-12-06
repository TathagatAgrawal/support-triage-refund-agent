"""Structured-output helper: turn an LLM response into a validated Pydantic object.

M1 version: a single call plus validation. M2 adds strategy selection by adapter capability and
retry-with-error-feedback (spec §6.3).
"""

from __future__ import annotations

from pydantic import BaseModel, ValidationError

from triage.llm.base import GenerationParams, LLMClient, LLMOutputError, Message


def generate_structured[T: BaseModel](
    llm: LLMClient,
    messages: list[Message],
    schema: type[T],
    *,
    params: GenerationParams | None = None,
) -> T:
    """Call `llm` requesting `schema` and return a validated instance, or raise `LLMOutputError`."""
    response = llm.generate(messages, response_format=schema, params=params)
    try:
        if isinstance(response.parsed, schema):
            return response.parsed
        if response.parsed is not None:
            return schema.model_validate(response.parsed.model_dump())
        if response.text:
            return schema.model_validate_json(response.text)
    except ValidationError as exc:
        raise LLMOutputError(f"{schema.__name__} validation failed: {exc}") from exc
    raise LLMOutputError(f"Empty response; expected {schema.__name__}")
