"""Regression coverage for document-only submission and extraction failures."""
import asyncio
import json
from dataclasses import replace

import httpx
import pytest
from backend.tests.auth_helpers import ReviewerClient as TestClient, TEST_PASSWORD

from backend.app.db import connect, initialize_database
from backend.app.gemini import classify_and_extract
from backend.app.main import create_app
from backend.app.validators import ALWAYS_REQUIRED_SLOTS, build_gstin
from backend.tests.test_api import make_settings, sample_pdf

NAME = "Synthetic Example Private Limited"
PAN = "ABCDE1234F"
GSTIN = build_gstin("27", PAN)
CIN = "U12345MH2020PTC123456"
BANK = {"bank_holder": NAME, "account_number": "001234567890", "ifsc": "ABCD0123456"}
FORM = {"legal_name": NAME, "pan": PAN, "gstins": [GSTIN], "cin": CIN,
        **BANK, "is_msme": False, "state_declared": "Maharashtra", "entity_type": "company"}
SUPPORT = {
    "coi": {"legal_name": NAME, "cin": CIN},
    "company_pan": {"legal_name": NAME, "pan": PAN},
    "gst_cert": {"legal_name": NAME, "gstin": GSTIN},
    "bank_certificate": BANK,
    "cancelled_cheque": BANK,
    "signed_agreement": {"legal_name": NAME},
}
SIGNALS = {"signature_present": True, "stamp_present": True, "cancelled_mark_present": True}


def fake_extract(form, unavailable=False):
    async def extract(content, media_type, slot, **kwargs):
        if unavailable:
            return {"classification": "unknown", "source": "unavailable", "available": False,
                    "needs_human_review": True, "extracted_fields": {}, "signals": {},
                    "error_code": "http_503", "http_status": 503, "message": "Gemini service is temporarily unavailable."}
        return {"classification": slot, "source": "gemini", "available": True,
                "needs_human_review": False, "extracted_fields": dict(form if slot == "cbre_vendor_form" else SUPPORT[slot]),
                "signals": SIGNALS}
    return extract


def submit(client, slots=ALWAYS_REQUIRED_SLOTS, **metadata):
    result = client.post("/api/submissions?live=true", data={"metadata_json": json.dumps({
        "declaration_source": "vendor_form", **metadata})},
        files={slot: (slot + ".pdf", sample_pdf(slot + str(metadata)), "application/pdf") for slot in slots})
    assert result.status_code == 202, result.text
    return client.get(f"/api/submissions/{result.json()['id']}").json()


@pytest.mark.parametrize("form,unavailable,status,expected_code", [
    (FORM, False, "approved", None),
    ({k: v for k, v in FORM.items() if k != "pan"}, False, "needs_review", "form_declarations_missing"),
    ({**FORM, "pan": "ZZZZZ9999Z"}, False, "rejected", "gstin_pan_link_1"),
    ({**FORM, "pan": "BAD"}, False, "rejected", "pan_format"),
    (FORM, True, "needs_review", "extraction_unavailable"),
    ({**FORM, "is_msme": True, "udyam_number": "UDYAM-MH-01-1234567"}, False, "incomplete", "required_documents"),
])
def test_pdf_declared_metadata(tmp_path, monkeypatch, form, unavailable, status, expected_code):
    monkeypatch.setattr("backend.app.pipeline.classify_and_extract", fake_extract(form, unavailable))
    with TestClient(create_app(make_settings(tmp_path))) as client:
        result = submit(client, pan="CLIENTDATA", legal_name_declared="Not trustworthy")
        assert result["status"] == status, result["rule_matrix"]
        metadata = result["metadata"]
        assert metadata["declaration_source"] == "vendor_form"
        checks = {c["code"]: c for c in result["rule_matrix"]}
        if expected_code:
            assert checks[expected_code]["status"] in ("fail", "review")
        if unavailable:
            assert "pan" not in metadata and "pan_format" not in checks
            assert "identity_name_match" not in checks and "bank_holder_match" not in checks
            assert len(checks["extraction_unavailable"]["evidence"]["documents"]) == 7
            assert all(e["status"] == "failed" for e in result["run_events"] if e["stage"] == "extraction")
            assert [c["code"] for c in checks.values() if c["status"] == "review"] == ["extraction_unavailable"]
        else:
            assert metadata["legal_name"] == NAME
            assert metadata["account_number"] == "001234567890"
            assert metadata["declaration_provenance"]["document_id"]
            assert metadata.get("pan") == form.get("pan")
            assert metadata["is_msme"] == form["is_msme"]


def test_internal_resubmission_reextracts_vendor_form(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.app.pipeline.classify_and_extract", fake_extract({**FORM, "pan": "BAD"}))
    with TestClient(create_app(make_settings(tmp_path))) as client:
        parent = submit(client)
        assert parent["status"] == "rejected"
        monkeypatch.setattr("backend.app.pipeline.classify_and_extract", fake_extract(FORM))
        child = submit(client, slots={"cbre_vendor_form"}, parent_submission_id=parent["id"])
        assert child["status"] == "approved", child["rule_matrix"]
        assert child["metadata"]["pan"] == PAN
        assert child["metadata"]["declaration_provenance"]["document_id"] != parent["metadata"]["declaration_provenance"]["document_id"]
        assert client.get(f"/api/submissions/{parent['id']}").json()["metadata"]["pan"] == "BAD"


@pytest.mark.parametrize("http_status,body,code", [
    (401, {}, "http_401"), (429, {}, "http_429"), (503, {}, "http_503"),
    (200, {"candidates": [{"finishReason": "MAX_TOKENS"}]}, "output_truncated"),
    (200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "not JSON"}]}}]}, "invalid_response"),
])
def test_provider_failure_bounded_retry_and_no_cache(tmp_path, monkeypatch, http_status, body, code):
    db = tmp_path / "db.sqlite"
    initialize_database(db)
    calls = []
    def respond(request):
        calls.append(request)
        return httpx.Response(http_status, json=body)
    original = httpx.AsyncClient
    monkeypatch.setattr("backend.app.gemini.httpx.AsyncClient",
                        lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs))
    async def no_wait(delay):
        pass
    monkeypatch.setattr("backend.app.gemini._wait_before_retry", no_wait)
    result = asyncio.run(classify_and_extract(b"sample", "application/pdf", "company_pan", mock_mode=False,
                         api_key="fake", model_name="gemini-3.1-flash-lite", database_path=db))
    assert result["source"] == "unavailable" and result["error_code"] == code
    assert len(calls) == (3 if http_status in {429,503} else 1)
    assert len(result["transport_attempts"]) == len(calls)
    assert calls[0].url.path.endswith("/models/gemini-3.1-flash-lite:generateContent")
    with connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM llm_cache").fetchone()[0] == 0


def test_health_checks_pdf_capability_and_does_not_use_cache(tmp_path, monkeypatch):
    calls = []
    def respond(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {
            "parts": [{"text": json.dumps({"classification": "unknown", "extracted_fields": {}, "signals": {}, "needs_human_review": True})}]}}]})
    original = httpx.AsyncClient
    monkeypatch.setattr("backend.app.gemini.httpx.AsyncClient",
                        lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs))
    with TestClient(create_app(replace(make_settings(tmp_path), mock_mode=False, gemini_api_key="fake"))) as client:
        for _ in range(2):
            response = client.post("/api/health/gemini")
            assert response.json()["ok"] is True
        assert len(calls) == 2
        assert calls[0]["contents"][0]["parts"][1]["inlineData"]["mimeType"] == "application/pdf"
        assert calls[0]["generationConfig"]["maxOutputTokens"] == 400
    with connect(tmp_path / "onboarding.sqlite3") as conn:
        assert conn.execute("SELECT COUNT(*) FROM llm_cache").fetchone()[0] == 0


def test_old_cache_version_is_not_used(tmp_path, monkeypatch):
    from backend.app.gemini import cache_key
    db = tmp_path / "db.sqlite"
    initialize_database(db)
    with connect(db) as conn:
        conn.execute("INSERT INTO llm_cache VALUES (?, ?, ?, ?, ?)",
                     (cache_key(b"sample"), "gemini-3.1-flash-lite", "submission-stage2-v3:company_pan",
                      json.dumps({"classification": "company_pan", "available": True, "needs_human_review": False,
                                  "extracted_fields": {"pan": "WRONG"}}), "2026-01-01"))
    calls = []
    def respond(request):
        calls.append(request)
        return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"text": json.dumps({"classification": "company_pan", "extracted_fields": {"pan": PAN, "legal_name": NAME},
                                  "signals": {}, "needs_human_review": False})}]}}]})
    original = httpx.AsyncClient
    monkeypatch.setattr("backend.app.gemini.httpx.AsyncClient",
                        lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs))
    args = dict(mock_mode=False, api_key="fake", model_name="gemini-3.1-flash-lite", database_path=db)
    result = asyncio.run(classify_and_extract(b"sample", "application/pdf", "company_pan", **args))
    assert result["extracted_fields"]["pan"] == PAN and not result["cached"]
    assert asyncio.run(classify_and_extract(b"sample", "application/pdf", "company_pan", **args))["cached"]
    assert len(calls) == 1


def test_targeted_reread_does_not_retry_provider_failure(tmp_path):
    from backend.app.extraction_service import extract_with_retries
    calls = []
    async def extract(content, media_type, slot, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return {"classification": slot, "available": True, "source": "gemini", "needs_human_review": False,
                    "extracted_fields": {"gstin": "unreadable"}}
        return {"classification": "unknown", "available": False, "source": "unavailable",
                "error_code": "http_503", "http_status": 503, "message": "Service unavailable"}
    result = asyncio.run(extract_with_retries(extract, {"slot": "gst_cert", "content": b"x",
                "media_type": "application/pdf"}, gst_budget=2, mock_mode=False,
                api_key="fake", model_name="test", database_path=tmp_path / "db.sqlite"))
    assert len(calls) == 2
    assert result["retry_count"] == 1 and result["retry_attempts"][0]["error_code"] == "http_503"


def test_timeout_then_success_and_retry_after(tmp_path, monkeypatch):
    db = tmp_path / "retry.sqlite"
    initialize_database(db)
    waits, calls = [], []
    async def record(delay):
        waits.append(delay)
    monkeypatch.setattr("backend.app.gemini._wait_before_retry", record)
    def respond(request):
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ReadTimeout("injected timeout", request=request)
        if len(calls) == 2:
            return httpx.Response(429, headers={"Retry-After":"6"}, json={})
        return httpx.Response(200,json={"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps({
            "classification":"company_pan","extracted_fields":{"legal_name":NAME,"pan":PAN},
            "signals":{},"needs_human_review":False})}]}}]})
    original = httpx.AsyncClient
    monkeypatch.setattr("backend.app.gemini.httpx.AsyncClient",
                        lambda **kw: original(transport=httpx.MockTransport(respond), **kw))
    kwargs = dict(mock_mode=False,api_key="fake",model_name="gemini-3.1-flash-lite",database_path=db)
    result = asyncio.run(classify_and_extract(b"sample","application/pdf","company_pan",**kwargs))
    assert result["available"] and len(calls) == 3
    assert 2 <= waits[0] <= 2.5 and waits[1] == 6
    assert [a.get("error_code") for a in result["transport_attempts"]] == ["timeout","http_429",None]
    cached = asyncio.run(classify_and_extract(b"sample","application/pdf","company_pan",**kwargs))
    assert cached["cached"] and cached["transport_attempts"] == [] and len(calls) == 3
