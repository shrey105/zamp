from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Generator

from backend.tests.auth_helpers import ReviewerClient as TestClient, TEST_PASSWORD
from pypdf import PdfWriter

from backend.app.config import Settings
from backend.app.db import connect, initialize_database
from backend.app.main import create_app
from backend.app.resubmit_service import derive_flagged_slots


@contextmanager
def temporary_workspace() -> Generator[Path, None, None]:
    parent = Path(__file__).resolve().parent / ".test-data"
    workspace = parent / uuid.uuid4().hex
    workspace.mkdir(parents=True)
    try:
        yield workspace
    finally:
        shutil.rmtree(workspace, ignore_errors=True)
        try:
            parent.rmdir()
        except OSError:
            pass


def make_settings(directory: Path) -> Settings:
    return Settings(
        reviewer_password=TEST_PASSWORD,
        mock_mode=True,
        gemini_review_enabled=True,
        gemini_api_key="",
        gemini_model="gemini-flash-latest",
        database_path=directory / "onboarding.sqlite3",
        upload_dir=directory / "uploads",
        max_upload_bytes=1024 * 1024,
        max_pdf_pages=10,
        max_image_pixels=1_000_000,
    )


def sample_pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    output = __import__("io").BytesIO()
    writer.write(output)
    return output.getvalue()


def make_pending_parent(client: TestClient, database_path: Path) -> str:
    seeded = client.post("/api/demo/seed").json()["submissions"]
    parent = next(item for item in seeded if item["status"] == "approved")
    parent_id = parent["id"]
    detail = client.get(f"/api/submissions/{parent_id}").json()
    checks = detail["rule_matrix"]
    updated = []
    for check in checks:
        if check["code"] == "bank_certificate_signature_present":
            updated.append({**check, "status": "fail", "severity": "error", "message": "Bank letter signature is missing", "evidence": {"slot": "bank_certificate"}})
        else:
            updated.append(check)
    with connect(database_path) as connection:
        connection.execute(
            "UPDATE submissions SET status = 'pending_resubmit', rule_matrix_json = ? WHERE id = ?",
            (json.dumps(updated), parent_id),
        )
        run_id = "test-resubmit-parent-run"
        connection.executemany(
            """
            INSERT INTO run_checks(
                id, run_id, submission_id, check_code, status, severity, message, evidence_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    str(uuid.uuid4()),
                    run_id,
                    parent_id,
                    check["code"],
                    check["status"],
                    check["severity"],
                    check["message"],
                    json.dumps(check["evidence"]),
                    "9999-12-31T00:00:00+00:00",
                )
                for check in updated
            ],
        )
    return parent_id


def test_scoped_link_reuse_parent_immutability_and_before_after_diff(monkeypatch) -> None:
    with temporary_workspace() as directory:
        settings = make_settings(directory)
        with TestClient(create_app(settings)) as client:
            parent_id = make_pending_parent(client, settings.database_path)
            required, reasons = derive_flagged_slots(settings.database_path, parent_id)
            assert required == ["bank_certificate"]
            assert "Bank letter signature is missing" in reasons["bank_certificate"]

            first = client.post(
                f"/api/submissions/{parent_id}/resubmit-link",
                json={"reviewer_name": "Reviewer"},
            ).json()
            second = client.post(
                f"/api/submissions/{parent_id}/resubmit-link",
                json={"reviewer_name": "Reviewer"},
            ).json()
            assert client.get(f"/api/resubmit/{first['token']}").status_code == 410
            portal = client.get(f"/api/resubmit/{second['token']}")
            assert portal.status_code == 200
            portal_data = portal.json()
            assert portal_data["required_slots"] == ["bank_certificate"]
            assert all(doc["doc_slot"] != "bank_certificate" for doc in portal_data["accepted_docs"])
            assert "audit" not in portal_data

            called_slots: list[str] = []

            async def mock_extract(_content, _media_type, slot, **_kwargs):
                called_slots.append(slot)
                return {
                    "classification": slot,
                    "extracted_fields": {},
                    "signals": {},
                    "needs_human_review": False,
                    "source": "mock_test",
                    "available": True,
                }

            monkeypatch.setattr("backend.app.resubmit_service.classify_and_extract", mock_extract)
            files = [
                ("bank_certificate", ("bank.pdf", sample_pdf(), "application/pdf")),
                ("coi", ("locked.pdf", sample_pdf(), "application/pdf")),
            ]
            locked = client.post(f"/api/resubmit/{second['token']}", files=files)
            assert locked.status_code == 422

            missing = client.post(f"/api/resubmit/{second['token']}", data={})
            assert missing.status_code == 422

            parent_before = client.get(f"/api/submissions/{parent_id}").json()
            with connect(settings.database_path) as connection:
                checks_before = connection.execute(
                    "SELECT COUNT(*) FROM run_checks WHERE submission_id = ?", (parent_id,)
                ).fetchone()[0]
                docs_before = [
                    dict(row)
                    for row in connection.execute(
                        "SELECT id, slot, storage_name, sha256, stage2_json FROM documents WHERE submission_id = ? ORDER BY id",
                        (parent_id,),
                    )
                ]

            response = client.post(
                f"/api/resubmit/{second['token']}",
                files={"bank_certificate": ("replacement.pdf", sample_pdf(), "application/pdf")},
            )
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["docs_inherited_count"] == 6
            assert result["docs_reprocessed_count"] == 1
            assert called_slots == ["bank_certificate"]
            assert client.get(f"/api/resubmit/{second['token']}").status_code == 410

            with connect(settings.database_path) as connection:
                child_docs = connection.execute(
                    "SELECT * FROM documents WHERE submission_id = ?", (result["child_submission_id"],)
                ).fetchall()
                inherited = [row for row in child_docs if row["is_inherited"]]
                assert len(inherited) == 6
                assert all(row["reused_from_document_id"] for row in inherited)
                assert all(
                    row["storage_name"] in {parent_doc["storage_name"] for parent_doc in docs_before}
                    for row in inherited
                )
                docs_after = [
                    dict(row)
                    for row in connection.execute(
                        "SELECT id, slot, storage_name, sha256, stage2_json FROM documents WHERE submission_id = ? ORDER BY id",
                        (parent_id,),
                    )
                ]
                checks_after = connection.execute(
                    "SELECT COUNT(*) FROM run_checks WHERE submission_id = ?", (parent_id,)
                ).fetchone()[0]
            assert docs_after == docs_before
            assert checks_after == checks_before
            parent_after = client.get(f"/api/submissions/{parent_id}").json()
            assert parent_after["status"] == parent_before["status"] == "pending_resubmit"
            assert result["child_submission_id"] in parent_after["child_submission_ids"]

            diff = client.get(f"/api/submissions/{result['child_submission_id']}/diff")
            assert diff.status_code == 200
            diff_data = diff.json()
            assert diff_data["docs_inherited_count"] == 6
            assert diff_data["docs_reprocessed_count"] == 1
            assert any(item["change_type"] == "INHERITED" for item in diff_data["doc_changes"])
            assert any(item["change_type"] == "REPLACED" for item in diff_data["doc_changes"])
            assert any(
                item["rule_code"] == "bank_certificate_signature_present" and item["change_type"] == "FIXED"
                for item in diff_data["check_changes"]
            )


def test_resubmit_token_expiration_is_persisted_and_new_token_revokes_previous() -> None:
    with temporary_workspace() as directory:
        settings = make_settings(directory)
        with TestClient(create_app(settings)) as client:
            parent_id = make_pending_parent(client, settings.database_path)
            first = client.post(
                f"/api/submissions/{parent_id}/resubmit-link",
                json={"reviewer_name": "Reviewer"},
            ).json()
            second = client.post(
                f"/api/submissions/{parent_id}/resubmit-link",
                json={"reviewer_name": "Reviewer"},
            ).json()
            assert client.get(f"/api/resubmit/{first['token']}").status_code == 410
            with connect(settings.database_path) as connection:
                connection.execute(
                    "UPDATE resubmit_tokens SET expires_at = ? WHERE token = ?",
                    ((datetime.now(timezone.utc) - timedelta(days=1)).isoformat(), second["token"]),
                )
            expired = client.get(f"/api/resubmit/{second['token']}")
            assert expired.status_code == 410
            with connect(settings.database_path) as connection:
                row = connection.execute(
                    "SELECT status FROM resubmit_tokens WHERE token = ?", (second["token"],)
                ).fetchone()
            assert row["status"] == "EXPIRED"


def test_startup_migrates_legacy_document_storage_and_aop_columns(tmp_path: Path) -> None:
    database_path = tmp_path / "legacy.sqlite3"
    connection = sqlite3.connect(database_path)
    connection.executescript(
        """
        CREATE TABLE submissions (
            id TEXT PRIMARY KEY, parent_submission_id TEXT, status TEXT NOT NULL,
            decision_source TEXT NOT NULL DEFAULT 'automatic', metadata_json TEXT NOT NULL,
            rule_matrix_json TEXT NOT NULL DEFAULT '[]', stage2_summary_json TEXT NOT NULL DEFAULT '{}',
            reviewer_name TEXT, decision_reason TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE documents (
            id TEXT PRIMARY KEY, submission_id TEXT NOT NULL, slot TEXT NOT NULL, original_filename TEXT NOT NULL,
            storage_name TEXT NOT NULL UNIQUE, media_type TEXT NOT NULL, size_bytes INTEGER NOT NULL,
            sha256 TEXT NOT NULL, classification TEXT NOT NULL, stage2_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );
        CREATE TABLE aop_versions (
            version INTEGER PRIMARY KEY, is_active INTEGER NOT NULL, aliases_json TEXT NOT NULL,
            created_by TEXT NOT NULL, change_reason TEXT NOT NULL, created_at TEXT NOT NULL
        );
        INSERT INTO submissions(id, status, metadata_json, created_at, updated_at)
            VALUES ('legacy', 'approved', '{}', '2024-01-01', '2024-01-01');
        INSERT INTO documents(
            id, submission_id, slot, original_filename, storage_name, media_type, size_bytes,
            sha256, classification, stage2_json, created_at
        ) VALUES ('doc1', 'legacy', 'coi', 'coi.pdf', 'same-file-id', 'application/pdf', 10, 'hash', 'coi', '{}', '2024-01-01');
        INSERT INTO aop_versions(version, is_active, aliases_json, created_by, change_reason, created_at)
            VALUES (1, 1, '{"legal_names":[],"bank_holders":[]}', 'system', 'legacy', '2024-01-01');
        """
    )
    connection.close()

    initialize_database(database_path)
    with connect(database_path) as migrated:
        document_columns = {row["name"] for row in migrated.execute("PRAGMA table_info(documents)")}
        aop_columns = {row["name"] for row in migrated.execute("PRAGMA table_info(aop_versions)")}
        submission_columns = {row["name"] for row in migrated.execute("PRAGMA table_info(submissions)")}
        assert {"is_inherited", "reused_from_document_id"} <= document_columns
        assert "config_json" in aop_columns
        assert "aop_version" in submission_columns
        migrated.execute(
            """
            INSERT INTO documents(
                id, submission_id, slot, original_filename, storage_name, media_type, size_bytes,
                sha256, classification, stage2_json, is_inherited, created_at
            ) VALUES ('doc2', 'legacy', 'coi', 'reuse.pdf', 'same-file-id', 'application/pdf', 10, 'hash', 'coi', '{}', 1, '2024-01-02')
            """
        )
        assert migrated.execute("SELECT COUNT(*) FROM documents WHERE storage_name = 'same-file-id'").fetchone()[0] == 2
