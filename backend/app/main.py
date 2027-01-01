from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from collections import deque
from time import monotonic
from fastapi.staticfiles import StaticFiles
from contextlib import suppress
import uuid
from contextlib import asynccontextmanager
from typing import Any

from pydantic import BaseModel, Field
from email_validator import EmailNotValidError, EmailSyntaxError, validate_email
from typing import Literal

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from starlette.datastructures import UploadFile as StarletteUploadFile

from . import storage
from .config import Settings
from .reviewer_auth import install_auth
from . import vendor_portal
from .risk_assessment import initialize_risk, risk_router, risk_db
from .case_service import case_details, case_index
from .lifecycle import (LifecycleError, create_draft, save_draft, open_revision, reserve_verification,
                        verify_persisted, reserve_live_submission, reserve_scoped_revision, scoped_receipt)
from . import pipeline, resubmit_service
from .db import connect, initialize_database, transaction
from .models import OverrideRequest, ReviewerFeedback
from .feedback import analyse, technical
from .aop_service import (
    active_aop_config,
    apply_patch,
    new_proposal_id,
    propose_patch_from_note,
    proposal_diff_summary,
    proposal_record,
    run_regression_dry_run,
    utc_now as aop_utc_now,
)
from .pipeline import (
    MissingParentDocument,
    MissingParentSubmission,
    record_review,
    append_audit_event,
    create_submission,
    normalize_metadata,
    get_aop,
    seed_demo,
)
from .resubmit_service import (
    ResubmitTokenError,
    create_resubmit_link,
    get_resubmit_info,
    get_submission_diff,
)
from .schemas import DiscardAopProposalRequest, MergeAopProposalRequest, ProposeAopRequest, ResubmitLinkRequest
from .security import UploadTooLarge, UnsafeUpload, inspect_and_sanitize, read_upload_bytes
from .validators import DOC_TYPES, SUPPORTED_DOCUMENT_TYPES
from .automation_service import automatic_slots, complete_automation, followup_worker, notify_decision
from .ingestion_service import classify_bulk
from .gemini import check_gemini
from .pipeline import _demo_pdf
from .run_events import RunEvents, now as event_now
from .security import safe_original_filename

from .lifecycle import processing_details

logger = logging.getLogger(__name__)


class RevisionRequest(BaseModel):
    mode: Literal["replace","rerun","recover"] = "replace"
    reason: str = Field(min_length=1, max_length=2000)



def _validate_received_upload(config, upload, slot=None):
    """Report the exact rejected upload consistently across ingestion routes."""
    try:
        return inspect_and_sanitize(
            upload.filename or "", read_upload_bytes(upload, config.max_upload_bytes),
            max_bytes=config.max_upload_bytes, max_pdf_pages=config.max_pdf_pages,
            max_image_pixels=config.max_image_pixels,
        )
    except UnsafeUpload as exc:
        name = safe_original_filename(upload.filename or "upload")
        location = f" ({slot})" if slot else ""
        raise type(exc)(f"{name}{location}: {exc}") from exc


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(_application: FastAPI):
        if storage.hosted():
            if not all(os.getenv(k, "").strip() for k in ("DATABASE_URL", "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY")):
                raise RuntimeError("Missing Supabase deployment settings")
            if config.mock_mode or not config.gemini_api_key or not config.gemini_review_enabled:
                raise RuntimeError("Hosted deployment requires live Gemini")
            if not config.reviewer_cookie_secure or len(config.reviewer_password) < 12 or not config.public_app_url.startswith("https://"):
                raise RuntimeError("Configure secure cookies, reviewer password and HTTPS app URL")
            storage.check_bucket()
        config.database_path.parent.mkdir(parents=True, exist_ok=True)
        config.upload_dir.mkdir(parents=True, exist_ok=True)
        initialize_database(config.database_path)
        initialize_risk(config)
        # Single-process MVP: interrupted in-memory jobs are explicitly marked failed.
        with transaction(config.database_path) as connection:
            connection.execute("UPDATE submissions SET status='processing_failed',updated_at=? WHERE status='processing'", (event_now(),))
            connection.execute("UPDATE run_events SET status='failed',message='Interrupted by server restart',completed_at=? WHERE status='running'", (event_now(),))
            connection.execute("UPDATE vendor_messages SET status='delivery_unknown',completed_at=? WHERE status='sending'", (event_now(),))
        worker = asyncio.create_task(followup_worker(config))
        try:
            yield
        finally:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker

    application = FastAPI(
        title="Zamp Vendor Onboarding Verification API",
        version="2.0.0",
        lifespan=lifespan,
    )
    application.state.settings = config
    install_auth(application, config)
    application.include_router(risk_router(config))

    if os.getenv("PUBLIC_DEMO_LIMITS", "").lower() == "true":
        writes, jobs = deque(), deque()

        @application.middleware("http")
        async def demo_limits(request: Request, call_next):
            path = request.url.path.rstrip("/")
            if path.startswith("/api/") and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
                size = request.headers.get("content-length", "0")
                if not size.isdecimal() or len(size) > 12 or "transfer-encoding" in request.headers:
                    return JSONResponse({"detail": "A fixed request size is required."}, 411)
                if int(size) > 50 * 1024 * 1024:
                    return JSONResponse({"detail": "Upload fewer files at once (50 MiB maximum)."}, 413)
                expensive = request.method == "POST" and (
                    path.endswith(("/verify", "/retry", "/classify", "/risk-assessments",
                                   "/feedback", "/override", "/propose", "/gemini"))
                    or path.startswith("/api/resubmit/") or path == "/api/submissions")
                current = monotonic()
                for queue, seconds, cap in [(writes, 60, 120), (jobs, 3600, 30)]:
                    if queue is jobs and not expensive:
                        continue
                    while queue and queue[0] <= current - seconds:
                        queue.popleft()
                    if len(queue) >= cap:
                        return JSONResponse({"detail": "Demo usage limit reached. Please try again later."},
                                            429, headers={"Retry-After": str(int(queue[0]+seconds-current)+1)})
                    queue.append(current)
            return await call_next(request)

    @application.exception_handler(LifecycleError)
    async def lifecycle_error(_request: Request, exc: LifecycleError):
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)


    @application.exception_handler(UnsafeUpload)
    async def unsafe_upload_handler(_request: Request, exc: UnsafeUpload) -> JSONResponse:
        return JSONResponse(
            status_code=413 if isinstance(exc, UploadTooLarge) else 400,
            content={"detail": str(exc)},
        )

    @application.get("/api/health")
    def health(response: Response) -> dict[str, str]:
        try:
            with connect(config.database_path) as connection:
                connection.execute("SELECT 1 FROM submissions LIMIT 1")
            with connect(risk_db(config)) as connection:
                connection.execute("SELECT 1 FROM risk_assessments LIMIT 1")
            db_status = "ok"
        except Exception:
            response.status_code = 503
            db_status = "unavailable"
        return {
            "status": "ok" if db_status == "ok" else "degraded",
            "mode": "mock" if config.mock_mode else "gemini",
            "database": db_status,
        }

    @application.post("/api/health/gemini")
    async def gemini_health() -> dict[str, Any]:
        return await check_gemini(_demo_pdf("Gemini connectivity diagnostic"),
                                  enabled=not config.mock_mode and config.gemini_review_enabled,
                                  api_key=config.gemini_api_key, model_name=config.gemini_model)

    @application.get("/api/doc-types")
    def doc_types() -> list[dict[str, Any]]:
        return list(DOC_TYPES)

    @application.post("/api/demo/seed")
    def demo_seed() -> dict[str, Any]:
        return seed_demo(config.database_path, config.upload_dir)

    @application.post("/api/ingestion/classify")
    async def classify_uploads(request: Request, msme: bool = False) -> dict[str, Any]:
        try:
            form = await request.form(max_files=32, max_fields=0)
        except Exception as exc:
            raise HTTPException(400, "Could not parse bulk upload") from exc
        try:
            uploads = form.getlist("files")
            if not uploads or set(form.keys()) != {"files"}:
                raise HTTPException(422, "Supply one or more files")
            files = []
            for upload in uploads:
                if not isinstance(upload, StarletteUploadFile):
                    raise HTTPException(422, "Expected uploaded files")
                validated = _validate_received_upload(config, upload)
                files.append({"original_filename": safe_original_filename(upload.filename or "upload"),
                              "content": validated.content, "media_type": validated.media_type})
            return await classify_bulk(files, config, msme)
        finally:
            await form.close()

    @application.post("/api/submissions/drafts", status_code=201)
    def new_draft():
        return create_draft(config.database_path)

    @application.put("/api/submissions/{submission_id}/draft")
    async def update_draft(submission_id: str, request: Request):
        try:
            form = await request.form(max_files=32,max_fields=4,max_part_size=64*1024)
        except Exception as exc:
            raise HTTPException(400,"Could not parse draft multipart upload") from exc
        try:
            if set(form.keys()) - (SUPPORTED_DOCUMENT_TYPES | {"metadata_json","remove_slots_json","remove_document_ids_json","expected_updated_at"}):
                raise HTTPException(422,"Unsupported draft fields")
            try:
                metadata = json.loads(form.get("metadata_json","{}"))
                remove_slots = json.loads(form.get("remove_slots_json","[]"))
                remove_ids = json.loads(form.get("remove_document_ids_json","[]"))
                if not isinstance(metadata,dict) or not isinstance(remove_slots,list) or not all(isinstance(s,str) for s in remove_slots) or not isinstance(remove_ids,list) or not all(isinstance(s,str) for s in remove_ids):
                    raise ValueError()
            except (ValueError,TypeError) as exc:
                raise HTTPException(422,"Invalid draft metadata or removed slots") from exc
            files = []
            for slot in SUPPORTED_DOCUMENT_TYPES:
                uploads = form.getlist(slot)
                if slot != "gst_cert" and len(uploads)>1:
                    raise HTTPException(422,"Only GST accepts multiple files")
                for upload in uploads:
                    if not isinstance(upload,StarletteUploadFile):
                        raise HTTPException(422,f"{slot} must contain a file")
                    validated = _validate_received_upload(config, upload, slot)
                    files.append({"slot":slot,"content":validated.content,"media_type":validated.media_type,
                                  "original_filename":upload.filename or "upload"})
            try:
                return save_draft(config,submission_id,metadata,files,remove_slots,remove_ids,form.get("expected_updated_at"), actor="vendor" if request.url.path.startswith("/api/vendor/") else "reviewer")
            except (ValueError,TypeError) as exc:
                if isinstance(exc,LifecycleError):
                    raise
                raise HTTPException(422,"Check the name, state and contact details in this draft.") from exc
        finally:
            await form.close()

    @application.post("/api/submissions/{submission_id}/reopen")
    def reopen(submission_id: str, payload: RevisionRequest):
        return open_revision(config,submission_id,payload.mode,payload.reason)

    async def run_saved(submission_id, *, extractor=None):
        try:
            await verify_persisted(config,submission_id,extractor=extractor)
        except Exception:
            logger.exception("Saved verification failed for %s",submission_id)
            with transaction(config.database_path) as connection:
                connection.execute("UPDATE submissions SET status='processing_failed',updated_at=? WHERE id=? AND status='processing'",
                                   (event_now(),submission_id))
                append_audit_event(connection,submission_id,"VERIFICATION_FAILED",{"status":"processing_failed"})
            return
        await complete_automation(config,submission_id,live=True)

    async def check_contact(metadata):
        # A delivery address belongs to this submission. Never use it to find or merge vendors.
        value = metadata.get("contact_email")
        error = "Enter a valid contact email, such as name@company.com."
        if isinstance(value, str) and value.strip():
            if not config.check_contact_domain and config.email_delivery == "outbox":
                return
            try:
                await asyncio.to_thread(validate_email, value.strip(), allow_smtputf8=False,
                                        check_deliverability=True, timeout=4)
                return
            except EmailSyntaxError:
                pass
            except EmailNotValidError:
                error = "This domain cannot receive email. Check the spelling after @."
        raise HTTPException(422, detail={"field": "contact_email", "message": error})

    async def queue_verification(submission_id: str, response: Response, background_tasks: BackgroundTasks, *, actor="reviewer"):
        with connect(config.database_path) as connection:
            draft = connection.execute("SELECT metadata_json, parent_submission_id, status FROM submissions WHERE id=?",
                                       (submission_id,)).fetchone()
        checked_email = None
        if draft and draft["status"] == "draft":
            metadata = json.loads(draft["metadata_json"])
            # Retrying a legacy case without an email must not block technical recovery.
            if not draft["parent_submission_id"] or metadata.get("contact_email"):
                await check_contact(metadata)
                checked_email = metadata["contact_email"]
        result = reserve_verification(config,submission_id,actor=actor,checked_email=checked_email)
        if result["queued"]:
            with RunEvents(config.database_path,submission_id).stage("accepted","Saved documents accepted for verification"):
                pass
            background_tasks.add_task(run_saved,submission_id)
            response.status_code = 202
        elif result.get("duplicate_candidates"):
            background_tasks.add_task(notify_decision, config, submission_id)
        return result

    @application.post("/api/submissions/{submission_id}/verify")
    async def verify(submission_id: str, response: Response, background_tasks: BackgroundTasks):
        return await queue_verification(submission_id, response, background_tasks)

    @application.post("/api/submissions", status_code=201)
    async def submit(request: Request, response: Response, background_tasks: BackgroundTasks, live: bool = False) -> dict[str, Any]:
        try:
            form = await request.form(max_files=32, max_fields=32, max_part_size=64 * 1024)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Could not parse multipart form data") from exc
        try:
            metadata_values = form.getlist("metadata_json")
            if len(metadata_values) != 1 or not isinstance(metadata_values[0], str):
                raise HTTPException(status_code=422, detail="metadata_json must be supplied once as a JSON object")
            metadata_raw = metadata_values[0]
            if len(metadata_raw.encode("utf-8")) > 64 * 1024:
                raise HTTPException(status_code=413, detail="metadata_json exceeds the 64 KB limit")
            try:
                metadata = json.loads(metadata_raw)
            except json.JSONDecodeError as exc:
                raise HTTPException(status_code=422, detail="metadata_json must contain valid JSON") from exc
            if not isinstance(metadata, dict):
                raise HTTPException(status_code=422, detail="metadata_json must be a JSON object")

            if not metadata.get("parent_submission_id") or metadata.get("contact_email"):
                await check_contact(metadata)
            allowed_fields = set(SUPPORTED_DOCUMENT_TYPES) | {"metadata_json"}
            unexpected = set(form.keys()) - allowed_fields
            if unexpected:
                raise HTTPException(status_code=422, detail=f"Unsupported multipart fields: {', '.join(sorted(unexpected))}")
            files: list[dict[str, Any]] = []
            for slot in SUPPORTED_DOCUMENT_TYPES:
                values = form.getlist(slot)
                if not values:
                    continue
                if slot != "gst_cert" and len(values) > 1:
                    raise HTTPException(status_code=422, detail=f"Only gst_cert accepts multiple files")
                for upload in values:
                    if not isinstance(upload, StarletteUploadFile):
                        raise HTTPException(status_code=422, detail=f"{slot} must contain uploaded files")
                    try:
                        safe_file = _validate_received_upload(config, upload, slot)
                        files.append(
                            {
                                "slot": slot,
                                "original_filename": upload.filename or "upload",
                                "media_type": safe_file.media_type,
                                "content": safe_file.content,
                            }
                        )
                    finally:
                        await upload.close()
            try:
                if live:
                    result = reserve_live_submission(config, normalize_metadata(metadata), files)
                    with RunEvents(config.database_path, result["id"]).stage("accepted", f"Accepted {len(files)} validated uploads"):
                        pass
                    background_tasks.add_task(run_saved, result["id"], extractor=pipeline.classify_and_extract)
                    response.status_code = 202
                    return result
                result = await create_submission(
                    config.database_path,
                    config.upload_dir,
                    metadata,
                    files,
                    mock_mode=config.mock_mode,
                    gemini_review_enabled=config.gemini_review_enabled,
                    api_key=config.gemini_api_key,
                    model_name=config.gemini_model,
                    max_upload_bytes=config.max_upload_bytes,
                    demo_mode=config.onboarding_demo_mode,
                    allow_duplicates=config.allow_duplicate_demo_submissions,
                )
            except LifecycleError:
                raise
            except MissingParentDocument as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except MissingParentSubmission as exc:
                raise HTTPException(status_code=404, detail="Parent submission not found") from exc
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            await complete_automation(config, result["id"])
            return result
        finally:
            await form.close()

    def request_states(connection):
        return {r["submission_id"]: r["status"] for r in connection.execute(
            "SELECT submission_id,status FROM resubmit_tokens WHERE status='USED' OR (status='ACTIVE' AND expires_at>?)",
            (aop_utc_now(),))}

    @application.get("/api/submissions")
    def list_submissions(
        status: str | None = None,
        search: str | None = None,
        q: str | None = None,
        latest_only: bool = False,
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        term = (search or q or "").strip().casefold()
        with connect(config.database_path) as connection:
            query = """
                SELECT s.*, COUNT(d.id) AS document_count
                FROM submissions s LEFT JOIN documents d ON d.submission_id = s.id
            """
            params: list[Any] = []
            where: list[str] = []
            if status:
                where.append("s.status = ?")
                params.append(status.strip().lower())
            if where:
                query += " WHERE " + " AND ".join(where)
            query += " GROUP BY s.id ORDER BY s.updated_at DESC, s.created_at DESC"
            rows = connection.execute(query, params).fetchall()
            summaries = []
            indexed_rows, roots, latest = case_index(connection)
            requests = request_states(connection)
            reports = {r["submission_id"]: json.loads(r["report_json"]) for r in connection.execute(
                "SELECT submission_id,report_json FROM exception_reports")}
            for row in rows:
                case_latest = latest.get(roots[row["id"]], row["id"])
                if latest_only and case_latest != row["id"]:
                    continue
                metadata = json.loads(row["metadata_json"])
                haystack = " ".join(
                    [
                        row["id"],
                        str(metadata.get("legal_name", "")),
                        str(metadata.get("company_name", "")),
                        str(metadata.get("contact_email", "")),
                        str(metadata.get("pan", "")),
                        str(metadata.get("cin", "")),
                    ]
                ).casefold()
                if term and term not in haystack:
                    continue
                issues = reports.get(row["id"], {}).get("issues", [])
                workflow = vendor_portal.next_status(row["status"], None, requests.get(row["id"]), row["decision_source"])
                if case_latest == row["id"] and row["id"] not in requests and automatic_slots(
                        row["status"], reports.get(row["id"]), row["decision_source"]):
                    workflow = "pending_resubmit"
                if any(i["cause"] == "provider_failure" for i in issues):
                    workflow = "processing_failed"
                summaries.append(
                    {
                        "id": row["id"],
                        "parent_submission_id": row["parent_submission_id"],
                        "case_id": roots[row["id"]],
                        "workflow_status": workflow,
                        "exception_summary": " · ".join(dict.fromkeys(i.get("title", i["message"]) for i in issues))[:180],
                        "latest_submission_id": case_latest,
                        "latest_status": indexed_rows[case_latest]["status"],
                        "is_latest": case_latest == row["id"],
                        "status": row["status"],
                        "decision_source": row["decision_source"],
                        "legal_name": metadata.get("legal_name") or metadata.get("company_name", ""),
                        "contact_email": metadata.get("contact_email", ""),
                        "pan": metadata.get("pan", ""),
                        "document_count": row["document_count"],
                        "created_at": row["created_at"],
                        "updated_at": row["updated_at"],
                    }
                )
        total = len(summaries)
        return {"items": summaries[offset : offset + limit], "total": total, "limit": limit, "offset": offset}

    @application.get("/api/submissions/{submission_id}")
    def get_submission(submission_id: str) -> dict[str, Any]:
        with connect(config.database_path) as connection:
            submission = connection.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,)).fetchone()
            if not submission:
                raise HTTPException(status_code=404, detail="Submission not found")
            case = case_details(connection,submission_id)
            documents = connection.execute(
                "SELECT * FROM documents WHERE submission_id = ? ORDER BY slot, created_at",
                (submission_id,),
            ).fetchall()
            checks = connection.execute(
                "SELECT * FROM run_checks WHERE submission_id = ? ORDER BY created_at, check_code",
                (submission_id,),
            ).fetchall()
            audit = connection.execute(
                "SELECT * FROM audit_events WHERE submission_id = ? ORDER BY created_at, id",
                (submission_id,),
            ).fetchall()
            proposals = {r["id"]: r["status"] for r in connection.execute(
                "SELECT id,status FROM aop_proposals WHERE source_submission_id=?", (submission_id,))}
            children = connection.execute(
                "SELECT id, status, created_at, updated_at FROM submissions WHERE parent_submission_id = ? ORDER BY created_at",
                (submission_id,),
            ).fetchall()
            events = connection.execute("SELECT * FROM run_events WHERE submission_id=? ORDER BY id", (submission_id,)).fetchall()
            messages = connection.execute("SELECT * FROM vendor_messages WHERE submission_id=? ORDER BY created_at", (submission_id,)).fetchall()
            exceptions = connection.execute("SELECT report_json FROM exception_reports WHERE submission_id=?", (submission_id,)).fetchone()
            requested = connection.execute("SELECT status FROM resubmit_tokens WHERE submission_id=? ORDER BY created_at DESC LIMIT 1", (submission_id,)).fetchone()
            active_resubmit = connection.execute(
                """
                SELECT token, expires_at, required_slots_json, slot_reasons_json
                FROM resubmit_tokens WHERE submission_id = ? AND status = 'ACTIVE' AND expires_at > ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (submission_id, aop_utc_now()),
            ).fetchone()
        processing = processing_details(submission["status"], documents)
        request_state = "ACTIVE" if active_resubmit else requested["status"] if requested and requested["status"] == "USED" else None
        return {
            "id": submission["id"],
            **case,
            **processing,
            "children": [dict(row) for row in children],
            "duplicate_candidates": json.loads(submission["stage2_summary_json"]).get("duplicate_candidates", []),
            "parent_submission_id": submission["parent_submission_id"],
            "aop_version": submission["aop_version"],
            "child_submission_ids": [row["id"] for row in children],
            "correction_requested": bool(requested),
            "workflow_status": vendor_portal.next_status(submission["status"], processing["processing_status"], request_state, submission["decision_source"]),
            "active_resubmit_link": (
                {
                    "token": active_resubmit["token"],
                    "url": f"/resubmit/{active_resubmit['token']}",
                    "expires_at": active_resubmit["expires_at"],
                    "required_slots": json.loads(active_resubmit["required_slots_json"]),
                    "slot_reasons": json.loads(active_resubmit["slot_reasons_json"]),
                }
                if active_resubmit
                else None
            ),
            "run_events": [dict(row) for row in events],
            "vendor_messages": [dict(row) for row in messages],
            "exception_report": json.loads(exceptions["report_json"]) if exceptions else None,
            "status": submission["status"],
            "decision_source": submission["decision_source"],
            "metadata": json.loads(submission["metadata_json"]),
            "rule_matrix": json.loads(submission["rule_matrix_json"]),
            "stage2_summary": json.loads(submission["stage2_summary_json"]),
            "reviewer_name": submission["reviewer_name"],
            "decision_reason": submission["decision_reason"],
            "created_at": submission["created_at"],
            "updated_at": submission["updated_at"],
            "documents": [
                {
                    "id": row["id"],
                    "slot": row["slot"],
                    "original_filename": row["original_filename"],
                    "media_type": row["media_type"],
                    "size_bytes": row["size_bytes"],
                    "sha256": row["sha256"],
                    "classification": row["classification"],
                    "is_inherited": bool(row["is_inherited"]),
                    "reused_from_document_id": row["reused_from_document_id"],
                    "stage2": json.loads(row["stage2_json"]),
                    "preview_url": f"/api/documents/{row['id']}/file",
                    "created_at": row["created_at"],
                }
                for row in documents
            ],
            "checks": [
                {
                    "id": row["id"],
                    "run_id": row["run_id"],
                    "code": row["check_code"],
                    "status": row["status"],
                    "severity": row["severity"],
                    "message": row["message"],
                    "evidence": json.loads(row["evidence_json"]),
                    "created_at": row["created_at"],
                }
                for row in checks
            ],
            "feedback": [
                {**data, "reviewer_name": row["actor"], "created_at": row["created_at"],
                 "proposal_status": proposals.get(data["proposal_id"])}
                for row in reversed(audit) if row["event_type"] == "reviewer_feedback"
                for data in [json.loads(row["payload_json"])]
            ],
            "audit": [
                {
                    "id": row["id"],
                    "actor": row["actor"],
                    "event_type": row["event_type"],
                    "payload": json.loads(row["payload_json"]),
                    "created_at": row["created_at"],
                }
                for row in audit
            ],
            "children": [dict(row) for row in children],
        }

    @application.post("/api/vendor/session")
    def vendor_session(request: Request, response: Response):
        return vendor_portal.start_session(request, response, config)

    @application.get("/api/vendor/doc-types")
    def vendor_doc_types(request: Request):
        vendor_portal.owner(request)
        return doc_types()

    @application.post("/api/vendor/ingestion/classify")
    async def vendor_classify(request: Request, msme: bool = False):
        vendor_portal.owner(request)
        result = await classify_uploads(request, msme)
        # Keep provider errors and classification diagnostics in the reviewer workspace.
        fields = ("index", "input_index", "filename", "suggested_slot", "assigned",
                  "start_page", "end_page", "page_count", "pdf_base64")
        return {"suggestions": [{key: item[key] for key in fields if key in item} for item in result["suggestions"]],
                "missing_slots": result["missing_slots"]}

    @application.post("/api/vendor/submissions/drafts", status_code=201)
    def vendor_draft(request: Request):
        return vendor_portal.create_owned_draft(config, request)

    @application.get("/api/vendor/submissions")
    def vendor_history(request: Request):
        allowed = vendor_portal.own_ids(config, request)
        with connect(config.database_path) as connection:
            rows, roots, latest = case_index(connection)
            items = []
            requests = request_states(connection)
            for sid in allowed:
                row = rows[sid]
                metadata = json.loads(row["metadata_json"])
                docs = connection.execute("SELECT * FROM documents WHERE submission_id=?", (sid,)).fetchall()
                processing = processing_details(row["status"], docs)["processing_status"]
                workflow = vendor_portal.next_status(row["status"], processing, requests.get(sid), row["decision_source"])
                if workflow == "needs_review" and latest.get(roots[sid]) == sid:
                    report = connection.execute("SELECT report_json FROM exception_reports WHERE submission_id=?", (sid,)).fetchone()
                    if report and automatic_slots(row["status"], json.loads(report["report_json"]), row["decision_source"]):
                        workflow = "pending_resubmit"
                items.append({"id": sid, "status": row["status"], "processing_status": processing,
                    "workflow_status": workflow,
                    "legal_name": metadata.get("legal_name") or metadata.get("legal_name_declared", ""),
                    "created_at": row["created_at"], "updated_at": row["updated_at"],
                    "is_latest": latest.get(roots[sid], sid) == sid,
                    "parent_submission_id": row["parent_submission_id"]})
        return {"items": sorted(items, key=lambda item: item["updated_at"], reverse=True)}

    @application.get("/api/vendor/submissions/{submission_id}")
    def vendor_detail(submission_id: str, request: Request):
        vendor_portal.require_owned(config, request, submission_id)
        detail = get_submission(submission_id)
        result = vendor_portal.safe_detail(detail, vendor_portal.own_ids(config, request))
        report = detail["exception_report"]
        # Older completed runs may have actionable findings but no token. Reading
        # a report never creates a token or sends a notification.
        if detail["is_latest"] and detail["processing_status"] == "complete":
            slots = automatic_slots(detail["status"], report, detail["decision_source"])
            if slots and not detail["active_resubmit_link"] and result["workflow_status"] != "processing":
                result["correction"] = {"url": "", "required_slots": slots,
                    "slot_reasons": {slot: report["slot_reasons"][slot] for slot in slots}}
                result["workflow_status"] = "pending_resubmit"
            if result.get("correction") and report and any(i.get("material") for i in report["issues"]):
                result["correction"]["review_pending"] = True
        return result

    @application.post("/api/vendor/submissions/{submission_id}/correction")
    def vendor_correction(submission_id: str, request: Request):
        detail = vendor_detail(submission_id, request)
        correction = detail.get("correction")
        if not correction or detail["workflow_status"] != "pending_resubmit":
            raise HTTPException(409, "This application has no pending request.")
        if correction["url"]:
            return {"url": correction["url"]}
        try:
            link = create_resubmit_link(config.database_path, submission_id, "Automated workflow",
                allow_correctable_rejected=True, reuse_active=True, scope=correction["required_slots"])
        except ValueError as exc:
            raise HTTPException(409, "This request has changed.") from exc
        return {"url": link["url"]}

    @application.put("/api/vendor/submissions/{submission_id}/draft")
    async def vendor_save(submission_id: str, request: Request):
        vendor_portal.require_owned(config, request, submission_id)
        if get_submission(submission_id)["parent_submission_id"]:
            raise HTTPException(403, "This revision is managed by the onboarding team.")
        return await update_draft(submission_id, request)

    @application.post("/api/vendor/submissions/{submission_id}/verify")
    async def vendor_verify(submission_id: str, request: Request, response: Response, background_tasks: BackgroundTasks):
        vendor_portal.require_owned(config, request, submission_id)
        if get_submission(submission_id)["parent_submission_id"]:
            raise HTTPException(403, "This revision is managed by the onboarding team.")
        result = await queue_verification(submission_id, response, background_tasks, actor="vendor")
        return {k: result[k] for k in ("id", "status")}

    @application.post("/api/vendor/submissions/{submission_id}/retry")
    async def vendor_retry(submission_id: str, request: Request, response: Response, background_tasks: BackgroundTasks):
        vendor_portal.require_owned(config, request, submission_id)
        detail = get_submission(submission_id)
        if not detail["is_latest"] or detail["processing_status"] not in {"technical_failure", "interrupted"} or detail["status"] in {"approved", "draft", "processing", "duplicate_candidate"}:
            raise HTTPException(409, "Only an unfinished technical verification can be retried.")
        revision = open_revision(config, submission_id, "recover", "Vendor retried an interrupted verification", actor="vendor")
        if revision.get("reused"):
            return {k: revision[k] for k in ("id", "status")}
        result = await queue_verification(revision["id"], response, background_tasks, actor="vendor")
        return {k: result[k] for k in ("id", "status")}

    @application.get("/api/documents/{document_id}/file")
    def preview_document(document_id: str) -> Response:
        with connect(config.database_path) as connection:
            row = connection.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Document not found")
        try:
            storage_name = str(uuid.UUID(row["storage_name"]))
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="Document file not found") from exc
        root = config.upload_dir.resolve()
        path = (root / storage_name).resolve()
        if path.parent != root:
            raise HTTPException(status_code=404, detail="Document file not found")
        extension = {"application/pdf": "pdf", "image/jpeg": "jpg", "image/png": "png"}.get(row["media_type"])
        if not extension:
            raise HTTPException(status_code=415, detail="Unsupported preview media type")
        return storage.preview(
            path,
            media_type=row["media_type"],
            headers={
                "Content-Disposition": f'inline; filename="preview.{extension}"',
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            },
        )

    async def review(submission_id, payload):
        submission = get_submission(submission_id)
        if not submission["is_latest"] or submission["status"] in {"processing", "processing_failed", "draft", "duplicate_candidate"}:
            raise HTTPException(422, "Review the latest completed verification")
        try:
            analysis = await analyse(config, submission, payload)
            record_review(config.database_path, submission, payload, analysis)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if isinstance(payload, OverrideRequest):
            await complete_automation(config, submission_id)
        updated = get_submission(submission_id)
        updated["aop_proposal_id"] = updated["feedback"][0]["proposal_id"]
        return updated

    @application.post("/api/submissions/{submission_id}/feedback")
    async def feedback(submission_id: str, payload: ReviewerFeedback):
        return await review(submission_id, payload)

    @application.post("/api/submissions/{submission_id}/override")
    async def override_submission(submission_id: str, payload: OverrideRequest):
        return await review(submission_id, payload)

    @application.get("/api/aop")
    def aop() -> dict[str, Any]:
        return get_aop(config.database_path)

    @application.post("/api/aop/propose", status_code=201)
    async def propose_aop(payload: ProposeAopRequest) -> dict[str, Any]:
        with connect(config.database_path) as connection:
            base_version, active_config = active_aop_config(connection)
            source_context = None
            if payload.source_submission_id:
                source = connection.execute(
                    "SELECT id, status, metadata_json, rule_matrix_json FROM submissions WHERE id = ?",
                    (payload.source_submission_id,),
                ).fetchone()
                if not source:
                    raise HTTPException(status_code=404, detail="Source submission not found")
                if source["status"] in {"processing", "processing_failed", "draft", "duplicate_candidate"}:
                    raise HTTPException(422, "Choose a completed source verification")
                documents = connection.execute(
                    "SELECT id, slot, classification, stage2_json FROM documents WHERE submission_id = ?",
                    (payload.source_submission_id,),
                ).fetchall()
                source_context = {
                    "submission_id": source["id"],
                    "metadata": json.loads(source["metadata_json"]),
                    "checks": [
                        check
                        for check in json.loads(source["rule_matrix_json"] or "[]")
                        if isinstance(check, dict) and check.get("status") in {"review", "fail"}
                    ],
                    "documents": [
                        {
                            "id": row["id"],
                            "slot": row["slot"],
                            "classification": row["classification"],
                            "stage2": json.loads(row["stage2_json"]),
                        }
                        for row in documents
                    ],
                }
                if technical(source_context["checks"], source_context["documents"]):
                    raise HTTPException(422, "Recover technical failures before proposing a learning")
        try:
            draft = await propose_patch_from_note(
                payload.override_note,
                active_config,
                source_context,
                mock_mode=config.mock_mode or not config.gemini_review_enabled,
                api_key=config.gemini_api_key,
                model_name=config.gemini_model,
            )
            for op in draft["ops"]:
                if op["op"] == "add_verified_alias":
                    if source_context:
                        op["source_submission_id"] = payload.source_submission_id
                    else:
                        draft["unsupported_reason"] = "Select a verified source submission to scope this alias."
            proposed_config, diffs = apply_patch(active_config, draft["ops"],
                                                 source_metadata=source_context["metadata"] if source_context else None)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        diff_summary = proposal_diff_summary(diffs)
        if not diffs and draft.get("diff_summary"):
            diff_summary = str(draft["diff_summary"])
        report = run_regression_dry_run(config.database_path, proposed_config)
        proposal_id = new_proposal_id()
        created_at = aop_utc_now()
        with connect(config.database_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                INSERT INTO aop_proposals(
                    id, base_version, source_submission_id, reviewer_name, override_note, proposed_patch_json,
                    proposed_config_json, diff_summary, ai_rationale, unsupported_reason, dry_run_report_json,
                    status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'DRAFT', ?)
                """,
                (
                    proposal_id,
                    base_version,
                    payload.source_submission_id,
                    payload.reviewer_name,
                    payload.override_note,
                    json.dumps(draft["ops"], sort_keys=True),
                    json.dumps(proposed_config, sort_keys=True),
                    diff_summary,
                    draft["rationale"],
                    draft["unsupported_reason"],
                    json.dumps(report, sort_keys=True),
                    created_at,
                ),
            )
            if payload.source_submission_id:
                append_audit_event(
                    connection,
                    payload.source_submission_id,
                    "AOP_PROPOSAL_CREATED",
                    {"proposal_id": proposal_id, "base_version": base_version, "diff_summary": diff_summary},
                    payload.reviewer_name,
                )
            row = connection.execute("SELECT * FROM aop_proposals WHERE id = ?", (proposal_id,)).fetchone()
        return proposal_record(row)

    @application.get("/api/aop/proposals")
    def list_aop_proposals(status: str | None = None) -> list[dict[str, Any]]:
        with connect(config.database_path) as connection:
            if status:
                normalized = status.strip().upper()
                if normalized not in {"DRAFT", "MERGED", "DISCARDED"}:
                    raise HTTPException(status_code=422, detail="status must be DRAFT, MERGED, or DISCARDED")
                rows = connection.execute(
                    "SELECT * FROM aop_proposals WHERE status = ? ORDER BY created_at DESC, id DESC",
                    (normalized,),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM aop_proposals ORDER BY created_at DESC, id DESC"
                ).fetchall()
        return [proposal_record(row) for row in rows]

    @application.post("/api/aop/proposals/{proposal_id}/dry-run")
    def refresh_aop_dry_run(proposal_id: str) -> dict[str, Any]:
        with connect(config.database_path) as connection:
            row = connection.execute("SELECT * FROM aop_proposals WHERE id = ?", (proposal_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="AOP proposal not found")
        report = run_regression_dry_run(config.database_path, json.loads(row["proposed_config_json"]))
        with connect(config.database_path) as connection:
            connection.execute(
                "UPDATE aop_proposals SET dry_run_report_json = ? WHERE id = ?",
                (json.dumps(report, sort_keys=True), proposal_id),
            )
            updated = connection.execute("SELECT * FROM aop_proposals WHERE id = ?", (proposal_id,)).fetchone()
        return proposal_record(updated)

    @application.post("/api/aop/proposals/{proposal_id}/merge")
    def merge_aop_proposal(proposal_id: str, payload: MergeAopProposalRequest) -> dict[str, Any]:
        now = aop_utc_now()
        with connect(config.database_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            proposal = connection.execute("SELECT * FROM aop_proposals WHERE id = ?", (proposal_id,)).fetchone()
            if not proposal:
                raise HTTPException(status_code=404, detail="AOP proposal not found")
            active_version, _ = active_aop_config(connection)
            if int(proposal["base_version"]) != active_version:
                raise HTTPException(status_code=409, detail="AOP changed since this proposal was drafted; refresh or redraft it")
            if proposal["status"] != "DRAFT":
                raise HTTPException(status_code=409, detail="Only DRAFT AOP proposals can be merged")
            if proposal["unsupported_reason"]:
                raise HTTPException(status_code=400, detail="Unsupported proposals cannot be merged")
            if not json.loads(proposal["proposed_patch_json"]):
                raise HTTPException(status_code=400, detail="There are no supported patch operations to merge")
            report = run_regression_dry_run(
                config.database_path,
                json.loads(proposal["proposed_config_json"]),
            )
            connection.execute(
                "UPDATE aop_proposals SET dry_run_report_json = ? WHERE id = ?",
                (json.dumps(report, sort_keys=True), proposal_id),
            )
            if int(report.get("regression_count", 0)) > 0 and not payload.acknowledge_regressions:
                connection.commit()
                raise HTTPException(status_code=400, detail="Acknowledge the regression risks before merging this proposal")
            proposed = json.loads(proposal["proposed_config_json"])
            aliases = proposed.get("aliases") or {"legal_names": [], "bank_holders": []}
            merged_version = int(connection.execute("SELECT COALESCE(MAX(version), 0) + 1 AS n FROM aop_versions").fetchone()["n"])
            connection.execute(
                """
                INSERT INTO aop_versions(
                    version, is_active, aliases_json, config_json, created_by, change_reason, created_at
                ) VALUES (?, 1, ?, ?, ?, ?, ?)
                """,
                (
                    merged_version,
                    json.dumps(aliases, sort_keys=True),
                    json.dumps(proposed, sort_keys=True),
                    payload.reviewer_name,
                    proposal["override_note"],
                    now,
                ),
            )
            connection.execute(
                "UPDATE aop_proposals SET status = 'MERGED', merged_version = ?, decided_at = ? WHERE id = ?",
                (merged_version, now, proposal_id),
            )
            append_audit_event(
                connection,
                proposal["source_submission_id"],
                "AOP_PROPOSAL_MERGED",
                {"proposal_id": proposal_id, "merged_version": merged_version, "reviewer_name": payload.reviewer_name},
                payload.reviewer_name,
            )
            updated = connection.execute("SELECT * FROM aop_proposals WHERE id = ?", (proposal_id,)).fetchone()
        return proposal_record(updated)

    @application.post("/api/aop/proposals/{proposal_id}/discard")
    def discard_aop_proposal(proposal_id: str, payload: DiscardAopProposalRequest) -> dict[str, Any]:
        now = aop_utc_now()
        with connect(config.database_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            proposal = connection.execute("SELECT * FROM aop_proposals WHERE id = ?", (proposal_id,)).fetchone()
            if not proposal:
                raise HTTPException(status_code=404, detail="AOP proposal not found")
            if proposal["status"] != "DRAFT":
                raise HTTPException(status_code=409, detail="Only DRAFT AOP proposals can be discarded")
            connection.execute(
                "UPDATE aop_proposals SET status = 'DISCARDED', decided_at = ? WHERE id = ?",
                (now, proposal_id),
            )
            append_audit_event(
                connection,
                proposal["source_submission_id"],
                "AOP_PROPOSAL_DISCARDED",
                {"proposal_id": proposal_id, "reason": payload.reason or "", "reviewer_name": payload.reviewer_name},
                payload.reviewer_name,
            )
            updated = connection.execute("SELECT * FROM aop_proposals WHERE id = ?", (proposal_id,)).fetchone()
        return proposal_record(updated)

    @application.post("/api/submissions/{submission_id}/resubmit-link")
    def create_scoped_resubmit_link(submission_id: str, payload: ResubmitLinkRequest, background_tasks: BackgroundTasks) -> dict[str, Any]:
        try:
            link = create_resubmit_link(
                config.database_path,
                submission_id,
                payload.reviewer_name,
                payload.expires_in_days,
                allow_correctable_rejected=True,
            )
            background_tasks.add_task(notify_decision, config, submission_id, requested_link=link)
            return link
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Submission not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @application.get("/api/resubmit/{token}")
    def resubmit_details(token: str) -> dict[str, Any]:
        try:
            return get_resubmit_info(config.database_path, token)
        except ResubmitTokenError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @application.get("/api/resubmit/{token}/receipt")
    def receipt(token: str):
        return scoped_receipt(config,token)

    @application.post("/api/resubmit/{token}")
    async def receive_resubmission(token: str, request: Request, response: Response, background_tasks: BackgroundTasks, live: bool = False) -> dict[str, Any]:
        # Reject invalid or expired bearer links before reading uploaded files.
        try:
            resubmit_service._active_token(config.database_path,token)
        except ResubmitTokenError as exc:
            raise HTTPException(exc.status_code,str(exc)) from exc
        try:
            form = await request.form(max_files=32, max_fields=32, max_part_size=64 * 1024)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Could not parse multipart form data") from exc
        uploads: dict[str, list[dict[str, Any]]] = {}
        try:
            unexpected = set(form.keys()) - set(SUPPORTED_DOCUMENT_TYPES)
            if unexpected:
                raise HTTPException(status_code=422, detail=f"Unsupported multipart fields: {', '.join(sorted(unexpected))}")
            for slot in SUPPORTED_DOCUMENT_TYPES:
                values = form.getlist(slot)
                if slot != "gst_cert" and len(values) > 1:
                    raise HTTPException(status_code=422, detail="Only gst_cert accepts multiple files")
                for upload in values:
                    if not isinstance(upload, StarletteUploadFile):
                        raise HTTPException(status_code=422, detail=f"{slot} must contain uploaded files")
                    try:
                        safe_file = _validate_received_upload(config, upload, slot)
                        uploads.setdefault(slot, []).append(
                            {
                                "slot": slot,
                                "original_filename": upload.filename or "upload",
                                "media_type": safe_file.media_type,
                                "content": safe_file.content,
                            }
                        )
                    finally:
                        await upload.close()
            try:
                if live:
                    result = reserve_scoped_revision(config, token, uploads)
                    child_id = result["child_submission_id"]
                    with RunEvents(config.database_path, child_id).stage("accepted", "Accepted requested replacement documents"):
                        pass
                    background_tasks.add_task(run_saved, child_id, extractor=resubmit_service.classify_and_extract)
                    response.status_code = 202
                    return result
                result = reserve_scoped_revision(config,token,uploads)
                try:
                    outcome = await verify_persisted(config,result["child_submission_id"],extractor=resubmit_service.classify_and_extract)
                except Exception:
                    logger.exception("Saved scoped verification failed")
                    with transaction(config.database_path) as connection:
                        connection.execute("UPDATE submissions SET status='processing_failed',updated_at=? WHERE id=?",
                                           (event_now(),result["child_submission_id"]))
                    return {**result,"status":"processing_failed","message":"Files are saved; the reviewer can retry verification."}
                await complete_automation(config,result["child_submission_id"])
                return {**result,"status":outcome["status"],"message":"Your resubmission was received and verification completed."}
            except ResubmitTokenError as exc:
                raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        finally:
            await form.close()

    @application.get("/api/submissions/{submission_id}/diff")
    def submission_diff(submission_id: str) -> dict[str, Any]:
        try:
            return get_submission_diff(config.database_path, submission_id)
        except KeyError as exc:
            if str(exc).strip("'") == submission_id:
                raise HTTPException(status_code=404, detail="Submission not found") from exc
            raise HTTPException(status_code=404, detail="Submission has no parent resubmission") from exc

    if dist := os.getenv("FRONTEND_DIST"):
        root = Path(dist)
        application.mount("/assets", StaticFiles(directory=root / "assets"), name="assets")

        @application.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            if path.split("/", 1)[0] == "api":
                raise HTTPException(404, "Unknown API endpoint")
            return FileResponse(root / "index.html", headers={"Cache-Control": "no-cache"})

    return application

app = create_app()
