"""Tests for the client-side rate limiter and retrying wrapper, using a fake clock (no waiting)."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from triage.llm import (
    LLMResponse,
    Message,
    ProviderError,
    QuotaExhaustedError,
    RateLimitedError,
    Usage,
)
from triage.llm.config import RateLimits
from triage.llm.ratelimit import QuotaStore, RateLimitedClient, RateLimiter

MSGS = [Message(role="user", content="x" * 40)]


class FakeClock:
    """A controllable clock whose `sleep` advances time instantly."""

    def __init__(self, start: float) -> None:
        """Start at epoch seconds `start`."""
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        """Return the current fake time."""
        return self.now

    def sleep(self, seconds: float) -> None:
        """Advance the fake time and record the wait."""
        self.sleeps.append(seconds)
        self.now += seconds


def _ts(text: str, tz: str = "America/Los_Angeles") -> float:
    """Return epoch seconds for an ISO local datetime in `tz`."""
    return datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(tz)).timestamp()


@pytest.fixture
def clock() -> FakeClock:
    """A fake clock starting mid-morning Pacific time."""
    return FakeClock(_ts("2026-12-01T10:00:00"))


def _limiter(clock, store=None, margin=1.0, tz="America/Los_Angeles", **limits) -> RateLimiter:
    """Build a limiter with the given limits on the fake clock."""
    return RateLimiter(
        provider="p",
        model="m",
        limits=RateLimits(**limits),
        store=store or QuotaStore(),
        timezone=tz,
        safety_margin=margin,
        clock=clock,
        sleep=clock.sleep,
    )


def test_rpm_waits_for_window_to_slide(clock):
    """The (rpm+1)th request in a minute waits until the oldest one leaves the window."""
    limiter = _limiter(clock, rpm=2)
    limiter.acquire(10)
    clock.now += 5
    limiter.acquire(10)
    limiter.acquire(10)
    assert clock.sleeps == [pytest.approx(55.0)]


def test_tpm_waits_when_tokens_would_overflow(clock):
    """A request that would exceed tokens-per-minute waits for room."""
    limiter = _limiter(clock, tpm=100)
    limiter.acquire(80)
    limiter.acquire(30)
    assert clock.sleeps == [pytest.approx(60.0)]


def test_oversized_request_is_admitted_on_empty_window(clock):
    """A single request larger than tpm is not blocked forever."""
    _limiter(clock, tpm=100).acquire(500)
    assert clock.sleeps == []


def test_rpd_fails_fast_without_waiting(clock):
    """Hitting the daily request cap raises instead of sleeping."""
    limiter = _limiter(clock, rpd=2)
    limiter.acquire(1)
    limiter.acquire(1)
    with pytest.raises(QuotaExhaustedError, match="daily request budget 2"):
        limiter.acquire(1)
    assert clock.sleeps == []


def test_tpd_fails_fast(clock):
    """Exceeding the daily token cap raises."""
    limiter = _limiter(clock, tpd=100)
    limiter.acquire(90)
    with pytest.raises(QuotaExhaustedError, match="token budget"):
        limiter.acquire(20)


def test_safety_margin_reduces_caps(clock):
    """Only `safety_margin` of each limit is usable (never below 1)."""
    limiter = _limiter(clock, margin=0.9, rpd=20, rpm=1)
    assert (limiter.rpd, limiter.rpm) == (18, 1)


def test_daily_counters_persist_across_instances(clock, tmp_path):
    """Usage recorded by one limiter is seen by a new one using the same store file."""
    path = tmp_path / "quota.sqlite3"
    first = _limiter(clock, store=QuotaStore(path), rpd=2)
    first.acquire(1)
    first.acquire(1)
    second = _limiter(clock, store=QuotaStore(path), rpd=2)
    with pytest.raises(QuotaExhaustedError):
        second.acquire(1)


def test_daily_quota_resets_at_midnight_in_provider_timezone(clock):
    """Counters roll over at local midnight of the provider's timezone, not UTC."""
    clock.now = _ts("2026-12-01T23:59:00")
    limiter = _limiter(clock, rpd=1)
    limiter.acquire(1)
    with pytest.raises(QuotaExhaustedError):
        limiter.acquire(1)
    clock.now = _ts("2026-12-02T00:00:01")
    limiter.acquire(1)
    assert limiter.day() == "2026-12-02"


def test_record_replaces_estimate_with_actual(clock):
    """Recording actual usage corrects both the daily counter and the minute window."""
    limiter = _limiter(clock, tpm=100)
    reservation = limiter.acquire(90)
    limiter.record(reservation, 20)
    assert limiter.usage_today() == (1, 20)
    limiter.acquire(70)  # fits because the window now holds 20, not 90
    assert clock.sleeps == []


# --------------------------------------------------------------------------- RateLimitedClient


class FlakyClient:
    """Fake inner client that raises queued errors before succeeding."""

    def __init__(self, errors) -> None:
        """Queue `errors` to raise, one per call, then succeed."""
        from triage.llm import Capabilities

        self.capabilities = Capabilities()
        self.errors = list(errors)
        self.calls = 0

    def generate(self, messages, *, tools=None, response_format=None, params=None):
        """Raise the next queued error, or return a response with usage."""
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return LLMResponse(text="ok", usage=Usage(input_tokens=5, output_tokens=5))


def _wrapped(clock, inner, limiter=None, **kwargs) -> RateLimitedClient:
    """Wrap `inner` with a limiter on the fake clock."""
    return RateLimitedClient(inner, limiter or _limiter(clock), sleep=clock.sleep, **kwargs)


def test_429_is_retried_after_retry_after_and_every_attempt_counts(clock):
    """A 429 is retried after the suggested wait; both attempts count against the daily quota."""
    limiter = _limiter(clock, rpd=10)
    inner = FlakyClient([RateLimitedError("429", retry_after=7)])
    response = _wrapped(clock, inner, limiter).generate(MSGS)
    assert response.text == "ok"
    assert inner.calls == 2
    assert clock.sleeps == [7]
    assert limiter.usage_today()[0] == 2


def test_transient_errors_use_exponential_backoff(clock):
    """Retryable errors without Retry-After back off exponentially."""
    inner = FlakyClient(
        [ProviderError("503", retryable=True), ProviderError("503", retryable=True)]
    )
    _wrapped(clock, inner, backoff_base_s=2.0).generate(MSGS)
    assert clock.sleeps == [2.0, 4.0]


def test_non_retryable_error_propagates_immediately(clock):
    """A 4xx is not retried."""
    inner = FlakyClient([ProviderError("400", status=400, retryable=False)])
    with pytest.raises(ProviderError):
        _wrapped(clock, inner).generate(MSGS)
    assert inner.calls == 1


def test_retries_are_bounded(clock):
    """After `max_retries` the last error is raised."""
    inner = FlakyClient([RateLimitedError("429", retry_after=1)] * 5)
    with pytest.raises(RateLimitedError):
        _wrapped(clock, inner, max_retries=2).generate(MSGS)
    assert inner.calls == 3


def test_long_provider_wait_is_reported_as_exhausted_quota(clock):
    """A Retry-After beyond `max_backoff_s` fails fast as an exhausted provider quota."""
    inner = FlakyClient([RateLimitedError("429", retry_after=3600)])
    with pytest.raises(QuotaExhaustedError, match="provider-side quota"):
        _wrapped(clock, inner, max_backoff_s=60).generate(MSGS)
    assert clock.sleeps == []


def test_successful_call_records_actual_usage(clock):
    """After success, the daily token counter reflects provider-reported usage."""
    limiter = _limiter(clock)
    _wrapped(clock, FlakyClient([]), limiter).generate(MSGS)
    assert limiter.usage_today() == (1, 10)
