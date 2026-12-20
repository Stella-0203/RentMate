"""Synchronous document extraction plus a bounded async parse pool.

Format checks stay in ``files.py``. Library errors stay inside the process;
callers receive ``parse_failed`` or ``parse_timeout``. The async pool is the
only production parse path: it runs work on a dedicated, bounded executor so a
parse never blocks the event loop and never queues without a limit.
"""

from __future__ import annotations

import asyncio
import io
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable

_PARSE_TIMEOUT_SECONDS = 15.0
_DEFAULT_QUEUE_TIMEOUT_SECONDS = 5.0
_DEFAULT_MAX_CONCURRENCY = 2


class _Unreadable(Exception):
    """The file has no usable text. The message is never returned to the client."""


@dataclass(frozen=True)
class ParseOutcome:
    ok: bool
    text: str | None
    error: str | None


def parse_document(material_type: str, data: bytes) -> ParseOutcome:
    """Parse bytes without any concurrency management.

    This is the function executed by the parse pool. It never raises for
    library errors; callers distinguish success from ``parse_failed``.
    """

    if material_type == "text":
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return ParseOutcome(False, None, "parse_failed")
        if not text.strip():
            return ParseOutcome(False, None, "parse_failed")
        return ParseOutcome(True, text, None)
    if material_type == "pdf":
        return _run_sync(_parse_pdf, data)
    if material_type == "word":
        return _run_sync(_parse_docx, data)
    return ParseOutcome(False, None, "parse_failed")


def _run_sync(parser: Callable[[bytes], str], data: bytes) -> ParseOutcome:
    try:
        text = parser(data)
    except Exception:  # noqa: BLE001 - library errors become parse_failed
        return ParseOutcome(False, None, "parse_failed")
    if text is None or not str(text).strip():
        return ParseOutcome(False, None, "parse_failed")
    return ParseOutcome(True, text, None)


# Compatibility path for direct/sync callers and tests. Production uploads use
# ParsePool; this shared pool avoids creating one executor per call.
_SYNC_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rentmate-parse-sync")


def parse_text(material_type: str, data: bytes) -> ParseOutcome:
    """Synchronous compatibility wrapper with the historical 15 s limit."""

    if material_type == "text":
        return parse_document(material_type, data)
    future = _SYNC_POOL.submit(parse_document, material_type, data)
    try:
        return future.result(timeout=_PARSE_TIMEOUT_SECONDS)
    except TimeoutError:
        return ParseOutcome(False, None, "parse_timeout")


class ParsePool:
    """Process-level bounded parser.

    - At most ``max_concurrency`` parse threads exist.
    - Callers wait at most ``queue_timeout_seconds`` for a slot; over-limit
      callers receive ``parse_timeout`` instead of an unbounded queue.
    - A parse that exceeds ``parse_timeout_seconds`` returns ``parse_timeout``
      while its thread keeps running; the slot is released only when that
      thread actually finishes, so the global concurrency cap still holds.
    - Waiting for a slot is an event-loop await: no thread and no database
      connection is held by the caller.
    """

    def __init__(
        self,
        max_concurrency: int = _DEFAULT_MAX_CONCURRENCY,
        queue_timeout_seconds: float = _DEFAULT_QUEUE_TIMEOUT_SECONDS,
        parse_timeout_seconds: float = _PARSE_TIMEOUT_SECONDS,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be at least 1")
        self.max_concurrency = max_concurrency
        self.queue_timeout_seconds = queue_timeout_seconds
        self.parse_timeout_seconds = parse_timeout_seconds
        self._executor: ThreadPoolExecutor | None = None
        self._slots = asyncio.Semaphore(max_concurrency)
        self._running = 0
        self._waiting = 0
        self._closed = False

    def snapshot(self) -> dict[str, int]:
        """Current parse concurrency for tests/observability."""

        return {
            "max_concurrency": self.max_concurrency,
            "running": self._running,
            "waiting": self._waiting,
        }

    async def parse(
        self,
        material_type: str,
        data: bytes,
        parser: Callable[[str, bytes], ParseOutcome] = parse_document,
    ) -> ParseOutcome:
        if self._closed:
            return ParseOutcome(False, None, "parse_failed")

        self._waiting += 1
        try:
            try:
                await asyncio.wait_for(
                    self._slots.acquire(), timeout=self.queue_timeout_seconds
                )
            except TimeoutError:
                return ParseOutcome(False, None, "parse_timeout")
        finally:
            self._waiting -= 1

        if self._closed:
            self._slots.release()
            return ParseOutcome(False, None, "parse_failed")

        self._running += 1
        try:
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=self.max_concurrency,
                    thread_name_prefix="rentmate-parse",
                )
            loop = asyncio.get_running_loop()
            future = loop.run_in_executor(self._executor, parser, material_type, data)
        except Exception:
            self._running -= 1
            self._slots.release()
            if self._closed:
                return ParseOutcome(False, None, "parse_failed")
            raise

        future.add_done_callback(self._release_slot)
        try:
            # Shield the executor future: a request timeout/cancellation must not
            # pretend the worker thread stopped. The slot is released by the
            # callback only when the thread actually finishes.
            return await asyncio.wait_for(
                asyncio.shield(future), timeout=self.parse_timeout_seconds
            )
        except TimeoutError:
            return ParseOutcome(False, None, "parse_timeout")

    def _release_slot(self, _future: object) -> None:
        self._running -= 1
        self._slots.release()

    def shutdown(self) -> None:
        """Stop accepting parses and drop queued futures.

        Running threads cannot be interrupted safely; they are left to finish
        and the process exit will terminate them. The bounded executor means
        there are at most ``max_concurrency`` such threads.
        """

        self._closed = True
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)


def _parse_pdf(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        raise _Unreadable()
    pages: list[str] = []
    for page in reader.pages:
        pages.append(page.extract_text() or "")
    return "\n".join(pages)


def _parse_docx(data: bytes) -> str:
    from docx import Document

    document = Document(io.BytesIO(data))
    parts = [paragraph.text or "" for paragraph in document.paragraphs]
    for table in document.tables:
        try:
            parts.extend(_table_lines(table))
        except Exception:
            continue
    return "\n".join(parts)


def _table_lines(table) -> list[str]:
    lines: list[str] = []
    for row in table.rows:
        seen: set[int] = set()
        for cell in row.cells:
            identity = id(cell._tc)
            if identity in seen:
                continue
            seen.add(identity)
            lines.append(cell.text or "")
            for nested in cell.tables:
                lines.extend(_table_lines(nested))
    return lines
