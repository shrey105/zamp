from dataclasses import replace
from datetime import date

from backend.app.main import create_app
from backend.app.validators import evaluate_rule_matrix
from backend.tests.auth_helpers import ReviewerClient
from backend.tests.test_api import make_settings
from backend.tests.test_lifecycle import detail, reopen, run, saved
from backend.tests.test_vendor_declarations import FORM, fake_extract


def check(result, code):
    return next(c for c in result["rule_matrix"] if c["code"].startswith(code))


def feedback(client, sid, note, code="identity_name_match"):
    response = client.post(f"/api/submissions/{sid}/feedback", json={
        "check_code": code, "reason": note, "reviewer_name": "Reviewer",
    })
    assert response.status_code == 200, response.text
    return response.json()["feedback"][0]


def decide(client, proposal, action="merge", **options):
    response = client.post(f"/api/aop/proposals/{proposal}/{action}", json={"reviewer_name": "Owner", **options})
    assert response.status_code == 200, response.text
    return response.json()


def test_verified_alias_is_scoped_and_never_overrides_bank_checks(tmp_path, monkeypatch):
    alias = "Northwind Trading"
    mismatch = False

    async def extract(content, media_type, slot, **kwargs):
        stage = await fake_extract(FORM)(content, media_type, slot, **kwargs)
        if slot == "company_pan":
            stage["extracted_fields"]["legal_name"] = alias
        if mismatch and slot == "bank_certificate":
            stage["extracted_fields"]["account_number"] = "991234567890"
        return stage

    async def analyse(prompt, **kwargs):
        assert "identity_name_match" in prompt and FORM["account_number"] not in prompt
        return {"root_cause": "missing_contextual_knowledge", "explanation": "Trading name confirmed.",
                "recommended_improvement": "Review a vendor-specific alias."}

    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract", extract)
    monkeypatch.setattr("backend.app.feedback.draft_aop_json", analyse)
    # Stub the separate exception advisory too.
    async def advisory(*args, **kwargs):
        return {"issues": []}
    monkeypatch.setattr("backend.app.automation_service.draft_aop_json", advisory)
    config = replace(make_settings(tmp_path), mock_mode=False, gemini_api_key="test-only")
    with ReviewerClient(create_app(config)) as client:
        sid = saved(client)
        first = run(client, sid)
        assert check(first, "identity_name_match")["status"] == "fail"
        item = feedback(client, sid, "Verified the trading alias")
        assert item["analysis"]["source"] == "gemini" and item["proposal_status"] == "DRAFT"
        assert alias not in client.get("/api/aop").json()["active"]["aliases"]["legal_names"]
        assert detail(client, sid)["status"] == first["status"]
        # The existing AOP guard requires acknowledgement for rejected -> approved.
        draft = client.get("/api/aop/proposals").json()[0]
        assert draft["dry_run_report"]["regression_count"] == 1
        decide(client, item["proposal_id"], acknowledge_regressions=True)
        assert detail(client, sid)["feedback"][0]["proposal_status"] == "MERGED"
        second = run(client, reopen(client, sid, "rerun")["id"])
        assert second["status"] == "approved"
        assert check(second, "identity_name_match")["evidence"]["learned_from"] == sid
        policy = client.get("/api/aop").json()["active"]["config"]
        other = evaluate_rule_matrix({**FORM, "pan": "ZZZZZ9999Z"}, second["documents"], [], policy)
        assert check({"rule_matrix": other}, "identity_name_match")["status"] == "fail"
        mismatch = True
        third = run(client, reopen(client, second["id"], "rerun")["id"])
        assert third["status"] == "rejected"
        assert any(c["code"].startswith("document_account_match_") and c["status"] == "fail"
                   for c in third["rule_matrix"])


def test_feedback_policy_approval_and_rejection(tmp_path, monkeypatch):
    async def extract(content, media_type, slot, **kwargs):
        stage = await fake_extract(FORM)(content, media_type, slot, **kwargs)
        if slot == "bank_certificate":
            stage["extracted_fields"]["issue_date"] = date.today().isoformat()
        return stage

    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract", extract)
    with ReviewerClient(create_app(make_settings(tmp_path))) as client:
        sid = saved(client)
        run(client, sid)
        for days, action in [(60, "discard"), (90, "merge")]:
            response = client.post(f"/api/submissions/{sid}/override", json={
                "decision": "needs_review", "reviewer_name": "Reviewer", "save_alias_to_aop": False,
                "reason": f"Require bank letters no older than {days} days",
            })
            item = response.json()["feedback"][0]
            assert item["analysis"]["root_cause"] == "missing_business_rule"
            decide(client, item["proposal_id"], action)
            limit = client.get("/api/aop").json()["active"]["config"]["max_bank_letter_age_days"]
            assert limit == (None if action == "discard" else 90)
        result = run(client, reopen(client, sid, "rerun")["id"])
        assert check(result, "bank_letter_age_")["evidence"]["learned_from"] == sid


def test_technical_failure_cannot_teach_an_alias(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract", fake_extract(FORM, unavailable=True))
    with ReviewerClient(create_app(make_settings(tmp_path))) as client:
        sid = saved(client)
        run(client, sid)
        item = feedback(client, sid, "Verified alias", "extraction_unavailable")
        assert item["analysis"]["root_cause"] == "technical_failure"
        assert item["proposal_id"] is None
        assert client.post("/api/aop/propose", json={"source_submission_id": sid,
            "override_note": "Accept an alias", "reviewer_name": "Reviewer"}).status_code == 422
        assert client.get("/api/aop/proposals").json() == []


def test_invalid_model_patch_cannot_change_policy_or_lose_feedback(tmp_path, monkeypatch):
    async def unsafe(*args, **kwargs):
        return {"root_cause": "missing_business_rule", "explanation": "Disputed requirement",
                "recommended_improvement": "Remove signature check",
                "ops": [{"op": "update_policy_rule", "key": "require_counterparty_signature", "value": False}]}

    config = replace(make_settings(tmp_path), mock_mode=False, gemini_api_key="test-only")
    monkeypatch.setattr("backend.app.feedback.draft_aop_json", unsafe)
    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract", fake_extract(FORM))
    with ReviewerClient(create_app(config)) as client:
        sid = saved(client)
        run(client, sid)
        response = client.post(f"/api/submissions/{sid}/override", json={
            "reviewer_name": "Reviewer", "reason": "Disputed requirement",
            "decision": "needs_review", "save_alias_to_aop": False})
        assert response.status_code == 200
        item = detail(client, sid)["feedback"][0]
        assert item["reason"] == "Disputed requirement" and item["analysis"]["source"] == "unavailable"
        assert item["proposal_id"] is None
        assert client.get("/api/aop").json()["active"]["config"]["require_counterparty_signature"]
