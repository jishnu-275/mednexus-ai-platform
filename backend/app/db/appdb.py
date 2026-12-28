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


def _m3_query_history_details(conn: sqlite3.Connection) -> None:
    """Query history keeps how each question was interpreted, validated and executed. Result *rows*
    are deliberately not stored: history never becomes a second copy of patient data, and viewing an
    old entry can never show more than the user's current permissions allow (reruns re-execute)."""
    cols = _column_names(conn, "query_history")
    for col, ddl in (
        ("normalized_question", "TEXT"), ("intent", "TEXT"), ("validation_status", "TEXT"),
        ("permission_status", "TEXT"), ("execution_status", "TEXT"), ("semantic_status", "TEXT"),
        ("execution_ms", "INTEGER"), ("mode", "TEXT"), ("model", "TEXT"),
        ("fallback_used", "INTEGER NOT NULL DEFAULT 0"), ("error_code", "TEXT"), ("error_category", "TEXT"),
        ("context_id", "TEXT"), ("parent_id", "INTEGER"), ("result_meta", "TEXT"), ("deleted_at", "TEXT"),
    ):
        if col not in cols:
            conn.execute(f"ALTER TABLE query_history ADD COLUMN {col} {ddl}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_history_context ON query_history(context_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_history_user_id ON query_history(user_id, id)")


USERS_V4 = """
CREATE TABLE users_v4 (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    full_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('ADMIN','DOCTOR','NURSE','STAFF','ANALYST','RECEPTIONIST','PATIENT')),
    is_active INTEGER NOT NULL DEFAULT 1,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    registration_source TEXT NOT NULL DEFAULT 'self',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    last_login_at TEXT,
    created_by INTEGER REFERENCES users(id),
    employee_id TEXT,
    department TEXT,
    designation TEXT,
    username TEXT COLLATE NOCASE,
    phone TEXT,
    analyst_subrole TEXT CHECK (analyst_subrole IS NULL OR analyst_subrole IN ('CLINICAL','FINANCIAL','OPERATIONAL','RESEARCH')),
    suspended INTEGER NOT NULL DEFAULT 0,
    suspended_reason TEXT,
    deactivated_at TEXT,
    patient_id TEXT
)"""

CLINICAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS id_counters (name TEXT PRIMARY KEY, value INTEGER NOT NULL);

CREATE TABLE IF NOT EXISTS staff_profiles (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    kind TEXT NOT NULL CHECK (kind IN ('DOCTOR','NURSE')),
    professional_id TEXT NOT NULL UNIQUE COLLATE NOCASE,
    hospital_doctor_id TEXT,
    department_id TEXT,
    specialization TEXT,
    qualifications TEXT,
    shift TEXT,
    employment_status TEXT NOT NULL DEFAULT 'Active',
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_staff_dept ON staff_profiles(kind, department_id);

CREATE TABLE IF NOT EXISTS reception_operators (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    staff_identifier TEXT NOT NULL UNIQUE COLLATE NOCASE,
    full_name TEXT NOT NULL,
    pin_hash TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT,
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS patient_registry (
    patient_id TEXT PRIMARY KEY,
    source TEXT NOT NULL CHECK (source IN ('hospital','registered','emergency')),
    first_name TEXT, last_name TEXT, date_of_birth TEXT, sex TEXT,
    phone TEXT, email TEXT, address TEXT, city TEXT,
    attendant_name TEXT, attendant_phone TEXT,
    is_temporary INTEGER NOT NULL DEFAULT 0,
    temp_description TEXT,
    linked_patient_id TEXT,
    identity_verified INTEGER NOT NULL DEFAULT 0,
    verification_method TEXT,
    verified_at TEXT,
    created_by INTEGER, created_by_operator INTEGER,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_registry_name ON patient_registry(last_name, first_name, date_of_birth);

CREATE TABLE IF NOT EXISTS patient_signups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER REFERENCES users(id),
    source TEXT NOT NULL CHECK (source IN ('self','reception')),
    first_name TEXT NOT NULL, last_name TEXT NOT NULL, date_of_birth TEXT NOT NULL, phone TEXT,
    email TEXT NOT NULL, claimed_patient_id TEXT, patient_id TEXT,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')),
    review_note TEXT, reviewed_by INTEGER, reviewed_at TEXT, requested_by_operator INTEGER,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS patient_assignments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id TEXT NOT NULL, user_id INTEGER NOT NULL REFERENCES users(id),
    role TEXT NOT NULL, reason TEXT, assigned_by INTEGER, case_id TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')), ended_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_assign ON patient_assignments(user_id, active, patient_id);
CREATE INDEX IF NOT EXISTS idx_assign_patient ON patient_assignments(patient_id, active);

CREATE TABLE IF NOT EXISTS doctor_availability (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doctor_user_id INTEGER NOT NULL REFERENCES users(id),
    weekday INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    start_time TEXT NOT NULL, end_time TEXT NOT NULL,
    slot_minutes INTEGER NOT NULL DEFAULT 15,
    break_start TEXT, break_end TEXT
);
CREATE TABLE IF NOT EXISTS doctor_unavailability (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doctor_user_id INTEGER NOT NULL REFERENCES users(id),
    start_at TEXT NOT NULL, end_at TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'leave', reason TEXT,
    created_by INTEGER, created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS scheduled_appointments (
    appointment_id TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL, doctor_user_id INTEGER NOT NULL REFERENCES users(id), department_id TEXT,
    start_at TEXT NOT NULL, end_at TEXT NOT NULL,
    appointment_type TEXT NOT NULL CHECK (appointment_type IN ('routine','follow_up','specialist','referral')),
    reason TEXT,
    status TEXT NOT NULL DEFAULT 'Scheduled' CHECK (status IN ('Scheduled','Confirmed','Checked in','In consultation',
                                                              'Completed','Cancelled','Rescheduled','No-show')),
    notes TEXT, referral_id TEXT, cancel_reason TEXT, rescheduled_to TEXT, reminder_sent INTEGER NOT NULL DEFAULT 0,
    created_by INTEGER, created_by_operator INTEGER,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_appt_doctor ON scheduled_appointments(doctor_user_id, start_at);
CREATE INDEX IF NOT EXISTS idx_appt_patient ON scheduled_appointments(patient_id, start_at);

CREATE TABLE IF NOT EXISTS emergency_cases (
    case_id TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL, temp_patient_id TEXT,
    arrival_at TEXT NOT NULL, reason TEXT NOT NULL, arrival_mode TEXT, receiving_department_id TEXT,
    registered_by INTEGER, registered_by_operator INTEGER,
    status TEXT NOT NULL DEFAULT 'Awaiting triage' CHECK (status IN ('Awaiting triage','Triaged','Under treatment',
                                                                     'Observation','Transferred','Closed')),
    priority INTEGER, critical INTEGER NOT NULL DEFAULT 0,
    assigned_doctor_id INTEGER REFERENCES users(id), assigned_nurse_id INTEGER REFERENCES users(id),
    disposition TEXT, closure_notes TEXT, transfer_to TEXT, closed_by INTEGER, closed_at TEXT,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_emergency_status ON emergency_cases(status, priority);

CREATE TABLE IF NOT EXISTS triage_assessments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT NOT NULL REFERENCES emergency_cases(case_id), patient_id TEXT NOT NULL,
    nurse_id INTEGER NOT NULL REFERENCES users(id),
    systolic INTEGER, diastolic INTEGER, heart_rate INTEGER, resp_rate INTEGER, spo2 INTEGER, temperature REAL,
    consciousness TEXT, symptoms TEXT, allergies TEXT, conditions TEXT, observations TEXT,
    priority INTEGER NOT NULL CHECK (priority BETWEEN 1 AND 5), red_flags TEXT,
    assessed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS vital_signs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id TEXT NOT NULL, case_id TEXT, recorded_by INTEGER NOT NULL REFERENCES users(id),
    systolic INTEGER, diastolic INTEGER, heart_rate INTEGER, resp_rate INTEGER, spo2 INTEGER, temperature REAL,
    pain_score INTEGER, consciousness TEXT, other TEXT,
    recorded_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    corrects_id INTEGER REFERENCES vital_signs(id), correction_reason TEXT, superseded_by INTEGER
);
CREATE INDEX IF NOT EXISTS idx_vitals_patient ON vital_signs(patient_id, recorded_at);

CREATE TABLE IF NOT EXISTS clinical_documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id TEXT NOT NULL, case_id TEXT, referral_id TEXT,
    doc_type TEXT NOT NULL, author_id INTEGER NOT NULL REFERENCES users(id), author_role TEXT NOT NULL,
    title TEXT, body TEXT NOT NULL, data TEXT,
    status TEXT NOT NULL DEFAULT 'signed' CHECK (status IN ('draft','signed')), signed_at TEXT,
    released_to_patient INTEGER NOT NULL DEFAULT 0, released_at TEXT,
    corrects_id INTEGER REFERENCES clinical_documents(id), correction_reason TEXT, superseded_by INTEGER,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_docs_patient ON clinical_documents(patient_id, created_at);
-- Clinical documentation is never overwritten: content columns are immutable, only the link to a
-- newer correcting entry (superseded_by), signing a draft and release may change.
CREATE TRIGGER IF NOT EXISTS docs_immutable BEFORE UPDATE OF doc_type, author_id, body, data, title,
    corrects_id, created_at ON clinical_documents
WHEN OLD.status = 'signed'
BEGIN SELECT RAISE(ABORT, 'signed clinical documents cannot be modified; record a correction'); END;
CREATE TRIGGER IF NOT EXISTS docs_no_delete BEFORE DELETE ON clinical_documents
BEGIN SELECT RAISE(ABORT, 'clinical documents cannot be deleted'); END;
CREATE TRIGGER IF NOT EXISTS vitals_immutable BEFORE UPDATE OF systolic, diastolic, heart_rate, resp_rate,
    spo2, temperature, pain_score, consciousness, other, recorded_by, recorded_at ON vital_signs
BEGIN SELECT RAISE(ABORT, 'vital signs cannot be modified; record a correction'); END;
CREATE TRIGGER IF NOT EXISTS vitals_no_delete BEFORE DELETE ON vital_signs
BEGIN SELECT RAISE(ABORT, 'vital signs cannot be deleted'); END;

CREATE TABLE IF NOT EXISTS clinical_orders (
    order_id TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL, case_id TEXT, doctor_id INTEGER NOT NULL REFERENCES users(id),
    order_type TEXT NOT NULL CHECK (order_type IN ('medication','investigation','procedure','nursing','observation')),
    description TEXT NOT NULL, medication TEXT, dose TEXT, route TEXT, frequency TEXT,
    priority TEXT NOT NULL DEFAULT 'routine' CHECK (priority IN ('routine','urgent','stat')), instructions TEXT,
    status TEXT NOT NULL DEFAULT 'Active' CHECK (status IN ('Active','Acknowledged','Completed','Cancelled',
                                                            'Clarification requested')),
    acknowledged_by INTEGER, acknowledged_at TEXT, completed_by INTEGER, completed_at TEXT, completion_note TEXT,
    reviewed_at TEXT, cancelled_reason TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_orders_patient ON clinical_orders(patient_id, status);
CREATE TRIGGER IF NOT EXISTS orders_prescription_fixed BEFORE UPDATE OF medication, dose, route, frequency,
    description, doctor_id, order_type ON clinical_orders
BEGIN SELECT RAISE(ABORT, 'an order''s prescription cannot be changed; cancel it and write a new order'); END;

CREATE TABLE IF NOT EXISTS medication_administrations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL REFERENCES clinical_orders(order_id), patient_id TEXT NOT NULL,
    nurse_id INTEGER NOT NULL REFERENCES users(id), nurse_professional_id TEXT,
    medication TEXT NOT NULL, prescribed_dose TEXT, administered_dose TEXT, route TEXT,
    administered_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('Given','Missed','Refused','Delayed','Withheld')),
    reason TEXT, patient_response TEXT, dose_variance INTEGER NOT NULL DEFAULT 0,
    corrects_id INTEGER REFERENCES medication_administrations(id), correction_reason TEXT, superseded_by INTEGER,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TRIGGER IF NOT EXISTS medadmin_immutable BEFORE UPDATE OF order_id, nurse_id, medication,
    prescribed_dose, administered_dose, route, administered_at, status, reason, patient_response
    ON medication_administrations
BEGIN SELECT RAISE(ABORT, 'medication administration records cannot be modified; record a correction'); END;

-- The patient a clinical entry belongs to never changes, with one exception: entries recorded against a
-- temporary emergency identity (TMP-...) are re-pointed once to the verified permanent patient ID.
CREATE TRIGGER IF NOT EXISTS docs_patient_fixed BEFORE UPDATE OF patient_id ON clinical_documents
WHEN OLD.patient_id NOT LIKE 'TMP-%'
BEGIN SELECT RAISE(ABORT, 'the patient of a clinical document cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS vitals_patient_fixed BEFORE UPDATE OF patient_id ON vital_signs
WHEN OLD.patient_id NOT LIKE 'TMP-%'
BEGIN SELECT RAISE(ABORT, 'the patient of a vital-signs entry cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS medadmin_patient_fixed BEFORE UPDATE OF patient_id ON medication_administrations
WHEN OLD.patient_id NOT LIKE 'TMP-%'
BEGIN SELECT RAISE(ABORT, 'the patient of a medication record cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS orders_patient_fixed BEFORE UPDATE OF patient_id ON clinical_orders
WHEN OLD.patient_id NOT LIKE 'TMP-%'
BEGIN SELECT RAISE(ABORT, 'the patient of an order cannot be changed'); END;

CREATE TABLE IF NOT EXISTS clinical_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id TEXT NOT NULL, from_user_id INTEGER NOT NULL REFERENCES users(id),
    to_user_id INTEGER NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL CHECK (kind IN ('clarification','escalation','handover','referral','info_request','response',
                                       'update')),
    order_id TEXT, referral_id TEXT, case_id TEXT, subject TEXT, body TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')), read_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_msgs_to ON clinical_messages(to_user_id, read_at);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT, link TEXT, patient_id TEXT, ref TEXT,
    priority TEXT NOT NULL DEFAULT 'normal',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')), read_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_notif_user ON notifications(user_id, read_at, id);

CREATE TABLE IF NOT EXISTS clinical_referrals (
    referral_id TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL, from_user_id INTEGER NOT NULL REFERENCES users(id), from_department_id TEXT,
    to_user_id INTEGER REFERENCES users(id), to_department_id TEXT NOT NULL,
    reason TEXT NOT NULL, urgency TEXT NOT NULL DEFAULT 'routine' CHECK (urgency IN ('routine','urgent','emergency')),
    handover_summary TEXT, shared_categories TEXT NOT NULL, shared_items TEXT, consent_id INTEGER,
    status TEXT NOT NULL DEFAULT 'Pending' CHECK (status IN ('Pending','Accepted','Rejected','Information requested',
                                                             'Scheduled','Completed','Cancelled')),
    response TEXT, accepted_by INTEGER, appointment_id TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS patient_consents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id TEXT NOT NULL, recipient_user_id INTEGER, recipient_department_id TEXT,
    categories TEXT NOT NULL, purpose TEXT NOT NULL,
    method TEXT NOT NULL CHECK (method IN ('verbal','written','portal','legal_basis')),
    given_by TEXT NOT NULL, legal_basis TEXT, recorded_by INTEGER,
    given_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    expires_at TEXT, withdrawn_at TEXT, withdrawn_by INTEGER
);

CREATE TABLE IF NOT EXISTS access_grants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id TEXT NOT NULL, grantee_user_id INTEGER, grantee_department_id TEXT,
    categories TEXT NOT NULL, purpose TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('referral','break_glass')), source_id TEXT, consent_id INTEGER,
    granted_by INTEGER,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    expires_at TEXT NOT NULL, revoked_at TEXT, revoked_by INTEGER, revoke_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_grants ON access_grants(patient_id, grantee_user_id);
"""


def _m4_accounts_and_clinical_workflows(conn: sqlite3.Connection) -> None:
    """New roles (single Super Admin, one shared Receptionist, Patient), analyst subroles, account
    suspension, and the clinical-workflow tables. ``users`` is rebuilt because SQLite cannot alter a
    CHECK constraint; every existing account is copied unchanged."""
    old_cols = [r[1] for r in conn.execute("PRAGMA table_info(users)")]
    conn.execute(USERS_V4)
    keep = [c for c in old_cols if c in {
        "id", "email", "full_name", "password_hash", "role", "is_active", "must_change_password",
        "registration_source", "created_at", "updated_at", "last_login_at", "created_by", "employee_id",
        "department", "designation"}]
    cols = ", ".join(keep)
    conn.execute(f"INSERT INTO users_v4 ({cols}) SELECT {cols} FROM users")
    conn.execute("DROP TABLE users")
    conn.execute("ALTER TABLE users_v4 RENAME TO users")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_employee_id ON users(employee_id) "
                 "WHERE employee_id IS NOT NULL")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username ON users(username) WHERE username IS NOT NULL")
    # One portal account per permanent patient identity.
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_patient ON users(patient_id) WHERE patient_id IS NOT NULL")
    # Exactly one Super Admin and one shared Receptionist account, enforced by the database. A legacy
    # database that already holds several administrators keeps them (code still refuses new ones).
    if conn.execute("SELECT COUNT(*) FROM users WHERE role = 'ADMIN'").fetchone()[0] <= 1:
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_single_admin ON users(role) WHERE role = 'ADMIN'")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_single_reception ON users(role) WHERE role = 'RECEPTIONIST'")
    scols = _column_names(conn, "sessions")
    for col, ddl in (("operator_id", "INTEGER"), ("operator_verified_at", "TEXT")):
        if col not in scols:
            conn.execute(f"ALTER TABLE sessions ADD COLUMN {col} {ddl}")
    for stmt in _split(CLINICAL_SCHEMA):
        conn.execute(stmt)


MIGRATIONS: list[tuple[int, str, object]] = [
    (1, "baseline schema", _m1_baseline),
    (2, "employee metadata, invitations, app settings", _m2_employees_invitations_settings),
    (3, "query history: interpretation, statuses, engine, context, soft delete", _m3_query_history_details),
    (4, "roles, subroles, accounts and clinical workflows", _m4_accounts_and_clinical_workflows),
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


def _backup_before_migration(conn: sqlite3.Connection, path: Path, pending: list[int]) -> Path:
    """Snapshot an existing application database before schema changes are applied to it."""
    from datetime import datetime
    target_dir = Path(get_settings().backup_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = target_dir / f"app_db_before_migration_{'_'.join(map(str, pending))}_{stamp}.sqlite"
    dst = sqlite3.connect(target)
    try:
        conn.backup(dst)
    finally:
        dst.close()
    return target


def run_migrations(db: "AppDB") -> list[int]:
    applied_now = []
    conn = sqlite3.connect(db.path, timeout=10, isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL,"
                     " applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')))")
        done = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
        pending = [v for v, _, _ in MIGRATIONS if v not in done]
        if pending and done:
            _backup_before_migration(conn, db.path, pending)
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
