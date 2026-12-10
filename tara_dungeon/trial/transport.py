"""Shared OpenRouter-aware HTTP retry and adaptive concurrency transport."""

from __future__ import annotations

import asyncio
import contextvars
import json
import random
import time
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from datetime import UTC
from email.utils import parsedate_to_datetime
from typing import Any

import httpx2

RETRYABLE_SERVER_STATUSES = frozenset({408, 500, 502, 503, 504})


class DeadlineExceededError(TimeoutError):
    """Raised when waiting or backing off would exceed the active trial/episode deadline."""


_request_deadline: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "tara_request_deadline", default=None
)
_retry_observer: contextvars.ContextVar[Callable[[dict[str, Any]], None] | None] = (
    contextvars.ContextVar("tara_retry_observer", default=None)
)


@contextmanager
def bind_request_context(
    *,
    deadline: float | None = None,
    on_retry: Callable[[dict[str, Any]], None] | None = None,
) -> Generator[None]:
    """Bind per-task deadline and retry telemetry callback for transport calls."""
    deadline_token = _request_deadline.set(deadline)
    observer_token = _retry_observer.set(on_retry)
    try:
        yield
    finally:
        _retry_observer.reset(observer_token)
        _request_deadline.reset(deadline_token)


def parse_retry_after(headers: httpx2.Headers, *, now_epoch: float | None = None) -> float | None:
    """Parse an HTTP Retry-After header (seconds or HTTP-date) into non-negative seconds."""
    raw = headers.get("retry-after")
    if not raw:
        return None
    text = raw.strip()
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    now = time.time() if now_epoch is None else now_epoch
    return max(0.0, parsed.timestamp() - now)


def _extract_limit_source(body: bytes) -> str | None:
    if not body:
        return None
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    error = data.get("error")
    if not isinstance(error, dict):
        return None
    metadata = error.get("metadata")
    if not isinstance(metadata, dict):
        return None
    source = metadata.get("limit_source")
    return source if isinstance(source, str) else None


def _extract_error_code(body: bytes) -> int | None:
    if not body:
        return None
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    error = data.get("error")
    if not isinstance(error, dict):
        return None
    code = error.get("code")
    return code if isinstance(code, int) else None


def classify_retryable_response(status_code: int, body: bytes) -> tuple[str | None, str | None]:
    """Return (retry_reason, limit_source) if the response is transiently retryable."""
    if status_code == 429:
        return "rate_limit", _extract_limit_source(body)
    if status_code == 402:
        limit_source = _extract_limit_source(body)
        if limit_source == "openrouter_in_flight_budget":
            return "in_flight_budget", limit_source
        return None, limit_source
    if status_code in RETRYABLE_SERVER_STATUSES:
        return "server_error", None
    if status_code == 200:
        code = _extract_error_code(body)
        if code == 429:
            return "rate_limit", _extract_limit_source(body)
        if code in RETRYABLE_SERVER_STATUSES:
            return "server_error", None
    return None, None


class OpenRouterRateController:
    """Process-wide AIMD concurrency gate, RPM spacer, and shared throttle backoff."""

    def __init__(
        self,
        *,
        max_inflight: int = 8,
        min_inflight: int = 1,
        max_rpm: float | None = None,
        max_retries: int = 6,
        base_backoff: float = 1.0,
        max_backoff: float = 60.0,
        aimd_recovery_successes: int = 8,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[float, float], float] = random.uniform,
    ) -> None:
        if max_inflight < 1:
            raise ValueError("max_inflight must be at least 1")
        if min_inflight < 1 or min_inflight > max_inflight:
            raise ValueError("min_inflight must be between 1 and max_inflight")
        if max_rpm is not None and max_rpm <= 0:
            raise ValueError("max_rpm must be positive")
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        if base_backoff < 0 or max_backoff < 0:
            raise ValueError("backoff values must be non-negative")
        if aimd_recovery_successes < 1:
            raise ValueError("aimd_recovery_successes must be at least 1")
        self.max_inflight = max_inflight
        self.min_inflight = min_inflight
        self.max_rpm = max_rpm
        self.max_retries = max_retries
        self.base_backoff = base_backoff
        self.max_backoff = max_backoff
        self.aimd_recovery_successes = aimd_recovery_successes
        self.clock = clock
        self.sleep = sleep
        self.jitter = jitter

        self._current_limit = max_inflight
        self._in_flight = 0
        self._paused_until = 0.0
        self._next_start_at = 0.0
        self._success_streak = 0
        self._cond: asyncio.Condition | None = None
        self._cond_loop: asyncio.AbstractEventLoop | None = None

    @property
    def current_limit(self) -> int:
        return self._current_limit

    def _condition(self) -> asyncio.Condition:
        loop = asyncio.get_running_loop()
        if self._cond is None or self._cond_loop is not loop:
            self._cond = asyncio.Condition()
            self._cond_loop = loop
        return self._cond

    def compute_backoff(self, retry_index: int) -> float:
        cap = min(self.max_backoff, self.base_backoff * (2**retry_index))
        if cap <= 0:
            return 0.0
        return max(0.0, self.jitter(0.5 * cap, cap))

    async def acquire(self, deadline: float | None = None) -> None:
        cond = self._condition()
        while True:
            gate_sleep = 0.0
            async with cond:
                while self._in_flight >= self._current_limit:
                    now = self.clock()
                    if deadline is not None and now >= deadline:
                        raise DeadlineExceededError(
                            "Trial deadline reached while waiting for request slot"
                        )
                    if deadline is None:
                        await cond.wait()
                    else:
                        try:
                            await asyncio.wait_for(cond.wait(), timeout=deadline - now)
                        except TimeoutError as exc:
                            raise DeadlineExceededError(
                                "Trial deadline reached while waiting for request slot"
                            ) from exc
                now = self.clock()
                if deadline is not None and now >= deadline:
                    raise DeadlineExceededError(
                        "Trial deadline reached while waiting for request slot"
                    )
                wake_at = max(self._paused_until, self._next_start_at)
                if now < wake_at:
                    if deadline is not None and wake_at >= deadline:
                        raise DeadlineExceededError(
                            "Trial deadline reached while waiting for rate limit"
                        )
                    gate_sleep = wake_at - now
                else:
                    if self.max_rpm is not None:
                        self._next_start_at = now + (60.0 / self.max_rpm)
                    self._in_flight += 1
                    return
            await self.sleep(gate_sleep)

    async def release(self) -> None:
        cond = self._condition()
        async with cond:
            self._in_flight = max(0, self._in_flight - 1)
            cond.notify_all()

    async def on_throttled(self, wait_seconds: float) -> int:
        cond = self._condition()
        async with cond:
            now = self.clock()
            self._success_streak = 0
            if now >= self._paused_until:
                self._current_limit = max(self.min_inflight, self._current_limit // 2)
            if wait_seconds > 0:
                self._paused_until = max(self._paused_until, now + wait_seconds)
            cond.notify_all()
            return self._current_limit

    async def on_success(self) -> None:
        cond = self._condition()
        async with cond:
            if self._current_limit < self.max_inflight:
                self._success_streak += 1
                if self._success_streak >= self.aimd_recovery_successes:
                    self._success_streak = 0
                    self._current_limit += 1
                    cond.notify_all()


class RateLimitedTransport(httpx2.AsyncBaseTransport):
    """Async transport that coordinates concurrency, retries, and OpenRouter backoffs."""

    def __init__(
        self,
        inner: httpx2.AsyncBaseTransport,
        controller: OpenRouterRateController,
    ) -> None:
        self._inner = inner
        self.controller = controller

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        await request.aread()
        deadline = _request_deadline.get()
        on_retry = _retry_observer.get()
        for retry in range(self.controller.max_retries + 1):
            await self.controller.acquire(deadline)
            response: httpx2.Response | None = None
            try:
                try:
                    response = await self._inner.handle_async_request(request)
                    body = await response.aread()
                finally:
                    await self.controller.release()
            except (
                httpx2.TimeoutException,
                httpx2.NetworkError,
                httpx2.RemoteProtocolError,
            ) as exc:
                if response is not None:
                    await response.aclose()
                if retry >= self.controller.max_retries:
                    raise
                wait = self.controller.compute_backoff(retry)
                if deadline is not None and self.controller.clock() + wait >= deadline:
                    raise DeadlineExceededError(
                        "Trial deadline reached before transport retry"
                    ) from exc
                if on_retry is not None:
                    on_retry(
                        {
                            "retry": retry + 1,
                            "status_code": None,
                            "reason": "transport_error",
                            "limit_source": None,
                            "wait_seconds": round(wait, 3),
                            "error": repr(exc)[:300],
                            "concurrency_limit": self.controller.current_limit,
                        }
                    )
                if wait > 0:
                    await self.controller.sleep(wait)
                continue
            except BaseException:
                if response is not None:
                    await response.aclose()
                raise

            reason, limit_source = classify_retryable_response(response.status_code, body)
            if reason is None:
                if response.status_code < 400:
                    await self.controller.on_success()
                return response

            retry_after = parse_retry_after(response.headers)
            backoff = self.controller.compute_backoff(retry)
            wait = max(retry_after or 0.0, backoff)
            throttled = reason in ("rate_limit", "in_flight_budget")
            if retry >= self.controller.max_retries:
                if throttled:
                    await self.controller.on_throttled(
                        retry_after if retry_after is not None else self.controller.base_backoff
                    )
                return response

            limit = (
                await self.controller.on_throttled(wait)
                if throttled
                else self.controller.current_limit
            )
            if deadline is not None and self.controller.clock() + wait >= deadline:
                await response.aclose()
                raise DeadlineExceededError("Trial deadline reached before retry")
            if on_retry is not None:
                on_retry(
                    {
                        "retry": retry + 1,
                        "status_code": response.status_code,
                        "reason": reason,
                        "limit_source": limit_source,
                        "wait_seconds": round(wait, 3),
                        "concurrency_limit": limit,
                    }
                )
            await response.aclose()
            if wait > 0:
                await self.controller.sleep(wait)
        raise AssertionError("unreachable")  # pragma: no cover

    async def aclose(self) -> None:
        await self._inner.aclose()


def build_http_client(
    controller: OpenRouterRateController,
    *,
    timeout: float = 300.0,
) -> httpx2.AsyncClient:
    """Build a pooled httpx2.AsyncClient wrapped with OpenRouter rate control."""
    limits = httpx2.Limits(
        max_connections=max(20, controller.max_inflight * 2),
        max_keepalive_connections=max(10, controller.max_inflight),
    )
    inner = httpx2.AsyncHTTPTransport(limits=limits)
    return httpx2.AsyncClient(transport=RateLimitedTransport(inner, controller), timeout=timeout)
