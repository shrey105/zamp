"""Persistent draft, case routing, authorized revisions, and scoped access regressions."""
import json
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.db import connect
from backend.app import gemini
from backend.app.main import create_app
from backend.tests.auth_helpers import ReviewerClient, TEST_PASSWORD
from backend.tests.test_api import make_settings, sample_pdf
from backend.tests.test_vendor_declarations import FORM, fake_extract
from backend.tests.test_security import credential_pdf
from backend.app.validators import ALWAYS_REQUIRED_SLOTS

FORM_BYTES = sample_pdf("Reusable vendor form lifecycle fixture")
META = {"declaration_source": "vendor_form"}


def saved(client, slots=ALWAYS_REQUIRED_SLOTS, form_content=FORM_BYTES):
    draft = client.post("/api/submissions/drafts").json()
    sid = draft["id"]
    files = [(slot,(f"{slot}.pdf", form_content if slot == "cbre_vendor_form" else sample_pdf(f"same vendor {slot}"),
                    "application/pdf")) for slot in slots]
    response = client.put(f"/api/submissions/{sid}/draft",data={"metadata_json":json.dumps(META)},files=files)
    assert response.status_code == 200, response.text
    return sid


def detail(client, sid):
    response = client.get(f"/api/submissions/{sid}")
    assert response.status_code == 200, response.text
    return response.json()


def run(client, sid):
    response = client.post(f"/api/submissions/{sid}/verify")
    assert response.status_code in {200,202}, response.text
    return detail(client,response.json()["id"])


def reopen(client, sid, mode="replace"):
    response = client.post(f"/api/submissions/{sid}/reopen",json={"mode":mode,"reason":"Review corrected evidence"})
    assert response.status_code == 200,response.text
    return response.json()


def test_password_required_and_session_survives_restart(tmp_path):
    settings=make_settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/submissions").status_code == 401
        assert client.get("/api/documents/missing/file").status_code == 401
        assert client.post("/api/submissions/drafts").status_code == 401
        assert client.get("/api/aop").status_code == 401
        assert client.post("/api/demo/seed").status_code == 401
        assert client.get("/api/resubmit/not-a-valid-token").status_code == 404
        assert client.post("/api/auth/login",json={"password":"wrong"}).status_code==401
        login=client.post("/api/auth/login",json={"password":TEST_PASSWORD})
        assert login.status_code==200
        assert "HttpOnly" in login.headers["set-cookie"] and "SameSite=strict" in login.headers["set-cookie"]
        assert client.post("/api/submissions/drafts",headers={"Origin":"https://evil.invalid"}).status_code==403
        sid=saved(client,{"cbre_vendor_form"})
        cookie=client.cookies.get("zamp_reviewer")
        before=detail(client,sid)
        assert before["status"]=="draft"
        assert client.get(before["documents"][0]["preview_url"]).content==FORM_BYTES
    with TestClient(create_app(settings)) as client:
        client.cookies.set("zamp_reviewer",cookie)
        assert client.get("/api/auth/session").json()["authenticated"]
        after=detail(client,sid)
        assert after["documents"] == before["documents"]
        assert client.get("/api/submissions?latest_only=true").json()["total"]==1
        assert client.post("/api/auth/logout").status_code==200
        assert client.get(f"/api/submissions/{sid}").status_code==401
    with TestClient(create_app(replace(settings,reviewer_password=""))) as client:
        assert not client.get("/api/auth/session").json()["configured"]
        assert client.get("/api/submissions").status_code==503


def test_same_case_rerun_reuses_files_but_reads_fresh(tmp_path, monkeypatch):
    calls=[]
    extractor=fake_extract(FORM)
    async def observe(content,media_type,slot,**kwargs):
        calls.append((slot,kwargs.get("force_extract")))
        return await extractor(content,media_type,slot,**kwargs)
    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract",observe)
    config=make_settings(tmp_path)
    with ReviewerClient(create_app(config)) as client:
        sid=saved(client)
        first=run(client,sid)
        assert first["status"]=="approved",first["rule_matrix"]
        assert first["case_id"]==sid and len(calls)==7
        assert client.post(f"/api/submissions/{sid}/reopen",json={"mode":"replace","reason":"change"}).status_code==409
        revision=reopen(client,sid,"rerun")
        rid=revision["id"]
        assert rid!=sid and detail(client,rid)["case_id"]==sid
        assert reopen(client,sid,"rerun")["id"]==rid  # no parallel child
        assert len(detail(client,rid)["documents"])==7
        result=run(client,rid)
        assert result["status"]=="approved",result["rule_matrix"]
        assert len(calls)==14 and all(force is True for _,force in calls[7:])
        assert detail(client,sid)["status"]=="approved"
        assert not detail(client,sid)["is_latest"]
        assert client.get("/api/submissions?latest_only=true").json()["total"]==1
        assert not any(c["status"]=="fail" for c in result["rule_matrix"])
        with connect(config.database_path) as connection:
            assert connection.execute("SELECT COUNT(DISTINCT storage_name) FROM documents").fetchone()[0]==7
        # Another initial application is flagged and linked to the current case,
        # not registered as an independent vendor and not sent to Gemini.
        duplicate=saved(client)
        dup=run(client,duplicate)
        assert dup["status"]=="duplicate_candidate"
        assert dup["duplicate_candidates"]==[{"case_id":sid,"submission_id":rid,"status":"approved","reasons":["same_vendor_form"]}]
        assert len(calls)==14
        assert not dup["vendor_messages"]
        assert client.post(f"/api/submissions/{duplicate}/reopen",json={"mode":"replace","reason":"try"}).status_code==409


@pytest.mark.parametrize("status",["draft","processing","needs_review","pending_resubmit","rejected","approved","processing_failed"])
def test_existing_status_routes_to_existing_case(tmp_path,status):
    config=make_settings(tmp_path)
    with ReviewerClient(create_app(config)) as client:
        first=saved(client,{"cbre_vendor_form"})
        with connect(config.database_path) as conn:
            conn.execute("UPDATE submissions SET status=? WHERE id=?",(status,first))
        repeated=saved(client,{"cbre_vendor_form"})
        candidate=run(client,repeated)
        assert candidate["status"]=="duplicate_candidate"
        assert candidate["duplicate_candidates"][0]["submission_id"]==first
        assert candidate["duplicate_candidates"][0]["status"]==status
        if status in {"processing","draft"}:
            assert reopen(client,first)["id"]==first
        elif status=="approved":
            assert client.post(f"/api/submissions/{first}/reopen",json={"mode":"replace","reason":"prevent duplicate"}).status_code==409
        else:
            assert reopen(client,first)["status"]=="draft"


def test_replace_one_document_preserves_evidence_and_prior_decision(tmp_path, monkeypatch):
    bad_form={**FORM,"pan":"BAD"}
    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract",fake_extract(bad_form))
    config=make_settings(tmp_path)
    with ReviewerClient(create_app(config)) as client:
        sid=saved(client)
        before=run(client,sid)
        assert before["status"]=="rejected"
        rid=reopen(client,sid)["id"]
        old=detail(client,rid)
        old_form=next(d for d in old["documents"] if d["slot"]=="cbre_vendor_form")
        response=client.put(f"/api/submissions/{rid}/draft",data={"metadata_json":json.dumps(META)},
            files={"cbre_vendor_form":("corrected.pdf",sample_pdf("corrected vendor form"),"application/pdf")})
        assert response.status_code==200,response.text
        calls=[]
        extractor=fake_extract(FORM)
        async def observe(content,media_type,slot,**kwargs):
            calls.append(slot)
            return await extractor(content,media_type,slot,**kwargs)
        monkeypatch.setattr("backend.app.lifecycle.classify_and_extract",observe)
        new=run(client,rid)
        assert new["status"]=="approved",new["rule_matrix"]
        assert calls==["cbre_vendor_form"]
        assert len(new["documents"])==7
        assert old_form["sha256"]!=next(d for d in new["documents"] if d["slot"]=="cbre_vendor_form")["sha256"]
        assert detail(client,sid)["metadata"]["pan"]=="BAD"
        assert detail(client,rid)["metadata"]["pan"]==FORM["pan"]
        assert new["stage2_summary"]["docs_inherited_count"]==6
        assert client.get(f"/api/submissions/{rid}/diff").status_code==200


def test_different_form_bytes_same_pan_are_flagged(tmp_path,monkeypatch):
    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract",fake_extract(FORM))
    with ReviewerClient(create_app(make_settings(tmp_path))) as client:
        first=run(client,saved(client))
        second=run(client,saved(client,form_content=sample_pdf("different filename and PDF bytes")))
        assert second["status"]=="duplicate_candidate"
        assert second["duplicate_candidates"][0]["submission_id"]==first["id"]
        assert "matching_pan" in second["duplicate_candidates"][0]["reasons"]


def test_failed_run_can_retry_with_persisted_files(tmp_path,monkeypatch):
    async def broken(*_a,**_kw): raise RuntimeError("interrupted")
    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract",broken)
    config=make_settings(tmp_path)
    with ReviewerClient(create_app(config)) as client:
        sid=saved(client)
        failed=run(client,sid)
        assert failed["status"]=="processing_failed" and len(failed["documents"])==7
    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract",fake_extract(FORM))
    with ReviewerClient(create_app(config)) as client:
        rid=reopen(client,sid,"rerun")["id"]
        new=run(client,rid)
        assert new["status"]=="approved" and new["case_id"]==sid


def test_scoped_vendor_token_only_accesses_own_receipt(tmp_path,monkeypatch):
    config=make_settings(tmp_path)
    async def missing_stamp(content,media_type,slot,**kwargs):
        result=await fake_extract(FORM)(content,media_type,slot,**kwargs)
        if slot=="bank_certificate":
            result["signals"]={**result["signals"],"stamp_present":None}
        return result
    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract",missing_stamp)
    monkeypatch.setattr("backend.app.resubmit_service.classify_and_extract",fake_extract(FORM))
    with ReviewerClient(create_app(config)) as client:
        sid=saved(client)
        parent=run(client,sid)
        assert parent["status"]=="needs_review"
        response=client.post(f"/api/submissions/{sid}/resubmit-link",json={"reviewer_name":"Reviewer","expires_in_days":7})
        assert response.status_code==200,response.text
        link=response.json()
        assert link["required_slots"]==["bank_certificate"]
        client.cookies.clear()
        assert client.get(f"/api/submissions/{sid}").status_code==401
        assert client.get(f"/api/resubmit/{link['token']}").status_code==200
        res=client.post(f"/api/resubmit/{link['token']}?live=true",files={"bank_certificate":("fixed.pdf",sample_pdf("bank fix"),"application/pdf")})
        assert res.status_code==202,res.text
        rid=res.json()["child_submission_id"]
        receipt=client.get(f"/api/resubmit/{link['token']}/receipt")
        assert receipt.status_code==200 and receipt.json()["status"]=="approved"
        assert client.get(f"/api/submissions/{rid}").status_code==401
        assert client.post(f"/api/resubmit/{link['token']}?live=true",files={"bank_certificate":("fixed.pdf",sample_pdf("other"),"application/pdf")}).status_code==410
        assert client.get("/api/resubmit/bad-token/receipt").status_code==404


def test_draft_conflicting_window_cannot_overwrite_newer_save(tmp_path):
    with ReviewerClient(create_app(make_settings(tmp_path))) as client:
        sid=saved(client,{"cbre_vendor_form"})
        old=detail(client,sid)
        data={"metadata_json":json.dumps(META),"expected_updated_at":old["updated_at"]}
        saved_result=client.put(f"/api/submissions/{sid}/draft",data=data,
            files={"company_pan":("new.pdf",sample_pdf("new evidence"),"application/pdf")})
        assert saved_result.status_code==200
        stale=client.put(f"/api/submissions/{sid}/draft",data={**data,"remove_slots_json":'["company_pan"]'})
        assert stale.status_code==409
        assert {d["slot"] for d in detail(client,sid)["documents"]}=={"company_pan","cbre_vendor_form"}


def test_replacement_content_credentials_upload_and_rerun(tmp_path, monkeypatch):
    config = make_settings(tmp_path)
    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract", fake_extract({**FORM, "pan": "BAD"}))
    with ReviewerClient(create_app(config)) as client:
        sid = saved(client)
        assert run(client, sid)["status"] == "rejected"
        rid = reopen(client, sid)["id"]
        old = detail(client, rid)
        metadata = {"metadata_json": json.dumps(META), "expected_updated_at": old["updated_at"]}
        unsafe = client.put(f"/api/submissions/{rid}/draft", data=metadata, files={
            "cbre_vendor_form": ("unsafe-form.pdf", credential_pdf(javascript=True), "application/pdf"),
        })
        assert unsafe.status_code == 400
        assert "unsafe-form.pdf (cbre_vendor_form)" in unsafe.json()["detail"]
        assert detail(client, rid)["documents"] == old["documents"]
        content = credential_pdf()
        correction = client.put(f"/api/submissions/{rid}/draft", data=metadata, files={
            "cbre_vendor_form": ("corrected-form.pdf", content, "application/pdf"),
        })
        assert correction.status_code == 200, correction.text
        monkeypatch.setattr("backend.app.lifecycle.classify_and_extract", fake_extract(FORM))
        result = run(client, rid)
        assert result["status"] == "approved"
        rerun_id = reopen(client, rid, "rerun")["id"]
        rerun = run(client, rerun_id)
        assert rerun["status"] == "approved" and rerun["case_id"] == sid
        form = next(d for d in rerun["documents"] if d["slot"] == "cbre_vendor_form")
        assert client.get(form["preview_url"]).content == content


def test_selective_recovery_preserves_successes_and_case(tmp_path, monkeypatch):
    calls = []
    config = make_settings(tmp_path)
    fail = True
    async def extract(content, media_type, slot, **kwargs):
        calls.append((slot, kwargs.get("force_extract")))
        return await fake_extract(FORM, unavailable=fail and slot == "bank_certificate")(content, media_type, slot, **kwargs)
    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract", extract)
    with ReviewerClient(create_app(config)) as client:
        sid = saved(client)
        before = run(client, sid)
        assert before["status"] == "needs_review"
        assert before["processing_status"] == "technical_failure"
        assert before["saved_document_count"] == 6
        assert [f["slot"] for f in before["technical_failures"]] == ["bank_certificate"]
        assert not before["vendor_messages"] and not before["active_resubmit_link"]
        assert len(calls) == 7
        fail = False
        rid = reopen(client, sid, "recover")["id"]
        draft = detail(client, rid)
        assert sum(d["is_inherited"] for d in draft["documents"]) == 6
        assert draft["pending_document_count"] == 1
        recovered = run(client, rid)
        assert calls[7:] == [("bank_certificate", True)]
        assert recovered["status"] == "approved"
        assert recovered["processing_status"] == "complete"
        assert recovered["saved_document_count"] == 7
        assert recovered["case_id"] == sid
        assert detail(client, sid)["documents"] == before["documents"]
        assert client.post(f"/api/submissions/{rid}/reopen",json={"mode":"recover","reason":"not needed"}).status_code == 409


def test_timeout_recovery_after_restart(tmp_path, monkeypatch):
    config = replace(make_settings(tmp_path), mock_mode=False, gemini_api_key="test-only")
    calls, attempts, waits = [], [], []

    async def timeout(*args):
        attempts.append(1)
        raise httpx.ReadTimeout("injected")

    async def wait(delay):
        waits.append(delay)

    async def extract(content, media_type, slot, **kwargs):
        calls.append((slot, kwargs["force_extract"]))
        if slot == "company_pan" and not kwargs["force_extract"]:
            return await gemini.classify_and_extract(content, media_type, slot, **kwargs)
        return await fake_extract(FORM)(content, media_type, slot, **kwargs)

    async def no_advisory(*args, **kwargs):
        return {}

    monkeypatch.setattr(gemini, "_generate_once", timeout)
    monkeypatch.setattr(gemini, "_wait_before_retry", wait)
    monkeypatch.setattr("backend.app.automation_service.draft_aop_json", no_advisory)
    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract", extract)
    with ReviewerClient(create_app(config)) as client:
        sid = saved(client)
        before = run(client, sid)
        assert len(attempts) == 3 and len(waits) == 2
        assert len(calls) == 7 and before["saved_document_count"] == 6
        failure, = before["technical_failures"]
        assert (failure["slot"], failure["error_code"], failure["attempt_count"]) == ("company_pan", "timeout", 3)
        assert not before["vendor_messages"] and not before["active_resubmit_link"]
        response = client.post(f"/api/submissions/{sid}/resubmit-link", json={"reviewer_name": "Reviewer"})
        assert response.status_code == 400 and "technical" in response.json()["detail"]
    with ReviewerClient(create_app(config)) as client:
        result = run(client, reopen(client, sid, "recover")["id"])
        assert calls[7:] == [("company_pan", True)]
        assert result["status"] == "approved" and result["saved_document_count"] == 7
        assert sum(d["is_inherited"] for d in result["documents"]) == 6
        assert detail(client, sid)["documents"] == before["documents"]


@pytest.mark.parametrize("missing", [False, True])
def test_document_uncertainty_keeps_one_review(tmp_path, monkeypatch, missing):
    async def extract(content, media_type, slot, **kwargs):
        result = await fake_extract(FORM)(content, media_type, slot, **kwargs)
        if slot == "company_pan":
            result["needs_human_review"] = True
            if missing:
                result["extracted_fields"].pop("pan")
        return result

    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract", extract)
    with ReviewerClient(create_app(make_settings(tmp_path))) as client:
        result = run(client, saved(client))
        assert result["status"] == "needs_review"
        review, = [c for c in result["rule_matrix"] if c["status"] == "review"]
        assert review["code"].startswith("evidence_fields_missing_" if missing else "stage2_review_")
        if missing:
            assert review["evidence"]["needs_human_review"]
            assert result["exception_report"]["requested_slots"] == ["company_pan"]


@pytest.mark.parametrize("direct_upload", [False, True])
def test_interruption_checkpoints_before_next_read(tmp_path, monkeypatch, direct_upload):
    config = make_settings(tmp_path)
    calls = []
    async def interrupted(content, media_type, slot, **kwargs):
        calls.append(slot)
        if len(calls) == 2:
            with connect(config.database_path) as conn:
                saved_stage = conn.execute("SELECT stage2_json FROM documents WHERE slot=?",(calls[0],)).fetchone()
                assert json.loads(saved_stage["stage2_json"])["source"] == "gemini"
            raise RuntimeError("injected process interruption")
        return await fake_extract(FORM)(content, media_type, slot, **kwargs)
    monkeypatch.setattr("backend.app.pipeline.classify_and_extract" if direct_upload
                        else "backend.app.lifecycle.classify_and_extract", interrupted)
    with ReviewerClient(create_app(config)) as client:
        if direct_upload:
            files = {slot: (slot + ".pdf", sample_pdf(slot), "application/pdf") for slot in ALWAYS_REQUIRED_SLOTS}
            response = client.post("/api/submissions?live=true", data={"metadata_json": json.dumps(META)}, files=files)
            assert response.status_code == 202
            sid = response.json()["id"]
            first = detail(client, sid)
        else:
            sid = saved(client)
            first = run(client,sid)
        assert first["status"] == "processing_failed"
        assert first["saved_document_count"] == 1
        assert first["pending_document_count"] == 6
        completed_slot = calls[0]
    recovered_calls = []
    async def recovered(content, media_type, slot, **kwargs):
        recovered_calls.append(slot)
        return await fake_extract(FORM)(content,media_type,slot,**kwargs)
    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract", recovered)
    with ReviewerClient(create_app(config)) as client:
        result = run(client,reopen(client,sid,"recover")["id"])
        assert result["status"] == "approved"
        assert len(recovered_calls) == 6 and completed_slot not in recovered_calls
