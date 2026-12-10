"""Tests for the shared OpenRouter-aware rate-limit and retry transport."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable

import httpx2
import pytest

from tara_dungeon.trial.transport import (
    DeadlineExceededError,
    OpenRouterRateController,
    RateLimitedTransport,
    bind_request_context,
    parse_retry_after,
)


def _fake_clock():
    now = {"t": 100.0}
    sleeps: list[float] = []

    def clock() -> float:
        return now["t"]

    async def sleep(delay: float) -> None:
        sleeps.append(delay)
        now["t"] += delay
        await asyncio.sleep(0)

    return now, sleeps, clock, sleep


def test_parse_retry_after_supports_seconds_and_http_date():
    assert parse_retry_after(httpx2.Headers({"Retry-After": "12.5"})) == 12.5
    assert parse_retry_after(httpx2.Headers({"Retry-After": "-2"})) == 0.0
    assert parse_retry_after(httpx2.Headers({})) is None
    assert parse_retry_after(httpx2.Headers({"Retry-After": "not-a-date"})) is None
    seconds = parse_retry_after(
        httpx2.Headers({"Retry-After": "Thu, 01 Jan 1970 00:01:00 GMT"}),
        now_epoch=45.0,
    )
    assert seconds == 15.0


def test_429_retries_with_retry_after_and_halves_aimd_limit():
    _, sleeps, clock, sleep = _fake_clock()
    calls = {"n": 0}

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx2.Response(
                429,
                headers={"Retry-After": "5"},
                json={"error": {"metadata": {"limit_source": "upstream_provider_shared_pool"}}},
            )
        return httpx2.Response(200, json={"ok": True})

    controller = OpenRouterRateController(
        max_inflight=8,
        max_retries=2,
        base_backoff=1.0,
        clock=clock,
        sleep=sleep,
        jitter=lambda lo, _hi: lo,
    )
    transport = RateLimitedTransport(httpx2.MockTransport(handler), controller)
    events: list[dict] = []

    async def run() -> None:
        async with httpx2.AsyncClient(transport=transport) as client:
            with bind_request_context(on_retry=events.append):
                resp = await client.post("https://openrouter.ai/api/v1/chat/completions", json={})
                assert resp.status_code == 200
                assert resp.json() == {"ok": True}

    asyncio.run(run())
    assert calls["n"] == 2
    assert sleeps == [5.0]
    assert controller.current_limit == 4
    assert events == [
        {
            "retry": 1,
            "status_code": 429,
            "reason": "rate_limit",
            "limit_source": "upstream_provider_shared_pool",
            "wait_seconds": 5.0,
            "concurrency_limit": 4,
        }
    ]


def test_402_only_retries_on_openrouter_in_flight_budget():
    _, sleeps, clock, sleep = _fake_clock()
    calls = {"n": 0}

    def handler_inflight(request: httpx2.Request) -> httpx2.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx2.Response(
                402,
                json={"error": {"metadata": {"limit_source": "openrouter_in_flight_budget"}}},
            )
        return httpx2.Response(200, json={"ok": True})

    controller = OpenRouterRateController(
        max_inflight=6,
        max_retries=2,
        base_backoff=2.0,
        clock=clock,
        sleep=sleep,
        jitter=lambda _lo, hi: hi,
    )

    async def run_inflight() -> None:
        transport = RateLimitedTransport(httpx2.MockTransport(handler_inflight), controller)
        async with httpx2.AsyncClient(transport=transport) as client:
            resp = await client.post("https://openrouter.ai/api/v1/chat/completions", json={})
            assert resp.status_code == 200

    asyncio.run(run_inflight())
    assert calls["n"] == 2
    assert sleeps == [2.0]
    assert controller.current_limit == 3

    for non_retryable_body in (
        {"error": {"metadata": {"limit_source": "openrouter_credits"}}},
        {"error": {"message": "insufficient credits"}},
    ):
        credit_calls = {"n": 0}

        def handler_credits(request: httpx2.Request, body=non_retryable_body) -> httpx2.Response:
            credit_calls["n"] += 1
            return httpx2.Response(402, json=body)

        c2 = OpenRouterRateController(
            max_inflight=4,
            max_retries=3,
            clock=clock,
            sleep=sleep,
        )

        async def run_credits() -> None:
            transport = RateLimitedTransport(httpx2.MockTransport(handler_credits), c2)
            async with httpx2.AsyncClient(transport=transport) as client:
                resp = await client.post("https://openrouter.ai/api/v1/chat/completions", json={})
                assert resp.status_code == 402
                assert json.loads(resp.content) == non_retryable_body

        asyncio.run(run_credits())
        assert credit_calls["n"] == 1
        assert c2.current_limit == 4


def test_5xx_and_network_errors_retry_up_to_max_retries():
    _, sleeps, clock, sleep = _fake_clock()
    calls = {"n": 0}

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx2.ConnectError("transient socket reset", request=request)
        if calls["n"] == 2:
            return httpx2.Response(503, text="upstream unavailable")
        if calls["n"] == 3:
            return httpx2.Response(502, text="bad gateway")
        return httpx2.Response(200, json={"ok": True})

    controller = OpenRouterRateController(
        max_inflight=4,
        max_retries=3,
        base_backoff=1.0,
        clock=clock,
        sleep=sleep,
        jitter=lambda lo, _hi: lo,
    )

    async def run() -> None:
        transport = RateLimitedTransport(httpx2.MockTransport(handler), controller)
        async with httpx2.AsyncClient(transport=transport) as client:
            resp = await client.post("https://openrouter.ai/api/v1/chat/completions", json={})
            assert resp.status_code == 200

    asyncio.run(run())
    assert calls["n"] == 4
    assert sleeps == [0.5, 1.0, 2.0]
    # Network/5xx errors do not halve AIMD concurrency limit.
    assert controller.current_limit == 4


def test_shared_backoff_gate_blocks_peer_coroutines_and_aimd_recovers():
    now, _, clock, sleep = _fake_clock()
    seen_times: list[tuple[str, float]] = []
    first_done = {"429": False}

    def handler(request: httpx2.Request) -> httpx2.Response:
        tag = request.headers["x-tag"]
        seen_times.append((tag, clock()))
        if tag == "a" and not first_done["429"]:
            first_done["429"] = True
            return httpx2.Response(429, headers={"Retry-After": "10"})
        return httpx2.Response(200, json={"ok": True})

    controller = OpenRouterRateController(
        max_inflight=4,
        max_retries=2,
        base_backoff=1.0,
        aimd_recovery_successes=3,
        clock=clock,
        sleep=sleep,
        jitter=lambda lo, _hi: lo,
    )

    async def run() -> None:
        transport = RateLimitedTransport(httpx2.MockTransport(handler), controller)
        async with httpx2.AsyncClient(transport=transport) as client:
            await client.get("https://openrouter.ai/api/v1/models", headers={"x-tag": "a"})
            assert controller.current_limit == 2
            # Peer request starts after "a" triggered 10s shared pause; clock is already >= 110.0.
            # Test concurrent peer hitting gate while "a" is sleeping on 429:
            first_done["429"] = False
            now["t"] = 200.0
            seen_times.clear()

            async def peer():
                # Yield once so "a" sends first and gets 429 at t=200.0.
                await asyncio.sleep(0)
                await client.get("https://openrouter.ai/api/v1/models", headers={"x-tag": "b"})

            await asyncio.gather(
                client.get("https://openrouter.ai/api/v1/models", headers={"x-tag": "a"}),
                peer(),
            )
            # Second 429 halved limit 2 -> 1; "a" retry + "b" gave 2 successes.
            assert controller.current_limit == 1
            # Four more 200s (total 6 after the 429) recover 1 -> 2 -> 3.
            for idx in range(4):
                await client.get(
                    "https://openrouter.ai/api/v1/models", headers={"x-tag": f"r{idx}"}
                )

    asyncio.run(run())
    # Both "a" retry and "b" wait until t >= 210.0 (after the 10s shared pause).
    b_times = [t for tag, t in seen_times if tag == "b"]
    assert b_times == [210.0]
    assert controller.current_limit == 3


def test_max_rpm_paces_request_starts_across_concurrent_callers():
    _, _, clock, sleep = _fake_clock()
    start_times: list[float] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        start_times.append(clock())
        return httpx2.Response(200, json={"ok": True})

    controller = OpenRouterRateController(
        max_inflight=4,
        max_rpm=30.0,  # 1 request every 2.0s
        clock=clock,
        sleep=sleep,
    )

    async def run() -> None:
        transport = RateLimitedTransport(httpx2.MockTransport(handler), controller)
        async with httpx2.AsyncClient(transport=transport) as client:
            await asyncio.gather(
                client.get("https://openrouter.ai/api/v1/models"),
                client.get("https://openrouter.ai/api/v1/models"),
                client.get("https://openrouter.ai/api/v1/models"),
            )

    asyncio.run(run())
    assert start_times == [100.0, 102.0, 104.0]


def test_deadline_aborts_before_sleeping_past_budget():
    _, sleeps, clock, sleep = _fake_clock()

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(429, headers={"Retry-After": "30"})

    controller = OpenRouterRateController(
        max_inflight=2,
        max_retries=3,
        clock=clock,
        sleep=sleep,
    )

    async def run() -> None:
        transport = RateLimitedTransport(httpx2.MockTransport(handler), controller)
        async with httpx2.AsyncClient(transport=transport) as client:
            with bind_request_context(deadline=110.0):
                with pytest.raises(DeadlineExceededError):
                    await client.get("https://openrouter.ai/api/v1/models")

    asyncio.run(run())
    assert sleeps == []


def test_retry_observer_is_isolated_per_async_task():
    _, _, clock, sleep = _fake_clock()
    counts: dict[str, int] = {"t1": 0, "t2": 0}

    def handler(request: httpx2.Request) -> httpx2.Response:
        tag = request.headers["x-task"]
        counts[tag] += 1
        if counts[tag] == 1:
            return httpx2.Response(429, headers={"Retry-After": "0.01"})
        return httpx2.Response(200, json={"task": tag})

    controller = OpenRouterRateController(
        max_inflight=4,
        max_retries=2,
        base_backoff=0.0,
        clock=clock,
        sleep=sleep,
    )
    events_1: list[dict] = []
    events_2: list[dict] = []

    async def run() -> None:
        transport = RateLimitedTransport(httpx2.MockTransport(handler), controller)
        async with httpx2.AsyncClient(transport=transport) as client:

            async def one(tag: str, sink: list[dict]) -> None:
                with bind_request_context(on_retry=sink.append):
                    resp = await client.get(
                        "https://openrouter.ai/api/v1/models", headers={"x-task": tag}
                    )
                    assert resp.json() == {"task": tag}

            await asyncio.gather(one("t1", events_1), one("t2", events_2))

    asyncio.run(run())
    assert len(events_1) == 1
    assert len(events_2) == 1


class _CallbackAsyncTransport(httpx2.AsyncBaseTransport):
    def __init__(
        self,
        handler: Callable[[httpx2.Request], Awaitable[httpx2.Response]],
    ) -> None:
        self._handler = handler

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        return await self._handler(request)


def test_burst_429_in_same_pause_window_halves_once_then_halves_after_expiry():
    now = {"t": 100.0}
    sleeps: list[float] = []

    def clock() -> float:
        return now["t"]

    async def sleep(delay: float) -> None:
        sleeps.append(delay)
        target = now["t"] + delay
        await asyncio.sleep(0)
        now["t"] = max(now["t"], target)

    burst_size = 8
    arrived = 0
    all_arrived = asyncio.Event()
    phase_one_done = {"count": 0}
    second_window_429_sent = {"done": False}
    events: list[dict] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal arrived
        if phase_one_done["count"] < burst_size:
            arrived += 1
            if arrived == burst_size:
                all_arrived.set()
            await all_arrived.wait()
            phase_one_done["count"] += 1
            return httpx2.Response(429, headers={"Retry-After": "10"})

        # After the 10s pause window expires (now >= 110.0), trigger one more 429.
        if clock() >= 110.0 and not second_window_429_sent["done"]:
            second_window_429_sent["done"] = True
            return httpx2.Response(429, headers={"Retry-After": "5"})

        return httpx2.Response(200, json={"ok": True})

    controller = OpenRouterRateController(
        max_inflight=8,
        min_inflight=1,
        max_retries=3,
        base_backoff=1.0,
        aimd_recovery_successes=20,
        clock=clock,
        sleep=sleep,
        jitter=lambda lo, _hi: lo,
    )

    async def run() -> None:
        transport = RateLimitedTransport(_CallbackAsyncTransport(handler), controller)
        async with httpx2.AsyncClient(transport=transport) as client:
            with bind_request_context(on_retry=events.append):
                responses = await asyncio.gather(
                    *(client.get("https://openrouter.ai/api/v1/models") for _ in range(burst_size))
                )
            assert all(resp.status_code == 200 for resp in responses)

    asyncio.run(run())

    # First 8 concurrent 429s happened in the same pause window: 8 -> 4 once.
    burst_limits = [e["concurrency_limit"] for e in events[:burst_size]]
    assert burst_limits == [4] * burst_size
    # Subsequent 429 after pause window expiry (t >= 110.0) halved again: 4 -> 2.
    assert len(events) == burst_size + 1
    assert events[-1]["concurrency_limit"] == 2
    assert controller.current_limit == 2


def test_concurrency_slot_held_until_response_body_finishes_reading():
    _, _, clock, sleep = _fake_clock()
    first_body_started = asyncio.Event()
    release_first_body = asyncio.Event()
    entered_order: list[str] = []

    class _GatedStream(httpx2.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b'{"pa'
            first_body_started.set()
            await release_first_body.wait()
            yield b'rt":1}'

    async def handler(request: httpx2.Request) -> httpx2.Response:
        tag = request.headers["x-tag"]
        entered_order.append(tag)
        if tag == "first":
            return httpx2.Response(200, stream=_GatedStream())
        return httpx2.Response(200, json={"part": 2})

    controller = OpenRouterRateController(
        max_inflight=1,
        max_retries=0,
        clock=clock,
        sleep=sleep,
    )

    async def run() -> None:
        transport = RateLimitedTransport(_CallbackAsyncTransport(handler), controller)
        async with httpx2.AsyncClient(transport=transport) as client:
            t1 = asyncio.create_task(
                client.get("https://openrouter.ai/api/v1/models", headers={"x-tag": "first"})
            )
            await first_body_started.wait()
            t2 = asyncio.create_task(
                client.get("https://openrouter.ai/api/v1/models", headers={"x-tag": "second"})
            )
            for _ in range(5):
                await asyncio.sleep(0)

            assert entered_order == ["first"]
            assert controller._in_flight == 1

            release_first_body.set()
            r1, r2 = await asyncio.gather(t1, t2)
            assert r1.json() == {"part": 1}
            assert r2.json() == {"part": 2}

    asyncio.run(run())
    assert entered_order == ["first", "second"]
    assert controller._in_flight == 0


def test_mid_body_remote_protocol_error_closes_response_and_retries():
    _, sleeps, clock, sleep = _fake_clock()
    calls = {"n": 0}
    closed = {"first": False}
    events: list[dict] = []

    class _FailingBodyStream(httpx2.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b'{"partial":'
            raise httpx2.RemoteProtocolError("stream reset mid-body")

        async def aclose(self) -> None:
            closed["first"] = True

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx2.Response(200, stream=_FailingBodyStream())
        return httpx2.Response(200, json={"ok": True})

    controller = OpenRouterRateController(
        max_inflight=1,
        max_retries=2,
        base_backoff=1.0,
        clock=clock,
        sleep=sleep,
        jitter=lambda lo, _hi: lo,
    )

    async def run() -> None:
        transport = RateLimitedTransport(_CallbackAsyncTransport(handler), controller)
        async with httpx2.AsyncClient(transport=transport) as client:
            with bind_request_context(on_retry=events.append):
                resp = await client.get("https://openrouter.ai/api/v1/models")
                assert resp.status_code == 200
                assert resp.json() == {"ok": True}

    asyncio.run(run())
    assert calls["n"] == 2
    assert closed["first"] is True
    assert sleeps == [0.5]
    assert controller._in_flight == 0
    assert controller.current_limit == 1
    assert len(events) == 1
    assert events[0]["retry"] == 1
    assert events[0]["status_code"] is None
    assert events[0]["reason"] == "transport_error"
    assert events[0]["wait_seconds"] == 0.5
    assert "RemoteProtocolError" in events[0]["error"]


def test_http_504_and_200_embedded_504_error_retry_transparently():
    _, sleeps, clock, sleep = _fake_clock()
    calls = {"n": 0}
    events: list[dict] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx2.Response(504, json={"error": {"code": 504, "message": "timeout"}})
        if calls["n"] == 2:
            return httpx2.Response(
                200, json={"error": {"code": 504, "message": "Provider timed out"}}
            )
        return httpx2.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    controller = OpenRouterRateController(
        max_inflight=2,
        max_retries=3,
        base_backoff=1.0,
        clock=clock,
        sleep=sleep,
        jitter=lambda lo, _hi: lo,
    )

    async def run() -> None:
        transport = RateLimitedTransport(httpx2.MockTransport(handler), controller)
        async with httpx2.AsyncClient(transport=transport) as client:
            with bind_request_context(on_retry=events.append):
                resp = await client.post("https://openrouter.ai/api/v1/chat/completions", json={})
                assert resp.status_code == 200
                assert "choices" in resp.json()

    asyncio.run(run())
    assert calls["n"] == 3
    assert sleeps == [0.5, 1.0]
    assert [e["reason"] for e in events] == ["server_error", "server_error"]
    assert [e["status_code"] for e in events] == [504, 200]
