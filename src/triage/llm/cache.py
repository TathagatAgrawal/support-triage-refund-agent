"""Record/replay cache for LLM responses (spec §6.6): saves eval quota, enables offline replay.

`CachingClient` wraps an `LLMClient`. The key is a hash of the model label, the request (messages,
tools, response format), and the generation params, so any prompt change is a cache miss.

Modes:
- `auto`: return a cached response if present, otherwise call the model and store the response.
- `record`: always call the model and overwrite the stored response.
- `replay`: only return cached responses; a miss raises `CacheMissError` (no network, no quota).
- `off`: no caching.

Cache hits never reach the rate limiter, so a re-run (or a run resumed the next day after a daily
quota ran out) only spends quota on requests that were not answered before.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from triage.llm.base import GenerationParams, LLMClient, LLMError, LLMResponse, Message, ToolSpec
from triage.llm.recording import prompt_hash

CacheMode = Literal["auto", "record", "replay", "off"]
DEFAULT_CACHE_PATH = Path(".cache/llm_responses.sqlite3")


class CacheMissError(LLMError):
    """Raised in `replay` mode when a request has no cached response."""


class ResponseCache:
    """SQLite store of LLM responses keyed by request hash."""

    def __init__(self, path: str | Path = DEFAULT_CACHE_PATH) -> None:
        """Open (and create if needed) the cache at `path`."""
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS responses (
                key TEXT PRIMARY KEY, model TEXT NOT NULL, response TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        self._conn.commit()

    def get(self, key: str) -> LLMResponse | None:
        """Return the cached response for `key`, or None."""
        row = self._conn.execute("SELECT response FROM responses WHERE key = ?", (key,)).fetchone()
        return LLMResponse.model_validate_json(row[0]) if row else None

    def put(self, key: str, model: str, response: LLMResponse) -> None:
        """Store (or replace) the response for `key`; the parsed object is not stored."""
        stored = response.model_copy(update={"parsed": None}).model_dump_json()
        self._conn.execute(
            "INSERT OR REPLACE INTO responses (key, model, response, created_at) "
            "VALUES (?, ?, ?, ?)",
            (key, model, stored, datetime.now(UTC).isoformat()),
        )
        self._conn.commit()

    def __len__(self) -> int:
        """Return the number of cached responses."""
        return self._conn.execute("SELECT COUNT(*) FROM responses").fetchone()[0]


def cache_key(
    model: str,
    messages: list[Message],
    tools: list[ToolSpec] | None,
    response_format: type[BaseModel] | None,
    params: GenerationParams | None,
) -> str:
    """Return the cache key for a request to `model`."""
    payload = {
        "model": model,
        "request": prompt_hash(messages, tools, response_format),
        "schema": response_format.model_json_schema() if response_format else None,
        "params": (params or GenerationParams()).model_dump(),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


class CachingClient:
    """`LLMClient` wrapper that records and replays responses."""

    def __init__(
        self, inner: LLMClient, *, model: str, cache: ResponseCache, mode: CacheMode = "auto"
    ) -> None:
        """Wrap `inner` (labelled `model`) with `cache` in the given mode."""
        self.inner = inner
        self.model = model
        self.cache = cache
        self.mode = mode
        self.capabilities = inner.capabilities
        self.hits = 0
        self.misses = 0

    def generate(
        self,
        messages: list[Message],
        *,
        tools: list[ToolSpec] | None = None,
        response_format: type[BaseModel] | None = None,
        params: GenerationParams | None = None,
    ) -> LLMResponse:
        """Serve from the cache or call the model, according to the mode."""
        if self.mode == "off":
            return self.inner.generate(
                messages, tools=tools, response_format=response_format, params=params
            )
        key = cache_key(self.model, messages, tools, response_format, params)
        if self.mode in ("auto", "replay"):
            cached = self.cache.get(key)
            if cached is not None:
                self.hits += 1
                return cached
            if self.mode == "replay":
                raise CacheMissError(f"{self.model}: no cached response (replay mode)")
        self.misses += 1
        response = self.inner.generate(
            messages, tools=tools, response_format=response_format, params=params
        )
        self.cache.put(key, self.model, response)
        return response
