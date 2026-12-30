import base64
import hashlib
import io
import json
from dataclasses import replace
from unittest.mock import patch

import httpx
import pytest
from pypdf import PdfReader

from backend.app.security import inspect_and_sanitize
from backend.app.config import Settings
from evaluation.benchmark import cases, DATASET_VERSION
from evaluation.documents import materialize
from evaluation.reporting import summarize, compare
from evaluation.runner import run_case, clean_bytes, oracle_stage
from evaluation.scoring import same_field, stable_code


@pytest.fixture(scope="module")
def generated(tmp_path_factory):
    return materialize(tmp_path_factory.mktemp("dataset"), cases())


def config(tmp_path):
    # Even if the operator has configured a real workspace, the evaluator uses
    # private temporary paths and never changes these sentinel files.
    db = tmp_path / "production.sqlite"
    db.write_bytes(b"sentinel database; must never be opened")
    uploads = tmp_path / "production-uploads"
    uploads.mkdir()
    (uploads / "marker").write_text("keep")
    return replace(Settings.from_env(), database_path=db, upload_dir=uploads, gemini_api_key="not-a-real-key",
                   gemini_model="test-model", mock_mode=False, gemini_review_enabled=True, email_delivery="smtp")


def metadata(selected, manifest, mode="offline", bulk=False):
    return {"dataset_version": DATASET_VERSION, "dataset_fingerprint": manifest["fingerprint"], "mode": mode,
            "selected_cases": [c.id for c in selected], "expected_verification_steps": sum(1+len(c.revisions) for c in selected),
            "model": None if mode == "offline" else "test-model", "bulk": bulk}


def test_fixtures_valid_and_repeatable(generated, tmp_path):
    artifacts, manifest = generated
    other, repeat = materialize(tmp_path, cases())
    assert len(cases()) == 20 and len(artifacts) == 145
    assert manifest["fingerprint"] == repeat["fingerprint"]
    assert {a.sha256 for a in artifacts.values()} == {a.sha256 for a in other.values()}
    for a in artifacts.values():
        safe = inspect_and_sanitize(a.path.name, a.content, max_bytes=10*1024*1024,
                                   max_pdf_pages=100, max_image_pixels=20_000_000)
        if a.media_type == "application/pdf":
            extracted = PdfReader(io.BytesIO(safe.content), strict=True).pages[0].extract_text()
            assert "SYNTHETIC BENCHMARK" in extracted
            # Known critical printed values really are present in the test PDF.
            for k, value in a.document.fields.items():
                if k not in {"pan", "gstin", "gstins", "cin", "ifsc", "account_number", "udyam_number"}:
                    continue
                for label in value if isinstance(value, list) else [value]:
                    if label is not None:
                        assert label in extracted


def test_scoring_preserves_critical_values_and_types():
    assert same_field("account_number", "000123456", "000123456")
    assert not same_field("account_number", "000123456", "123456")
    assert not same_field("account_number", "000123456", 123456)
    assert same_field("is_msme", False, False)
    assert not same_field("is_msme", False, 0)
    assert not same_field("is_msme", False, None)
    assert same_field("pan", None, None)
    assert not same_field("pan", None, "ZZZCZ1234Z")
    assert same_field("gstins", ["one", "two"], ["two", "one"])
    assert stable_code("document_pan_match_abcdef", {"abcdef": "company_pan"}) == "document_pan_match@company_pan"


def test_offline_uses_real_api_revisions_without_touching_configured_workspace(generated, tmp_path):
    artifacts, manifest = generated
    env = config(tmp_path)
    selected = [c for c in cases() if c.id in {"TC_001", "TC_012", "TC_013", "TC_019", "TC_020"}]
    records = [run_case(c, artifacts, env, "offline") for c in selected]
    assert all(r["error"] is None and r["provider_requests"] == [] for r in records)
    assert all(r["passed"] for r in records)
    assert records[1]["steps"][0]["rules"]["decision"]["expected"] == "approved"
    summary = summarize(records, metadata(selected, manifest))
    assert summary["metrics"]["live_classification"] is None
    assert summary["metrics"]["live_critical_field_extraction"] is None
    assert summary["performance"]["provider_http_requests"] == 0
    assert summary["verification_steps"] == {"completed": 8, "planned": 8}
    assert env.database_path.read_bytes() == b"sentinel database; must never be opened"
    assert (env.upload_dir / "marker").read_text() == "keep"
    assert compare(summary, summary)["regressions"] == []
    changed = {**summary, "metadata": {**summary["metadata"], "mode": "live"}}
    with pytest.raises(ValueError, match="mode"):
        compare(summary, changed)


def mock_http(handler):
    original = httpx.AsyncClient.__init__
    def init(client, *args, **kwargs):
        kwargs.update(transport=httpx.MockTransport(handler), trust_env=False)
        original(client, *args, **kwargs)
    return patch.object(httpx.AsyncClient, "__init__", init)


def test_live_path_instruments_provider_and_scores_actual_parsed_response(generated, tmp_path):
    # Test the live harness without sending real requests. This is a transport
    # stub, not a measurement of Gemini quality.
    artifacts, manifest = generated
    env = config(tmp_path)
    selected = [next(c for c in cases() if c.id == "TC_014")]
    truth = {}
    for (cid, _, _), artifact in artifacts.items():
        if cid == selected[0].id:
            truth[hashlib.sha256(clean_bytes(artifact, env)).hexdigest()] = oracle_stage(artifact)

    def transport(request):
        assert str(request.url).endswith(":generateContent")
        payload = json.loads(request.content)
        if len(payload["contents"][0]["parts"]) > 1:
            data = base64.b64decode(payload["contents"][0]["parts"][1]["inlineData"]["data"])
            stage = truth[hashlib.sha256(data).hexdigest()]
            parsed = {k: stage[k] for k in ("classification", "extracted_fields", "signals", "needs_human_review")}
            body = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(parsed)}]}}],
                    "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15}}
        else:
            assert payload["generationConfig"] == {"maxOutputTokens": 1200, "responseMimeType": "application/json"}
            text = json.dumps({"issues": [], "communication_style":"concise"})
            body = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": text}]}}]}
        return httpx.Response(200, request=request, json=body)

    with mock_http(transport):
        record = run_case(selected[0], artifacts, env, "live", bulk=True)
    assert record["error"] is None, record
    assert record["passed"]
    summary = summarize([record], metadata(selected, manifest, "live", True))
    assert summary["metrics"]["live_classification"]["rate"] == 1
    assert summary["metrics"]["live_signature_stamp_cheque_signals"]["rate"] == 1
    assert summary["metrics"]["live_bulk_classification"]["total"] == 7
    assert summary["performance"]["provider_requests_by_endpoint"] == {"generateContent": 15}
    assert summary["performance"]["observed_input_tokens"] == 140
    assert summary["performance"]["input_token_usage_response_count"] == 14


def test_live_provider_outage_is_not_scored_as_success(generated, tmp_path, monkeypatch):
    async def no_wait(delay):
        pass
    monkeypatch.setattr("backend.app.gemini._wait_before_retry", no_wait)
    artifacts, manifest = generated
    env = config(tmp_path)
    selected = [cases()[0]]

    def transport(request):
        return httpx.Response(503, request=request, json={})

    with mock_http(transport):
        record = run_case(selected[0], artifacts, env, "live")
    assert record["error"] is None and not record["passed"]
    summary = summarize([record], metadata(selected, manifest, "live"))
    assert summary["performance"]["provider_http_requests"] == 21
    assert summary["performance"]["provider_http_failures"] == 21
    assert summary["performance"]["extraction_transport_retries"] == 14
    assert summary["performance"]["targeted_rereads"] == 0
    assert summary["performance"]["extraction_diagnostics"] == {"http_503": 7}
    assert summary["metrics"]["live_classification"]["rate"] == 0
    assert summary["metrics"]["live_critical_field_extraction"]["rate"] == 0
