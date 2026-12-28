"""Shared helpers for the clinical workflows: ids, clock, hospital lookups and notifications."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from app.db.appdb import get_appdb
from app.db.hospital import get_hospital


class ClinicError(Exception):
    """A workflow error with an HTTP status; messages are safe to show to the user."""

    def __init__(self, message: str, status: int = 400, field: str | None = None):
        super().__init__(message)
        self.status = status
        self.field = field


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def iso_in(hours: float = 0, days: float = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours, days=days)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def next_id(conn, name: str, prefix: str, width: int = 6) -> str:
    """Stable, human-readable sequential IDs (APT-000001, EMG-000001 ...)."""
    conn.execute("INSERT INTO id_counters (name, value) VALUES (?, 0) ON CONFLICT(name) DO NOTHING", (name,))
    conn.execute("UPDATE id_counters SET value = value + 1 WHERE name = ?", (name,))
    value = conn.execute("SELECT value FROM id_counters WHERE name = ?", (name,)).fetchone()[0]
    return f"{prefix}{value:0{width}d}"


def rows(conn, sql: str, params=()) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, params)]


def hq(sql: str, params=()) -> list[dict]:
    """Fixed, parameterised server-side read of the hospital database (read-only connection).
    Callers decide access first (``access.py``); nothing user-written reaches this function."""
    h = get_hospital()
    if not h.available:
        return []
    conn = h.connect_readonly()
    try:
        cur = conn.execute(sql, params)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()


_DEPTS: dict[str, str] | None = None


def departments() -> dict[str, str]:
    global _DEPTS
    if _DEPTS is None:
        _DEPTS = {r["department_id"]: r["department_name"]
                  for r in hq("SELECT department_id, department_name FROM departments ORDER BY department_name")}
    return _DEPTS


def department_name(dept_id: str | None) -> str | None:
    return departments().get(dept_id or "", dept_id)


def require_department(dept_id: str | None, field: str = "department_id") -> str:
    if not dept_id or dept_id not in departments():
        raise ClinicError("Choose a valid department.", field=field)
    return dept_id


def emergency_department() -> str | None:
    return next((k for k, v in departments().items() if v.lower() == "emergency"), None)


def user_brief(conn, user_id: int | None) -> dict | None:
    if not user_id:
        return None
    r = conn.execute("SELECT u.id, u.full_name, u.role, p.professional_id, p.department_id, p.specialization "
                     "FROM users u LEFT JOIN staff_profiles p ON p.user_id = u.id WHERE u.id = ?", (user_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["department_name"] = department_name(d.get("department_id"))
    return d


def staff_profile(conn, user_id: int) -> dict | None:
    r = conn.execute("SELECT * FROM staff_profiles WHERE user_id = ?", (user_id,)).fetchone()
    return dict(r) if r else None


# --------------------------------------------------------------------------- notifications
def notify(conn, user_ids, kind: str, title: str, body: str | None = None, *, link: str | None = None,
           patient_id: str | None = None, ref: str | None = None, priority: str = "normal") -> int:
    ids = sorted({int(u) for u in user_ids if u})
    for uid in ids:
        conn.execute("INSERT INTO notifications (user_id, kind, title, body, link, patient_id, ref, priority) "
                     "VALUES (?,?,?,?,?,?,?,?)", (uid, kind, title[:200], (body or "")[:1000] or None, link, patient_id,
                                                ref, priority))
    return len(ids)


def role_recipients(conn, role: str, department_id: str | None = None) -> list[int]:
    """Active accounts of a role; for clinicians, those of the department (all of the role if the
    department has nobody, so a notification is never silently lost)."""
    base = "SELECT u.id FROM users u LEFT JOIN staff_profiles p ON p.user_id = u.id " \
           "WHERE u.role = ? AND u.is_active = 1 AND u.suspended = 0"
    if department_id and role in {"DOCTOR", "NURSE"}:
        found = [r[0] for r in conn.execute(base + " AND p.department_id = ?", (role, department_id))]
        if found:
            return found
    return [r[0] for r in conn.execute(base, (role,))]


def notify_role(conn, role: str, kind: str, title: str, body: str | None = None, *, department_id: str | None = None,
                **kw) -> int:
    return notify(conn, role_recipients(conn, role, department_id), kind, title, body, **kw)


def dumps(v) -> str:
    return json.dumps(v, default=str)


def loads(v, default=None):
    if not v:
        return default
    try:
        return json.loads(v)
    except ValueError:
        return default


def session():
    db = get_appdb()
    return db.session()


def write():
    """Serialised write transaction (appointment booking, ID generation)."""
    db = get_appdb()

    class _W:
        def __enter__(self):
            db.write_lock.acquire()
            self._cm = db.session()
            conn = self._cm.__enter__()
            conn.execute("BEGIN IMMEDIATE")
            return conn

        def __exit__(self, et, ev, tb):
            try:
                return self._cm.__exit__(et, ev, tb)
            finally:
                db.write_lock.release()
    return _W()
