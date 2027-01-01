"""One-time import from a stopped local demo into a fresh Supabase schema."""
import hashlib
import json
import sqlite3
from contextlib import closing
from uuid import UUID

from psycopg import sql

from . import db, postgres, storage
from .config import Settings
from .risk_assessment import RISK_SCHEMA, path_for, risk_db

TABLES = ("submissions", "vendor_portal_cases", "documents", "run_checks", "aop_versions",
          "audit_events", "llm_cache", "aop_proposals", "resubmit_tokens", "run_events",
          "exception_reports", "vendor_messages")


def copy_rows(target, source, table):
    # Table names come from the fixed lists above. SQLite row order preserves parent inserts.
    rows = source.execute(f"SELECT * FROM {table} ORDER BY rowid")
    columns = [sql.Identifier(field[0]) for field in rows.description]
    statement = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
        sql.Identifier(table), sql.SQL(",").join(columns),
        sql.SQL(",").join([sql.Placeholder()] * len(columns)))
    with target.conn.cursor() as cursor:
        cursor.executemany(statement, rows)


def copy_files(config, source, risk):
    root = config.upload_dir.resolve()
    if risk:
        for aid, docs in source.execute("SELECT id,documents_json FROM risk_assessments"):
            for slot in json.loads(docs):
                yield path_for(config, str(UUID(aid)), slot), None
    else:
        for name, digest in source.execute("SELECT DISTINCT storage_name,sha256 FROM documents"):
            yield root / str(UUID(name)), digest


def main():
    config = Settings.from_env()
    if not db.hosted() or not config.database_path.is_file():
        raise SystemExit("Set SUPABASE_DEPLOYMENT=true and point DATABASE_PATH at an existing SQLite file.")
    storage.check_bucket()
    uploaded = []
    try:
        with db.transaction(config.database_path) as target:
            if target.execute("SELECT 1 FROM pg_namespace WHERE nspname='zamp'").fetchone():
                raise SystemExit("Import requires a new destination without a zamp schema.")
            postgres.initialize(target, db.SCHEMA)
            target.executescript(RISK_SCHEMA)
            for risk, path, tables in (
                (False, config.database_path, TABLES),
                (True, risk_db(config), ("risk_assessments", "risk_owners")),
            ):
                if risk and not path.exists():
                    continue
                with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as source:
                    for table in tables:
                        copy_rows(target, source, table)
                    for file, digest in copy_files(config, source, risk):
                        storage.object_key(file)
                        if not file.resolve().is_relative_to(config.upload_dir.resolve()):
                            raise ValueError("Invalid source file path")
                        content = file.read_bytes()
                        if digest and hashlib.sha256(content).hexdigest() != digest:
                            raise ValueError("Source file integrity check failed")
                        storage.save(file, content)
                        uploaded.append(file)
                        if storage.read(file) != content:
                            raise ValueError("Uploaded file integrity check failed")
            target.execute("SELECT setval('run_events_id_seq', coalesce(max(id),1), count(*)>0) FROM run_events")
    except Exception:
        for file in uploaded:
            storage.discard(file)
        raise
    print(f"Import completed and verified {len(uploaded)} files. Reviewer sessions were excluded.")


if __name__ == "__main__":
    main()
