"""Structured-output engine: get a validated Pydantic object out of any model (spec §6.3).

Strategy by adapter capability (the adapter sets the wire-level `response_format` accordingly):

| Capability          | What this engine does                                        |
| ------------------- | ------------------------------------------------------------ |
| JSON schema         | Nothing extra; the provider constrains output to the schema  |
| JSON mode only      | Adds the JSON Schema to the system prompt                    |
| Neither             | Adds the JSON Schema to the system prompt; extracts JSON     |

Every response is validated with Pydantic. On failure the invalid output and the validation error
are
fed back to the model and it retries, up to `max_retries` times; then `LLMOutputError` is raised.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from pydantic import BaseModel, ValidationError

from triage.llm.base import GenerationParams, LLMClient, LLMOutputError, LLMResponse, Message, Usage

DEFAULT_MAX_RETRIES = 2
_ERROR_FEEDBACK_CHARS = 1500
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


@dataclass
class StructuredResult[T: BaseModel]:
    """A validated value plus what it cost to get it (for the audit log)."""

    value: T
    attempts: int
    usage: Usage = field(default_factory=Usage)
    latency_ms: float = 0.0


def extract_json(text: str) -> str:
    """Return the JSON object in `text`, tolerating code fences and surrounding prose."""
    text = text.strip()
    fenced = _FENCE.search(text)
    if fenced:
        text = fenced.group(1).strip()
    if text.startswith("{"):
        return text
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        return text[start : end + 1]
    return text


def schema_instructions(schema: type[BaseModel]) -> str:
    """Return prompt text telling the model to answer with JSON matching `schema`."""
    return (
        "Respond with a single JSON object only (no prose, no code fences) that conforms to this "
        f"JSON Schema:\n{json.dumps(schema.model_json_schema(), separators=(',', ':'))}"
    )


def _with_schema_in_prompt(messages: list[Message], schema: type[BaseModel]) -> list[Message]:
    """Append schema instructions to the first system message, or prepend one if there is none."""
    instructions = schema_instructions(schema)
    if messages and messages[0].role == "system":
        first = messages[0].model_copy(
            update={"content": f"{messages[0].content}\n\n{instructions}"}
        )
        return [first, *messages[1:]]
    return [Message(role="system", content=instructions), *messages]


def _parse[T: BaseModel](response: LLMResponse, schema: type[T]) -> T:
    """Validate a response into `schema`, raising `LLMOutputError` with a readable reason."""
    try:
        if isinstance(response.parsed, schema):
            return response.parsed
        if response.parsed is not None:
            return schema.model_validate(response.parsed.model_dump())
        if response.text:
            return schema.model_validate_json(extract_json(response.text))
    except ValidationError as exc:
        raise LLMOutputError(f"{schema.__name__} validation failed: {exc}") from exc
    reason = f" (finish_reason={response.finish_reason})" if response.finish_reason else ""
    raise LLMOutputError(f"Empty response; expected {schema.__name__}{reason}")


def generate_structured_result[T: BaseModel](
    llm: LLMClient,
    messages: list[Message],
    schema: type[T],
    *,
    params: GenerationParams | None = None,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> StructuredResult[T]:
    """Call `llm` until it returns valid `schema` output (or runs out of retries), with costs."""
    conversation = list(messages)
    if not llm.capabilities.supports_json_schema:
        conversation = _with_schema_in_prompt(conversation, schema)

    usage = Usage()
    latency_ms = 0.0
    last_error: LLMOutputError | None = None
    for attempt in range(1, max_retries + 2):
        response = llm.generate(conversation, response_format=schema, params=params)
        usage = Usage(
            input_tokens=usage.input_tokens + response.usage.input_tokens,
            output_tokens=usage.output_tokens + response.usage.output_tokens,
        )
        latency_ms += response.latency_ms
        try:
            value = _parse(response, schema)
        except LLMOutputError as exc:
            last_error = exc
            conversation += [
                Message(role="assistant", content=response.text or ""),
                Message(
                    role="user",
                    content=(
                        f"That response was invalid: {str(exc)[:_ERROR_FEEDBACK_CHARS]}\n"
                        "Respond again with only a JSON object that matches the required schema."
                    ),
                ),
            ]
            continue
        return StructuredResult(value=value, attempts=attempt, usage=usage, latency_ms=latency_ms)

    raise LLMOutputError(
        f"No valid {schema.__name__} after {max_retries + 1} attempts: {last_error}"
    )


def generate_structured[T: BaseModel](
    llm: LLMClient,
    messages: list[Message],
    schema: type[T],
    *,
    params: GenerationParams | None = None,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> T:
    """Call `llm` until it returns valid `schema` output; raise `LLMOutputError` on failure."""
    return generate_structured_result(
        llm, messages, schema, params=params, max_retries=max_retries
    ).value
