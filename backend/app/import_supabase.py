"""Read-only inventory by default. Use --apply for a resumable, insert-only merge."""
import argparse
import hashlib
import json
import os
import sqlite3
from collections import Counter
from contextlib import closing
from getpass import getpass
from urllib.parse import urlsplit
from uuid import UUID

from psycopg import sql

from . import db, postgres, storage
from .config import Settings
from .risk_assessment import RISK_SCHEMA, path_for, risk_db

# Keep parent records ahead of their children. Never migrate login sessions.
KEYS = {
    "aop_versions": ("version",),
    "submissions": ("id",),
    "vendor_portal_cases": ("root_id",),
    "documents": ("id",),
    "run_checks": ("id",),
    "audit_events": ("id",),
    "llm_cache": ("content_sha256", "model_name", "prompt_version"),
    "aop_proposals": ("id",),
    "resubmit_tokens": ("token",),
    # Event IDs are generated independently in each database.
    "run_events": ("submission_id", "stage", "started_at"),
    "exception_reports": ("submission_id",),
    "vendor_messages": ("submission_id", "kind"),
    "risk_assessments": ("id",),
    "risk_owners": ("assessment_id",),
}
RISK = {"risk_assessments", "risk_owners"}
# Never attach a history to an unrelated submission or change existing ownership.
IDENTITY = {
    "submissions": ("parent_submission_id", "created_at"),
    "documents": ("submission_id", "storage_name", "sha256", "slot"),
    "vendor_portal_cases": ("owner_hash",),
    "risk_owners": ("owner_hash",),
    "risk_assessments": ("created_at", "vendor_name"),
    "aop_versions": ("config_json", "aliases_json"),
    "aop_proposals": ("base_version", "source_submission_id", "created_at"),
    "resubmit_tokens": ("submission_id",),
    "audit_events": ("submission_id", "event_type", "created_at"),
    "run_checks": ("submission_id", "run_id", "check_code"),
}


def inventory(config):
    data = {table: [] for table in KEYS}
    for risk, path in ((False, config.database_path), (True, risk_db(config))):
        if risk and not path.exists():
            continue
        if not path.is_file():
            raise SystemExit("Local database missing. Check DATABASE_PATH.")
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as source:
            source.row_factory = sqlite3.Row
            source.execute("BEGIN")
            if source.execute("PRAGMA foreign_key_check").fetchone():
                raise SystemExit("SQLite contains broken references. Resolve these before importing.")
            tables = {r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in KEYS:
                if (table in RISK) != risk:
                    continue
                if table in {"risk_owners", "vendor_portal_cases"} and table not in tables:
                    print(f"Legacy source has no {table}. No browser ownership will be invented.")
                    continue
                data[table] = [dict(row) for row in source.execute(f"SELECT * FROM {table} ORDER BY rowid")]

    files = {}
    for row in data["documents"]:
        path = config.upload_dir / str(UUID(row["storage_name"]))
        if files.setdefault(path, row["sha256"]) != row["sha256"]:
            raise SystemExit("Inconsistent hashes for a shared document.")
    for row in data["risk_assessments"]:
        for slot in json.loads(row["documents_json"]):
            files[path_for(config, str(UUID(row["id"])), slot)] = None
    for path, expected in files.items():
        storage.object_key(path)
        if not path.resolve().is_relative_to(config.upload_dir.resolve()) or not path.is_file():
            raise SystemExit("Missing or unsafe local file. Check UPLOAD_DIR.")
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if expected is not None and actual != expected:
            raise SystemExit("A local document failed integrity verification.")
        files[path] = actual
    print(f"Verified {len(files)} unique local files.")
    return data, files


def inspect_files(files, apply):
    missing = []
    for path, digest in files.items():
        try:
            content = storage.read(path)
        except FileNotFoundError:
            missing.append(path)
            continue
        if hashlib.sha256(content).hexdigest() != digest:
            raise SystemExit("Storage key collision. Refusing to overwrite different document bytes.")
    print(f"Remote files matching {len(files)-len(missing)}, missing {len(missing)}")
    if apply:
        for path in missing:
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != files[path]:
                raise SystemExit("Local file changed during import.")
            storage.save(path, content)  # x-upsert=false; retries reuse verified objects.
            if storage.read(path) != content:
                raise SystemExit("Uploaded file failed verification.")
        print(f"Uploaded and verified {len(missing)} files.")
    return len(missing)


def check_identity(table, row, existing):
    for field in IDENTITY.get(table, ()):
        left, right = row[field], existing[field]
        if field.endswith("_json"):
            left, right = json.loads(left), json.loads(right)
        if left != right:
            raise SystemExit(f"Conflicting {table}.{field}. Stopped without replacing destination data.")
    if table == "exception_reports":
        saved = json.loads(existing["report_json"]).get("feedback") or []
        if any(item not in saved for item in json.loads(row["report_json"]).get("feedback") or []):
            raise SystemExit("Divergent reviewer feedback requires reconciliation. No report overwritten.")


def plan(target, data):
    fresh = not target.execute("SELECT 1 FROM pg_namespace WHERE nspname='zamp'").fetchone()
    missing = {}
    print(f"{'Table':24} {'Source':>8} {'Destination':>12} {'Missing':>8}")
    for table, keys in KEYS.items():
        fields = keys + IDENTITY.get(table, ())
        if table == "exception_reports":
            fields += ("report_json",)
        # Identifiers are exclusively from the fixed lists above.
        records = [] if fresh else target.execute(f"SELECT {','.join(fields)} FROM zamp.{table}").fetchall()
        def key(row):
            return tuple(row[k] for k in keys)
        known = {key(row): row for row in records}
        remaining = Counter(key(row) for row in records)
        pending = []
        for row in data[table]:
            identity = key(row)
            if remaining[identity]:
                check_identity(table, row, known[identity])
                remaining[identity] -= 1
            else:
                pending.append(row)
        missing[table] = pending
        print(f"{table:24} {len(data[table]):8} {len(records):12} {len(pending):8}")
    return fresh, missing


def insert(target, table, rows):
    if not rows:
        return
    columns = [key for key in rows[0] if not (table == "run_events" and key == "id")]
    statement = sql.SQL("INSERT INTO zamp.{} ({}) VALUES ({})").format(
        sql.Identifier(table), sql.SQL(",").join(map(sql.Identifier, columns)),
        sql.SQL(",").join([sql.Placeholder()] * len(columns)))
    with target.conn.cursor() as cursor:
        cursor.executemany(statement, [tuple(row[k] for k in columns) for row in rows])


def compare(config, data):
    with db.connect(config.database_path) as target:
        target.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        return plan(target, data)[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--local", action="store_true", help="Inspect SQLite and uploads only")
    mode.add_argument("--apply", action="store_true", help="Insert missing rows and upload missing files")
    mode.add_argument("--verify", action="store_true", help="Fail if any source records or files are missing")
    parser.add_argument("--prompt", action="store_true", help="Read missing Render settings in this terminal only")
    args = parser.parse_args()
    config = Settings.from_env()
    data, files = inventory(config)
    if args.local:
        for table, rows in data.items():
            print(table, len(rows))
        return
    required = ("DATABASE_URL", "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY")
    if args.prompt:
        os.environ["SUPABASE_DEPLOYMENT"] = "true"
        for k in required:
            if not os.getenv(k):
                os.environ[k] = getpass(f"Paste Render {k} (hidden): ").strip()
        os.environ["SUPABASE_BUCKET"] = input(f"Bucket [{storage.bucket()}]: ").strip() or storage.bucket()
    if not db.hosted() or not all(os.getenv(k) for k in required):
        raise SystemExit("Set SUPABASE_DEPLOYMENT=true, DATABASE_URL, SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY.")
    uri = urlsplit(os.environ["DATABASE_URL"])
    host = urlsplit(os.environ["SUPABASE_URL"]).hostname or ""
    if host.endswith(".supabase.co") and (uri.hostname or "").endswith(".pooler.supabase.com"):
        if uri.username != "postgres." + host.split(".")[0]:
            raise SystemExit("The database and Storage project references do not match.")
    print(f"Destination {host}, bucket {storage.bucket()}, schema zamp")
    storage.check_bucket()
    missing = compare(config, data)
    absent = inspect_files(files, args.apply)
    if args.apply:
        # Avoid long transactions while transferring files. Recheck under the app writer lock.
        with db.transaction(config.database_path) as target:
            fresh, pending = plan(target, data)
            if fresh:
                postgres.initialize(target, db.SCHEMA)
                target.executescript(RISK_SCHEMA)
            for table, rows in pending.items():
                insert(target, table, rows)
        print("Committed. Verifying destination records.")
        missing = compare(config, data)
    if args.apply or args.verify:
        if any(missing.values()) or (absent and not args.apply):
            raise SystemExit("Verification incomplete. Review missing counts.")
        print("All source identities and referenced files verified.")
    else:
        print("Read-only preview. Use --apply to import.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Database exceptions can include vendor data or secrets.
        code = getattr(exc, "sqlstate", None) or getattr(exc, "status_code", "")
        raise SystemExit(f"Migration failed ({type(exc).__name__} {code}). Check connection, schema and bucket settings.") from None
    finally:
        if postgres.pool.cache_info().currsize:
            postgres.pool().close()
