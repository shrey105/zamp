from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Generator


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS submissions (
    id TEXT PRIMARY KEY,
    parent_submission_id TEXT REFERENCES submissions(id),
    status TEXT NOT NULL,
    decision_source TEXT NOT NULL DEFAULT 'automatic',
    metadata_json TEXT NOT NULL,
    rule_matrix_json TEXT NOT NULL DEFAULT '[]',
    stage2_summary_json TEXT NOT NULL DEFAULT '{}',
    reviewer_name TEXT,
    decision_reason TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_submissions_status ON submissions(status);
CREATE INDEX IF NOT EXISTS idx_submissions_parent ON submissions(parent_submission_id);
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    submission_id TEXT NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
    slot TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    storage_name TEXT NOT NULL UNIQUE,
    media_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
    sha256 TEXT NOT NULL,
    classification TEXT NOT NULL,
    stage2_json TEXT NOT NULL DEFAULT '{}',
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
    created_by TEXT NOT NULL,
    change_reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_one_active_aop ON aop_versions(is_active) WHERE is_active = 1;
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
    for old, renamed in (("audit_log", "legacy_audit_log"), ("model_cache", "legacy_model_cache")):
        if old in table_names and renamed not in table_names:
            connection.execute(f"ALTER TABLE {old} RENAME TO {renamed}")


def connect(database_path: Path) -> sqlite3.Connection:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path, timeout=15, factory=_ClosingConnection)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_database(database_path: Path) -> None:
    with connect(database_path) as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        _migrate_legacy_tables(connection)
        connection.executescript(SCHEMA)
        active = connection.execute("SELECT 1 FROM aop_versions WHERE is_active = 1").fetchone()
        if not active:
            connection.execute(
                """
                INSERT INTO aop_versions(version, is_active, aliases_json, created_by, change_reason, created_at)
                VALUES (1, 1, ?, 'system', 'Initial empty AOP', datetime('now'))
                """,
                (json.dumps({"legal_names": [], "bank_holders": []}),),
            )


@contextmanager
def transaction(database_path: Path) -> Generator[sqlite3.Connection, None, None]:
    connection = connect(database_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
