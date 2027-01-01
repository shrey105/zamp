"""Fresh demo applications exercise the same portal routes as deployed vendors."""
from dataclasses import replace
import json

import pytest

from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.validators import ALWAYS_REQUIRED_SLOTS
from backend.tests.auth_helpers import ReviewerClient
from backend.tests.test_api import make_settings, sample_pdf
from backend.tests.test_feedback import check, decide, detail, feedback
from backend.tests.test_vendor_declarations import FORM, fake_extract
from backend.tests.test_vendor_portal import open_vendor


def submit(client, files):
    sid = client.post("/api/vendor/submissions/drafts").json()["id"]
    url = f"/api/vendor/submissions/{sid}"
    metadata = {"declaration_source": "vendor_form", "contact_email": "demo@example.com"}
    client.put(url + "/draft", files=files, data={"metadata_json": json.dumps(metadata)}).raise_for_status()
    client.post(url + "/verify").raise_for_status()
    return detail(client, sid)


@pytest.mark.parametrize("flag", [None, "false", "true"])
def test_duplicate_demo(tmp_path, monkeypatch, flag):
    if flag is None:
        monkeypatch.delenv("ALLOW_DUPLICATE_DEMO_SUBMISSIONS", raising=False)
    else:
        monkeypatch.setenv("ALLOW_DUPLICATE_DEMO_SUBMISSIONS", flag)
    enabled = Settings.from_env().allow_duplicate_demo_submissions
    assert enabled == (flag == "true")
    config = replace(make_settings(tmp_path), check_contact_domain=False, onboarding_demo_mode=True,
                     allow_duplicate_demo_submissions=enabled, mock_mode=False, gemini_api_key="test-only")
    calls = []
    async def extract(content, media_type, slot, **kwargs):
        calls.append(kwargs.get("force_extract"))
        stage = await fake_extract(FORM)(content, media_type, slot, **kwargs)
        if enabled and slot == "company_pan":
            stage["extracted_fields"]["legal_name"] = "Northwind Trading"
        return stage

    async def analyse(*args, **kwargs):
        return {"root_cause": "missing_contextual_knowledge", "explanation": "Trading name confirmed.",
                "recommended_improvement": "Review a vendor-specific alias."}

    async def advisory(*args, **kwargs):
        return {"issues": []}

    monkeypatch.setattr("backend.app.lifecycle.classify_and_extract", extract)
    monkeypatch.setattr("backend.app.feedback.draft_aop_json", analyse)
    monkeypatch.setattr("backend.app.automation_service.draft_aop_json", advisory)
    files = {slot: (slot + ".pdf", sample_pdf(slot), "application/pdf") for slot in ALWAYS_REQUIRED_SLOTS}
    with ReviewerClient(create_app(config)) as client:
        open_vendor(client)
        first = submit(client, files)
        if not enabled:
            assert first["status"] == "approved"
            assert submit(client, files)["status"] == "duplicate_candidate"
            assert len(calls) == len(files)
            return
        assert check(first, "identity_name_match")["status"] == "fail"
        item = feedback(client, first["id"], "Verified the trading alias")
        decide(client, item["proposal_id"], acknowledge_regressions=True)
        second = submit(client, files)
        client.cookies.delete("zamp_vendor")
        open_vendor(client)
        assert client.get("/api/vendor/submissions/" + first["id"]).status_code == 404
        third = submit(client, files)
        assert len({first["id"], second["id"], third["id"]}) == 3
        assert calls == [True] * (3 * len(files))
        for row in (second, third):
            assert row["status"] == "approved" and not row["parent_submission_id"]
            assert check(row, "cross_vendor_pan")["status"] == "info"
            assert check(row, "identity_name_match")["evidence"]["learned_from"] == first["id"]
        assert detail(client, first["id"])["status"] == first["status"]
        bad = submit(client, {**files, "signed_agreement": files["company_pan"]})
        assert check(bad, "duplicate_document_content")["status"] == "fail"
