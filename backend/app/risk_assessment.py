"""Standalone vendor-session risk assessments. No changes to onboarding records or AOP."""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import date, datetime, timezone

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from urllib.parse import quote
from starlette.datastructures import UploadFile
from . import storage
from .vendor_portal import owner

from .config import Settings
from .db import connect, transaction
from .risk_ai import extract_document
from .risk_policy import DOCUMENTS, expected_years
from .risk_judgment import assess_risk
from .gemini import _diagnostic
from .security import UnsafeUpload, inspect_and_sanitize, read_upload_bytes, safe_original_filename

logger = logging.getLogger(__name__)


def now():
    return datetime.now(timezone.utc).isoformat()


def risk_db(config):
    return config.database_path.with_name(config.database_path.stem + "-risk.sqlite3")


RISK_SCHEMA = """CREATE TABLE IF NOT EXISTS risk_assessments (
          id TEXT PRIMARY KEY, vendor_name TEXT NOT NULL, status TEXT NOT NULL,
          documents_json TEXT NOT NULL, report_json TEXT, review_json TEXT,
          as_of TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
          error TEXT
        );
        CREATE TABLE IF NOT EXISTS risk_owners (
          assessment_id TEXT PRIMARY KEY REFERENCES risk_assessments(id),
          owner_hash TEXT NOT NULL
        );"""


def initialize_risk(config):
    with connect(risk_db(config)) as con:
        con.executescript(RISK_SCHEMA)
        con.execute("UPDATE risk_assessments SET status='failed', error='Assessment interrupted by restart', updated_at=? WHERE status='processing'", (now(),))


def record(config, assessment_id):
    with connect(risk_db(config)) as con:
        row = con.execute("SELECT * FROM risk_assessments WHERE id=?", (assessment_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Risk assessment not found")
    output = dict(row)
    for key in ("documents", "report", "review"):
        raw = output.pop(key + "_json")
        output[key] = json.loads(raw) if raw else None
    return output


def path_for(config, assessment_id, slot):
    return config.upload_dir / "risk_assessments" / assessment_id / f"{slot}.pdf"


async def run_assessment(config: Settings, assessment_id: str):
    case = record(config, assessment_id)
    docs = case["documents"]
    as_of = date.fromisoformat(case["as_of"])
    facts = {}
    # Bounded concurrent work: six docs, no separate worker system.
    limiter = asyncio.Semaphore(3)

    async def process(slot, doc):
        async with limiter:
            try:
                accepted, info = await extract_document(config, slot, case["vendor_name"], doc["filename"],
                                                        await asyncio.to_thread(storage.read, path_for(config, assessment_id, slot)), expected_years(as_of))
                return slot, accepted, info
            except Exception as exc:
                # Provider/parse failures are data availability problems, not adverse risk evidence.
                logger.warning("Risk document extraction failed: assessment=%s slot=%s", assessment_id, slot)
                return slot, {}, {"status": "technical_failure", **_diagnostic(exc)}

    try:
        for completed in asyncio.as_completed([process(slot, doc) for slot, doc in docs.items()]):
            slot, accepted, info = await completed
            facts[slot] = accepted
            docs[slot].update(info)
            with transaction(risk_db(config)) as con:
                con.execute("UPDATE risk_assessments SET documents_json=?, updated_at=? WHERE id=?",
                            (json.dumps(docs), now(), assessment_id))
        report = await assess_risk(config, facts, docs, as_of)
        with transaction(risk_db(config)) as con:
            con.execute("UPDATE risk_assessments SET status='completed',report_json=?,updated_at=? WHERE id=?",
                        (json.dumps(report, allow_nan=False), now(), assessment_id))
    except Exception:
        logger.exception("Risk assessment failed: %s", assessment_id)
        with transaction(risk_db(config)) as con:
            con.execute("UPDATE risk_assessments SET status='failed',error='Could not complete assessment',updated_at=? WHERE id=?",
                        (now(), assessment_id))


def vendor_record(config, assessment_id, owner_hash):
    with connect(risk_db(config)) as con:
        owned = con.execute("SELECT 1 FROM risk_owners WHERE assessment_id=? AND owner_hash=?",
                            (assessment_id, owner_hash)).fetchone()
    if not owned:
        raise HTTPException(404, "Risk assessment not found")
    case = record(config, assessment_id)
    case.pop("review", None)
    case["documents"] = {slot: {"filename": doc["filename"], "status": doc["status"]}
                         for slot, doc in case["documents"].items()}
    return case


def risk_router(config: Settings):
    router = APIRouter(prefix="/api/vendor/risk-assessments", tags=["standalone-risk"])

    @router.get("")
    def list_cases(request: Request):
        key = owner(request)
        with connect(risk_db(config)) as con:
            rows = con.execute("""SELECT a.id, a.vendor_name, a.status, a.created_at, a.report_json
                FROM risk_assessments a JOIN risk_owners o ON o.assessment_id=a.id
                WHERE o.owner_hash=? ORDER BY a.created_at DESC""", (key,)).fetchall()
        cases = []
        for row in rows:
            case = dict(row)
            report = json.loads(case.pop("report_json") or "null")
            case["report"] = {k: report[k] for k in ("classification", "overall_score", "provisional", "decision")} if report else None
            cases.append(case)
        return cases

    @router.post("", status_code=202)
    async def create_case(request: Request, background: BackgroundTasks):
        key = owner(request)
        if config.mock_mode or not config.gemini_review_enabled or not config.gemini_api_key:
            raise HTTPException(503, "Risk assessment is unavailable. Please contact the onboarding team.")
        form = await request.form(max_files=6, max_fields=1)
        try:
            vendor = form.get("vendor_name")
            if not isinstance(vendor, str) or not 1 <= len(vendor.strip()) <= 200:
                raise HTTPException(422, "Enter the vendor's full legal name.")
            if set(form.keys()) - {"vendor_name", *DOCUMENTS}:
                raise HTTPException(422, "Unknown document slot.")
            uploads = {}
            for slot in DOCUMENTS:
                items = form.getlist(slot)
                if not items:
                    continue
                if len(items) != 1 or not isinstance(items[0], UploadFile):
                    raise HTTPException(422, f"Supply one PDF for {slot}.")
                upload = items[0]
                filename = safe_original_filename(upload.filename or "upload")
                try:
                    safe = inspect_and_sanitize(filename, read_upload_bytes(upload, config.max_upload_bytes),
                                                max_bytes=config.max_upload_bytes, max_pdf_pages=config.max_pdf_pages,
                                                max_image_pixels=config.max_image_pixels)
                except UnsafeUpload as exc:
                    raise type(exc)(f"{filename}: {exc}") from exc
                if safe.media_type != "application/pdf":
                    raise HTTPException(422, "Risk assessment accepts PDF documents only.")
                uploads[slot] = (filename, safe.content)
            if not uploads:
                raise HTTPException(422, "Upload at least one document.")
            assessment_id = str(uuid.uuid4())
            docs = {}
            saved = []
            try:
                for slot, (filename, content) in uploads.items():
                    path = path_for(config, assessment_id, slot)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    await asyncio.to_thread(storage.save, path, content)
                    saved.append(path)
                    docs[slot] = {"filename": filename, "status": "processing"}
                stamp = now()
                with transaction(risk_db(config)) as con:
                    con.execute("""INSERT INTO risk_assessments(id,vendor_name,status,documents_json,as_of,created_at,updated_at)
                                   VALUES (?,?,'processing',?,?,?,?)""",
                                (assessment_id, vendor.strip(), json.dumps(docs), date.today().isoformat(), stamp, stamp))
                    con.execute("INSERT INTO risk_owners(assessment_id,owner_hash) VALUES(?,?)", (assessment_id, key))
            except Exception:
                for path in saved:
                    await asyncio.to_thread(storage.discard, path)
                raise
            background.add_task(run_assessment, config, assessment_id)
            return vendor_record(config, assessment_id, key)
        finally:
            await form.close()

    @router.get("/{assessment_id}")
    def detail(assessment_id: str, request: Request):
        return vendor_record(config, assessment_id, owner(request))

    @router.get("/{assessment_id}/documents/{slot}")
    def document(assessment_id: str, slot: str, request: Request):
        case = vendor_record(config, assessment_id, owner(request))
        if slot not in case["documents"] or slot not in DOCUMENTS:
            raise HTTPException(404, "Risk document not found")
        path = path_for(config, assessment_id, slot)
        filename = quote(case["documents"][slot]["filename"], safe="")
        return storage.preview(path, "application/pdf", {
            "Content-Disposition": f"inline; filename*=UTF-8''{filename}",
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    return router
