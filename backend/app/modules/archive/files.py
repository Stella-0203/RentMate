"""Filename, size, and content checks for material uploads.

PNG and JPEG are recognized as image materials. This module does not store
files or write database rows.
"""

from pathlib import PurePosixPath

from app.shared.errors import AppError

_EXTENSIONS = {
    ".txt": "text",
    ".md": "text",
    ".pdf": "pdf",
    ".docx": "word",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
}
_MIME = {
    "text": "text/plain",
    "pdf": "application/pdf",
    "word": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "image/png": "image/png",
    "image/jpeg": "image/jpeg",
}
_PNG = b"\x89PNG\r\n\x1a\n"
_JPEG = b"\xff\xd8\xff"
_PDF = b"%PDF-"
_ZIP = b"PK\x03\x04"
_GENERIC_MIME = {"", "application/octet-stream"}


class UploadRejected(Exception):
    """A file failed a contract check. The route turns this into AppError."""

    def __init__(self, code: str, field: str) -> None:
        self.code = code
        self.field = field
        super().__init__(code)


def extension_of(filename: str) -> str:
    suffix = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
    return suffix


def material_type_for_extension(suffix: str) -> str | None:
    return _EXTENSIONS.get(suffix)


def display_name(filename: str) -> str:
    """Return a single path segment. Directory separators and parent segments are rejected."""

    raw = filename.replace("\x00", "").strip()
    if not raw or "/" in raw or "\\" in raw or ".." in raw or ":" in raw:
        raise UploadRejected("VALIDATION_FAILED", "filename")
    base = raw
    cleaned = []
    for char in base:
        if char.isalnum() or char in "._-":
            cleaned.append(char)
        else:
            cleaned.append("_")
    name = "".join(cleaned).strip("._")
    if not name or ".." in name:
        raise UploadRejected("VALIDATION_FAILED", "filename")
    return name[:120]


def storage_name(material_id: str, filename: str) -> str:
    """Relative key under the storage root. The root is already the uploads directory."""

    safe = display_name(filename)
    return f"{material_id}/{material_id}_{safe}"


def mime_for(material_type: str, suffix: str) -> str:
    if material_type == "image":
        return "image/png" if suffix == ".png" else "image/jpeg"
    return _MIME[material_type]


def check_size(size: int, limit: int) -> None:
    if size > limit:
        raise UploadRejected("PAYLOAD_TOO_LARGE", "file")


def check_upload(filename: str, declared_type: str | None, data: bytes, limit: int) -> tuple[str, str, str]:
    """Return material type, safe display name, and mime after content checks."""

    check_size(len(data), limit)
    if not data:
        raise UploadRejected("UNSUPPORTED_FORMAT", "file")
    suffix = extension_of(filename)
    material_type = material_type_for_extension(suffix)
    if material_type is None:
        raise UploadRejected("UNSUPPORTED_FORMAT", "file")
    name = display_name(filename)
    if not name.lower().endswith(suffix):
        raise UploadRejected("VALIDATION_FAILED", "filename")
    _check_declared_type(declared_type, material_type, suffix)
    if not _matches_content(material_type, suffix, data):
        raise UploadRejected("UNSUPPORTED_FORMAT", "file")
    return material_type, name, mime_for(material_type, suffix)


def reject(exc: UploadRejected) -> AppError:
    if exc.code == "VALIDATION_FAILED":
        return AppError("VALIDATION_FAILED", "请求参数不正确", details=[{"field": exc.field, "issue": "invalid"}])
    if exc.code == "PAYLOAD_TOO_LARGE":
        return AppError("PAYLOAD_TOO_LARGE", "文件超过大小限制")
    if exc.code == "UNSUPPORTED_FORMAT":
        return AppError("UNSUPPORTED_FORMAT", "不支持的文件格式")
    return AppError("VALIDATION_FAILED", "请求参数不正确", details=[{"field": exc.field, "issue": "invalid"}])


def _check_declared_type(declared_type: str | None, material_type: str, suffix: str) -> None:
    if declared_type is None:
        return
    declared = declared_type.split(";", 1)[0].strip().lower()
    if declared in _GENERIC_MIME:
        return
    expected = mime_for(material_type, suffix)
    if declared != expected:
        raise UploadRejected("UNSUPPORTED_FORMAT", "file")


def _matches_content(material_type: str, suffix: str, data: bytes) -> bool:
    if material_type == "image":
        if suffix == ".png":
            return data.startswith(_PNG)
        return data.startswith(_JPEG)
    if material_type == "pdf":
        return data.startswith(_PDF)
    if material_type == "word":
        return _is_docx(data)
    return _is_text(data)


def _is_text(data: bytes) -> bool:
    if data.startswith((_PNG, _JPEG, _PDF, _ZIP)):
        return False
    if b"\x00" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _is_docx(data: bytes) -> bool:
    if not data.startswith(_ZIP):
        return False
    import io
    import zipfile

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return "word/document.xml" in archive.namelist()
    except zipfile.BadZipFile:
        return False
