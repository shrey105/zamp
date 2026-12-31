"""Demo vendor access: a browser-held opaque capability, never a PAN/email lookup.

Only roots created by this browser are accessible; reviewer-created revisions inherit
the root's scope. This is intentionally not an account or cross-device login system.
"""
import re
import secrets

from fastapi import HTTPException
from .case_service import case_index
from .db import connect, transaction
from .lifecycle import _new_draft
from .reviewer_auth import digest

COOKIE = "zamp_vendor"
MAX_AGE = 90 * 24 * 60 * 60


def browser_token(request):
    value = request.cookies.get(COOKIE, "")
    return value if re.fullmatch(r"[A-Za-z0-9_-]{43}", value) else None


def start_session(request, response, config):
    token = browser_token(request) or secrets.token_urlsafe(32)
    response.set_cookie(COOKIE, token, max_age=MAX_AGE, httponly=True,
                        secure=config.reviewer_cookie_secure, samesite="strict", path="/api/vendor")
    return {"ready": True}


def owner(request):
    token = browser_token(request)
    if not token:
        raise HTTPException(401, "Open the vendor portal to start a session.")
    return digest(token)


def roots_for(connection, owner_hash):
    return {row["root_id"] for row in connection.execute(
        "SELECT root_id FROM vendor_portal_cases WHERE owner_hash=?", (owner_hash,))}


def require_owned(config, request, sid):
    key = owner(request)
    with connect(config.database_path) as connection:
        _, roots, _ = case_index(connection)
        if roots.get(sid) not in roots_for(connection, key):
            raise HTTPException(404, "Submission not found in your portal.")


def create_owned_draft(config, request):
    key = owner(request)
    with transaction(config.database_path) as connection:
        sid = _new_draft(connection, {"declaration_source": "vendor_form"}, actor="vendor")
        connection.execute("INSERT INTO vendor_portal_cases VALUES(?,?)", (sid, key))
    return {"id": sid, "status": "draft"}


def own_ids(config, request):
    key = owner(request)
    with connect(config.database_path) as connection:
        _, roots, _ = case_index(connection)
        allowed = roots_for(connection, key)
        return {sid for sid, root in roots.items() if root in allowed}


def public_stages(events):
    # Stage lifecycle only; provider diagnostics and internal messages stay reviewer-only.
    return [{k: event[k] for k in ("id", "stage", "status", "started_at", "completed_at")}
            for event in events]


def next_status(status, processing, request_state, source=None):
    if request_state == "USED":
        return "correction_submitted"
    if processing in {"technical_failure", "interrupted"}:
        return "processing_failed"
    if request_state == "ACTIVE" and status in {"rejected", "pending_resubmit", "incomplete", "needs_review"}:
        return "pending_resubmit"
    if status in {"incomplete", "pending_resubmit"} or (status == "rejected" and source != "human_override"):
        return "needs_review"
    return status


def safe_detail(detail, allowed_ids):
    status = detail["status"]
    metadata = detail["metadata"]
    latest = detail["latest_submission_id"]
    # Explicit allow-list: no internal policy, extraction values, reviewer feedback,
    # audit events, confidence, other vendors' identifiers, or raw provider logs.
    result = {k: detail[k] for k in ("id", "status", "created_at", "updated_at",
              "parent_submission_id", "is_latest", "latest_submission_id", "latest_status",
              "processing_status", "pending_document_count", "saved_document_count")}
    result["metadata"] = {k: metadata[k] for k in ("declaration_source", "legal_name",
        "legal_name_declared", "contact_email", "state_declared", "declared_msme") if k in metadata}
    result["documents"] = [{k: doc[k] for k in ("id", "slot", "original_filename", "media_type")}
                           for doc in detail["documents"]]
    result["run_events"] = public_stages(detail["run_events"])
    affected = {slot for issue in (detail["exception_report"] or {}).get("issues", [])
                for slot in issue.get("slots", [])}
    for doc in result["documents"]:
        if (status == "approved" or (detail["active_resubmit_link"] and doc["slot"] not in affected
                and detail["processing_status"] == "complete" and any(
                    c["status"] == "pass" and (doc["id"] in c["code"] or c["code"].startswith(doc["slot"] + "_"))
                    for c in detail["rule_matrix"]))):
            doc["status"] = "passed"
    result["duplicate_matches"] = [{"id": candidate["submission_id"], "status": candidate["status"]}
        for candidate in detail["duplicate_candidates"] if candidate["submission_id"] in allowed_ids]
    # Use the existing authorized, one-use correction workflow. Only expose it for
    # the latest nontechnical run, never expose reviewer notes or delivery logs.
    link = detail["active_resubmit_link"]
    if link and latest == detail["id"] and status in {"pending_resubmit", "incomplete", "rejected", "needs_review"} and detail["processing_status"] == "complete":
        result["correction"] = {"url": link["url"], "required_slots": link["required_slots"],
                                "slot_reasons": link["slot_reasons"]}
    result["workflow_status"] = detail["workflow_status"]
    if result["workflow_status"] == "pending_resubmit" and "correction" not in result:
        result["workflow_status"] = "correction_submitted"
    if status in {"rejected", "needs_review", "pending_resubmit", "incomplete"} and detail["processing_status"] == "complete":
        messages = {
            "missing_document": "One or more required documents are missing.",
            "unreadable_evidence": "Some required information could not be read or confirmed.",
            "format_error": "Some submitted details are not in the expected format.",
            "identity_discrepancy": "Company or banking details do not match across documents.",
            "duplicate_detected": "An existing registration or document needs to be checked.",
            "missing_signature_or_stamp": "A required signature, stamp or cheque marking needs to be checked.",
            "policy_exception": "The onboarding team needs to confirm a requirement.",
            "unknown": "Some information requires an additional check.",
        }
        issues = (detail["exception_report"] or {}).get("issues", [])
        result["next_step_reasons"] = list(dict.fromkeys(
            "The bank details disagree. We need to confirm the intended account before requesting new evidence."
            if i["check_code"].startswith(("document_account", "document_ifsc", "bank_holder"))
            else messages.get(i.get("cause"), messages["unknown"])
            for i in issues if i.get("cause") != "provider_failure"))
    if status == "processing" or any(e["status"] == "running" for e in result["run_events"]):
        result["workflow_status"] = "processing"
    return result
