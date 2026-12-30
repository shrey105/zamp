"""Separate vendor capability and reviewer access, with real lifecycle integration."""
import json

import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.validators import ALWAYS_REQUIRED_SLOTS
from backend.tests.auth_helpers import TEST_PASSWORD
from backend.tests.test_api import make_settings, sample_pdf
from backend.tests.test_vendor_declarations import FORM, fake_extract


def open_vendor(client):
    response = client.post("/api/vendor/session")
    assert response.status_code == 200
    assert "HttpOnly" in response.headers["set-cookie"]
    assert "SameSite=strict" in response.headers["set-cookie"]


def draft(client, label="Vendor", slots=ALWAYS_REQUIRED_SLOTS):
    response = client.post("/api/vendor/submissions/drafts")
    assert response.status_code == 201, response.text
    sid = response.json()["id"]
    files = [(slot, (f"{slot}.pdf", sample_pdf(f"{label} {slot}"), "application/pdf")) for slot in slots]
    response = client.put(f"/api/vendor/submissions/{sid}/draft", files=files,
                          data={"metadata_json":json.dumps({"declaration_source":"vendor_form"})})
    assert response.status_code == 200, response.text
    return sid


def test_vendor_and_reviewer_are_separate(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract",fake_extract(FORM))
    config = make_settings(tmp_path)
    with TestClient(create_app(config)) as vendor, TestClient(create_app(config)) as stranger:
        assert vendor.get("/api/vendor/submissions").status_code == 401
        open_vendor(vendor)
        open_vendor(stranger)
        sid = draft(vendor)
        other = draft(stranger, "Other", {"cbre_vendor_form"})
        assert [row["id"] for row in vendor.get("/api/vendor/submissions").json()["items"]] == [sid]
        assert vendor.get(f"/api/vendor/submissions/{other}").status_code == 404
        assert stranger.get(f"/api/vendor/submissions/{sid}").status_code == 404
        assert stranger.put(f"/api/vendor/submissions/{sid}/draft").status_code == 404
        assert stranger.post(f"/api/vendor/submissions/{sid}/verify").status_code == 404
        assert stranger.post(f"/api/vendor/submissions/{sid}/retry").status_code == 404
        for path in ["/api/submissions",f"/api/submissions/{sid}","/api/aop","/api/risk/assessments"]:
            assert vendor.get(path).status_code == 401
        assert vendor.post(f"/api/submissions/{sid}/override",json={}).status_code == 401
        assert vendor.post("/api/vendor/submissions/drafts",headers={"Origin":"https://evil.invalid"}).status_code == 403
        response=vendor.post(f"/api/vendor/submissions/{sid}/verify")
        assert response.status_code==202,response.text
        public=vendor.get(f"/api/vendor/submissions/{sid}").json()
        assert public["status"]=="approved"
        assert {e["stage"] for e in public["run_events"]} >= {"accepted","extraction","rule_matrix"}
        assert all("message" not in e for e in public["run_events"])
        assert not {"checks","audit","feedback","stage2_summary","rule_matrix","vendor_messages","duplicate_candidates"} & public.keys()
        assert all("stage2" not in doc and "preview_url" not in doc for doc in public["documents"])
        assert vendor.post(f"/api/vendor/submissions/{sid}/retry").status_code==409
        assert stranger.post("/api/auth/login",json={"password":TEST_PASSWORD}).status_code==200
        reviewer=stranger.get(f"/api/submissions/{sid}").json()
        assert reviewer["checks"] and reviewer["audit"] and reviewer["documents"][0]["stage2"]
        assert stranger.get(f"/api/vendor/submissions/{sid}").status_code==404
        token=vendor.cookies.get("zamp_vendor")
    with TestClient(create_app(config)) as reopened:
        reopened.cookies.set("zamp_vendor",token,path="/api/vendor")
        assert reopened.get(f"/api/vendor/submissions/{sid}").json()["status"]=="approved"


def test_vendor_bulk_response_omits_provider_diagnostics(tmp_path, monkeypatch):
    async def unavailable(files, config, msme):
        return {"missing_slots": ["coi"], "suggestions": [{
            "index": 0, "filename": "scan.pdf", "suggested_slot": "unknown",
            "assigned": False, "source": "unavailable", "error_code": "http_503",
            "message": "private diagnostic", "reason": "private diagnostic",
        }]}

    monkeypatch.setattr("backend.app.main.classify_bulk", unavailable)
    with TestClient(create_app(make_settings(tmp_path))) as client:
        open_vendor(client)
        result = client.post("/api/vendor/ingestion/classify",
                             files={"files": ("scan.pdf", sample_pdf("scan"), "application/pdf")})
        assert result.json()["suggestions"] == [{
            "index": 0, "filename": "scan.pdf", "suggested_slot": "unknown", "assigned": False,
        }]


@pytest.mark.parametrize("unavailable", [False, True])
def test_vendor_correction_and_history(tmp_path, monkeypatch, unavailable):
    async def missing_stamp(content,media_type,slot,**kwargs):
        result=await fake_extract(FORM)(content,media_type,slot,**kwargs)
        if slot=="bank_certificate":
            result["signals"]={**result["signals"],"stamp_present":None}
        return result
    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract",missing_stamp)
    monkeypatch.setattr("backend.app.resubmit_service.classify_and_extract",fake_extract(FORM, unavailable))
    with TestClient(create_app(make_settings(tmp_path))) as client:
        open_vendor(client)
        sid=draft(client)
        assert client.post(f"/api/vendor/submissions/{sid}/verify").status_code==202
        assert client.post("/api/auth/login",json={"password":TEST_PASSWORD}).status_code==200
        link=client.post(f"/api/submissions/{sid}/resubmit-link",json={"reviewer_name":"Reviewer","expires_in_days":7})
        assert link.status_code==200,link.text
        client.post("/api/auth/logout")
        public=client.get(f"/api/vendor/submissions/{sid}").json()
        assert public["correction"]["required_slots"]==["bank_certificate"]
        token=link.json()["token"]
        result=client.post(f"/api/resubmit/{token}?live=true",files={"bank_certificate":("fixed.pdf",sample_pdf("fixed"),"application/pdf")})
        assert result.status_code==202,result.text
        child=result.json()["child_submission_id"]
        receipt=client.get(f"/api/resubmit/{token}/receipt").json()
        if unavailable:
            assert receipt["processing_status"] == "technical_failure"
            assert "http_503" not in json.dumps(receipt)
            assert "technical_failures" not in receipt
            return
        assert receipt["processing_status"] == "complete"
        assert receipt["status"]=="approved" and receipt["run_events"]
        assert client.get(f"/api/vendor/submissions/{child}").json()["status"]=="approved"
        rows=client.get("/api/vendor/submissions").json()["items"]
        assert {r["id"] for r in rows}=={sid,child}
        assert client.get(f"/api/vendor/submissions/{sid}").json()["is_latest"] is False


def test_duplicate_does_not_disclose_other_vendor(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as client, TestClient(create_app(make_settings(tmp_path))) as other:
        open_vendor(client)
        open_vendor(other)
        sid=draft(client,"Same",{"cbre_vendor_form"})
        duplicate=draft(other,"Same",{"cbre_vendor_form"})
        result=other.post(f"/api/vendor/submissions/{duplicate}/verify")
        assert result.status_code==200,result.text
        assert result.json()=={"id":duplicate,"status":"duplicate_candidate"}
        public=other.get(f"/api/vendor/submissions/{duplicate}").json()
        assert public["duplicate_matches"]==[]
        assert sid not in json.dumps(public)


def test_vendor_technical_retry_reuses_successful_documents(tmp_path, monkeypatch):
    seen=[]
    async def interrupted(content,media_type,slot,**kwargs):
        seen.append(slot)
        return await fake_extract(FORM, unavailable=slot=="bank_certificate")(content,media_type,slot,**kwargs)
    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract", interrupted)
    with TestClient(create_app(make_settings(tmp_path))) as client:
        open_vendor(client)
        sid=draft(client)
        assert client.post(f"/api/vendor/submissions/{sid}/verify").status_code==202
        public=client.get(f"/api/vendor/submissions/{sid}").json()
        assert public["processing_status"]=="technical_failure"
        assert "correction" not in public
        assert len(seen)==7
        seen.clear()
        async def recovered(content,media_type,slot,**kwargs):
            seen.append(slot)
            return await fake_extract(FORM)(content,media_type,slot,**kwargs)
        monkeypatch.setattr("backend.app.lifecycle.classify_and_extract", recovered)
        retry=client.post(f"/api/vendor/submissions/{sid}/retry")
        assert retry.status_code==202,retry.text
        child=retry.json()["id"]
        assert child!=sid
        assert seen==["bank_certificate"]
        assert client.get(f"/api/vendor/submissions/{child}").json()["status"]=="approved"
        assert client.post(f"/api/vendor/submissions/{sid}/retry").status_code==409
