"""Append-only, hash-chained application audit trail.

Never pass passwords, session tokens or row-level patient data in ``details``.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from app.db.appdb import get_appdb

SENSITIVE_KEYS = {"password", "new_password", "current_password", "token", "csrf", "csrf_token",
                  "session", "cookie", "password_hash"}


def _scrub(details: dict | None) -> dict:
    if not details:
        return {}
    return {k: ("[redacted]" if k.lower() in SENSITIVE_KEYS else v) for k, v in details.items()}


def _digest(prev_hash: str, payload: dict) -> str:
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256((prev_hash + body).encode()).hexdigest()


def record(action: str, outcome: str, *, user: dict | None = None, target: str | None = None,
           ip: str | None = None, details: dict | None = None, actor_email: str | None = None) -> None:
    db = get_appdb()
    payload = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "actor_user_id": user["id"] if user else None,
        "actor_email": user["email"] if user else actor_email,
        "actor_role": user["role"] if user else None,
        "action": action,
        "target": target,
        "outcome": outcome,
        "ip": ip,
        "details": json.dumps(_scrub(details), default=str),
    }
    with db.write_lock, db.session() as conn:
        row = conn.execute("SELECT hash FROM audit_events ORDER BY id DESC LIMIT 1").fetchone()
        prev = row["hash"] if row else "GENESIS"
        h = _digest(prev, payload)
        conn.execute(
            "INSERT INTO audit_events (ts, actor_user_id, actor_email, actor_role, action, target, outcome, ip,"
            " details, prev_hash, hash) VALUES (:ts,:actor_user_id,:actor_email,:actor_role,:action,:target,"
            ":outcome,:ip,:details,:prev_hash,:hash)",
            {**payload, "prev_hash": prev, "hash": h},
        )


def verify_chain() -> dict:
    """Recompute the hash chain; returns the first broken record if any."""
    db = get_appdb()
    with db.session() as conn:
        rows = conn.execute("SELECT * FROM audit_events ORDER BY id").fetchall()
    prev = "GENESIS"
    for r in rows:
        payload = {k: r[k] for k in ("ts", "actor_user_id", "actor_email", "actor_role", "action", "target",
                                     "outcome", "ip", "details")}
        if r["prev_hash"] != prev or _digest(prev, payload) != r["hash"]:
            return {"valid": False, "records": len(rows), "broken_at_id": r["id"]}
        prev = r["hash"]
    return {"valid": True, "records": len(rows), "broken_at_id": None}
