from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from io import BytesIO
from pathlib import Path
from typing import Any

from pypdf import PdfWriter

from .db import connect, transaction
from .fixtures import demo_fixtures
from .gemini import classify_and_extract, utc_now
from .models import OverrideRequest, SubmissionMetadata
from .security import safe_original_filename
from .validators import evaluate_rule_matrix, route_decision


class MissingParentSubmission(ValueError):
    pass


class MissingParentDocument(ValueError):
    pass


def append_audit_event(
    connection: sqlite3.Connection,
    submission_id: str | None,
    event_type: str,
    payload: dict[str, Any],
    actor: str = "system",
) -> None:
    connection.execute(
        """
        INSERT INTO audit_events(id, submission_id, actor, event_type, payload_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (str(uuid.uuid4()), submission_id, actor, event_type, json.dumps(payload, sort_keys=True), utc_now()),
    )


def normalize_metadata(raw_metadata: dict[str, Any]) -> dict[str, Any]:
    metadata = SubmissionMetadata.model_validate(raw_metadata).model_dump(exclude_none=True)
    legal_name = str(
        metadata.get("legal_name_declared")
        or metadata.get("legal_name")
        or metadata.get("company_name")
        or metadata.get("company_legal_name")
        or metadata.get("vendor_name")
        or ""
    ).strip()
    if legal_name:
        metadata["legal_name"] = legal_name
    if metadata.get("contact_email"):
        metadata["contact_email"] = str(metadata["contact_email"]).strip()
    if metadata.get("state_declared"):
        metadata["state_declared"] = str(metadata["state_declared"]).strip()
    pan = str(metadata.get("pan") or metadata.get("company_pan") or "").strip().upper()
    if pan:
        metadata["pan"] = pan
    gst_values: list[str] = []
    for key in ("gstins", "gstin_numbers", "gstin"):
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            gst_values.append(value.strip().upper())
        elif isinstance(value, list):
            gst_values.extend(str(item).strip().upper() for item in value if str(item).strip())
    metadata["gstins"] = list(dict.fromkeys(gst_values))
    metadata.pop("gstin", None)
    for canonical, alternatives in (
        ("cin", ("cin", "cin_number")),
        ("udyam_number", ("udyam_number", "udyam_no")),
        ("ifsc", ("ifsc", "ifsc_code")),
    ):
        value = next((metadata.get(key) for key in alternatives if metadata.get(key)), "")
        if value:
            metadata[canonical] = str(value).strip().upper()
    if not metadata.get("account_number"):
        metadata["account_number"] = metadata.get("bank_account_number") or metadata.get("bank_account_no") or ""
    if not metadata.get("bank_holder"):
        metadata["bank_holder"] = (
            metadata.get("bank_account_holder")
            or metadata.get("account_holder_name")
            or metadata.get("account_holder")
            or ""
        )
    if metadata.get("declared_msme") is not None:
        metadata["is_msme"] = metadata["declared_msme"]
    elif metadata.get("is_msme") is None and metadata.get("is_msme_vendor") is not None:
        metadata["is_msme"] = metadata["is_msme_vendor"]
    parent_id = metadata.get("parent_submission_id")
    if parent_id:
        try:
            metadata["parent_submission_id"] = str(uuid.UUID(parent_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("parent_submission_id must be a UUID string") from exc
    return metadata


def _active_aop_aliases(connection: sqlite3.Connection) -> dict[str, Any]:
    row = connection.execute("SELECT aliases_json FROM aop_versions WHERE is_active = 1").fetchone()
    return json.loads(row["aliases_json"]) if row else {"legal_names": [], "bank_holders": []}


def _other_submissions(
    connection: sqlite3.Connection,
    submission_id: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    rows = connection.execute(
        "SELECT id, parent_submission_id, metadata_json FROM submissions ORDER BY created_at"
    ).fetchall()
    related: dict[str, set[str]] = {}
    for row in rows:
        related.setdefault(row["id"], set())
        if row["parent_submission_id"]:
            related[row["id"]].add(row["parent_submission_id"])
            related.setdefault(row["parent_submission_id"], set()).add(row["id"])
    family_ids = {submission_id}
    frontier = [submission_id]
    while frontier:
        current = frontier.pop()
        for related_id in related.get(current, set()):
            if related_id not in family_ids:
                family_ids.add(related_id)
                frontier.append(related_id)
    other_rows = [
        row for row in rows if row["id"] not in family_ids
    ]
    other_ids = [row["id"] for row in other_rows]
    hashes: list[str] = []
    other_submissions = [{"id": row["id"], "metadata": json.loads(row["metadata_json"])} for row in other_rows]
    if other_ids:
        other_id_set = set(other_ids)
        rows_by_id = {submission["id"]: submission["metadata"] for submission in other_submissions}
        documents = connection.execute(
            "SELECT submission_id, slot, sha256, stage2_json FROM documents"
        ).fetchall()
        for document in documents:
            if document["submission_id"] not in other_id_set:
                continue
            hashes.append(document["sha256"])
            metadata = rows_by_id[document["submission_id"]]
            fields = json.loads(document["stage2_json"]).get("extracted_fields", {})
            if not metadata.get("pan") and document["slot"] == "company_pan":
                metadata["pan"] = fields.get("pan", "")
            if not metadata.get("account_number") and document["slot"] in {"bank_certificate", "cancelled_cheque"}:
                metadata["account_number"] = fields.get("account_number", "")
    return other_submissions, hashes


def _save_submission(
    database_path: Path,
    upload_dir: Path,
    submission_id: str,
    parent_id: str | None,
    metadata: dict[str, Any],
    files: list[dict[str, Any]],
    *,
    source: str = "user",
    reviewer_hint: bool = False,
) -> dict[str, Any]:
    now = utc_now()
    stored_paths: list[Path] = []
    prepared: list[dict[str, Any]] = []
    try:
        upload_dir.mkdir(parents=True, exist_ok=True)
        for item in files:
            storage_name = str(uuid.uuid4())
            path = upload_dir / storage_name
            with path.open("xb") as target:
                target.write(item["content"])
            stored_paths.append(path)
            prepared.append(
                {
                    **item,
                    "id": str(uuid.uuid4()),
                    "storage_name": storage_name,
                    "sha256": hashlib.sha256(item["content"]).hexdigest(),
                    "original_filename": safe_original_filename(item["original_filename"]),
                }
            )

        with transaction(database_path) as connection:
            if parent_id and not connection.execute("SELECT 1 FROM submissions WHERE id = ?", (parent_id,)).fetchone():
                raise MissingParentSubmission(parent_id)
            connection.execute(
                """
                INSERT INTO submissions(
                    id, parent_submission_id, status, decision_source, metadata_json, created_at, updated_at
                ) VALUES (?, ?, 'processing', ?, ?, ?, ?)
                """,
                (submission_id, parent_id, source, json.dumps(metadata, sort_keys=True), now, now),
            )
            for item in prepared:
                connection.execute(
                    """
                    INSERT INTO documents(
                        id, submission_id, slot, original_filename, storage_name, media_type, size_bytes,
                        sha256, classification, stage2_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item["id"],
                        submission_id,
                        item["slot"],
                        item["original_filename"],
                        item["storage_name"],
                        item["media_type"],
                        len(item["content"]),
                        item["sha256"],
                        item["stage2"].get("classification", "unknown"),
                        json.dumps(item["stage2"], sort_keys=True),
                        now,
                    ),
                )
            documents_for_rules = [
                {
                    "id": item["id"],
                    "slot": item["slot"],
                    "sha256": item["sha256"],
                    "classification": item["stage2"].get("classification", "unknown"),
                    "stage2": item["stage2"],
                }
                for item in prepared
            ]
            other_submissions, other_hashes = _other_submissions(connection, submission_id)
            checks = evaluate_rule_matrix(
                metadata,
                documents_for_rules,
                other_submissions,
                _active_aop_aliases(connection),
                other_hashes,
            )
            for item in prepared:
                if item["stage2"].get("needs_human_review"):
                    checks.append(
                        {
                            "code": f"stage2_review_{item['id']}",
                            "status": "review",
                            "severity": "warning",
                            "message": "Stage 2 could not confidently classify or extract this file",
                            "evidence": {"slot": item["slot"], "source": item["stage2"].get("source")},
                        }
                    )
            status = route_decision(checks, reviewer_hint=reviewer_hint)
            run_id = str(uuid.uuid4())
            stage2_summary = {
                "source": source,
                "documents": [
                    {
                        "document_id": item["id"],
                        "slot": item["slot"],
                        "classification": item["stage2"].get("classification", "unknown"),
                        "source": item["stage2"].get("source"),
                        "cached": item["stage2"].get("cached", False),
                    }
                    for item in prepared
                ],
            }
            connection.execute(
                """
                UPDATE submissions SET status = ?, rule_matrix_json = ?, stage2_summary_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, json.dumps(checks), json.dumps(stage2_summary), now, submission_id),
            )
            connection.executemany(
                """
                INSERT INTO run_checks(id, run_id, submission_id, check_code, status, severity, message, evidence_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        str(uuid.uuid4()),
                        run_id,
                        submission_id,
                        check["code"],
                        check["status"],
                        check["severity"],
                        check["message"],
                        json.dumps(check["evidence"], sort_keys=True),
                        now,
                    )
                    for check in checks
                ],
            )
            append_audit_event(
                connection,
                submission_id,
                "submission_created",
                {
                    "status": status,
                    "source": source,
                    "document_count": len(prepared),
                    "carried_forward_document_count": sum(bool(item.get("carried_forward")) for item in prepared),
                    "parent_submission_id": parent_id,
                },
                "system" if source == "demo" else "vendor",
            )
            append_audit_event(
                connection,
                submission_id,
                "stage2_and_rules_completed",
                {"status": status, "check_count": len(checks), "run_id": run_id},
            )
        return {"id": submission_id, "status": status, "document_count": len(prepared), "created_at": now}
    except Exception:
        for path in stored_paths:
            path.unlink(missing_ok=True)
        raise


async def create_submission(
    database_path: Path,
    upload_dir: Path,
    raw_metadata: dict[str, Any],
    files: list[dict[str, Any]],
    *,
    mock_mode: bool,
    gemini_review_enabled: bool,
    api_key: str,
    model_name: str,
    max_upload_bytes: int,
) -> dict[str, Any]:
    metadata = normalize_metadata(raw_metadata)
    submission_id = str(uuid.uuid4())
    parent_id = metadata.get("parent_submission_id")
    if parent_id and not isinstance(parent_id, str):
        raise ValueError("parent_submission_id must be a UUID string")
    with connect(database_path) as connection:
        parent = (
            connection.execute("SELECT metadata_json FROM submissions WHERE id = ?", (parent_id,)).fetchone()
            if parent_id
            else None
        )
        if parent_id and not parent:
            raise MissingParentSubmission(str(parent_id))
        if parent:
            parent_metadata = json.loads(parent["metadata_json"])
            for key, value in parent_metadata.items():
                if key != "parent_submission_id" and metadata.get(key) in (None, "", []):
                    metadata[key] = value

    staged_files: list[dict[str, Any]] = []
    if parent_id:
        with connect(database_path) as connection:
            parent_documents = connection.execute(
                "SELECT * FROM documents WHERE submission_id = ? ORDER BY slot, created_at",
                (parent_id,),
            ).fetchall()
        newly_uploaded_slots = {item["slot"] for item in files}
        root = upload_dir.resolve()
        for row in parent_documents:
            if row["slot"] != "gst_cert" and row["slot"] in newly_uploaded_slots:
                continue
            try:
                storage_name = str(uuid.UUID(row["storage_name"]))
            except (ValueError, TypeError, AttributeError) as exc:
                raise MissingParentDocument(f"Stored file for {row['slot']} is unavailable") from exc
            path = (root / storage_name).resolve()
            if path.parent != root or not path.is_file():
                raise MissingParentDocument(f"Stored file for {row['slot']} is unavailable")
            content = path.read_bytes()
            if len(content) > max_upload_bytes or hashlib.sha256(content).hexdigest() != row["sha256"]:
                raise MissingParentDocument(f"Stored file for {row['slot']} failed integrity validation")
            try:
                stage2 = json.loads(row["stage2_json"])
            except (TypeError, json.JSONDecodeError) as exc:
                raise MissingParentDocument(f"Stored verification data for {row['slot']} is unavailable") from exc
            if not isinstance(stage2, dict):
                raise MissingParentDocument(f"Stored verification data for {row['slot']} is unavailable")
            staged_files.append(
                {
                    "slot": row["slot"],
                    "original_filename": row["original_filename"],
                    "media_type": row["media_type"],
                    "content": content,
                    "stage2": stage2,
                    "carried_forward": True,
                }
            )
    for item in files:
        stage2 = await classify_and_extract(
            item["content"],
            item["media_type"],
            item["slot"],
            mock_mode=mock_mode or not gemini_review_enabled,
            api_key=api_key,
            model_name=model_name,
            database_path=database_path,
        )
        staged_files.append({**item, "stage2": stage2})
    return _save_submission(database_path, upload_dir, submission_id, parent_id, metadata, staged_files)


def _demo_pdf(label: str) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.add_metadata({"/Title": f"Zamp mock fixture: {label}"})
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def seed_demo(database_path: Path, upload_dir: Path) -> dict[str, Any]:
    created = 0
    output: list[dict[str, Any]] = []
    for fixture in demo_fixtures():
        submission_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"zamp-submission:{fixture['key']}"))
        with connect(database_path) as connection:
            existing = connection.execute("SELECT id, status FROM submissions WHERE id = ?", (submission_id,)).fetchone()
        if not existing:
            files: list[dict[str, Any]] = []
            for slot, documents in fixture["documents"].items():
                for index, extraction in enumerate(documents):
                    content = _demo_pdf(f"{fixture['key']}:{slot}:{index}")
                    stage2 = {
                        "classification": slot,
                        "extracted_fields": extraction.get("extracted_fields", {}),
                        "signals": extraction.get("signals", {}),
                        "needs_human_review": extraction.get("needs_human_review", fixture["needs_human_review"]),
                        "source": "mock_fixture",
                        "available": True,
                    }
                    files.append(
                        {
                            "slot": slot,
                            "original_filename": f"{fixture['key']}-{slot}-{index + 1}.pdf",
                            "media_type": "application/pdf",
                            "content": content,
                            "stage2": stage2,
                        }
                    )
            row = _save_submission(
                database_path,
                upload_dir,
                submission_id,
                None,
                fixture["metadata"],
                files,
                source="demo",
                reviewer_hint=fixture["needs_human_review"],
            )
            created += 1
        else:
            row = dict(existing)
            row["document_count"] = _document_count(database_path, submission_id)
        output.append(row)
    return {"created": created, "count": len(output), "submissions": output}


def _document_count(database_path: Path, submission_id: str) -> int:
    with connect(database_path) as connection:
        row = connection.execute("SELECT COUNT(*) AS count FROM documents WHERE submission_id = ?", (submission_id,)).fetchone()
    return int(row["count"])


def get_aop(database_path: Path) -> dict[str, Any]:
    with connect(database_path) as connection:
        rows = connection.execute("SELECT * FROM aop_versions ORDER BY version DESC").fetchall()
    versions = [
        {
            "version": row["version"],
            "active": bool(row["is_active"]),
            "aliases": json.loads(row["aliases_json"]),
            "created_by": row["created_by"],
            "reason": row["change_reason"],
            "created_at": row["created_at"],
        }
        for row in rows
    ]
    return {"active": next((version for version in versions if version["active"]), None), "versions": versions}


def apply_override(database_path: Path, submission_id: str, payload: OverrideRequest) -> dict[str, Any]:
    if payload.save_alias_to_aop and not (payload.alias_legal_name or payload.alias_bank_holder):
        raise ValueError("At least one alias must be provided when save_alias_to_aop is true")
    now = utc_now()
    with transaction(database_path) as connection:
        submission = connection.execute("SELECT id, status FROM submissions WHERE id = ?", (submission_id,)).fetchone()
        if not submission:
            raise KeyError(submission_id)
        aop_version: int | None = None
        if payload.save_alias_to_aop:
            active = connection.execute("SELECT * FROM aop_versions WHERE is_active = 1").fetchone()
            aliases = json.loads(active["aliases_json"]) if active else {"legal_names": [], "bank_holders": []}
            aliases.setdefault("legal_names", [])
            aliases.setdefault("bank_holders", [])
            if payload.alias_legal_name and payload.alias_legal_name not in aliases["legal_names"]:
                aliases["legal_names"].append(payload.alias_legal_name)
            if payload.alias_bank_holder and payload.alias_bank_holder not in aliases["bank_holders"]:
                aliases["bank_holders"].append(payload.alias_bank_holder)
            aop_version = int(connection.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM aop_versions").fetchone()[0])
            connection.execute("UPDATE aop_versions SET is_active = 0 WHERE is_active = 1")
            connection.execute(
                """
                INSERT INTO aop_versions(version, is_active, aliases_json, created_by, change_reason, created_at)
                VALUES (?, 1, ?, ?, ?, ?)
                """,
                (aop_version, json.dumps(aliases, sort_keys=True), payload.reviewer_name, payload.reason, now),
            )
        connection.execute(
            """
            UPDATE submissions SET status = ?, decision_source = 'human_override', reviewer_name = ?,
                decision_reason = ?, updated_at = ? WHERE id = ?
            """,
            (payload.decision, payload.reviewer_name, payload.reason, now, submission_id),
        )
        append_audit_event(
            connection,
            submission_id,
            "review_override",
            {
                "previous_status": submission["status"],
                "decision": payload.decision,
                "reviewer_name": payload.reviewer_name,
                "reason": payload.reason,
                "save_alias_to_aop": payload.save_alias_to_aop,
                "aop_version": aop_version,
            },
            payload.reviewer_name,
        )
    return {
        "submission_id": submission_id,
        "decision": payload.decision,
        "decision_source": "human_override",
        "aop_version": aop_version,
        "updated_at": now,
    }
