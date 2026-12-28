"""Server-side sessions.

The browser receives an opaque random token in an HttpOnly, SameSite=Lax cookie; only its
SHA-256 hash is stored. A per-session CSRF token must accompany every state-changing request.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

from app.config import get_settings
from app.db.appdb import get_appdb


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(user_id: int, ip: str | None, user_agent: str | None) -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(24)
    now = _now()
    expires = now + timedelta(hours=get_settings().session_hours)
    db = get_appdb()
    with db.session() as conn:
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, csrf_token, created_at, expires_at, last_seen_at, ip, user_agent)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (hash_token(token), user_id, csrf, _iso(now), _iso(expires), _iso(now), ip, (user_agent or "")[:300]),
        )
    return token, csrf


def lookup_session(token: str) -> dict | None:
    """Return {session..., user...} for a valid, unexpired session of an active user."""
    if not token:
        return None
    db = get_appdb()
    with db.session() as conn:
        row = conn.execute(
            "SELECT s.id AS session_id, s.csrf_token, s.expires_at, u.id, u.email, u.full_name, u.role,"
            " u.is_active, u.must_change_password, u.created_at, u.last_login_at, u.employee_id, u.department,"
            " u.designation, u.username, u.phone, u.analyst_subrole, u.suspended, u.patient_id,"
            " s.operator_id, s.operator_verified_at"
            " FROM sessions s JOIN users u ON u.id = s.user_id"
            " WHERE s.token_hash = ? AND s.revoked = 0",
            (hash_token(token),),
        ).fetchone()
        if not row:
            return None
        if row["expires_at"] < _iso(_now()) or not row["is_active"] or row["suspended"]:
            conn.execute("UPDATE sessions SET revoked = 1 WHERE id = ?", (row["session_id"],))
            return None
        conn.execute("UPDATE sessions SET last_seen_at = ? WHERE id = ?", (_iso(_now()), row["session_id"]))
        return dict(row)


def set_session_operator(session_id: int, operator_id: int | None) -> None:
    with get_appdb().session() as conn:
        conn.execute("UPDATE sessions SET operator_id = ?, operator_verified_at = ? WHERE id = ?",
                     (operator_id, _iso(_now()) if operator_id else None, session_id))


def list_user_sessions(user_id: int) -> list[dict]:
    with get_appdb().session() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id, created_at, last_seen_at, expires_at, ip, user_agent FROM sessions "
            "WHERE user_id = ? AND revoked = 0 AND expires_at > ? ORDER BY last_seen_at DESC", (user_id, _iso(_now())))]


def revoke_session(token: str) -> None:
    with get_appdb().session() as conn:
        conn.execute("UPDATE sessions SET revoked = 1 WHERE token_hash = ?", (hash_token(token),))


def revoke_user_sessions(user_id: int, except_session_id: int | None = None) -> None:
    with get_appdb().session() as conn:
        conn.execute("UPDATE sessions SET revoked = 1 WHERE user_id = ? AND id IS NOT ?",
                     (user_id, except_session_id))


class LoginThrottle:
    """In-memory failed-login counter keyed by normalised email."""

    def __init__(self):
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _window(self) -> float:
        return get_settings().login_lockout_minutes * 60

    def is_locked(self, key: str) -> bool:
        with self._lock:
            now = time.monotonic()
            recent = [t for t in self._failures.get(key, []) if now - t < self._window()]
            self._failures[key] = recent
            return len(recent) >= get_settings().login_max_failures

    def fail(self, key: str) -> None:
        with self._lock:
            self._failures.setdefault(key, []).append(time.monotonic())

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


throttle = LoginThrottle()
