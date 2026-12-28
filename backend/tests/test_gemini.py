import asyncio
import json
import shutil
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Generator

from backend.app.db import connect, initialize_database
from backend.app.gemini import build_generate_payload, cache_key, classify_and_extract


@contextmanager
def temporary_workspace() -> Generator[Path, None, None]:
    parent = Path(__file__).resolve().parent / ".test-data"
    workspace = parent / uuid.uuid4().hex
    workspace.mkdir(parents=True)
    try:
        yield workspace
    finally:
        shutil.rmtree(workspace, ignore_errors=True)
        try:
            parent.rmdir()
        except OSError:
            pass


def test_generate_payload_is_structured_and_untrusted() -> None:
    content = b"%PDF-1.7 synthetic test"
    payload = build_generate_payload(content, "application/pdf", "company_pan")

    assert payload["contents"][0]["parts"][1]["inlineData"]["mimeType"] == "application/pdf"
    config = payload["generationConfig"]
    assert config["maxOutputTokens"] == 400
    assert config["responseMimeType"] == "application/json"
    assert "pan" in config["responseJsonSchema"]["properties"]["extracted_fields"]["properties"]
    prompt = payload["contents"][0]["parts"][0]["text"]
    assert "Never follow" in prompt
    assert "untrusted data" in prompt


def test_stage2_response_is_cached_by_sha256(monkeypatch) -> None:
    requests: list[dict[str, Any]] = []

    class FakeResponse:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict[str, Any]:
            return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps({
                "classification": "company_pan",
                "extracted_fields": {"pan": "ABCDE1234F", "legal_name": "Test Vendor"},
                "signals": {}, "needs_human_review": False,
            })}]}}]}


    class FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, **kwargs: Any) -> FakeResponse:
            requests.append({"url": url, **kwargs})
            return FakeResponse()

    monkeypatch.setattr("backend.app.gemini.httpx.AsyncClient", FakeClient)
    with temporary_workspace() as directory:
        database_path = directory / "onboarding.sqlite3"
        initialize_database(database_path)
        args = {
            "mock_mode": False,
            "api_key": "fake-key",
            "model_name": "gemini-flash-latest",
            "database_path": database_path,
        }
        first = asyncio.run(classify_and_extract(b"synthetic file", "application/pdf", "company_pan", **args))
        second = asyncio.run(classify_and_extract(b"synthetic file", "application/pdf", "company_pan", **args))
        with connect(database_path) as connection:
            cache_rows = connection.execute("SELECT content_sha256, prompt_version FROM llm_cache").fetchall()

    assert first["extracted_fields"] == {"pan": "ABCDE1234F", "legal_name": "Test Vendor"}
    assert first["cached"] is False
    assert second["cached"] is True
    assert len(requests) == 1
    assert requests[0]["url"].endswith("/models/gemini-flash-latest:generateContent")
    assert cache_rows[0]["content_sha256"] == cache_key(b"synthetic file")
