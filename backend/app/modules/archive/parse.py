"""Synchronous text extraction for text, PDF, and Word materials.

Format checks stay in ``files.py``. This module only reads bytes that already
passed those checks. Library errors stay inside the process; callers receive
``parse_failed`` or ``parse_timeout``.
"""

import io
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

_PARSE_TIMEOUT_SECONDS = 15


class _Unreadable(Exception):
    """The file has no usable text. The message is never returned to the client."""


@dataclass(frozen=True)
class ParseOutcome:
    ok: bool
    text: str | None
    error: str | None


def parse_text(material_type: str, data: bytes) -> ParseOutcome:
    if material_type == "text":
        return ParseOutcome(True, data.decode("utf-8"), None)
    if material_type == "pdf":
        return _run(_parse_pdf, data)
    if material_type == "word":
        return _run(_parse_docx, data)
    return ParseOutcome(False, None, "parse_failed")


def _run(parser, data: bytes) -> ParseOutcome:
    pool = ThreadPoolExecutor(max_workers=1)
    future = pool.submit(parser, data)
    try:
        text = future.result(timeout=_PARSE_TIMEOUT_SECONDS)
    except TimeoutError:
        return ParseOutcome(False, None, "parse_timeout")
    except Exception:
        return ParseOutcome(False, None, "parse_failed")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    if text is None or not str(text).strip():
        return ParseOutcome(False, None, "parse_failed")
    return ParseOutcome(True, text, None)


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
