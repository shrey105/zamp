"""Persistent reviewer drafts, immutable verification revisions, and resumable runs."""
from __future__ import annotations

import hashlib
import json
import uuid

from . import storage
from .case_service import case_details, find_candidates
from .db import connect, transaction
from .gemini import classify_and_extract, utc_now
from .pipeline import _save_submission, append_audit_event, normalize_metadata
from .run_events import RunEvents
from .aop_service import active_aop_config
from .extraction_service import extract_with_retries
from .security import safe_original_filename
from .validators import SUPPORTED_DOCUMENT_TYPES


class LifecycleError(ValueError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _new_draft(connection, metadata, parent=None, reason="", *, actor="reviewer"):
    sid, now = str(uuid.uuid4()), utc_now()
    if parent:
        metadata = {**metadata, "parent_submission_id": parent}
    connection.execute("""INSERT INTO submissions(id,parent_submission_id,status,decision_source,metadata_json,
                       created_at,updated_at) VALUES (?,?,'draft',?,?,?,?)""",
                       (sid, parent, actor, json.dumps(metadata), now, now))
    append_audit_event(connection, sid, "DRAFT_CREATED", {"parent_submission_id": parent, "reason": reason}, actor)
    return sid


def create_draft(database_path):
    with transaction(database_path) as connection:
        sid = _new_draft(connection, {"declaration_source": "vendor_form"})
    return {"id": sid, "status": "draft"}


def _stored_content(config, row):
    try:
        name = str(uuid.UUID(row["storage_name"]))
        root = config.upload_dir.resolve()
        path = (root / name).resolve()
        if path.parent != root:
            raise ValueError("unsafe file")
        content = storage.read(path)
        if len(content) > config.max_upload_bytes or hashlib.sha256(content).hexdigest() != row["sha256"]:
            raise ValueError("hash mismatch")
        return content
    except (OSError, ValueError, TypeError) as exc:
        raise LifecycleError(409, f"Stored {row['slot']} file is missing or failed integrity checks; replace it before verification.") from exc


def needs_reprocessing(stage):
    return stage.get("source") in {"pending", "unavailable", "mock"} or stage.get("available") is False or stage.get("reprocessing_required") is True


def processing_details(status, documents):
    failures = []
    pending = 0
    for doc in documents:
        stage = json.loads(doc["stage2_json"])
        if stage.get("source") == "pending":
            pending += 1
        elif needs_reprocessing(stage):
            diagnostic = stage.get("technical_failure") or stage
            code = diagnostic.get("error_code", "disabled" if stage.get("source") == "mock" else "unavailable")
            category = "configuration_error" if code in {"disabled", "missing_api_key", "invalid_model", "http_400", "http_401", "http_403", "http_404"} else "technical_failure"
            failures.append({"document_id": doc["id"], "slot": doc["slot"], "error_code": code,
                             "category": category, "message": diagnostic.get("message", "Live extraction unavailable."),
                             "attempt_count": len(diagnostic.get("transport_attempts", []))})
    if status in {"draft", "processing", "duplicate_candidate"}:
        state = status
    elif failures:
        state = "technical_failure"
    elif status == "processing_failed" or pending:
        state = "interrupted"
    else:
        state = "complete"
    return {"processing_status": state, "technical_failures": failures, "pending_document_count": pending,
            "saved_document_count": len(documents) - len(failures) - pending}


def _clone_documents(connection, parent, sid, *, rerun=False):
    for row in connection.execute("SELECT * FROM documents WHERE submission_id=?", (parent,)).fetchall():
        stage = json.loads(row["stage2_json"])
        reread = rerun or needs_reprocessing(stage)
        if reread:
            stage = {"source": "pending", "force_extract": rerun or stage.get("source") == "unavailable" or stage.get("reprocessing_required") is True or bool(stage.get("force_extract")), "available": False}
        connection.execute("""INSERT INTO documents(id,submission_id,slot,original_filename,storage_name,media_type,
            size_bytes,sha256,classification,stage2_json,is_inherited,reused_from_document_id,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (str(uuid.uuid4()),sid,row["slot"],row["original_filename"],row["storage_name"],row["media_type"],
             row["size_bytes"],row["sha256"],"unknown" if reread else row["classification"],json.dumps(stage),
             0 if reread else 1,row["id"],utc_now()))


def open_revision(config, submission_id, mode, reason, *, actor="reviewer"):
    with transaction(config.database_path) as connection:
        detail = case_details(connection, submission_id)
        if not detail:
            raise LifecycleError(404, "Submission not found")
        parent = connection.execute("SELECT * FROM submissions WHERE id=?", (detail["latest_submission_id"],)).fetchone()
        status = parent["status"]
        if status == "duplicate_candidate":
            raise LifecycleError(409, "Open the matched vendor case before continuing.")
        if parent["id"] != submission_id or status in {"draft", "processing"}:
            return {"id": parent["id"], "status": status, "reused": True}
        if status not in {"needs_review", "pending_resubmit", "incomplete", "rejected", "approved", "processing_failed"}:
            raise LifecycleError(409, "This submission cannot be reopened.")
        if status == "approved" and mode != "rerun":
            raise LifecycleError(409, "Approved registrations are locked; use an explicit reviewer re-verification.")
        if not reason.strip():
            raise LifecycleError(422, "A reason for reopening or re-verification is required.")
        if mode == "recover" and status != "processing_failed" and not any(
                needs_reprocessing(json.loads(row["stage2_json"]))
                for row in connection.execute("SELECT stage2_json FROM documents WHERE submission_id=?", (parent["id"],))):
            raise LifecycleError(409, "No failed or unfinished document extractions to recover.")
        sid = _new_draft(connection, json.loads(parent["metadata_json"]), parent["id"], reason.strip(), actor=actor)
        _clone_documents(connection, parent["id"], sid, rerun=mode == "rerun")
        # Prevent vendor links from racing with a reviewer revision.
        connection.execute("UPDATE resubmit_tokens SET status='REVOKED' WHERE submission_id=? AND status='ACTIVE'", (parent["id"],))
        append_audit_event(connection, parent["id"], "REVISION_OPENED",
                           {"child_submission_id": sid,"mode": mode,"reason": reason.strip()}, actor)
    return {"id": sid, "status": "draft", "reused": False}


def _store_pending(connection, config, sid, file, paths):
    name = str(uuid.uuid4())
    path = config.upload_dir / name
    storage.save(path, file["content"])
    paths.append(path)
    connection.execute("""INSERT INTO documents(id,submission_id,slot,original_filename,storage_name,media_type,
       size_bytes,sha256,classification,stage2_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (str(uuid.uuid4()),sid,file["slot"],safe_original_filename(file["original_filename"]),name,file["media_type"],
         len(file["content"]),hashlib.sha256(file["content"]).hexdigest(),"unknown",
         json.dumps({"source":"pending","available":False}),utc_now()))


def reserve_live_submission(config, metadata, files):
    """Store validated direct uploads before acknowledging a background job."""
    parent = metadata.get("parent_submission_id")
    sid, started = str(uuid.uuid4()), utc_now()
    paths = []
    try:
        with transaction(config.database_path) as connection:
            if parent:
                current = connection.execute("SELECT status,metadata_json FROM submissions WHERE id=?", (parent,)).fetchone()
                if not current:
                    raise LifecycleError(404, "Parent submission not found")
                if current["status"] in {"draft", "processing", "duplicate_candidate", "approved"} or not case_details(connection, parent)["is_latest"]:
                    raise LifecycleError(409, "Open the current vendor case and choose an authorized revision")
                for key, value in json.loads(current["metadata_json"]).items():
                    if key != "parent_submission_id" and metadata.get(key) in (None, "", []):
                        metadata[key] = value
            connection.execute("""INSERT INTO submissions(id,parent_submission_id,status,decision_source,
                metadata_json,created_at,updated_at) VALUES (?,?,'processing','user',?,?,?)""",
                (sid, parent, json.dumps(metadata), started, started))
            if parent:
                _clone_documents(connection, parent, sid)
                for slot in {f["slot"] for f in files} - {"gst_cert"}:
                    connection.execute("DELETE FROM documents WHERE submission_id=? AND slot=?", (sid, slot))
                retained = connection.execute("SELECT COUNT(*) AS n FROM documents WHERE submission_id=?", (sid,)).fetchone()["n"]
                if retained + len(files) > 32:
                    raise LifecycleError(422, "A submission can contain at most 32 files")
                for row in connection.execute("SELECT * FROM documents WHERE submission_id=?", (sid,)):
                    _stored_content(config, row)
                connection.execute("UPDATE resubmit_tokens SET status='REVOKED' WHERE submission_id=? AND status='ACTIVE'", (parent,))
            for file in files:
                _store_pending(connection, config, sid, file, paths)
    except BaseException:
        for path in paths:
            storage.discard(path)
        raise
    return {"id": sid, "status": "processing", "created_at": started}


def save_draft(config, sid, raw_metadata, files, remove_slots, remove_ids=(), expected_updated_at=None, *, actor="reviewer"):
    if not set(remove_slots) <= SUPPORTED_DOCUMENT_TYPES:
        raise LifecycleError(422, "Invalid document slot to remove")
    # A client may not manufacture a parent/case relationship.
    # Draft text may be incomplete. Validate the address before it can enter verification or the outbox.
    email = raw_metadata.get("contact_email", "")
    if not isinstance(email, str) or len(email) > 254:
        raise LifecycleError(422, "Enter an email address of up to 254 characters.")
    metadata = normalize_metadata({k:v for k,v in raw_metadata.items() if k not in {"parent_submission_id", "contact_email"}})
    if email.strip():
        metadata["contact_email"] = email.strip()
    paths = []
    try:
        with transaction(config.database_path) as connection:
            current = connection.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
            if not current:
                raise LifecycleError(404, "Draft not found")
            if current["status"] != "draft":
                raise LifecycleError(409, "This submission is no longer editable; open its current run.")
            if expected_updated_at is not None and current["updated_at"] != expected_updated_at:
                raise LifecycleError(409,"This draft changed in another window. Reload it before saving additional edits.")
            previous = json.loads(current["metadata_json"])
            parent = current["parent_submission_id"]
            # Preserve legacy manual declaration fields not exposed in the form when editing a revision.
            if metadata.get("declaration_source") != "vendor_form" and previous.get("declaration_source") != "vendor_form":
                for key, value in previous.items():
                    if key not in {"parent_submission_id","contact_email","state_declared","legal_name_declared","legal_name"} and metadata.get(key) in (None,"",[]):
                        metadata[key] = value
            if parent:
                metadata["parent_submission_id"] = parent
            slots = set(remove_slots) | {item["slot"] for item in files if item["slot"] != "gst_cert"}
            for document_id in remove_ids:
                old = connection.execute("SELECT slot FROM documents WHERE id=? AND submission_id=?", (document_id,sid)).fetchone()
                if not old:
                    continue  # repeat saves are safe; no other draft can be changed
                connection.execute("DELETE FROM documents WHERE id=? AND submission_id=?",(document_id,sid))
            for slot in slots:
                connection.execute("DELETE FROM documents WHERE submission_id=? AND slot=?", (sid, slot))
            config.upload_dir.mkdir(parents=True, exist_ok=True)
            for file in files:
                sha = hashlib.sha256(file["content"]).hexdigest()
                if connection.execute("SELECT 1 FROM documents WHERE submission_id=? AND slot=? AND sha256=?",(sid,file["slot"],sha)).fetchone():
                    continue
                _store_pending(connection, config, sid, file, paths)
            if connection.execute("SELECT COUNT(*) AS n FROM documents WHERE submission_id=?",(sid,)).fetchone()["n"] > 32:
                raise LifecycleError(422,"A submission can contain at most 32 files")
            connection.execute("UPDATE submissions SET metadata_json=?,updated_at=? WHERE id=?", (json.dumps(metadata),utc_now(),sid))
            append_audit_event(connection,sid,"DRAFT_SAVED",{"changed_slots": sorted(slots | {item["slot"] for item in files}),"removed_document_ids":list(remove_ids)},actor)
    except BaseException:
        for path in paths:
            storage.discard(path)
        raise
    return {"id": sid,"status":"draft"}


def reserve_scoped_revision(config, token, uploads):
    """Consume a scoped link atomically with durable replacement uploads."""
    from .resubmit_service import _active_token, ResubmitTokenError
    token_row = _active_token(config.database_path, token)
    required = set(json.loads(token_row["required_slots_json"]))
    if required != set(uploads) or not all(uploads.values()):
        raise ResubmitTokenError(422, "Upload every requested slot and no locked slots")
    paths = []
    try:
        with transaction(config.database_path) as connection:
            current = connection.execute("SELECT * FROM resubmit_tokens WHERE token=?", (token,)).fetchone()
            if not current or current["status"] != "ACTIVE" or current["expires_at"] <= utc_now():
                raise ResubmitTokenError(410, "Resubmission link is unavailable")
            parent = connection.execute("SELECT * FROM submissions WHERE id=?", (current["submission_id"],)).fetchone()
            if not parent or parent["status"] not in {"pending_resubmit","incomplete","needs_review","rejected"}:
                raise ResubmitTokenError(409,"This submission is no longer awaiting corrections")
            if not case_details(connection,parent["id"])["is_latest"]:
                raise ResubmitTokenError(409,"A newer revision already exists")
            sid = _new_draft(connection,json.loads(parent["metadata_json"]),parent["id"],"Scoped vendor corrections")
            _clone_documents(connection,parent["id"],sid)
            for slot in required:
                if slot == "gst_cert":
                    # A missing registration is additive. Keep other verified GST certificates.
                    checks = [c for c in json.loads(parent["rule_matrix_json"]) if c["status"] in {"fail", "review"}]
                    gst = connection.execute("SELECT id, reused_from_document_id FROM documents WHERE submission_id=? AND slot='gst_cert'", (sid,)).fetchall()
                    affected = [doc["id"] for doc in gst if any(doc["reused_from_document_id"] in c["code"] for c in checks)]
                    if affected or any(c["code"] == "declared_gstin_evidence_missing" for c in checks):
                        connection.executemany("DELETE FROM documents WHERE id=?", [(key,) for key in affected])
                        continue
                connection.execute("DELETE FROM documents WHERE submission_id=? AND slot=?",(sid,slot))
            inherited = connection.execute("SELECT COUNT(*) AS n FROM documents WHERE submission_id=?",(sid,)).fetchone()["n"]
            for row in connection.execute("SELECT * FROM documents WHERE submission_id=?",(sid,)):
                _stored_content(config,row)
            for slot, files in uploads.items():
                for file in files:
                    _store_pending(connection, config, sid, {**file, "slot": slot}, paths)
            if inherited + sum(map(len, uploads.values())) > 32:
                raise LifecycleError(422, "A submission can contain at most 32 files")
            connection.execute("UPDATE submissions SET status='processing',decision_source='resubmission',updated_at=? WHERE id=?",(utc_now(),sid))
            connection.execute("UPDATE resubmit_tokens SET status='USED',used_by_submission_id=? WHERE token=?",(sid,token))
            connection.execute("UPDATE resubmit_tokens SET status='REVOKED' WHERE submission_id=? AND status='ACTIVE'",(parent["id"],))
            payload={"parent_submission_id":parent["id"],"child_submission_id":sid,"docs_inherited_count":inherited,
                     "docs_reprocessed_count":sum(map(len,uploads.values())),"status":"processing"}
            append_audit_event(connection,parent["id"],"RESUBMISSION_RECEIVED",payload,"vendor")
            append_audit_event(connection,sid,"RESUBMISSION_RECEIVED",payload,"vendor")
    except LifecycleError as exc:
        for path in paths:
            storage.discard(path)
        raise ResubmitTokenError(exc.status,str(exc)) from exc
    except BaseException:
        for path in paths:
            storage.discard(path)
        raise
    return {**payload,"message":"Your corrections are saved and verification has started."}


def scoped_receipt(config, token):
    with connect(config.database_path) as connection:
        row = connection.execute("""SELECT s.id,s.status,s.updated_at,s.decision_source FROM resubmit_tokens t
          JOIN submissions s ON s.id=t.used_by_submission_id WHERE t.token=? AND t.status='USED'
          AND t.expires_at>?""",(token,utc_now())).fetchone()
        if not row:
            raise LifecycleError(404,"No receipt is available for this link")
        from .vendor_portal import public_stages, next_status
        events = [dict(event) for event in connection.execute("SELECT * FROM run_events WHERE submission_id=? ORDER BY id", (row["id"],))]
        documents = connection.execute(
            "SELECT id,slot,stage2_json FROM documents WHERE submission_id=?", (row["id"],))
        processing = processing_details(row["status"], documents.fetchall())["processing_status"]
        request = connection.execute("SELECT status FROM resubmit_tokens WHERE submission_id=? AND "
                                     "(status='USED' OR (status='ACTIVE' AND expires_at>?))", (row["id"], utc_now())).fetchone()
        workflow = next_status(row["status"], processing, request["status"] if request else None, row["decision_source"])
        return {"child_submission_id":row["id"],"status":row["status"],"updated_at":row["updated_at"],
                "processing_status": processing, "workflow_status": workflow,
                "run_events":public_stages(events)}


def reserve_verification(config, sid, *, actor="reviewer", checked_email=None):
    with transaction(config.database_path) as connection:
        row = connection.execute("SELECT * FROM submissions WHERE id=?",(sid,)).fetchone()
        if not row:
            raise LifecycleError(404, "Submission not found")
        latest = case_details(connection, sid)
        if not latest["is_latest"]:
            return {"id":latest["latest_submission_id"], "status":latest["latest_status"], "queued":False}
        if row["status"] != "draft":
            return {"id":sid,"status":row["status"],"queued":False}
        metadata = json.loads(row["metadata_json"])
        if not row["parent_submission_id"] and not metadata.get("contact_email"):
            raise LifecycleError(422, "Enter a contact email.")
        if checked_email is not None and metadata.get("contact_email") != checked_email:
            raise LifecycleError(409, "The contact email changed. Review your draft and submit again.")
        from .models import SubmissionMetadata
        try:
            SubmissionMetadata.validate_contact_email(metadata.get("contact_email"))
        except ValueError as exc:
            raise LifecycleError(422, "Enter a valid contact email.") from exc
        if actor == "vendor" and metadata.get("declaration_source") == "manual" and not (
                metadata.get("legal_name_declared") and metadata.get("state_declared")):
            raise LifecycleError(422, "Enter your legal name and state.")
        docs = [dict(d) for d in connection.execute("SELECT * FROM documents WHERE submission_id=?",(sid,))]
        if not docs:
            raise LifecycleError(422, "Attach at least one document before starting verification")
        for doc in docs:
            _stored_content(config, doc)
        if not row["parent_submission_id"] and not config.allow_duplicate_demo_submissions:
            matches = find_candidates(connection, sid, json.loads(row["metadata_json"]), docs,
                                      before_extraction=True)
            if matches:
                connection.execute("UPDATE submissions SET status='duplicate_candidate',stage2_summary_json=?,updated_at=? WHERE id=?",
                                  (json.dumps({"duplicate_candidates":matches,"source":"existing_vendor_lookup"}),utc_now(),sid))
                append_audit_event(connection,sid,"EXISTING_VENDOR_FOUND",{"candidates":matches},actor)
                return {"id":sid,"status":"duplicate_candidate","queued":False,"duplicate_candidates":matches}
        connection.execute("UPDATE submissions SET status='processing',updated_at=? WHERE id=?", (utc_now(),sid))
        append_audit_event(connection,sid,"VERIFICATION_QUEUED",{"document_count":len(docs)},actor)
    return {"id":sid,"status":"processing","queued":True}


async def verify_persisted(config, sid, *, extractor=None):
    with connect(config.database_path) as connection:
        submission = connection.execute("SELECT * FROM submissions WHERE id=?",(sid,)).fetchone()
        docs = [dict(r) for r in connection.execute("SELECT * FROM documents WHERE submission_id=? ORDER BY slot,id",(sid,))]
        _, policy = active_aop_config(connection)
    if not submission or submission["status"] != "processing":
        raise LifecycleError(409,"Run is no longer queued")
    events = RunEvents(config.database_path,sid)
    if submission["parent_submission_id"]:
        with events.stage("reuse", f"Retained {sum(bool(d['is_inherited']) for d in docs)} saved extraction results"):
            pass
    files = []
    # All inputs were saved before scheduling. Retained evidence remains immutable.
    gst_remaining = max(0,int(policy["gstin_retry_budget"])-sum(
        int(json.loads(d["stage2_json"]).get("retry_count",0)) for d in docs
        if d["slot"]=="gst_cert" and json.loads(d["stage2_json"]).get("source")!="pending"))
    for doc in docs:
        content = _stored_content(config,doc)
        stage = json.loads(doc["stage2_json"])
        if stage.get("source") == "pending":
            stage = await extract_with_retries(extractor or classify_and_extract,{**doc,"content":content},
                gst_budget=gst_remaining,events=events,mock_mode=config.mock_mode or not config.gemini_review_enabled,
                api_key=config.gemini_api_key,model_name=config.gemini_model,database_path=config.database_path,
                force_extract=bool(stage.get("force_extract")) or (config.allow_duplicate_demo_submissions and not submission["parent_submission_id"]))
            # Commit each completed reading before starting the next provider call.
            # If the process crashes, this checkpoint survives independently of the final matrix.
            with transaction(config.database_path) as connection:
                changed = connection.execute("""UPDATE documents SET classification=?,stage2_json=?
                    WHERE id=? AND submission_id=? AND sha256=?
                    AND EXISTS(SELECT 1 FROM submissions WHERE id=? AND status='processing')""",
                    (stage.get("classification", "unknown"),json.dumps(stage,sort_keys=True),
                     doc["id"],sid,doc["sha256"],sid))
                if changed.rowcount != 1:
                    raise LifecycleError(409, "Saved document changed during extraction")
            if doc["slot"]=="gst_cert":
                gst_remaining = max(0,gst_remaining-int(stage.get("retry_count",0)))
        files.append({**doc,"content":content,"classification":stage.get("classification","unknown"),"stage2":stage,"persisted":True,"carried_forward":bool(doc["is_inherited"])})
    with events.stage("rule_matrix","Running deterministic checks on the saved vendor documents") as event:
        result = _save_submission(config.database_path, config.upload_dir,sid,submission["parent_submission_id"],
                                  json.loads(submission["metadata_json"]),files,source=submission["decision_source"],
                                  detect_existing=True, demo_mode=config.onboarding_demo_mode,
                                  allow_duplicates=config.allow_duplicate_demo_submissions)
        event["message"] = f"Verification finished: {result['status']}"
    return result
