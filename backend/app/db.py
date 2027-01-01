from __future__ import annotations

import json
import os
from datetime import datetime, timezone
import sqlite3
from contextlib import contextmanager
from pathlib import Path


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS reviewer_sessions (
    token_hash TEXT PRIMARY KEY,
    credential_hash TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS submissions (
    id TEXT PRIMARY KEY,
    parent_submission_id TEXT REFERENCES submissions(id),
    status TEXT NOT NULL,
    decision_source TEXT NOT NULL DEFAULT 'automatic',
    aop_version INTEGER,
    metadata_json TEXT NOT NULL,
    rule_matrix_json TEXT NOT NULL DEFAULT '[]',
    stage2_summary_json TEXT NOT NULL DEFAULT '{}',
    reviewer_name TEXT,
    decision_reason TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vendor_portal_cases (
    root_id TEXT PRIMARY KEY REFERENCES submissions(id) ON DELETE CASCADE,
    owner_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_vendor_portal_owner ON vendor_portal_cases(owner_hash);
CREATE INDEX IF NOT EXISTS idx_submissions_status ON submissions(status);
CREATE INDEX IF NOT EXISTS idx_submissions_parent ON submissions(parent_submission_id);
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    submission_id TEXT NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
    slot TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    storage_name TEXT NOT NULL,
    media_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
    sha256 TEXT NOT NULL,
    classification TEXT NOT NULL,
    stage2_json TEXT NOT NULL DEFAULT '{}',
    is_inherited INTEGER NOT NULL DEFAULT 0,
    reused_from_document_id TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_documents_submission_slot ON documents(submission_id, slot);
CREATE INDEX IF NOT EXISTS idx_documents_sha256 ON documents(sha256);
CREATE TABLE IF NOT EXISTS run_checks (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    submission_id TEXT NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
    check_code TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pass', 'fail', 'review', 'info')),
    severity TEXT NOT NULL,
    message TEXT NOT NULL,
    evidence_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_run_checks_submission ON run_checks(submission_id, created_at);
CREATE INDEX IF NOT EXISTS idx_run_checks_run ON run_checks(run_id);
CREATE TABLE IF NOT EXISTS aop_versions (
    version INTEGER PRIMARY KEY,
    is_active INTEGER NOT NULL CHECK (is_active IN (0, 1)),
    aliases_json TEXT NOT NULL,
    config_json TEXT NOT NULL DEFAULT '{}',
    created_by TEXT NOT NULL,
    change_reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_events (
    id TEXT PRIMARY KEY,
    submission_id TEXT REFERENCES submissions(id),
    actor TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_events_submission ON audit_events(submission_id, created_at);
CREATE TRIGGER IF NOT EXISTS audit_events_no_update
BEFORE UPDATE ON audit_events BEGIN
    SELECT RAISE(ABORT, 'audit_events is append-only');
END;
CREATE TRIGGER IF NOT EXISTS audit_events_no_delete
BEFORE DELETE ON audit_events BEGIN
    SELECT RAISE(ABORT, 'audit_events is append-only');
END;
CREATE TABLE IF NOT EXISTS llm_cache (
    content_sha256 TEXT NOT NULL,
    model_name TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(content_sha256, model_name, prompt_version)
);
CREATE TABLE IF NOT EXISTS aop_proposals (
    id TEXT PRIMARY KEY,
    base_version INTEGER NOT NULL,
    source_submission_id TEXT,
    reviewer_name TEXT NOT NULL,
    override_note TEXT NOT NULL,
    proposed_patch_json TEXT NOT NULL,
    proposed_config_json TEXT NOT NULL,
    diff_summary TEXT NOT NULL,
    ai_rationale TEXT NOT NULL,
    unsupported_reason TEXT,
    dry_run_report_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('DRAFT', 'MERGED', 'DISCARDED')),
    merged_version INTEGER,
    created_at TEXT NOT NULL,
    decided_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_aop_proposals_status_created
    ON aop_proposals(status, created_at DESC);
CREATE TABLE IF NOT EXISTS resubmit_tokens (
    token TEXT PRIMARY KEY,
    submission_id TEXT NOT NULL REFERENCES submissions(id),
    required_slots_json TEXT NOT NULL,
    slot_reasons_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'USED', 'EXPIRED', 'REVOKED')),
    expires_at TEXT NOT NULL,
    used_by_submission_id TEXT,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    submission_id TEXT NOT NULL REFERENCES submissions(id),
    stage TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('running','completed','failed')),
    message TEXT NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    duration_ms INTEGER
);
CREATE INDEX IF NOT EXISTS idx_run_events_submission ON run_events(submission_id,id);
CREATE TABLE IF NOT EXISTS exception_reports (
    submission_id TEXT PRIMARY KEY REFERENCES submissions(id),
    report_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vendor_messages (
    id TEXT PRIMARY KEY,
    submission_id TEXT NOT NULL REFERENCES submissions(id),
    kind TEXT NOT NULL,
    recipient TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    UNIQUE(submission_id,kind)
);
CREATE INDEX IF NOT EXISTS idx_vendor_messages_submission ON vendor_messages(submission_id,created_at);
CREATE INDEX IF NOT EXISTS idx_resubmit_tokens_submission
    ON resubmit_tokens(submission_id, status);
"""


class _ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def _migrate_legacy_tables(connection: sqlite3.Connection) -> None:
    table_names = {
        row["name"]
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    if "documents" in table_names:
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(documents)").fetchall()}
        if "submission_id" not in columns:
            connection.execute("ALTER TABLE documents RENAME TO legacy_vendor_documents")
        else:
            unique_storage_name = False
            for index in connection.execute("PRAGMA index_list(documents)").fetchall():
                if not index["unique"]:
                    continue
                index_columns = {
                    row["name"]
                    for row in connection.execute(f"PRAGMA index_info('{index['name']}')").fetchall()
                }
                if index_columns == {"storage_name"}:
                    unique_storage_name = True
                    break
            if unique_storage_name:
                connection.execute("PRAGMA foreign_keys = OFF")
                connection.execute("DROP INDEX IF EXISTS idx_documents_submission_slot")
                connection.execute("ALTER TABLE documents RENAME TO documents_before_inheritance")
                connection.execute(
                    """
                    CREATE TABLE documents (
                        id TEXT PRIMARY KEY,
                        submission_id TEXT NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
                        slot TEXT NOT NULL,
                        original_filename TEXT NOT NULL,
                        storage_name TEXT NOT NULL,
                        media_type TEXT NOT NULL,
                        size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
                        sha256 TEXT NOT NULL,
                        classification TEXT NOT NULL,
                        stage2_json TEXT NOT NULL DEFAULT '{}',
                        is_inherited INTEGER NOT NULL DEFAULT 0,
                        reused_from_document_id TEXT,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                old_columns = {
                    row["name"]
                    for row in connection.execute("PRAGMA table_info(documents_before_inheritance)").fetchall()
                }
                inherited = "is_inherited" if "is_inherited" in old_columns else "0"
                reused_from = "reused_from_document_id" if "reused_from_document_id" in old_columns else "NULL"
                connection.execute(
                    f"""
                    INSERT INTO documents(
                        id, submission_id, slot, original_filename, storage_name, media_type, size_bytes,
                        sha256, classification, stage2_json, is_inherited, reused_from_document_id, created_at
                    )
                    SELECT id, submission_id, slot, original_filename, storage_name, media_type, size_bytes,
                        sha256, classification, stage2_json, {inherited}, {reused_from}, created_at
                    FROM documents_before_inheritance
                    """
                )
                connection.execute("DROP TABLE documents_before_inheritance")
                connection.execute("PRAGMA foreign_keys = ON")
    for old, renamed in (("audit_log", "legacy_audit_log"), ("model_cache", "legacy_model_cache")):
        if old in table_names and renamed not in table_names:
            connection.execute(f"ALTER TABLE {old} RENAME TO {renamed}")
    connection.execute("DROP INDEX IF EXISTS idx_one_active_aop")


def hosted():
    return os.getenv("SUPABASE_DEPLOYMENT", "").lower() == "true"


def connect(database_path: Path):
    if hosted():
        from .postgres import connection
        return connection()
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path, timeout=15, factory=_ClosingConnection)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_database(database_path: Path) -> None:
    with connect(database_path) as connection:
        if hosted():
            from .postgres import initialize
            initialize(connection, SCHEMA)
        else:
            connection.execute("PRAGMA journal_mode = WAL")
            _migrate_legacy_tables(connection)
            connection.executescript(SCHEMA)
            _migrate_columns(connection)
        latest = connection.execute("SELECT COALESCE(MAX(version), 0) AS version FROM aop_versions").fetchone()
        if int(latest["version"]) == 0:
            connection.execute(
                """
                INSERT INTO aop_versions(version, is_active, aliases_json, created_by, change_reason, created_at)
                VALUES (1, 1, ?, 'system', 'Initial empty AOP', ?)
                """,
                (json.dumps({"legal_names": [], "bank_holders": []}), datetime.now(timezone.utc).isoformat()),
            )


def _migrate_columns(connection: sqlite3.Connection) -> None:
    for table, column, definition in (
        ("submissions", "aop_version", "INTEGER"),
        ("documents", "is_inherited", "INTEGER NOT NULL DEFAULT 0"),
        ("documents", "reused_from_document_id", "TEXT"),
        ("aop_versions", "config_json", "TEXT NOT NULL DEFAULT '{}'"),
    ):
        columns = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in columns:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


@contextmanager
def transaction(database_path: Path):
    with connect(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        yield connection
