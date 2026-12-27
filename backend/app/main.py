from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.datastructures import UploadFile as StarletteUploadFile

from .config import Settings
from .db import connect, initialize_database
from .models import OverrideRequest
from .pipeline import (
    MissingParentDocument,
    MissingParentSubmission,
    apply_override,
    create_submission,
    get_aop,
    seed_demo,
)
from .security import UploadTooLarge, UnsafeUpload, inspect_and_sanitize, read_upload_bytes
from .validators import DOC_TYPES, SUPPORTED_DOCUMENT_TYPES


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(_application: FastAPI):
        config.database_path.parent.mkdir(parents=True, exist_ok=True)
        config.upload_dir.mkdir(parents=True, exist_ok=True)
        initialize_database(config.database_path)
        yield

    application = FastAPI(
        title="Zamp Vendor Onboarding Verification API",
        version="2.0.0",
        lifespan=lifespan,
    )
    application.state.settings = config

    @application.exception_handler(UnsafeUpload)
    async def unsafe_upload_handler(_request: Request, exc: UnsafeUpload) -> JSONResponse:
        return JSONResponse(
            status_code=413 if isinstance(exc, UploadTooLarge) else 400,
            content={"detail": str(exc)},
        )

    @application.get("/api/health")
    def health() -> dict[str, str]:
        try:
            with connect(config.database_path) as connection:
                connection.execute("SELECT 1").fetchone()
            db_status = "ok"
        except Exception:
            db_status = "unavailable"
        return {
            "status": "ok" if db_status == "ok" else "degraded",
            "mode": "mock" if config.mock_mode else "gemini",
            "database": db_status,
        }

    @application.get("/api/doc-types")
    def doc_types() -> list[dict[str, Any]]:
        return list(DOC_TYPES)

    @application.post("/api/demo/seed")
    def demo_seed() -> dict[str, Any]:
        return seed_demo(config.database_path, config.upload_dir)

    @application.post("/api/submissions", status_code=201)
    async def submit(request: Request) -> dict[str, Any]:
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
                        content = read_upload_bytes(upload, config.max_upload_bytes)
                        safe_file = inspect_and_sanitize(
                            upload.filename or "",
                            content,
                            max_bytes=config.max_upload_bytes,
                            max_pdf_pages=config.max_pdf_pages,
                            max_image_pixels=config.max_image_pixels,
                        )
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
                )
            except MissingParentDocument as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except MissingParentSubmission as exc:
                raise HTTPException(status_code=404, detail="Parent submission not found") from exc
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            return result
        finally:
            await form.close()

    @application.get("/api/submissions")
    def list_submissions(
        status: str | None = None,
        search: str | None = None,
        q: str | None = None,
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
            query += " GROUP BY s.id ORDER BY s.created_at DESC"
            rows = connection.execute(query, params).fetchall()
            summaries = []
            for row in rows:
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
                summaries.append(
                    {
                        "id": row["id"],
                        "parent_submission_id": row["parent_submission_id"],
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
            children = connection.execute(
                "SELECT id, status, created_at, updated_at FROM submissions WHERE parent_submission_id = ? ORDER BY created_at",
                (submission_id,),
            ).fetchall()
        return {
            "id": submission["id"],
            "parent_submission_id": submission["parent_submission_id"],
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

    @application.get("/api/documents/{document_id}/file")
    def preview_document(document_id: str) -> FileResponse:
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
        if path.parent != root or not path.is_file():
            raise HTTPException(status_code=404, detail="Document file not found")
        extension = {"application/pdf": "pdf", "image/jpeg": "jpg", "image/png": "png"}.get(row["media_type"])
        if not extension:
            raise HTTPException(status_code=415, detail="Unsupported preview media type")
        return FileResponse(
            path,
            media_type=row["media_type"],
            headers={
                "Content-Disposition": f'inline; filename="preview.{extension}"',
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            },
        )

    @application.post("/api/submissions/{submission_id}/override")
    def override_submission(submission_id: str, payload: OverrideRequest) -> dict[str, Any]:
        try:
            apply_override(config.database_path, submission_id, payload)
            return get_submission(submission_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Submission not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @application.get("/api/aop")
    def aop() -> dict[str, Any]:
        return get_aop(config.database_path)

    return application

app = create_app()
