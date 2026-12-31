"""End-to-end coverage of draft validation and repeated vendor corrections."""
import json

import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.tests.auth_helpers import TEST_PASSWORD
from backend.tests.test_api import make_settings, sample_pdf
from backend.tests.test_vendor_declarations import FORM, fake_extract
from backend.tests.test_vendor_portal import draft, open_vendor


def verify(client, sid):
    result = client.post(f"/api/vendor/submissions/{sid}/verify")
    assert result.status_code == 202, result.text
    return client.get(f"/api/vendor/submissions/{sid}").json()


def test_incomplete_address_can_be_saved_but_not_submitted(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as client:
        open_vendor(client)
        sid = draft(client)
        path = f"/api/vendor/submissions/{sid}"
        for address in ["a", "a@", "a@vendor."]:
            assert client.put(path+"/draft", data={"metadata_json":json.dumps({
                "declaration_source":"vendor_form", "contact_email":address})}).status_code == 200
            assert client.get(path).json()["metadata"]["contact_email"] == address
            result = client.post(path+"/verify")
            assert result.status_code == 422 and "valid contact email" in result.text
            assert "pydantic" not in result.text.lower()
        assert client.get(path).json()["status"] == "draft"


def test_four_corrections_scoped_to_same_case(tmp_path, monkeypatch):
    calls = []
    fixed = sample_pdf("signed")
    async def extract(content, media_type, slot, **kwargs):
        calls.append(slot)
        stage = await fake_extract(FORM)(content, media_type, slot, **kwargs)
        if slot == "signed_agreement":
            stage["signals"] = {**stage["signals"], "signature_present":content == fixed}
        return stage
    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract", extract)
    monkeypatch.setattr("backend.app.resubmit_service.classify_and_extract", extract)
    with TestClient(create_app(make_settings(tmp_path))) as client:
        open_vendor(client)
        sid = draft(client)
        current = verify(client, sid)
        assert len(calls) == 7
        previous = set()
        for attempt in range(4):
            assert current["workflow_status"] == "pending_resubmit"
            request = current["correction"]
            assert request["required_slots"] == ["signed_agreement"]
            assert "signature" in str(request["slot_reasons"])
            url = "/api" + request["url"]
            assert url not in previous
            previous.add(url)
            calls.clear()
            replacement = fixed if attempt == 3 else sample_pdf("still unsigned "+str(attempt))
            files = {"signed_agreement":("new.pdf", replacement, "application/pdf")}
            result = client.post(url+"?live=true", files=files)
            assert result.status_code == 202
            assert result.json()["docs_inherited_count"] == 6
            assert calls == ["signed_agreement"]
            assert client.post(url+"?live=true", files=files).status_code == 410
            parent = current
            current = client.get("/api/vendor/submissions/"+result.json()["child_submission_id"]).json()
            assert current["parent_submission_id"] == parent["id"]
            assert len(current["documents"]) == 7
            assert not current["duplicate_matches"]
            assert "correction" not in client.get("/api/vendor/submissions/"+parent["id"]).json()
        assert current["status"] == "approved"
        rows = client.get("/api/vendor/submissions").json()["items"]
        assert len(rows) == 5 and sum(r["is_latest"] for r in rows) == 1
        client.post("/api/auth/login",json={"password":TEST_PASSWORD})
        original = client.get("/api/submissions/"+sid).json()
        assert original["status"] == "rejected"
        assert original["latest_submission_id"] == current["id"]
        issue = original["exception_report"]["issues"][0]
        assert issue["actual"] == "Missing" and issue["sources"][0]["page"] == 1
        assert not issue["human_review"]


@pytest.mark.parametrize("problem", ["expiry", "unreadable", "stamp", "account", "invalid_account", "wrong_type"])
def test_vendor_routing(tmp_path, monkeypatch, problem):
    async def extract(content, media_type, slot, **kwargs):
        result = await fake_extract(FORM)(content, media_type, slot, **kwargs)
        if slot == "bank_certificate":
            fields = result["extracted_fields"]
            if problem == "expiry":
                fields["expiry_date"] = "2020-01-01"
            elif problem == "unreadable":
                fields.pop("ifsc")
            elif problem == "stamp":
                result["signals"] = {**result["signals"], "stamp_present":None}
            elif problem == "invalid_account":
                fields["account_number"] = "123"
            elif problem == "account":
                fields["account_number"] = "123450001111"
            else:
                result["classification"] = "company_pan"
        return result
    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract", extract)
    with TestClient(create_app(make_settings(tmp_path))) as client:
        open_vendor(client)
        sid = draft(client)
        result = verify(client, sid)
        assert "rule_matrix" not in result and "exception_report" not in result
        if problem == "account":
            assert "correction" not in result and result["workflow_status"] == "needs_review"
            client.post("/api/auth/login",json={"password":TEST_PASSWORD})
            detail = client.get("/api/submissions/"+sid).json()
            issue = next(i for i in detail["exception_report"]["issues"] if "account_match" in i["check_code"])
            assert issue["expected"] == FORM["account_number"] and issue["actual"] == "123450001111"
            assert issue["human_review"]
            assert client.post("/api/submissions/"+sid+"/resubmit-link",json={"reviewer_name":"QA"}).status_code == 200
            result = client.get("/api/vendor/submissions/"+sid).json()
            assert "123450001111" not in str(result) and FORM["account_number"] not in str(result)
            assert "1111" in str(result["correction"]["slot_reasons"])
        assert result["workflow_status"] == "pending_resubmit"
        assert result["correction"]["required_slots"] == ["bank_certificate"]


@pytest.mark.parametrize("bank_stamp_missing", [True, False])
def test_mixed_findings_allow_only_independent_corrections(tmp_path, monkeypatch, bank_stamp_missing):
    from backend.app.db import transaction
    fixed = sample_pdf("fixed signature")
    stamped = sample_pdf("stamped letter")
    async def extract(content, media_type, slot, **kwargs):
        result = await fake_extract(FORM)(content, media_type, slot, **kwargs)
        if slot == "bank_certificate":
            result["extracted_fields"]["account_number"] = "123450001111"
            result["signals"] = {**result["signals"], "stamp_present": not bank_stamp_missing or content == stamped}
        if slot == "signed_agreement":
            result["signals"] = {**result["signals"], "signature_present": content == fixed}
        return result
    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract", extract)
    monkeypatch.setattr("backend.app.resubmit_service.classify_and_extract", extract)
    config = make_settings(tmp_path)
    with TestClient(create_app(config)) as client:
        open_vendor(client)
        sid = draft(client)
        path = "/api/vendor/submissions/" + sid
        expected = ["bank_certificate", "signed_agreement"] if bank_stamp_missing else ["signed_agreement"]
        current = verify(client, sid)
        assert current["correction"]["required_slots"] == expected
        assert current["correction"]["review_pending"]
        # Reproduce a completed case from the previous routing logic without a token.
        with transaction(config.database_path) as db:
            db.execute("DELETE FROM resubmit_tokens WHERE submission_id=?", (sid,))
        original = client.get(path).json()
        assert original["workflow_status"] == "pending_resubmit"
        assert original["correction"]["required_slots"] == expected
        assert not original["correction"]["url"]
        with TestClient(create_app(config)) as other:
            open_vendor(other)
            assert other.post(path+"/correction").status_code == 404
        url = client.post(path+"/correction").json()["url"]
        assert client.post(path+"/correction").json()["url"] == url
        files = {key: ("fixed.pdf", stamped if key == "bank_certificate" else fixed, "application/pdf") for key in expected}
        result = client.post("/api"+url+"?live=true", files=files)
        assert result.status_code == 202
        child = client.get("/api/vendor/submissions/"+result.json()["child_submission_id"]).json()
        assert child["workflow_status"] == "needs_review" and "correction" not in child
        assert any("bank details disagree" in message for message in child["next_step_reasons"])
        assert client.post(path+"/correction").status_code == 409
