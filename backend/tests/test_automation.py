import asyncio
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from backend.tests.auth_helpers import ReviewerClient as TestClient, TEST_PASSWORD

from backend.app.automation_service import build_exception_report, process_followups
from backend.app.db import connect
from backend.app.extraction_service import extract_with_retries
from backend.app.main import create_app
from backend.app.validators import build_gstin
from backend.tests.test_api import make_settings, sample_pdf


def test_bulk_upload_suggestions_require_confirmation(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        response = client.post("/api/ingestion/classify", files=[
            ("files", ("company_pan.pdf", sample_pdf("pan"), "application/pdf")),
            ("files", ("other_pan.pdf", sample_pdf("pan2"), "application/pdf")),
            ("files", ("gst_cert.pdf", sample_pdf("gst"), "application/pdf")),
            ("files", ("unknown.pdf", sample_pdf("unknown"), "application/pdf")),
        ])
        assert response.status_code == 200, response.text
        result = response.json()
        assert [i["suggested_slot"] for i in result["suggestions"]] == ["company_pan", "company_pan", "gst_cert", "unknown"]
        assert [i["assigned"] for i in result["suggestions"]] == [True, False, True, False]
        assert all(i["needs_confirmation"] for i in result["suggestions"])
        assert "bank_certificate" in result["missing_slots"]
        assert "company_pan" not in result["missing_slots"]
        bad = client.post("/api/ingestion/classify", files={"files": ("bad.pdf", b"not pdf", "application/pdf")})
        assert bad.status_code == 400


def test_targeted_retry_budget_and_no_overwrite_of_valid_fields(tmp_path):
    gstin = build_gstin("27", "ABCDE1234F")
    calls = []

    async def fake(content, media_type, slot, **kwargs):
        calls.append(kwargs)
        return {"classification": slot, "source": "gemini", "available": True, "needs_human_review": False,
                "extracted_fields": {"gstin": gstin if kwargs.get("retry_attempt") else "unreadable",
                                     "legal_name": "Wrong name" if kwargs.get("retry_attempt") else "Original name"}}

    kwargs = dict(mock_mode=False, api_key="fake", model_name="test", database_path=tmp_path / "db.sqlite")
    item = {"slot": "gst_cert", "content": b"document", "media_type": "application/pdf"}
    result = asyncio.run(extract_with_retries(fake, item, gst_budget=1, **kwargs))
    assert len(calls) == 2
    assert calls[1]["focus"] == ("gstin",)
    assert result["extracted_fields"] == {"gstin": gstin, "legal_name": "Original name"}
    assert result["retry_count"] == 1
    assert result["retry_attempts"][0]["recovered_fields"] == ["gstin"]
    assert result["initial_retry_field_values"]["gstin"] == "unreadable"
    calls.clear()
    result = asyncio.run(extract_with_retries(fake, item, gst_budget=0, **kwargs))
    assert len(calls) == 1 and result["needs_human_review"] and result["unresolved_fields"] == ["gstin"]


def test_live_submission_outbox_followups_and_scoped_child(tmp_path, monkeypatch):
    settings = replace(make_settings(tmp_path), operations_email="ops@example.com")
    observed = []

    async def observe(content, media_type, slot, **kwargs):
        with connect(settings.database_path) as conn:
            row = conn.execute("SELECT * FROM submissions WHERE status='processing'").fetchone()
            assert row is not None
            assert conn.execute("SELECT 1 FROM run_events WHERE submission_id=? AND stage='extraction' AND status='running'",
                                (row["id"],)).fetchone()
            observed.append(slot)
        return {"classification": slot, "extracted_fields": {}, "signals": {}, "needs_human_review": True,
                "source": "mock", "available": False}

    monkeypatch.setattr("backend.app.pipeline.classify_and_extract", observe)
    monkeypatch.setattr("backend.app.resubmit_service.classify_and_extract", observe)
    with TestClient(create_app(settings)) as client:
        res = client.post("/api/submissions?live=true",
                          data={"metadata_json": json.dumps({"legal_name_declared": "Demo Vendor", "contact_email": "vendor@example.com"})},
                          files={"company_pan": ("pan.pdf", sample_pdf("pan"), "application/pdf")})
        assert res.status_code == 202, res.text
        assert res.json()["status"] == "processing"
        sid = res.json()["id"]
        detail = client.get(f"/api/submissions/{sid}").json()
        assert detail["status"] == "rejected"
        assert observed == ["company_pan"]
        assert [e["stage"] for e in detail["run_events"]] == [
            "accepted", "extraction", "rule_matrix", "exception_resolution", "vendor_communication"]
        assert all(e["status"] == "completed" and e["duration_ms"] >= 0 for e in detail["run_events"])
        assert detail["exception_report"]["source"] == "rules"
        link = detail["active_resubmit_link"]
        assert "gst_cert" in link["required_slots"]
        messages = detail["vendor_messages"]
        assert len(messages) == 1 and messages[0]["status"] == "simulated"
        assert link["url"] in messages[0]["body"]
        assert "not approved" in messages[0]["body"]
        created = datetime.now(timezone.utc)
        asyncio.run(process_followups(settings, created + timedelta(hours=49)))
        asyncio.run(process_followups(settings, created + timedelta(hours=50)))
        asyncio.run(process_followups(settings, created + timedelta(days=5, hours=1)))
        detail = client.get(f"/api/submissions/{sid}").json()
        assert {m["kind"] for m in detail["vendor_messages"]} == {"decision_rejected", "reminder", "escalation"}
        assert len(detail["vendor_messages"]) == 3

        files = [(slot, (f"{slot}.pdf", sample_pdf(slot), "application/pdf")) for slot in link["required_slots"]]
        child = client.post(f"/api/resubmit/{link['token']}?live=true", files=files)
        assert child.status_code == 202, child.text
        child_id = child.json()["child_submission_id"]
        child_detail = client.get(f"/api/submissions/{child_id}").json()
        assert child_detail["parent_submission_id"] == sid
        assert child_detail["status"] != "processing"
        assert child_detail["run_events"][0]["stage"] == "accepted"
        assert any(e["stage"] == "rule_matrix" for e in child_detail["run_events"])
        assert client.get(f"/api/resubmit/{link['token']}").status_code == 410


def test_exception_agent_cannot_change_decision_or_add_unknown_checks(tmp_path, monkeypatch):
    mock_settings = make_settings(tmp_path)
    with TestClient(create_app(mock_settings)) as client:
        seeded = client.post("/api/demo/seed").json()["submissions"]
        submission_id = next(s["id"] for s in seeded if s["status"] == "rejected")
        response = client.get(f"/api/submissions/{submission_id}").json()
        check = next(c for c in response["rule_matrix"] if c["status"] == "fail")

        async def draft(prompt, **kwargs):
            assert "check_code" in prompt
            return {"decision": "approved", "issues": [
                {"check_code": check["code"], "cause": "duplicate_detected", "explanation": "Possible duplicate.",
                 "recommended_action": "Review prior submission."},
                {"check_code": "invented", "cause": "unknown", "explanation": "Invented", "recommended_action": "Approve"}
            ]}

        monkeypatch.setattr("backend.app.automation_service.draft_aop_json", draft)
        config = replace(mock_settings, mock_mode=False, gemini_api_key="fake")
        report = asyncio.run(build_exception_report(config, submission_id))
        assert report["source"] == "gemini_advisory"
        assert not any(i["check_code"] == "invented" for i in report["issues"])
        assert client.get(f"/api/submissions/{submission_id}").json()["status"] == "rejected"
