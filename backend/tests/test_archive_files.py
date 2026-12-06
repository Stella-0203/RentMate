"""PDF, DOCX, and multipart limits for material upload."""

import asyncio
import io
import uuid
from tempfile import SpooledTemporaryFile

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import text
from starlette.datastructures import Headers

from app.core.settings import Settings
from app.main import create_app
from app.modules.archive.parse import parse_text
from app.modules.archive.uploads import read_upload
from app.modules.planning.models import RentalPlan
from app.modules.property.models import Property
from app.shared.errors import AppError
from test_materials import _DOCX_MIME, _api, _csrf, _open, _register, _seed_app

_PDF_MIME = "application/pdf"


def test_digital_pdf_and_docx_extract_text() -> None:
    pdf = parse_text("pdf", _text_pdf("Hello PDF"))
    assert pdf.ok is True
    assert pdf.text is not None
    assert "Hello PDF" in pdf.text
    assert pdf.error is None

    word = parse_text("word", _docx_with_table())
    assert word.ok is True
    assert word.text is not None
    assert "Rent paragraph" in word.text
    assert "cell-a" in word.text
    assert "cell-b" in word.text


def test_unreadable_pdf_and_docx_stay_failed() -> None:
    for payload in (
        _image_only_pdf(),
        _encrypted_pdf(),
        b"%PDF-1.4\nthis is not a pdf body",
        _blank_pdf(),
        _empty_docx(),
    ):
        kind = "pdf" if payload.startswith(b"%PDF") else "word"
        outcome = parse_text(kind, payload)
        assert outcome.ok is False
        assert outcome.error == "parse_failed"
        assert outcome.text is None


def test_upload_keeps_failed_pdf_and_extracts_real_documents(tmp_path) -> None:
    with _api(tmp_path) as client:
        owner = _register(client)
        _plan_id, property_id = _seed_app(client.app, owner)
        headers = _csrf(client, owner)
        broken = b"%PDF-1.4\nbroken"
        failed = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("broken.pdf", broken, _PDF_MIME)},
            headers=headers,
        )
        assert failed.status_code == 202
        failed_body = failed.json()
        assert failed_body["material"]["parse_status"] == "parse_failed"
        assert failed_body["job"] is None
        failed_id = failed_body["material"]["id"]
        stored = client.get(f"/api/v1/materials/{failed_id}/content", headers=headers)
        assert stored.status_code == 200
        assert stored.content == broken
        with _open(client.app) as session:
            row = session.execute(
                text("SELECT parsed_text, storage_key IS NOT NULL FROM materials WHERE id = :id"),
                {"id": failed_id},
            ).one()
        assert row[0] is None
        assert row[1] is True

        pdf_bytes = _text_pdf("Hello PDF")
        uploaded = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("note.pdf", pdf_bytes, _PDF_MIME)},
            headers=headers,
        )
        assert uploaded.status_code == 202
        body = uploaded.json()
        assert body["material"]["parse_status"] == "parsed"
        assert body["job"]["task_type"] == "extract_material"
        content = client.get(f"/api/v1/materials/{body['material']['id']}/content", headers=headers)
        assert content.content == pdf_bytes
        assert _parsed_text(client.app, body["material"]["id"]) == "Hello PDF"

        docx_bytes = _docx_with_table()
        word = client.post(
            f"/api/v1/properties/{property_id}/materials",
            files={"file": ("note.docx", docx_bytes, _DOCX_MIME)},
            headers=headers,
        )
        assert word.status_code == 202
        word_body = word.json()
        assert word_body["material"]["parse_status"] == "parsed"
        assert word_body["job"]["task_type"] == "extract_material"
        word_content = client.get(
            f"/api/v1/materials/{word_body['material']['id']}/content",
            headers=headers,
        )
        assert word_content.content == docx_bytes
        parsed = _parsed_text(client.app, word_body["material"]["id"])
        assert "Rent paragraph" in parsed
        assert "cell-a" in parsed
        assert "cell-b" in parsed


def test_multipart_rejects_bad_bodies_without_leaving_files(monkeypatch) -> None:
    opened: list[SpooledTemporaryFile[bytes]] = []
    original = SpooledTemporaryFile

    class Tracking(original):  # type: ignore[type-arg,misc]
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            opened.append(self)

    monkeypatch.setattr("app.modules.archive.uploads.SpooledTemporaryFile", Tracking)
    boundary = "abc123"
    payload = b"hello\r\n--abc123-lookalike\r\n--abc12\r\nstill the file"
    good = _part(boundary, 'name="file"; filename="note.txt"', payload)
    filename, media, data = asyncio.run(
        read_upload(_request(f"multipart/form-data; boundary={boundary}", [good]), 1000)
    )
    assert filename == "note.txt"
    assert media == "text/plain"
    assert data == payload

    starred = _part(
        boundary,
        "name=\"file\"; filename=\"fallback.txt\"; filename*=UTF-8''%E7%A7%9F%E7%BA%A6.txt",
        b"utf8-name",
    )
    name, _media, body = asyncio.run(
        read_upload(
            _request(f"multipart/form-data; Boundary={boundary}", [starred]),
            1000,
        )
    )
    assert name == "租约.txt"
    assert body == b"utf8-name"

    cases = [
        _request("multipart/form-data", [b"no-boundary"]),
        _request("multipart/form-data; boundary=", [b"x"]),
        _request(f"multipart/form-data; boundary={boundary}", [_part(boundary, 'name="file"; filename="a.txt"', b"hi", close=False)]),
        _request(
            f"multipart/form-data; boundary={boundary}",
            [_part(boundary, 'name="file"', b"no-filename")],
        ),
        _request(
            f"multipart/form-data; boundary={boundary}",
            [
                _part(boundary, 'name="file"; filename="a.txt"', b"one", close=False)
                + b"\r\n"
                + _part(boundary, 'name="file"; filename="b.txt"', b"two")
            ],
        ),
        _request(
            f"multipart/form-data; boundary={boundary}",
            [_part(boundary, 'filename="a.txt"', b"missing-name")],
        ),
    ]
    for request in cases:
        with pytest.raises(AppError) as caught:
            asyncio.run(read_upload(request, 1000))
        assert caught.value.code == "VALIDATION_FAILED"
        assert caught.value.http_status == 422
    assert opened
    assert all(item.closed for item in opened)


def test_body_limit_does_not_require_content_length() -> None:
    huge = _request(
        "multipart/form-data; boundary=abc",
        [
            _part("abc", 'name="file"; filename="big.txt"', b"", close=False),
            b"y" * 70000,
        ],
    )
    with pytest.raises(AppError) as caught:
        asyncio.run(read_upload(huge, 32))
    assert caught.value.code == "PAYLOAD_TOO_LARGE"

    early = _Request(
        [(b"content-type", b"multipart/form-data; boundary=abc"), (b"content-length", b"999999999")],
        [b"should-not-be-read"],
    )
    early.fail_if_read = True
    with pytest.raises(AppError) as declared:
        asyncio.run(read_upload(early, 32))
    assert declared.value.code == "PAYLOAD_TOO_LARGE"


def test_chunked_oversize_leaves_no_material_or_file() -> None:
    asyncio.run(_chunked_oversize())


def _parsed_text(app, material_id: str) -> str:
    with _open(app) as session:
        value = session.execute(
            text("SELECT parsed_text FROM materials WHERE id = :id"),
            {"id": material_id},
        ).scalar_one()
    assert isinstance(value, str)
    return value


def _text_pdf(text: str) -> bytes:
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=200)
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
    )
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _blank_pdf() -> bytes:
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _encrypted_pdf() -> bytes:
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(io.BytesIO(_text_pdf("Secret text")))
    writer = PdfWriter()
    writer.append(reader)
    writer.encrypt("secret")
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _image_only_pdf() -> bytes:
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=100, height=100)
    image = DecodedStreamObject()
    image.set_data(b"\xff\xd8\xff\xd9")
    image.update(
        {
            NameObject("/Type"): NameObject("/XObject"),
            NameObject("/Subtype"): NameObject("/Image"),
            NameObject("/Width"): NumberObject(1),
            NameObject("/Height"): NumberObject(1),
            NameObject("/ColorSpace"): NameObject("/DeviceGray"),
            NameObject("/BitsPerComponent"): NumberObject(8),
        }
    )
    image_ref = writer._add_object(image)
    content = DecodedStreamObject()
    content.set_data(b"q 100 0 0 100 0 0 cm /Im0 Do Q")
    page[NameObject("/Contents")] = writer._add_object(content)
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/XObject"): DictionaryObject({NameObject("/Im0"): image_ref})}
    )
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _docx_with_table() -> bytes:
    from docx import Document

    document = Document()
    document.add_paragraph("Rent paragraph")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "cell-a"
    table.cell(0, 1).text = "cell-b"
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _empty_docx() -> bytes:
    from docx import Document

    document = Document()
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _part(boundary: str, disposition: str, content: bytes, *, close: bool = True) -> bytes:
    head = (
        f"--{boundary}\r\n"
        f"Content-Disposition: form-data; {disposition}\r\n"
        "Content-Type: text/plain\r\n"
        "\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode() if close else b""
    return head + content + tail


class _Request:
    def __init__(self, headers: list[tuple[bytes, bytes]], chunks: list[bytes]) -> None:
        self.headers = Headers(raw=headers)
        self._chunks = chunks
        self.fail_if_read = False

    async def stream(self):
        if self.fail_if_read:
            raise AssertionError("body was read")
        for chunk in self._chunks:
            yield chunk


def _request(content_type: str, chunks: list[bytes]) -> _Request:
    return _Request([(b"content-type", content_type.encode())], chunks)


async def _chunked_oversize() -> None:
    application = create_app(
        Settings(
            _env_file=None,
            database_url=__import__("os").environ["DATABASE_URL"],
            storage_dir=__import__("tempfile").mkdtemp(),
            llm_enabled=False,
            allow_register=True,
            cookie_secure=False,
            max_upload_mb=1,
        )
    )
    transport = ASGITransport(app=application)
    async with application.router.lifespan_context(application):
        await _post_chunked(application, transport)


async def _post_chunked(application, transport) -> None:
    async with httpx.AsyncClient(transport=transport, base_url="http://test", headers={"Origin": "http://testserver"}) as client:
        email = f"m04-{uuid.uuid4().hex}@example.com"
        registered = await client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": "demo12345", "display_name": "Stella"},
        )
        assert registered.status_code == 200
        logged = await client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": "demo12345"},
        )
        assert logged.status_code == 200
        user_id = uuid.UUID(registered.json()["id"])
        plan = RentalPlan(user_id=user_id, name="plan")
        session = application.state.session_factory()
        try:
            session.add(plan)
            session.flush()
            prop = Property(plan_id=plan.id, name="room")
            session.add(prop)
            session.commit()
            property_id = prop.id
        finally:
            session.close()
        token = client.cookies.get("csrf_token")
        assert token
        boundary = "chunked-boundary"
        filler = b"x" * (1024 * 1024 + 65536 + 32)

        async def chunks():
            yield (
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="file"; filename="big.txt"\r\n'
                "Content-Type: text/plain\r\n\r\n"
            ).encode()
            yield filler
            yield f"\r\n--{boundary}--\r\n".encode()

        response = await client.post(
            f"/api/v1/properties/{property_id}/materials",
            content=chunks(),
            headers={"content-type": f"multipart/form-data; boundary={boundary}", "x-csrf-token": token},
        )
        assert response.status_code == 413
        assert response.json()["code"] == "PAYLOAD_TOO_LARGE"
        check = application.state.session_factory()
        try:
            count = check.execute(text("SELECT count(*) FROM materials WHERE title = 'big.txt'")).scalar_one()
            assert count == 0
        finally:
            check.close()
        root = application.state.settings.storage_path
        assert [path for path in root.rglob("*") if path.is_file()] == []
        from test_materials import _purge

        cleanup = application.state.session_factory()
        try:
            _purge(cleanup)
            cleanup.commit()
        finally:
            cleanup.close()
