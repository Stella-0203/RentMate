"""Bounded parse pool: concurrency, queue rejection, timeout and cancellation."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from app.modules.archive.parse import ParseOutcome, ParsePool, parse_document


async def _wait_until(predicate, timeout: float = 3.0) -> None:
    started = time.monotonic()
    while not predicate():
        if time.monotonic() - started > timeout:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.01)


def test_parse_document_reports_failures_without_raising() -> None:
    assert parse_document("word", b"not-a-zip").error == "parse_failed"
    assert parse_document("pdf", b"not-a-pdf").error == "parse_failed"
    assert parse_document("text", b"\xff").error == "parse_failed"
    assert parse_document("unknown", b"x").error == "parse_failed"


def test_parse_document_rejects_blank_text_but_keeps_content() -> None:
    for payload in (b"", b"   ", b"\n", b"\r\n", b" \n\t\r\n "):
        assert parse_document("text", payload) == ParseOutcome(False, None, "parse_failed")
    assert parse_document("text", b"normal text") == ParseOutcome(True, "normal text", None)
    assert parse_document("text", b"  padded\n") == ParseOutcome(True, "  padded\n", None)


def test_pool_caps_concurrency_and_bounds_queue() -> None:
    async def scenario() -> None:
        pool = ParsePool(max_concurrency=2, queue_timeout_seconds=1.0, parse_timeout_seconds=3.0)
        release = threading.Event()
        lock = threading.Lock()
        active = 0
        max_active = 0
        started = 0

        def parser(_kind, _data):
            nonlocal active, max_active, started
            with lock:
                active += 1
                started += 1
                max_active = max(max_active, active)
            release.wait(5)
            with lock:
                active -= 1
            return ParseOutcome(True, "ok", None)

        try:
            first = [asyncio.create_task(pool.parse("word", b"x", parser=parser)) for _ in range(2)]
            await _wait_until(lambda: pool.snapshot()["running"] == 2)
            third = asyncio.create_task(pool.parse("word", b"x", parser=parser))
            await _wait_until(lambda: pool.snapshot()["waiting"] == 1)
            assert pool.snapshot()["running"] == 2

            release.set()
            results = await asyncio.gather(*first, third)
            assert all(item.ok for item in results)
            assert max_active == 2
            assert started == 3
            await _wait_until(lambda: pool.snapshot()["running"] == 0)
        finally:
            pool.shutdown()

    asyncio.run(scenario())


def test_queue_timeout_rejects_without_starting_work() -> None:
    async def scenario() -> None:
        pool = ParsePool(max_concurrency=1, queue_timeout_seconds=0.2, parse_timeout_seconds=3.0)
        release = threading.Event()
        calls = 0

        def parser(_kind, _data):
            nonlocal calls
            calls += 1
            release.wait(5)
            return ParseOutcome(True, "ok", None)

        try:
            first = asyncio.create_task(pool.parse("word", b"x", parser=parser))
            await _wait_until(lambda: pool.snapshot()["running"] == 1)
            second = await pool.parse("word", b"x", parser=parser)
            assert second.ok is False
            assert second.error == "parse_timeout"
            assert calls == 1
            release.set()
            assert (await first).ok is True
            await _wait_until(lambda: pool.snapshot()["running"] == 0)
        finally:
            pool.shutdown()

    asyncio.run(scenario())


def test_timeout_holds_slot_until_worker_finishes() -> None:
    async def scenario() -> None:
        pool = ParsePool(max_concurrency=1, queue_timeout_seconds=1.0, parse_timeout_seconds=0.1)
        release = threading.Event()
        calls = 0

        def parser(_kind, _data):
            nonlocal calls
            calls += 1
            release.wait(5)
            return ParseOutcome(True, "ok", None)

        try:
            timed_out = await pool.parse("word", b"x", parser=parser)
            assert timed_out.ok is False
            assert timed_out.error == "parse_timeout"
            assert pool.snapshot()["running"] == 1  # worker still running

            second = asyncio.create_task(pool.parse("word", b"x", parser=parser))
            await _wait_until(lambda: pool.snapshot()["waiting"] == 1)
            assert pool.snapshot()["running"] == 1

            release.set()
            assert (await second).ok is True
            assert calls == 2
            await _wait_until(lambda: pool.snapshot()["running"] == 0)
        finally:
            pool.shutdown()

    asyncio.run(scenario())


def test_cancelled_caller_does_not_duplicate_or_leak_slot() -> None:
    async def scenario() -> None:
        pool = ParsePool(max_concurrency=1, queue_timeout_seconds=1.0, parse_timeout_seconds=3.0)
        release = threading.Event()
        calls = 0

        def parser(_kind, _data):
            nonlocal calls
            calls += 1
            release.wait(5)
            return ParseOutcome(True, "ok", None)

        try:
            task = asyncio.create_task(pool.parse("word", b"x", parser=parser))
            await _wait_until(lambda: pool.snapshot()["running"] == 1)

            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert calls == 1

            release.set()
            await _wait_until(lambda: pool.snapshot()["running"] == 0)
            # The slot is reusable; no duplicate worker was started.
            later = await pool.parse("word", b"y", parser=parser)
            assert later.ok is True
            assert calls == 2
        finally:
            pool.shutdown()

    asyncio.run(scenario())


def test_shutdown_rejects_new_parses() -> None:
    async def scenario() -> None:
        pool = ParsePool(max_concurrency=1)
        pool.shutdown()

        result = await pool.parse("word", b"x")
        assert result.ok is False
        assert result.error == "parse_failed"
        assert pool.snapshot()["running"] == 0
        assert pool.snapshot()["waiting"] == 0
        # Shutdown is idempotent; a second call must not raise.
        pool.shutdown()

    asyncio.run(scenario())


def test_shutdown_does_not_cancel_running_worker_or_admit_waiters() -> None:
    async def scenario() -> None:
        pool = ParsePool(max_concurrency=1, queue_timeout_seconds=5.0, parse_timeout_seconds=3.0)
        release = threading.Event()
        calls = 0

        def parser(_kind, _data):
            nonlocal calls
            calls += 1
            release.wait(5)
            return ParseOutcome(True, "ok", None)

        first = asyncio.create_task(pool.parse("word", b"x", parser=parser))
        await _wait_until(lambda: pool.snapshot()["running"] == 1)
        second = asyncio.create_task(pool.parse("word", b"x", parser=parser))
        await _wait_until(lambda: pool.snapshot()["waiting"] == 1)

        pool.shutdown()
        # The running worker is not falsely reported as stopped.
        assert pool.snapshot()["running"] == 1

        release.set()
        assert (await first).ok is True
        # The waiter acquired the slot after shutdown and must be refused
        # instead of submitting to the shut-down executor.
        waiter = await second
        assert waiter.ok is False
        assert waiter.error == "parse_failed"
        assert calls == 1
        await _wait_until(lambda: pool.snapshot()["running"] == 0)
        assert pool.snapshot()["waiting"] == 0

    asyncio.run(scenario())
