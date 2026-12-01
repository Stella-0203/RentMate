"""Read one contract file from a multipart body.

Boundary parsing is Starlette's ``MultiPartParser`` (python-multipart).
This module adds the limits that parser does not provide: the whole request
body is capped while it is read, and ``filename*`` is honored when a client
sends it beside or instead of ``filename``.
"""

from collections.abc import AsyncIterator
from tempfile import SpooledTemporaryFile
from urllib.parse import unquote

from starlette.datastructures import Headers, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from app.shared.errors import AppError

_TOO_LARGE = "文件超过大小限制"
_INVALID = "请求参数不正确"
_OVERHEAD = 65536
_FILE_FIELD = "file"


async def read_json_body(request, limit: int) -> bytes:
    """Read a JSON upload body without calling ``request.body()``."""

    _reject_declared_length(request, limit)
    return await _read_capped(request, limit + _OVERHEAD)


async def read_upload(request, limit: int) -> tuple[str, str | None, bytes]:
    """Return filename, part media type, and file bytes for the single ``file`` field."""

    content_type = request.headers.get("content-type", "")
    if not content_type.lower().startswith("multipart/form-data"):
        raise _invalid("required")
    _reject_declared_length(request, limit)
    parser = _SingleFileParser(
        request.headers,
        _capped_chunks(request, limit + _OVERHEAD),
        max_files=1,
        max_fields=0,
        max_part_size=limit + _OVERHEAD,
    )
    uploads: list[UploadFile] = []
    try:
        try:
            form = await parser.parse()
        except AppError:
            raise
        except MultiPartException as exc:
            raise _invalid("invalid") from exc
        uploads = [value for _name, value in form.multi_items() if isinstance(value, UploadFile)]
        found = [value for name, value in form.multi_items() if name == _FILE_FIELD and isinstance(value, UploadFile)]
        if len(found) != 1 or len(list(form.multi_items())) != 1:
            raise _invalid("invalid")
        upload = found[0]
        filename = upload.filename
        if not filename:
            raise _invalid("required")
        data = await upload.read()
        if len(data) > limit:
            raise AppError("PAYLOAD_TOO_LARGE", _TOO_LARGE)
        return filename, upload.content_type, data
    finally:
        for temporary in parser._files_to_close_on_error:
            temporary.close()
        for upload in uploads:
            await upload.close()


def _reject_declared_length(request, limit: int) -> None:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit + _OVERHEAD:
        raise AppError("PAYLOAD_TOO_LARGE", _TOO_LARGE)


async def _read_capped(request, ceiling: int) -> bytes:
    chunks: list[bytes] = []
    async for chunk in _capped_chunks(request, ceiling):
        chunks.append(chunk)
    return b"".join(chunks)


async def _capped_chunks(request, ceiling: int) -> AsyncIterator[bytes]:
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > ceiling:
            raise AppError("PAYLOAD_TOO_LARGE", _TOO_LARGE)
        if chunk:
            yield chunk


def _invalid(issue: str) -> AppError:
    return AppError("VALIDATION_FAILED", _INVALID, details=[{"field": _FILE_FIELD, "issue": issue}])


def _filename_star(header: bytes | None) -> str | None:
    if not header:
        return None
    text = header.decode("latin-1")
    token = "filename*="
    index = text.lower().find(token)
    if index < 0:
        return None
    raw = text[index + len(token) :].split(";", 1)[0].strip()
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        raw = raw[1:-1]
    if not raw:
        raise MultiPartException("invalid filename")
    charset, separator, encoded = raw.partition("''")
    if not separator:
        charset, encoded = "utf-8", raw
    try:
        name = unquote(encoded, encoding=charset or "utf-8", errors="strict")
    except (UnicodeDecodeError, LookupError, ValueError) as exc:
        raise MultiPartException("invalid filename") from exc
    if not name or "\x00" in name:
        raise MultiPartException("invalid filename")
    return name


def _decode_bytes(src: bytes, codec: str) -> str:
    try:
        return src.decode(codec or "utf-8")
    except (UnicodeDecodeError, LookupError):
        return src.decode("latin-1")


class _SingleFileParser(MultiPartParser):
    """Official multipart parser with ``filename*`` treated as the file name."""

    def on_headers_finished(self) -> None:
        from python_multipart.multipart import parse_options_header

        disposition, options = parse_options_header(self._current_part.content_disposition)
        try:
            self._current_part.field_name = _decode_bytes(options[b"name"], self._charset)
        except KeyError as exc:
            raise MultiPartException("missing content disposition name") from exc
        starred = _filename_star(self._current_part.content_disposition)
        if b"filename" in options or starred is not None:
            self._current_files += 1
            if self._current_files > self.max_files:
                raise MultiPartException("too many files")
            if starred is not None:
                filename = starred
            else:
                filename = _decode_bytes(options[b"filename"], self._charset)
            temporary = SpooledTemporaryFile(max_size=self.spool_max_size)
            self._files_to_close_on_error.append(temporary)
            self._current_part.file = UploadFile(
                file=temporary,  # type: ignore[arg-type]
                size=0,
                filename=filename,
                headers=Headers(raw=self._current_part.item_headers),
            )
            return
        self._current_fields += 1
        if self._current_fields > self.max_fields:
            raise MultiPartException("unexpected field")
        self._current_part.file = None
