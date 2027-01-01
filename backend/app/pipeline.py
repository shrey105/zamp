from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from typing import Any

from pypdf import PdfWriter

from . import storage
from .db import connect, transaction
from .case_service import case_details, find_candidates
from .declarations import DECLARATION_KEYS, extraction_unavailable, resolve_vendor_declarations
from .fixtures import demo_fixtures
from .gemini import classify_and_extract, utc_now
from .extraction_service import extract_with_retries
from .run_events import RunEvents
from .models import OverrideRequest, ReviewerFeedback, SubmissionMetadata
from .feedback import learning_patch
from .aop_service import (
    active_aop_config,
    apply_patch,
    config_for_version_row,
    new_proposal_id,
    normalize_aop_config,
    proposal_diff_summary,
    run_regression_dry_run,
)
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
    if raw_metadata.get("declaration_source") == "vendor_form":
        # The form, not arbitrary client fields or prior extracted values, is authoritative.
        raw_metadata = {k: v for k, v in raw_metadata.items()
                        if k not in {key for aliases in DECLARATION_KEYS.values() for key in aliases}
                        and k != "declaration_provenance"}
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


def _other_submissions(
    connection: sqlite3.Connection,
    submission_id: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    rows = connection.execute(
        "SELECT id, parent_submission_id, metadata_json, status FROM submissions ORDER BY created_at"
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
        row for row in rows if row["id"] not in family_ids and row["status"] not in {"processing", "processing_failed", "draft", "duplicate_candidate"}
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
    detect_existing: bool = False,
    demo_mode: bool = False,
    allow_duplicates: bool = False,
) -> dict[str, Any]:
    now = utc_now()
    stored_paths: list[Path] = []
    prepared: list[dict[str, Any]] = []
    try:
        upload_dir.mkdir(parents=True, exist_ok=True)
        for item in files:
            if item.get("persisted"):
                prepared.append({**item,"classification":item["stage2"].get("classification","unknown")})
                continue
            storage_name = str(uuid.uuid4())
            path = upload_dir / storage_name
            storage.save(path, item["content"])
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

        metadata = resolve_vendor_declarations(metadata, prepared)
        with transaction(database_path) as connection:
            if parent_id and not connection.execute("SELECT 1 FROM submissions WHERE id = ?", (parent_id,)).fetchone():
                raise MissingParentSubmission(parent_id)
            connection.execute(
                """
                INSERT INTO submissions(
                    id, parent_submission_id, status, decision_source, metadata_json, created_at, updated_at
                ) VALUES (?, ?, 'processing', ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET metadata_json=excluded.metadata_json, updated_at=excluded.updated_at
                """,
                (submission_id, parent_id, source, json.dumps(metadata, sort_keys=True), now, now),
            )
            for item in prepared:
                if item.get("persisted"):
                    changed = connection.execute("UPDATE documents SET classification=?,stage2_json=? WHERE id=? AND submission_id=?",
                        (item["stage2"].get("classification","unknown"),json.dumps(item["stage2"],sort_keys=True),item["id"],submission_id))
                    if changed.rowcount != 1:
                        raise MissingParentDocument("Saved evidence changed during verification")
                    continue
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
            if allow_duplicates:
                # Keep all checks within this application, including identical files in different slots.
                other_submissions, other_hashes = [], []
                append_audit_event(connection, submission_id, "DEMO_CROSS_VENDOR_CHECKS_SKIPPED", {})
            else:
                other_submissions, other_hashes = _other_submissions(connection, submission_id)
            aop_version, aop_config = active_aop_config(connection)
            checks = evaluate_rule_matrix(
                metadata,
                documents_for_rules,
                other_submissions,
                aop_config,
                other_hashes, allow_similar_names=demo_mode,
            )
            if allow_duplicates:
                for check in checks:
                    if check["code"] in {"cross_vendor_pan", "cross_vendor_account", "near_duplicate_vendor_name"}:
                        check.update(status="info", severity="info", message="Cross-application comparison skipped for demo")
                    elif check["code"] == "duplicate_document_content":
                        check["message"] = ("Repeated document within this application" if check["status"] == "fail"
                                            else "No repeated documents within this application")
            missing_reviews = {c["code"]: c for c in checks
                               if c["status"] == "review" and c["code"].startswith("evidence_fields_missing_")}
            for item in prepared:
                if item["stage2"].get("needs_human_review") and not extraction_unavailable(item, strict=metadata.get("declaration_source") == "vendor_form"):
                    # Preserve provider uncertainty on the specific review for this file.
                    missing = missing_reviews.get(f"evidence_fields_missing_{item['id']}")
                    if missing:
                        missing["evidence"]["needs_human_review"] = True
                        missing["message"] += " The extraction also requires human review."
                        continue
                    checks.append(
                        {
                            "code": f"stage2_review_{item['id']}",
                            "status": "review",
                            "severity": "warning",
                            "message": "Stage 2 could not confidently classify or extract this file",
                            "evidence": {"slot": item["slot"], "source": item["stage2"].get("source")},
                        }
                    )
            # A changed valid PAN on a revision is not automatically a new vendor identity.
            if parent_id:
                from .validators import is_valid_pan
                ancestor = parent_id
                while ancestor:
                    prior = connection.execute("SELECT parent_submission_id,metadata_json FROM submissions WHERE id=?", (ancestor,)).fetchone()
                    if not prior:
                        break
                    old_pan = str(json.loads(prior["metadata_json"]).get("pan") or "").upper()
                    new_pan = str(metadata.get("pan") or "").upper()
                    if is_valid_pan(old_pan):
                        if is_valid_pan(new_pan) and new_pan != old_pan:
                            checks.append({"code":"case_identity_changed","status":"fail","severity":"error",
                                "message":"Declared PAN differs from the existing vendor case; reviewer verification is required.",
                                "evidence":{"slot":"cbre_vendor_form","expected":old_pan,"extracted":new_pan}})
                        break
                    ancestor = prior["parent_submission_id"]
            matches = []
            if detect_existing and not parent_id and not allow_duplicates:
                matches = find_candidates(connection, submission_id, metadata, documents_for_rules)
            status = "duplicate_candidate" if matches else route_decision(checks, reviewer_hint=reviewer_hint)
            if matches:
                checks.append({"code":"existing_vendor_candidate","status":"review","severity":"warning",
                               "message":"An existing vendor case matches this application. Open the existing case rather than registering it again.",
                               "evidence":{"candidates":matches}})
                append_audit_event(connection,submission_id,"EXISTING_VENDOR_FOUND",{"candidates":matches},"reviewer")
            run_id = str(uuid.uuid4())
            stage2_summary = {
                "source": source,
                "duplicate_candidates": matches,
                "docs_inherited_count": sum(bool(item.get("carried_forward")) for item in prepared),
                "docs_reprocessed_count": sum(not bool(item.get("carried_forward")) for item in prepared),
                "documents": [
                    {
                        "document_id": item["id"],
                        "slot": item["slot"],
                        "classification": item["stage2"].get("classification", "unknown"),
                        "source": item["stage2"].get("source"),
                        "cached": item["stage2"].get("cached", False),
                        **{key: item["stage2"][key] for key in ("error_code", "http_status", "message") if key in item["stage2"]},
                    }
                    for item in prepared
                ],
            }
            connection.execute(
                """
                UPDATE submissions SET status = ?, rule_matrix_json = ?, stage2_summary_json = ?, aop_version = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, json.dumps(checks), json.dumps(stage2_summary), aop_version, now, submission_id),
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
            storage.discard(path)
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
    submission_id: str | None = None,
    demo_mode: bool = False,
    allow_duplicates: bool = False,
) -> dict[str, Any]:
    metadata = normalize_metadata(raw_metadata)
    events = RunEvents(database_path, submission_id) if submission_id else None
    submission_id = submission_id or str(uuid.uuid4())
    parent_id = metadata.get("parent_submission_id")
    if parent_id and not isinstance(parent_id, str):
        raise ValueError("parent_submission_id must be a UUID string")
    with connect(database_path) as connection:
        parent = (
            connection.execute("SELECT metadata_json,status FROM submissions WHERE id = ?", (parent_id,)).fetchone()
            if parent_id
            else None
        )
        if parent_id and not parent:
            raise MissingParentSubmission(str(parent_id))
        if parent:
            if parent["status"] in {"draft","processing","duplicate_candidate","approved"}:
                raise MissingParentDocument("Open the current vendor case before creating a revision")
            if connection.execute("SELECT 1 FROM submissions WHERE parent_submission_id=? AND id<>? AND status NOT IN ('duplicate_candidate')", (parent_id,submission_id)).fetchone():
                raise MissingParentDocument("A newer vendor case revision already exists")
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
            if path.parent != root:
                raise MissingParentDocument(f"Stored file for {row['slot']} is unavailable")
            try:
                content = storage.read(path)
            except FileNotFoundError as error:
                raise MissingParentDocument(f"Stored file for {row['slot']} is unavailable") from error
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
    with connect(database_path) as connection:
        _, policy = active_aop_config(connection)
    gst_remaining = max(0, int(policy["gstin_retry_budget"]) - sum(
        int(item["stage2"].get("retry_count", 0)) for item in staged_files if item["slot"] == "gst_cert"
    ))
    for item in files:
        stage2 = await extract_with_retries(
            classify_and_extract, item, gst_budget=gst_remaining, events=events,
            mock_mode=mock_mode or not gemini_review_enabled,
            api_key=api_key,
            model_name=model_name,
            database_path=database_path,
            force_extract=allow_duplicates and not parent_id,
        )
        if item["slot"] == "gst_cert":
            gst_remaining = max(0, gst_remaining - int(stage2.get("retry_count", 0)))
        staged_files.append({**item, "stage2": stage2})
    with (events.stage("rule_matrix", "Running deterministic rule matrix and routing decision") if events else nullcontext({})) as event:
        result = _save_submission(database_path, upload_dir, submission_id, parent_id, metadata, staged_files,
                                  detect_existing=True, demo_mode=demo_mode, allow_duplicates=allow_duplicates)
        event["message"] = f"Rule matrix completed; decision: {result['status']}"
    return result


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
    active_version = int(rows[0]["version"]) if rows else None
    versions = [
        {
            "version": row["version"],
            "active": int(row["version"]) == active_version,
            "aliases": json.loads(row["aliases_json"]),
            "config": config_for_version_row(row),
            "created_by": row["created_by"],
            "reason": row["change_reason"],
            "created_at": row["created_at"],
        }
        for row in rows
    ]
    return {"active": next((version for version in versions if version["active"]), None), "versions": versions}


def record_review(database_path: Path, submission: dict, payload: OverrideRequest | ReviewerFeedback, analysis: dict):
    submission_id = submission["id"]
    override = isinstance(payload, OverrideRequest)
    if override and payload.save_alias_to_aop and not (payload.alias_legal_name or payload.alias_bank_holder):
        raise ValueError("At least one alias must be provided when save_alias_to_aop is true")
    now = utc_now()
    with transaction(database_path) as connection:
        latest = connection.execute("SELECT status,updated_at FROM submissions WHERE id=?", (submission_id,)).fetchone()
        if not latest or latest["updated_at"] != submission["updated_at"] or not case_details(connection, submission_id)["is_latest"]:
            raise ValueError("The case changed during analysis. Reload its latest revision.")
        aop_proposal_id = None
        base_version, current_config = active_aop_config(connection)
        patch = learning_patch(submission, payload, analysis, current_config)
        if patch:
            proposed_config, diffs = apply_patch(current_config, patch, source_metadata=submission["metadata"])
            if patch[0]["op"] == "update_policy_rule":
                proposed_config["bank_age_source"] = submission_id
            aop_proposal_id = new_proposal_id()
            if patch[0]["op"] == "add_verified_alias":
                names = [f"{field}: {patch[0][key]}" for field, key in
                         (("legal name", "legal_name"), ("bank holder", "bank_holder_alias")) if patch[0].get(key)]
                change = "For this vendor only, accept " + ", ".join(names) + "."
            else:
                change = f"Require bank letters no older than {patch[0]['value']} days for all vendors."
            dry_run_report = run_regression_dry_run(database_path, proposed_config)
            connection.execute(
                """
                INSERT INTO aop_proposals(
                    id, base_version, source_submission_id, reviewer_name, override_note, proposed_patch_json,
                    proposed_config_json, diff_summary, ai_rationale, unsupported_reason, dry_run_report_json,
                    status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, 'DRAFT', ?)
                """,
                (
                    aop_proposal_id,
                    base_version,
                    submission_id,
                    payload.reviewer_name,
                    payload.reason,
                    json.dumps(patch, sort_keys=True),
                    json.dumps(proposed_config, sort_keys=True),
                    proposal_diff_summary(diffs),
                    f"{change} {analysis['source']} · {analysis['root_cause'].replace('_', ' ')}. "
                    f"{analysis['explanation']} {analysis['recommended_improvement']}",
                    json.dumps(dry_run_report, sort_keys=True),
                    now,
                ),
            )
            append_audit_event(
                connection,
                submission_id,
                "AOP_PROPOSAL_CREATED",
                {"proposal_id": aop_proposal_id, "base_version": base_version, "diff_summary": proposal_diff_summary(diffs)},
                payload.reviewer_name,
            )
        append_audit_event(connection, submission_id, "reviewer_feedback", {
            "reason": payload.reason, "check_code": getattr(payload, "check_code", None),
            "decision": getattr(payload, "decision", None), "analysis": analysis,
            "proposal_id": aop_proposal_id,
        }, payload.reviewer_name)
        if not override:
            return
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
                "aop_proposal_id": aop_proposal_id,
            },
            payload.reviewer_name,
        )
