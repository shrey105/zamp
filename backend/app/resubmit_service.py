from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .aop_service import active_aop_config, normalize_aop_config
from .db import connect, transaction
from .gemini import classify_and_extract, utc_now
from .pipeline import _other_submissions, append_audit_event, normalize_metadata
from .validators import ALWAYS_REQUIRED_SLOTS, DOC_TYPES, evaluate_rule_matrix, route_decision


class ResubmitTokenError(ValueError):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        super().__init__(detail)


def _required_slots(metadata: dict[str, Any], documents: list[Any], config: dict[str, Any]) -> set[str]:
    required = set(ALWAYS_REQUIRED_SLOTS)
    has_msme = bool(metadata.get("declared_msme", metadata.get("is_msme", False)))
    existing_slots = {row["slot"] for row in documents}
    if config.get("require_msme_pair_when_declared", True) and (
        has_msme or bool({"udyam_cert", "msmed_declaration"} & existing_slots)
    ):
        required.update({"udyam_cert", "msmed_declaration"})
    return required


def _check_slot(check: dict[str, Any], documents: list[Any]) -> str | None:
    evidence = check.get("evidence") or {}
    slot = evidence.get("slot") or evidence.get("doc_slot")
    if isinstance(slot, str):
        return slot
    code = str(check.get("check_code") or check.get("code") or "")
    for document in documents:
        if document["id"] in code:
            return document["slot"]
    for candidate in DOC_TYPES:
        if code.startswith(candidate["id"] + "_") or code.startswith(candidate["id"]):
            return candidate["id"]
    if code.startswith("cancelled_cheque"):
        return "cancelled_cheque"
    if code.startswith("bank_letter"):
        return "bank_certificate"
    return None


def derive_flagged_slots(database_path: Path, submission_id: str) -> tuple[list[str], dict[str, list[str]]]:
    with connect(database_path) as connection:
        submission = connection.execute(
            "SELECT id, metadata_json, rule_matrix_json FROM submissions WHERE id = ?",
            (submission_id,),
        ).fetchone()
        if not submission:
            raise KeyError(submission_id)
        documents = connection.execute(
            "SELECT * FROM documents WHERE submission_id = ? ORDER BY slot, created_at, id",
            (submission_id,),
        ).fetchall()
        active = connection.execute("SELECT * FROM aop_versions ORDER BY version DESC LIMIT 1").fetchone()
        config = normalize_aop_config(json.loads(active["config_json"]), json.loads(active["aliases_json"])) if active else normalize_aop_config(None)
        latest_run = connection.execute(
            "SELECT run_id FROM run_checks WHERE submission_id = ? ORDER BY created_at DESC, id DESC LIMIT 1",
            (submission_id,),
        ).fetchone()
        if latest_run:
            check_rows = connection.execute(
                "SELECT check_code, status, message, severity, evidence_json FROM run_checks WHERE submission_id = ? AND run_id = ?",
                (submission_id, latest_run["run_id"]),
            ).fetchall()
            checks = [
                {
                    "check_code": row["check_code"],
                    "status": row["status"],
                    "message": row["message"],
                    "severity": row["severity"],
                    "evidence": json.loads(row["evidence_json"]),
                }
                for row in check_rows
            ]
        else:
            checks = json.loads(submission["rule_matrix_json"] or "[]")
        metadata = json.loads(submission["metadata_json"])

    reasons: dict[str, list[str]] = {}

    def flag(slot: str, reason: str) -> None:
        reasons.setdefault(slot, [])
        if reason not in reasons[slot]:
            reasons[slot].append(reason)

    existing_slots = {row["slot"] for row in documents}
    for slot in sorted(_required_slots(metadata, documents, config) - existing_slots):
        label = next((item["name"] for item in DOC_TYPES if item["id"] == slot), slot)
        flag(slot, f"Upload the missing required {label}.")

    for document in documents:
        stage2 = json.loads(document["stage2_json"] or "{}")
        ingest_status = stage2.get("ingest_status")
        if ingest_status and ingest_status != "OK":
            flag(document["slot"], f"Replace this file: document processing status is {ingest_status.lower()}.")
        classification = document["classification"]
        if classification and classification != "unknown" and classification != document["slot"]:
            flag(document["slot"], "Upload the correct document for this slot.")

    for check in checks:
        if check.get("status") != "fail":
            continue
        code = str(check.get("check_code") or check.get("code") or "")
        evidence = check.get("evidence") or {}
        if code == "required_documents":
            for slot in evidence.get("missing_slots", []):
                if isinstance(slot, str):
                    label = next((item["name"] for item in DOC_TYPES if item["id"] == slot), slot)
                    flag(slot, f"Upload the missing required {label}.")
            continue
        slot = _check_slot(check, documents)
        if slot:
            message = str(check.get("message") or "This document did not pass verification.")
            flag(slot, message)

    return sorted(reasons), {slot: reasons[slot] for slot in sorted(reasons)}


def create_resubmit_link(
    database_path: Path,
    submission_id: str,
    reviewer_name: str,
    expires_in_days: int = 7,
) -> dict[str, Any]:
    required_slots, slot_reasons = derive_flagged_slots(database_path, submission_id)
    now = datetime.now(timezone.utc)
    token = secrets.token_urlsafe(24)
    created_at = now.isoformat()
    expires_at = (now + timedelta(days=expires_in_days)).isoformat()
    with transaction(database_path) as connection:
        submission = connection.execute(
            "SELECT status FROM submissions WHERE id = ?", (submission_id,)
        ).fetchone()
        if not submission:
            raise KeyError(submission_id)
        if submission["status"].casefold() not in {"pending_resubmit", "incomplete"}:
            raise ValueError("A scoped resubmission link requires a PENDING_RESUBMIT submission")
        connection.execute(
            "UPDATE resubmit_tokens SET status = 'REVOKED' WHERE submission_id = ? AND status = 'ACTIVE'",
            (submission_id,),
        )
        connection.execute(
            """
            INSERT INTO resubmit_tokens(
                token, submission_id, required_slots_json, slot_reasons_json, status, expires_at, created_by, created_at
            ) VALUES (?, ?, ?, ?, 'ACTIVE', ?, ?, ?)
            """,
            (
                token,
                submission_id,
                json.dumps(required_slots, sort_keys=True),
                json.dumps(slot_reasons, sort_keys=True),
                expires_at,
                reviewer_name,
                created_at,
            ),
        )
        append_audit_event(
            connection,
            submission_id,
            "RESUBMIT_LINK_CREATED",
            {"required_slots": required_slots, "expires_at": expires_at},
            reviewer_name,
        )
    return {
        "token": token,
        "url": f"/resubmit/{token}",
        "expires_at": expires_at,
        "required_slots": required_slots,
        "slot_reasons": slot_reasons,
    }


def _active_token(database_path: Path, token: str) -> Any:
    now = datetime.now(timezone.utc)
    expired = False
    inactive = False
    result = None
    with transaction(database_path) as connection:
        row = connection.execute("SELECT * FROM resubmit_tokens WHERE token = ?", (token,)).fetchone()
        if not row:
            raise ResubmitTokenError(404, "Resubmission link was not found")
        if row["status"] == "ACTIVE" and datetime.fromisoformat(row["expires_at"]) <= now:
            connection.execute("UPDATE resubmit_tokens SET status = 'EXPIRED' WHERE token = ?", (token,))
            expired = True
        elif row["status"] != "ACTIVE":
            inactive = True
        else:
            result = dict(row)
    if expired:
        raise ResubmitTokenError(410, "Resubmission link has expired")
    if inactive:
        raise ResubmitTokenError(410, f"Resubmission link is {row['status'].lower()}")
    if result is None:
        raise ResubmitTokenError(410, "Resubmission link is unavailable")
    return result


def get_resubmit_info(database_path: Path, token: str) -> dict[str, Any]:
    token_row = _active_token(database_path, token)
    with connect(database_path) as connection:
        submission = connection.execute(
            "SELECT id, metadata_json FROM submissions WHERE id = ?",
            (token_row["submission_id"],),
        ).fetchone()
        if not submission:
            raise ResubmitTokenError(404, "Resubmission record was not found")
        required = json.loads(token_row["required_slots_json"])
        accepted_docs = connection.execute(
            "SELECT slot, original_filename FROM documents WHERE submission_id = ? ORDER BY slot, created_at",
            (token_row["submission_id"],),
        ).fetchall()
    metadata = json.loads(submission["metadata_json"])
    return {
        "submission_id": submission["id"],
        "legal_name": str(metadata.get("legal_name") or metadata.get("company_name") or ""),
        "expires_at": token_row["expires_at"],
        "required_slots": required,
        "slot_reasons": json.loads(token_row["slot_reasons_json"]),
        "accepted_docs": [
            {"doc_slot": row["slot"], "original_filename": row["original_filename"]}
            for row in accepted_docs
            if row["slot"] not in set(required)
        ],
    }


async def process_resubmission(
    database_path: Path,
    upload_dir: Path,
    token: str,
    uploads_by_slot: dict[str, list[dict[str, Any]]],
    *,
    mock_mode: bool,
    gemini_review_enabled: bool,
    api_key: str,
    model_name: str,
) -> dict[str, Any]:
    token_row = _active_token(database_path, token)
    required_slots = json.loads(token_row["required_slots_json"])
    missing = sorted(slot for slot in required_slots if not uploads_by_slot.get(slot))
    unexpected = sorted(set(uploads_by_slot) - set(required_slots))
    if missing:
        raise ResubmitTokenError(422, f"Upload at least one file for every required slot: {', '.join(missing)}")
    if unexpected:
        raise ResubmitTokenError(422, f"Uploads are not allowed for locked slots: {', '.join(unexpected)}")

    with connect(database_path) as connection:
        parent = connection.execute(
            "SELECT * FROM submissions WHERE id = ?", (token_row["submission_id"],)
        ).fetchone()
        if not parent:
            raise ResubmitTokenError(404, "Parent submission was not found")
        parent_documents = connection.execute(
            "SELECT * FROM documents WHERE submission_id = ? ORDER BY slot, created_at, id",
            (token_row["submission_id"],),
        ).fetchall()
        parent_metadata = json.loads(parent["metadata_json"])

    now = utc_now()
    child_id = str(uuid.uuid4())
    inherited: list[dict[str, Any]] = []
    new_documents: list[dict[str, Any]] = []
    written_paths: list[Path] = []
    for row in parent_documents:
        if row["slot"] in required_slots:
            continue
        storage_name = str(uuid.UUID(row["storage_name"]))
        path = (upload_dir.resolve() / storage_name).resolve()
        if path.parent != upload_dir.resolve() or not path.is_file():
            raise ResubmitTokenError(409, f"Previously accepted document for {row['slot']} is unavailable")
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() != row["sha256"]:
            raise ResubmitTokenError(409, f"Previously accepted document for {row['slot']} failed integrity validation")
        inherited.append(dict(row))

    try:
        for slot, items in uploads_by_slot.items():
            for item in items:
                stage2 = await classify_and_extract(
                    item["content"],
                    item["media_type"],
                    slot,
                    mock_mode=mock_mode or not gemini_review_enabled,
                    api_key=api_key,
                    model_name=model_name,
                    database_path=database_path,
                )
                storage_name = str(uuid.uuid4())
                path = upload_dir / storage_name
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as target:
                    target.write(item["content"])
                written_paths.append(path)
                new_documents.append(
                    {
                        **item,
                        "id": str(uuid.uuid4()),
                        "storage_name": storage_name,
                        "sha256": hashlib.sha256(item["content"]).hexdigest(),
                        "stage2": stage2,
                        "is_inherited": False,
                    }
                )
    except Exception:
        for path in written_paths:
            path.unlink(missing_ok=True)
        raise

    metadata = normalize_metadata(parent_metadata)
    metadata["parent_submission_id"] = token_row["submission_id"]
    try:
        with transaction(database_path) as connection:
            current_token = connection.execute(
                "SELECT status, expires_at FROM resubmit_tokens WHERE token = ?", (token,)
            ).fetchone()
            if not current_token or current_token["status"] != "ACTIVE":
                raise ResubmitTokenError(410, "Resubmission link has already been used or revoked")
            if datetime.fromisoformat(current_token["expires_at"]) <= datetime.now(timezone.utc):
                connection.execute("UPDATE resubmit_tokens SET status = 'EXPIRED' WHERE token = ?", (token,))
                raise ResubmitTokenError(410, "Resubmission link has expired")
            connection.execute(
                """
                INSERT INTO submissions(
                    id, parent_submission_id, status, decision_source, metadata_json, aop_version, created_at, updated_at
                ) VALUES (?, ?, 'processing', 'resubmission', ?, NULL, ?, ?)
                """,
                (child_id, token_row["submission_id"], json.dumps(metadata, sort_keys=True), now, now),
            )
            for row in inherited:
                connection.execute(
                    """
                    INSERT INTO documents(
                        id, submission_id, slot, original_filename, storage_name, media_type, size_bytes, sha256,
                        classification, stage2_json, is_inherited, reused_from_document_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        str(uuid.uuid4()),
                        child_id,
                        row["slot"],
                        row["original_filename"],
                        row["storage_name"],
                        row["media_type"],
                        row["size_bytes"],
                        row["sha256"],
                        row["classification"],
                        row["stage2_json"],
                        row["id"],
                        now,
                    ),
                )
            for item in new_documents:
                connection.execute(
                    """
                    INSERT INTO documents(
                        id, submission_id, slot, original_filename, storage_name, media_type, size_bytes, sha256,
                        classification, stage2_json, is_inherited, reused_from_document_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?)
                    """,
                    (
                        item["id"],
                        child_id,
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
                    "classification": item["classification"],
                    "stage2": json.loads(item["stage2_json"]),
                }
                for item in inherited
            ] + [
                {
                    "id": item["id"],
                    "slot": item["slot"],
                    "sha256": item["sha256"],
                    "classification": item["stage2"].get("classification", "unknown"),
                    "stage2": item["stage2"],
                }
                for item in new_documents
            ]
            others, hashes = _other_submissions(connection, child_id)
            aop_version, aop_config = active_aop_config(connection)
            checks = evaluate_rule_matrix(metadata, documents_for_rules, others, aop_config, hashes)
            for item in new_documents:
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
            status = route_decision(checks)
            summary = {
                "source": "resubmission",
                "docs_inherited_count": len(inherited),
                "docs_reprocessed_count": len(new_documents),
                "documents": [
                    {
                        "document_id": doc["id"],
                        "slot": doc["slot"],
                        "inherited": True,
                        "source": json.loads(doc["stage2_json"]).get("source"),
                    }
                    for doc in inherited
                ]
                + [
                    {
                        "document_id": doc["id"],
                        "slot": doc["slot"],
                        "inherited": False,
                        "source": doc["stage2"].get("source"),
                        "cached": doc["stage2"].get("cached", False),
                    }
                    for doc in new_documents
                ],
            }
            connection.execute(
                """
                UPDATE submissions SET status = ?, rule_matrix_json = ?, stage2_summary_json = ?, aop_version = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, json.dumps(checks), json.dumps(summary), aop_version, now, child_id),
            )
            run_id = str(uuid.uuid4())
            connection.executemany(
                """
                INSERT INTO run_checks(id, run_id, submission_id, check_code, status, severity, message, evidence_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        str(uuid.uuid4()),
                        run_id,
                        child_id,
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
            connection.execute(
                "UPDATE resubmit_tokens SET status = 'USED', used_by_submission_id = ? WHERE token = ? AND status = 'ACTIVE'",
                (child_id, token),
            )
            event_payload = {
                "parent_submission_id": token_row["submission_id"],
                "child_submission_id": child_id,
                "docs_inherited_count": len(inherited),
                "docs_reprocessed_count": len(new_documents),
                "status": status,
            }
            append_audit_event(connection, token_row["submission_id"], "RESUBMISSION_RECEIVED", event_payload, "vendor")
            append_audit_event(connection, child_id, "RESUBMISSION_RECEIVED", event_payload, "vendor")
    except Exception:
        for path in written_paths:
            path.unlink(missing_ok=True)
        raise
    return {
        "child_submission_id": child_id,
        "parent_submission_id": token_row["submission_id"],
        "status": status,
        "docs_inherited_count": len(inherited),
        "docs_reprocessed_count": len(new_documents),
        "message": "Your resubmission was received and is being verified.",
    }


def get_submission_diff(database_path: Path, child_id: str) -> dict[str, Any]:
    with connect(database_path) as connection:
        child = connection.execute("SELECT * FROM submissions WHERE id = ?", (child_id,)).fetchone()
        if not child:
            raise KeyError(child_id)
        parent_id = child["parent_submission_id"]
        if not parent_id:
            raise KeyError("Submission has no parent")
        parent = connection.execute("SELECT * FROM submissions WHERE id = ?", (parent_id,)).fetchone()
        parent_documents = connection.execute(
            "SELECT * FROM documents WHERE submission_id = ? ORDER BY slot, created_at, id", (parent_id,)
        ).fetchall()
        child_documents = connection.execute(
            "SELECT * FROM documents WHERE submission_id = ? ORDER BY slot, created_at, id", (child_id,)
        ).fetchall()
        parent_checks = _latest_checks(connection, parent_id, parent["rule_matrix_json"])
        child_checks = _latest_checks(connection, child_id, child["rule_matrix_json"])
    old_by_slot: dict[str, list[Any]] = {}
    for doc in parent_documents:
        old_by_slot.setdefault(doc["slot"], []).append(doc)
    doc_changes = []
    for doc in child_documents:
        old = old_by_slot.get(doc["slot"], [])
        inherited_doc = bool(doc["is_inherited"])
        doc_changes.append(
            {
                "doc_slot": doc["slot"],
                "change_type": "INHERITED" if inherited_doc else "REPLACED" if old else "ADDED",
                "old_filename": old[0]["original_filename"] if old else None,
                "new_filename": doc["original_filename"],
                "ai_reprocessed": not inherited_doc,
            }
        )
    old_by_code = {check["code"]: check for check in parent_checks}
    new_by_code = {check["code"]: check for check in child_checks}
    check_changes = []
    for code in sorted(set(old_by_code) | set(new_by_code)):
        before = old_by_code.get(code)
        after = new_by_code.get(code)
        if before is None:
            change = "NEW"
        elif after is None:
            change = "REMOVED"
        elif before.get("status") == after.get("status") and before.get("evidence") == after.get("evidence"):
            change = "UNCHANGED"
        elif _check_rank(after.get("status")) < _check_rank(before.get("status")):
            change = "FIXED"
        elif _check_rank(after.get("status")) > _check_rank(before.get("status")):
            change = "REGRESSED"
        else:
            change = "FIXED" if after.get("status") == "pass" else "REGRESSED"
        evidence_before = before.get("evidence") if before else None
        evidence_after = after.get("evidence") if after else None
        check_changes.append(
            {
                "category": code.split("_", 1)[0],
                "rule_code": code,
                "doc_slot": (evidence_after or evidence_before or {}).get("slot"),
                "change_type": change,
                "before_status": before.get("status") if before else None,
                "after_status": after.get("status") if after else None,
                "before_value": evidence_before,
                "after_value": evidence_after,
                "after_detail": after.get("message") if after else before.get("message") if before else None,
            }
        )
    try:
        parent_summary = json.loads(parent["stage2_summary_json"])
        child_summary = json.loads(child["stage2_summary_json"])
    except json.JSONDecodeError:
        parent_summary, child_summary = {}, {}
    return {
        "parent_id": parent_id,
        "child_id": child_id,
        "parent_status": parent["status"],
        "child_status": child["status"],
        "parent_aop_version": parent["aop_version"],
        "child_aop_version": child["aop_version"],
        "docs_inherited_count": int(child_summary.get("docs_inherited_count", 0)),
        "docs_reprocessed_count": int(child_summary.get("docs_reprocessed_count", 0)),
        "doc_changes": doc_changes,
        "check_changes": check_changes,
    }


def _latest_checks(connection: Any, submission_id: str, fallback_json: str) -> list[dict[str, Any]]:
    run = connection.execute(
        "SELECT run_id FROM run_checks WHERE submission_id = ? ORDER BY created_at DESC, id DESC LIMIT 1",
        (submission_id,),
    ).fetchone()
    if not run:
        try:
            values = json.loads(fallback_json or "[]")
        except json.JSONDecodeError:
            values = []
        return values if isinstance(values, list) else []
    rows = connection.execute(
        "SELECT check_code, status, message, evidence_json FROM run_checks WHERE submission_id = ? AND run_id = ?",
        (submission_id, run["run_id"]),
    ).fetchall()
    return [
        {
            "code": row["check_code"],
            "status": row["status"],
            "message": row["message"],
            "evidence": json.loads(row["evidence_json"]),
        }
        for row in rows
    ]


def _check_rank(status: str | None) -> int:
    return {"pass": 0, "info": 0, "review": 1, "fail": 2}.get(str(status).casefold(), 1)
