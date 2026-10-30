"""Application database (separate from the hospital data).

Stores accounts, sessions, query history, the application audit trail, user settings and
import jobs. The audit table is append-only: SQLite triggers reject UPDATE and DELETE,
and each row carries a hash chained to the previous row so tampering is detectable.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app.config import get_settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    full_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('ADMIN','DOCTOR','NURSE','STAFF','ANALYST')),
    is_active INTEGER NOT NULL DEFAULT 1,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    registration_source TEXT NOT NULL DEFAULT 'self',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    last_login_at TEXT,
    created_by INTEGER REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL REFERENCES users(id),
    csrf_token TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    ip TEXT,
    user_agent TEXT,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);

CREATE TABLE IF NOT EXISTS query_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    question TEXT NOT NULL,
    interpretation TEXT,
    sql TEXT,
    engine TEXT,
    status TEXT NOT NULL,
    error TEXT,
    duration_ms INTEGER,
    row_count INTEGER,
    origin TEXT NOT NULL DEFAULT 'query_studio',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_history_user ON query_history(user_id, created_at);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor_user_id INTEGER,
    actor_email TEXT,
    actor_role TEXT,
    action TEXT NOT NULL,
    target TEXT,
    outcome TEXT NOT NULL,
    ip TEXT,
    details TEXT,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit_events(actor_user_id, ts);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;

CREATE TABLE IF NOT EXISTS user_settings (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    settings TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS import_jobs (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    filename TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    kind TEXT NOT NULL,
    stored_path TEXT NOT NULL,
    status TEXT NOT NULL,
    source_name TEXT,
    target_table TEXT,
    mapping TEXT,
    strategy TEXT,
    summary TEXT,
    backup_path TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


# ---------------------------------------------------------------------------
# Versioned migrations. Each runs once, in order, inside a transaction, and is recorded in
# ``schema_migrations``. Version 1 is the original (idempotent) baseline schema, so databases
# created before migrations existed upgrade cleanly without losing accounts or history.
# ---------------------------------------------------------------------------
def _m1_baseline(conn: sqlite3.Connection) -> None:
    for stmt in _split(SCHEMA):
        conn.execute(stmt)


def _column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _m2_employees_invitations_settings(conn: sqlite3.Connection) -> None:
    cols = _column_names(conn, "users")
    for col in ("employee_id", "department", "designation"):
        if col not in cols:
            conn.execute(f"ALTER TABLE users ADD COLUMN {col} TEXT")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_employee_id ON users(employee_id) "
                 "WHERE employee_id IS NOT NULL")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS invitations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL COLLATE NOCASE,
            full_name TEXT NOT NULL,
            employee_id TEXT NOT NULL,
            department TEXT,
            designation TEXT,
            role TEXT NOT NULL CHECK (role IN ('DOCTOR','NURSE','STAFF','ANALYST')),
            token_hash TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','accepted','revoked','expired')),
            created_by INTEGER NOT NULL REFERENCES users(id),
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            accepted_at TEXT,
            accepted_user_id INTEGER REFERENCES users(id),
            revoked_at TEXT,
            revoked_by INTEGER REFERENCES users(id),
            send_count INTEGER NOT NULL DEFAULT 0,
            last_sent_at TEXT,
            delivery_status TEXT,
            delivery_detail TEXT
        )""")
    # At most one live invitation per email address and per employee ID.
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_inv_pending_email ON invitations(email) "
                 "WHERE status = 'pending'")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_inv_pending_employee ON invitations(employee_id) "
                 "WHERE status = 'pending'")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_inv_status ON invitations(status, expires_at)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS app_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            updated_by INTEGER REFERENCES users(id)
        )""")


MIGRATIONS: list[tuple[int, str, object]] = [
    (1, "baseline schema", _m1_baseline),
    (2, "employee metadata, invitations, app settings", _m2_employees_invitations_settings),
]


def _split(script: str) -> list[str]:
    """Split the baseline script into statements (triggers contain inner semicolons)."""
    out, buf = [], []
    for line in script.splitlines():
        buf.append(line)
        joined = "\n".join(buf).strip()
        if joined and sqlite3.complete_statement(joined):
            out.append(joined)
            buf = []
    return out


def run_migrations(db: "AppDB") -> list[int]:
    applied_now = []
    conn = sqlite3.connect(db.path, timeout=10, isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL,"
                     " applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')))")
        done = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
        for version, name, fn in MIGRATIONS:
            if version in done:
                continue
            conn.execute("BEGIN IMMEDIATE")
            try:
                fn(conn)  # type: ignore[operator]
                conn.execute("INSERT INTO schema_migrations (version, name) VALUES (?, ?)", (version, name))
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            applied_now.append(version)
    finally:
        conn.close()
    return applied_now


class AppDB:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.write_lock = threading.RLock()
        self.applied_migrations = run_migrations(self)

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    @contextmanager
    def session(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


_appdb: AppDB | None = None


def get_appdb() -> AppDB:
    global _appdb
    if _appdb is None:
        _appdb = AppDB(get_settings().app_db)
    return _appdb


def set_appdb(db: AppDB | None) -> None:
    """Testing hook."""
    global _appdb
    _appdb = db
