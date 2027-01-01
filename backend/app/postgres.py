"""PostgreSQL support for the single-worker deployment."""
import os
from contextlib import contextmanager
from functools import lru_cache

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


def configure(conn):
    conn.execute("SET search_path TO zamp")
    conn.commit()


@lru_cache(maxsize=1)
def pool():
    return ConnectionPool(os.environ["DATABASE_URL"], min_size=0, max_size=5,
                          timeout=15, configure=configure, check=ConnectionPool.check_connection,
                          kwargs={"row_factory": dict_row, "prepare_threshold": None,
                                  "connect_timeout": 10})


def placeholders(sql):
    # Application SQL uses positional SQLite placeholders and literal LIKE patterns.
    return sql.replace("%", "%%").replace("?", "%s")


class Database:
    def __init__(self, conn):
        self.conn = conn

    def execute(self, query, params=None):
        if query == "BEGIN IMMEDIATE":
            # Preserve the SQLite single-writer contract for token claims and revisions.
            return self.conn.execute("SELECT pg_advisory_xact_lock(782301)")
        if params is None:
            return self.conn.execute(query)
        return self.conn.execute(placeholders(query), params)

    def executemany(self, query, rows):
        with self.conn.cursor() as cursor:
            cursor.executemany(placeholders(query), rows)

    def executescript(self, script):
        self.conn.execute(script)

    def commit(self):
        self.conn.commit()


@contextmanager
def connection():
    with pool().connection() as conn:
        yield Database(conn)


def initialize(db, schema):
    import re
    db.execute("CREATE SCHEMA IF NOT EXISTS zamp")
    db.execute("REVOKE ALL ON SCHEMA zamp FROM PUBLIC")
    schema = schema.replace("PRAGMA foreign_keys = ON;", "")
    schema = schema.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
    schema = re.sub(r"CREATE TRIGGER IF NOT EXISTS .*?END;", "", schema, flags=re.S)
    db.executescript(schema)
    db.executescript("""
        CREATE OR REPLACE FUNCTION reject_audit_edit() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'audit_events is append-only'; END; $$;
        CREATE OR REPLACE TRIGGER audit_events_immutable BEFORE UPDATE OR DELETE ON audit_events
        FOR EACH ROW EXECUTE FUNCTION reject_audit_edit();
    """)
