"""Query history and per-user settings."""

from __future__ import annotations

import json

from app.db.appdb import get_appdb
from app.lib import fuzzy

DEFAULT_SETTINGS = {"nl_engine": "hybrid", "show_sql_by_default": False, "page_size": 25, "theme": "system",
                    "voice_input": True}
ALLOWED_SETTINGS = {
    "nl_engine": {"hybrid", "auto", "llm", "rules"},
    "show_sql_by_default": {True, False},
    "page_size": {10, 25, 50, 100},
    "theme": {"light", "dark", "system"},
    "voice_input": {True, False},
}


def save(user_id: int, result: dict, origin: str = "query_studio") -> int:
    with get_appdb().session() as conn:
        cur = conn.execute(
            "INSERT INTO query_history (user_id, question, interpretation, sql, engine, status, error, duration_ms,"
            " row_count, origin) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (user_id, result["question"][:500], result.get("interpretation"), result.get("sql"), result.get("engine"),
             result["status"], result.get("error"), result.get("duration_ms"), result.get("row_count"), origin))
        return cur.lastrowid


FUZZY_CANDIDATES = 5000  # most recent entries considered by a fuzzy search


def list_history(user_id: int | None, limit: int = 50, offset: int = 0, status: str | None = None,
                 search: str | None = None) -> dict:
    """User-scoped history. With ``search``, results are typo-tolerant and ranked by match
    strength (exact question > exact words > partial words > spelling variants), newest first
    within the same strength. Scoping and status filters are applied in SQL before matching,
    so another user's history can never appear."""
    where, params = [], []
    if user_id is not None:
        where.append("h.user_id = ?"); params.append(user_id)
    if status:
        where.append("h.status = ?"); params.append(status)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    select = (f"SELECT h.*, u.email AS user_email, u.full_name AS user_name FROM query_history h"
              f" JOIN users u ON u.id = h.user_id{clause} ORDER BY h.id DESC")
    with get_appdb().session() as conn:
        if search and fuzzy.normalize(search):
            rows = conn.execute(f"{select} LIMIT ?", (*params, FUZZY_CANDIDATES)).fetchall()
            scored = [(fuzzy.score(search, r["question"]), r) for r in rows]
            matched = sorted([(s, r) for s, r in scored if s > 0], key=lambda x: (-x[0], -x[1]["id"]))
            page = [{**dict(r), "match_score": s} for s, r in matched[offset: offset + limit]]
            return {"total": len(matched), "items": page, "search": "fuzzy"}
        total = conn.execute(f"SELECT COUNT(*) FROM query_history h{clause}", params).fetchone()[0]
        rows = conn.execute(f"{select} LIMIT ? OFFSET ?", (*params, limit, offset)).fetchall()
    return {"total": total, "items": [dict(r) for r in rows]}


def get_entry(entry_id: int) -> dict | None:
    with get_appdb().session() as conn:
        row = conn.execute("SELECT * FROM query_history WHERE id = ?", (entry_id,)).fetchone()
    return dict(row) if row else None


def stats(user_id: int | None) -> dict:
    clause, params = ("WHERE user_id = ?", (user_id,)) if user_id is not None else ("", ())
    with get_appdb().session() as conn:
        rows = conn.execute(f"SELECT status, COUNT(*) n FROM query_history {clause} GROUP BY status", params).fetchall()
        avg = conn.execute(f"SELECT ROUND(AVG(duration_ms)) FROM query_history {clause}", params).fetchone()[0]
        engines = conn.execute(f"SELECT engine, COUNT(*) n FROM query_history {clause} GROUP BY engine",
                               params).fetchall()
    return {"by_status": {r["status"]: r["n"] for r in rows}, "avg_duration_ms": avg,
            "by_engine": {(r["engine"] or "none"): r["n"] for r in engines}}


def get_settings_for(user_id: int) -> dict:
    with get_appdb().session() as conn:
        row = conn.execute("SELECT settings FROM user_settings WHERE user_id = ?", (user_id,)).fetchone()
    stored = json.loads(row["settings"]) if row else {}
    return {**DEFAULT_SETTINGS, **{k: v for k, v in stored.items() if k in DEFAULT_SETTINGS}}


def update_settings_for(user_id: int, changes: dict) -> dict:
    current = get_settings_for(user_id)
    for k, v in changes.items():
        if k not in ALLOWED_SETTINGS:
            raise ValueError(f"Unknown setting '{k}'.")
        if v not in ALLOWED_SETTINGS[k]:
            raise ValueError(f"Invalid value for '{k}'.")
        current[k] = v
    with get_appdb().session() as conn:
        conn.execute("INSERT INTO user_settings (user_id, settings) VALUES (?, ?) "
                     "ON CONFLICT(user_id) DO UPDATE SET settings = excluded.settings",
                     (user_id, json.dumps(current)))
    return current
