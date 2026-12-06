"""Client-side rate limiting and retries for hosted LLM quotas (spec §6.7).

- Minute limits (rpm/tpm) use a sliding 60-second window: callers WAIT for a free slot.
- Daily limits (rpd/tpd) are enforced against counters persisted in SQLite: callers FAIL FAST with
  `QuotaExhaustedError`. Days roll over at midnight in the provider's quota timezone.
- Only `safety_margin` of each limit is used.
- `RateLimitedClient` wraps any `LLMClient`: it admits each attempt through the limiter (so retries
  count against the quota), retries 429s and transient provider errors with backoff, and records
  actual token usage after each call.
"""

from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from triage.llm.base import (
    GenerationParams,
    LLMClient,
    LLMResponse,
    Message,
    ProviderError,
    QuotaExhaustedError,
    RateLimitedError,
    ToolSpec,
)
from triage.llm.config import RateLimits

WINDOW_S = 60.0
_CHARS_PER_TOKEN = 4


class QuotaStore:
    """SQLite-backed daily usage counters, shared across processes and runs."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        """Open (and create if needed) the counter database at `path`."""
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_usage (
                provider TEXT NOT NULL, model TEXT NOT NULL, day TEXT NOT NULL,
                requests INTEGER NOT NULL DEFAULT 0, tokens INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (provider, model, day)
            )
            """
        )

    def get(self, provider: str, model: str, day: str) -> tuple[int, int]:
        """Return (requests, tokens) used by `provider/model` on `day`."""
        row = self._conn.execute(
            "SELECT requests, tokens FROM daily_usage WHERE provider = ? AND model = ? AND day = ?",
            (provider, model, day),
        ).fetchone()
        return (row[0], row[1]) if row else (0, 0)

    def add(self, provider: str, model: str, day: str, requests: int, tokens: int) -> None:
        """Atomically add to the counters for `provider/model` on `day`."""
        self._conn.execute(
            """
            INSERT INTO daily_usage (provider, model, day, requests, tokens) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (provider, model, day)
            DO UPDATE SET requests = requests + excluded.requests, tokens = tokens + excluded.tokens
            """,
            (provider, model, day, requests, tokens),
        )

    def close(self) -> None:
        """Close the database connection."""
        self._conn.close()


@dataclass
class _WindowEvent:
    """One admitted request inside the sliding minute window."""

    at: float
    tokens: int


@dataclass
class Reservation:
    """Handle returned by `RateLimiter.acquire`, used to record actual usage afterwards."""

    day: str
    tokens: int
    _event: _WindowEvent = field(repr=False)


def _cap(limit: int | None, margin: float) -> int | None:
    """Apply the safety margin to a limit, never going below 1."""
    return None if limit is None else max(1, math.floor(limit * margin))


class RateLimiter:
    """Enforces one provider/model's limits. Share one instance per provider/model across roles."""

    def __init__(
        self,
        *,
        provider: str,
        model: str,
        limits: RateLimits,
        store: QuotaStore,
        timezone: str = "UTC",
        safety_margin: float = 0.9,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Configure limits (with safety margin applied), the counter store, and injectable time."""
        self.provider, self.model = provider, model
        self.rpm = _cap(limits.rpm, safety_margin)
        self.tpm = _cap(limits.tpm, safety_margin)
        self.rpd = _cap(limits.rpd, safety_margin)
        self.tpd = _cap(limits.tpd, safety_margin)
        self._store = store
        self._tz = ZoneInfo(timezone)
        self._clock, self._sleep = clock, sleep
        self._window: deque[_WindowEvent] = deque()
        self._lock = threading.Lock()

    def day(self) -> str:
        """Return the current quota day (ISO date) in the provider's timezone."""
        return datetime.fromtimestamp(self._clock(), self._tz).date().isoformat()

    def usage_today(self) -> tuple[int, int]:
        """Return (requests, tokens) recorded for today."""
        return self._store.get(self.provider, self.model, self.day())

    def acquire(self, estimated_tokens: int) -> Reservation:
        """Admit one request: fail fast on daily limits, else wait for room in the minute window."""
        with self._lock:
            day = self.day()
            self._check_daily(day, estimated_tokens)
            while (wait := self._minute_wait(estimated_tokens)) > 0:
                self._sleep(wait)
            day = self.day()  # the wait may have crossed midnight
            event = _WindowEvent(at=self._clock(), tokens=estimated_tokens)
            self._window.append(event)
            self._store.add(self.provider, self.model, day, 1, estimated_tokens)
            return Reservation(day=day, tokens=estimated_tokens, _event=event)

    def record(self, reservation: Reservation, actual_tokens: int) -> None:
        """Replace the reservation's token estimate with the actual usage."""
        delta = actual_tokens - reservation.tokens
        if delta == 0:
            return
        with self._lock:
            reservation._event.tokens = actual_tokens
            self._store.add(self.provider, self.model, reservation.day, 0, delta)

    def _check_daily(self, day: str, estimated_tokens: int) -> None:
        """Raise `QuotaExhaustedError` if this request would exceed a daily limit."""
        requests, tokens = self._store.get(self.provider, self.model, day)
        where = f"{self.provider}/{self.model}"
        resets = f"resets at midnight {self._tz.key}"
        if self.rpd is not None and requests + 1 > self.rpd:
            raise QuotaExhaustedError(
                f"{where}: daily request budget {self.rpd} used up ({resets})"
            )
        if self.tpd is not None and tokens + estimated_tokens > self.tpd:
            raise QuotaExhaustedError(
                f"{where}: daily token budget {self.tpd} would be exceeded ({resets})"
            )

    def _minute_wait(self, estimated_tokens: int) -> float:
        """Return seconds to wait before the minute window admits the request (0 = go now)."""
        now = self._clock()
        while self._window and self._window[0].at <= now - WINDOW_S:
            self._window.popleft()
        if not self._window:
            return 0.0
        too_many_requests = self.rpm is not None and len(self._window) >= self.rpm
        used_tokens = sum(e.tokens for e in self._window)
        too_many_tokens = self.tpm is not None and used_tokens + estimated_tokens > self.tpm
        if not (too_many_requests or too_many_tokens):
            return 0.0
        return max(self._window[0].at + WINDOW_S - now, 0.01)


def estimate_tokens(
    messages: list[Message],
    tools: list[ToolSpec] | None,
    response_format: type[BaseModel] | None,
    params: GenerationParams | None,
) -> int:
    """Roughly estimate total tokens for a call: prompt chars / 4 plus the output budget."""
    chars = sum(len(m.content) for m in messages)
    if tools:
        chars += sum(len(json.dumps(t.model_dump())) for t in tools)
    if response_format is not None:
        chars += len(json.dumps(response_format.model_json_schema()))
    return chars // _CHARS_PER_TOKEN + (params or GenerationParams()).max_tokens


class RateLimitedClient:
    """`LLMClient` wrapper adding quota enforcement and retries with backoff."""

    def __init__(
        self,
        inner: LLMClient,
        limiter: RateLimiter,
        *,
        max_retries: int = 3,
        backoff_base_s: float = 2.0,
        max_backoff_s: float = 60.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Wrap `inner`; retry up to `max_retries` times, never waiting over `max_backoff_s`."""
        self.inner = inner
        self.limiter = limiter
        self.capabilities = inner.capabilities
        self._max_retries = max_retries
        self._backoff_base_s = backoff_base_s
        self._max_backoff_s = max_backoff_s
        self._sleep = sleep

    def generate(
        self,
        messages: list[Message],
        *,
        tools: list[ToolSpec] | None = None,
        response_format: type[BaseModel] | None = None,
        params: GenerationParams | None = None,
    ) -> LLMResponse:
        """Admit, call, and record usage; retry 429s and transient errors with backoff."""
        estimate = estimate_tokens(messages, tools, response_format, params)
        attempt = 0
        while True:
            reservation = self.limiter.acquire(estimate)
            try:
                response = self.inner.generate(
                    messages, tools=tools, response_format=response_format, params=params
                )
            except ProviderError as exc:
                if not exc.retryable or attempt >= self._max_retries:
                    raise
                wait = self._backoff(attempt, exc)
                attempt += 1
                self._sleep(wait)
                continue
            self.limiter.record(reservation, response.usage.total or estimate)
            return response

    def _backoff(self, attempt: int, exc: ProviderError) -> float:
        """Return the wait before retrying; raise if the provider asks for an unreasonable wait."""
        suggested = exc.retry_after if isinstance(exc, RateLimitedError) else None
        wait = suggested if suggested is not None else self._backoff_base_s * (2**attempt)
        if wait > self._max_backoff_s:
            raise QuotaExhaustedError(
                f"{self.limiter.provider}/{self.limiter.model}: provider asked to wait {wait:.0f}s "
                f"(over max_backoff_s={self._max_backoff_s:.0f}); the provider-side quota is "
                "likely "
                "exhausted"
            ) from exc
        return wait
