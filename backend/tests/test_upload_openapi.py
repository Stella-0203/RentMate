"""Upload route OpenAPI requestBody contract (A-03)."""

from pathlib import Path

import yaml

from app.core.settings import Settings
from app.main import create_app

_UPLOAD_PATH = "/api/v1/properties/{pid}/materials"


def test_upload_openapi_request_body_matches_static_contract(tmp_path: Path) -> None:
    application = create_app(
        Settings(
            _env_file=None,
            database_url="postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate_test",
            storage_dir=str(tmp_path / "uploads"),
            llm_enabled=False,
            allowed_origins="http://testserver",
        )
    )
    spec = application.openapi()
    operation = spec["paths"][_UPLOAD_PATH]["post"]
    runtime_body = operation["requestBody"]
    assert runtime_body["required"] is True
    assert set(runtime_body["content"]) == {"multipart/form-data", "application/json"}

    multipart = runtime_body["content"]["multipart/form-data"]["schema"]
    assert multipart["required"] == ["file"]
    assert multipart["properties"]["file"] == {"type": "string", "format": "binary"}
    json_schema = runtime_body["content"]["application/json"]["schema"]
    assert json_schema["required"] == ["content_text"]
    assert json_schema["properties"]["content_text"] == {
        "type": "string",
        "maxLength": 20000,
    }
    assert json_schema["properties"]["original_filename"] == {
        "type": "string",
        "maxLength": 200,
    }

    root = Path(__file__).resolve().parents[2]
    static = yaml.safe_load((root / "API_OPENAPI_V1.yaml").read_text("utf-8"))
    assert runtime_body == static["paths"]["/properties/{pid}/materials"]["post"]["requestBody"]
