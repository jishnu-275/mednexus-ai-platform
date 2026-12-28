"""Query history and per-user settings."""

from __future__ import annotations

import json

from app.db.appdb import get_appdb
from app.lib import fuzzy

DEFAULT_SETTINGS = {"show_sql_by_default": False, "page_size": 25, "theme": "system",
                    "voice_input": True}
ALLOWED_SETTINGS = {
    "show_sql_by_default": {True, False},
    "page_size": {10, 25, 50, 100},
    "theme": {"light", "dark", "system"},
    "voice_input": {True, False},
}


def _result_meta(result: dict) -> str:
    """What is kept about a result: its shape and how it was verified — never the rows. A single
    aggregate figure (a count, an average: the KPI card) is the one value stored, because it identifies
    no individual; it is shown again only while the user may still run the query (see ``detail``)."""
    verification = result.get("verification") or {}
    meta = {
        "columns": result.get("column_meta") or [{"name": c} for c in result.get("columns") or []],
        "row_count": result.get("row_count"),
        "truncated": result.get("truncated"),
        "tables": result.get("tables") or [],
        "plan": result.get("plan"),
        "stages": result.get("stages") or [],
        "verification": {"status": verification.get("status"), "detail": verification.get("detail"),
                         "checks": verification.get("checks") or []},
        "warnings": result.get("warnings") or [],
        "corrections": result.get("corrections") or [],
        "kpi": result.get("kpi"),
        "answer": result.get("answer") if result.get("kpi") else None,
        "fallback_reason": result.get("fallback_reason"),
    }
    return json.dumps(meta, default=str)


def save(user_id: int, result: dict, origin: str = "query_studio", context_id: str | None = None,
         parent_id: int | None = None) -> int:
    with get_appdb().session() as conn:
        cur = conn.execute(
            "INSERT INTO query_history (user_id, question, interpretation, sql, engine, status, error, duration_ms,"
            " row_count, origin, normalized_question, intent, validation_status, permission_status,"
            " execution_status, semantic_status, execution_ms, mode, model, fallback_used, error_code,"
            " error_category, context_id, parent_id, result_meta)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (user_id, result["question"][:500], result.get("interpretation"), result.get("sql"), result.get("engine"),
             result["status"], result.get("error"), result.get("duration_ms"), result.get("row_count"), origin,
             (result.get("normalized_question") or "")[:1000] or None, result.get("intent"),
             result.get("validation_status"), result.get("permission_status"), result.get("execution_status"),
             (result.get("verification") or {}).get("status"), result.get("execution_ms"), result.get("mode"),
             result.get("model") if result.get("mode") == "llm" else None, 1 if result.get("fallback_used") else 0,
             result.get("error_code"), result.get("error_category"), context_id, parent_id, _result_meta(result)))
        return cur.lastrowid


FUZZY_CANDIDATES = 5000  # most recent entries considered by a fuzzy search


def list_history(user_id: int | None, limit: int = 50, offset: int = 0, status: str | None = None,
                 search: str | None = None, date_from: str | None = None, date_to: str | None = None) -> dict:
    """User-scoped history. With ``search``, results are typo-tolerant and ranked by match
    strength (exact question > exact words > partial words > spelling variants), newest first
    within the same strength. Scoping, status and date filters are applied in SQL before matching,
    so another user's history can never appear."""
    where, params = ["h.deleted_at IS NULL"], []
    if user_id is not None:
        where.append("h.user_id = ?"); params.append(user_id)
    if status:
        where.append("h.status = ?"); params.append(status)
    if date_from:
        where.append("substr(h.created_at, 1, 10) >= ?"); params.append(date_from)
    if date_to:
        where.append("substr(h.created_at, 1, 10) <= ?"); params.append(date_to)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    select = (f"SELECT h.*, u.email AS user_email, u.full_name AS user_name FROM query_history h"
              f" JOIN users u ON u.id = h.user_id{clause} ORDER BY h.id DESC")
    with get_appdb().session() as conn:
        if search and fuzzy.normalize(search):
            rows = conn.execute(f"{select} LIMIT ?", (*params, FUZZY_CANDIDATES)).fetchall()
            scored = [(fuzzy.score(search, r["question"]), r) for r in rows]
            matched = sorted([(s, r) for s, r in scored if s > 0], key=lambda x: (-x[0], -x[1]["id"]))
            page = [{**_public(r), "match_score": s} for s, r in matched[offset: offset + limit]]
            return {"total": len(matched), "items": page, "search": "fuzzy"}
        total = conn.execute(f"SELECT COUNT(*) FROM query_history h{clause}", params).fetchone()[0]
        rows = conn.execute(f"{select} LIMIT ? OFFSET ?", (*params, limit, offset)).fetchall()
    return {"total": total, "items": [_public(r) for r in rows]}


def _public(row) -> dict:
    """A history row for the list view: metadata only (the stored result shape stays in the detail view)."""
    item = dict(row)
    item.pop("result_meta", None)
    item.pop("deleted_at", None)
    item.pop("engine", None)  # internal label; ``mode`` ("llm" / "rules") and ``model`` are the public fields
    item["fallback_used"] = bool(item.get("fallback_used"))
    return item


def get_entry(entry_id: int) -> dict | None:
    with get_appdb().session() as conn:
        row = conn.execute("SELECT * FROM query_history WHERE id = ? AND deleted_at IS NULL", (entry_id,)).fetchone()
    return dict(row) if row else None


def detail(entry: dict) -> dict:
    """A history entry with its stored interpretation/verification metadata parsed."""
    item = _public(entry)
    try:
        item["result_meta"] = json.loads(entry.get("result_meta") or "{}")
    except ValueError:
        item["result_meta"] = {}
    return item


def delete_entry(entry_id: int, user_id: int) -> bool:
    """Remove an entry from the user's own history (soft delete: the audit trail is unaffected)."""
    with get_appdb().session() as conn:
        cur = conn.execute("UPDATE query_history SET deleted_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') "
                           "WHERE id = ? AND user_id = ? AND deleted_at IS NULL", (entry_id, user_id))
        return cur.rowcount > 0


def stats(user_id: int | None) -> dict:
    clause, params = ("WHERE deleted_at IS NULL AND user_id = ?", (user_id,)) if user_id is not None \
        else ("WHERE deleted_at IS NULL", ())
    with get_appdb().session() as conn:
        rows = conn.execute(f"SELECT status, COUNT(*) n FROM query_history {clause} GROUP BY status", params).fetchall()
        avg = conn.execute(f"SELECT ROUND(AVG(duration_ms)) FROM query_history {clause}", params).fetchone()[0]
    return {"by_status": {r["status"]: r["n"] for r in rows}, "avg_duration_ms": avg}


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
