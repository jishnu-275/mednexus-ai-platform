"""Dashboard, analytics (predefined + custom builder), audit trail, settings and system status."""

from __future__ import annotations

import json
import re
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.config import get_settings
from app.db.appdb import get_appdb
from app.db.hospital import get_hospital
from app.nl2sql import llm
from app.nl2sql.rules import _label_column
from app.security.deps import client_ip, data_policy, require
from app.security.permissions import POLICIES, has_capability, policy_matrix
from app.services import audit, history
from app.services.analytics import ANALYSES, DASHBOARDS, METRICS, analysis_available, run_analysis, run_metric
from app.services.exporting import to_csv
from app.sql.executor import QueryExecutionError, run_sql
from app.sql.validator import SQLValidationError

router = APIRouter(prefix="/api", tags=["insights"])


def _hospital():
    h = get_hospital()
    if not h.available:
        raise HTTPException(503, "The hospital database is unavailable.")
    return h


def _data_period(h, policy) -> dict | None:
    try:
        r = run_sql(h, "SELECT MIN(arrival_datetime), MAX(arrival_datetime) FROM encounters", policy, max_rows=1)
        return {"from": r.rows[0][0][:10], "to": r.rows[0][1][:10], "source": "encounters.arrival_datetime"}
    except (SQLValidationError, QueryExecutionError, TypeError):
        return None


# --------------------------------------------------------------------------- dashboard
@router.get("/dashboard")
def dashboard(user: dict = Depends(require("dashboard.view"))):
    h = _hospital()
    policy = data_policy(user)
    spec = DASHBOARDS[user["role"]]
    catalog = h.require()
    out = {
        "role": user["role"], "title": spec["title"],
        "metrics": [run_metric(h, policy, METRICS[m]) for m in spec["metrics"]],
        "charts": [run_analysis(h, policy, ANALYSES[a]) for a in spec["charts"]],
        "table": run_analysis(h, policy, ANALYSES[spec["table"]]) if spec.get("table") else None,
        "data_period": _data_period(h, policy),
        "my_activity": history.stats(user["id"]),
        "recent_queries": history.list_history(user["id"], limit=5)["items"],
    }
    if user["role"] == "ANALYST":
        readable = [t for t in catalog.tables.values() if policy.can_read_table(t.name)]
        out["dataset"] = {"tables": len(readable), "rows": sum(t.row_count for t in readable),
                          "total_tables": len(catalog.tables)}
    if has_capability(user["role"], "system.status"):
        out["system"] = system_snapshot()
        with get_appdb().session() as conn:
            out["recent_audit"] = [dict(r) for r in conn.execute(
                "SELECT id, ts, actor_email, action, outcome, target FROM audit_events ORDER BY id DESC LIMIT 8")]
    return out


# --------------------------------------------------------------------------- analytics
@router.get("/analytics")
def analytics_catalog(user: dict = Depends(require("analytics.view"))):
    h = _hospital()
    policy = data_policy(user)
    items = [{"id": a.id, "title": a.title, "category": a.category, "description": a.description,
              "available": analysis_available(policy, a, h)} for a in ANALYSES.values()]
    return {"analyses": items, "can_build": has_capability(user["role"], "analytics.builder"),
            "can_export": policy.can_export, "data_period": _data_period(h, policy)}


@router.get("/analytics/{analysis_id}")
def analytics_run(analysis_id: str, user: dict = Depends(require("analytics.view"))):
    a = ANALYSES.get(analysis_id)
    if not a:
        raise HTTPException(404, "Unknown analysis.")
    return run_analysis(_hospital(), data_policy(user), a)


def _csv_response(name: str, columns, rows) -> Response:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe = re.sub(r"[^A-Za-z0-9_\-]+", "_", name)[:60]
    return Response(to_csv(columns, rows), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{safe}_{stamp}.csv"'})


@router.post("/analytics/{analysis_id}/export")
def analytics_export(analysis_id: str, request: Request, user: dict = Depends(require("export.results"))):
    a = ANALYSES.get(analysis_id)
    if not a:
        raise HTTPException(404, "Unknown analysis.")
    res = run_analysis(_hospital(), data_policy(user), a)
    if res["status"] not in {"ok", "empty"}:
        raise HTTPException(403 if res["status"] == "restricted" else 400, res.get("message", "Unavailable."))
    audit.record("EXPORT", "success", user=user, ip=client_ip(request), target=f"analysis:{analysis_id}",
                 details={"rows": len(res["rows"])})
    return _csv_response(analysis_id, res["columns"], res["rows"])


class CustomIn(BaseModel):
    table: str = Field(max_length=64)
    metric: str = "count"  # count | count_distinct | avg | sum | min | max
    measure: str | None = Field(default=None, max_length=64)
    group_by: str | None = Field(default=None, max_length=64)
    time_bucket: str = "none"  # none | month | year
    date_column: str | None = Field(default=None, max_length=64)
    filter_column: str | None = Field(default=None, max_length=64)
    filter_value: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=25, ge=1, le=200)


def build_custom_sql(body: CustomIn, h, policy) -> tuple[str, tuple, str, str]:
    catalog = h.require()
    t = catalog.get(body.table)
    if not t or not policy.can_read_table(t.name):
        raise HTTPException(400, "Table not available to your role.")

    def col(name: str | None, *, numeric: bool = False, what: str = "column"):
        if not name:
            return None
        c = t.column(name)
        if not c or not policy.can_read_column(t.name, c.name):
            raise HTTPException(400, f"Unknown or restricted {what}: {name}")
        if numeric and c.type not in {"INTEGER", "REAL"}:
            raise HTTPException(400, f"{what} must be numeric.")
        return c

    metric = body.metric.lower()
    if metric not in {"count", "count_distinct", "avg", "sum", "min", "max"}:
        raise HTTPException(400, "Unsupported metric.")
    measure = col(body.measure, numeric=metric in {"avg", "sum"}, what="measure")
    if metric != "count" and not measure:
        raise HTTPException(400, "This metric needs a measure column.")
    group = col(body.group_by, what="group-by column")
    joins, params = "", []
    label_expr = None
    if body.time_bucket in {"month", "year"}:
        dcol = col(body.date_column or (t.date_columns[0] if t.date_columns else None), what="date column")
        if not dcol:
            raise HTTPException(400, "This table has no date column for a time bucket.")
        n = 7 if body.time_bucket == "month" else 4
        label_expr, label = f'substr(t."{dcol.name}", 1, {n})', body.time_bucket
    elif group:
        label_expr, label = f't."{group.name}"', group.name
        if group.references and policy.can_read_table(group.references[0]):
            target = catalog.get(group.references[0])
            lbl = _label_column(target, policy)
            if lbl:
                joins = (f' LEFT JOIN "{target.name}" g ON g."{group.references[1]}" = t."{group.name}"')
                label_expr, label = f'g."{lbl}"', lbl
    elif body.time_bucket != "none":
        raise HTTPException(400, "Unsupported time bucket.")
    if metric == "count":
        value, vlabel = "COUNT(*)", "count"
    elif metric == "count_distinct":
        value, vlabel = f'COUNT(DISTINCT t."{measure.name}")', f"distinct_{measure.name}"
    else:
        value = f'{metric.upper()}(t."{measure.name}")'
        value = f"ROUND({value}, 2)" if metric == "avg" else value
        vlabel = f"{metric}_{measure.name}"
    where = ""
    fcol = col(body.filter_column, what="filter column")
    if fcol:
        if body.filter_value is None:
            raise HTTPException(400, "A filter value is required.")
        where = f' WHERE t."{fcol.name}" = ?'
        params.append(body.filter_value)
    if label_expr:
        order = f'"{label}"' if body.time_bucket in {"month", "year"} else f'"{vlabel}" DESC'
        sql = (f'SELECT {label_expr} AS "{label}", {value} AS "{vlabel}" FROM "{t.name}" t{joins}{where} '
               f"GROUP BY {label_expr} ORDER BY {order} LIMIT {body.limit}")
    else:
        sql = f'SELECT {value} AS "{vlabel}" FROM "{t.name}" t{where}'
        label = vlabel
    return sql, tuple(params), label, vlabel


@router.post("/analytics/custom/run")
def analytics_custom(body: CustomIn, request: Request, user: dict = Depends(require("analytics.builder"))):
    h = _hospital()
    policy = data_policy(user)
    sql, params, label, vlabel = build_custom_sql(body, h, policy)
    try:
        res = run_sql(h, sql, policy, params=params, max_rows=body.limit)
    except (SQLValidationError, QueryExecutionError) as e:
        raise HTTPException(400, str(e)) from e
    audit.record("ANALYTICS_CUSTOM", "success", user=user, ip=client_ip(request), target=body.table,
                 details={"metric": body.metric, "group_by": body.group_by, "time_bucket": body.time_bucket})
    chart = "line" if body.time_bucket in {"month", "year"} else "bar"
    return {"status": "ok" if res.rows else "empty", "columns": res.columns, "rows": res.rows, "sql": res.sql,
            "params": list(params), "chart": chart if len(res.columns) == 2 else "table", "x": label, "y": [vlabel]}


@router.post("/analytics/custom/export")
def analytics_custom_export(body: CustomIn, request: Request, user: dict = Depends(require("analytics.builder"))):
    policy = data_policy(user)
    if not policy.can_export:
        raise HTTPException(403, "Your role cannot export data.")
    h = _hospital()
    sql, params, _, _ = build_custom_sql(body, h, policy)
    res = run_sql(h, sql, policy, params=params, max_rows=body.limit)
    audit.record("EXPORT", "success", user=user, ip=client_ip(request), target=f"custom:{body.table}",
                 details={"rows": res.row_count})
    return _csv_response(f"custom_{body.table}", res.columns, res.rows)


# --------------------------------------------------------------------------- audit
@router.get("/audit")
def audit_list(user: dict = Depends(require("audit.view_own")), scope: str = "mine",
               limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
               action: str | None = Query(None, max_length=40), outcome: str | None = Query(None, max_length=20),
               actor: str | None = Query(None, max_length=120)):
    if scope == "all" and not has_capability(user["role"], "audit.view_all"):
        audit.record("ACCESS_DENIED", "denied", user=user, target="audit.view_all")
        raise HTTPException(403, "Only administrators can view the full audit trail.")
    where, params = [], []
    if scope != "all":
        where.append("actor_user_id = ?"); params.append(user["id"])
    if action:
        where.append("action = ?"); params.append(action)
    if outcome:
        where.append("outcome = ?"); params.append(outcome)
    if actor and scope == "all":
        where.append("actor_email LIKE ?"); params.append(f"%{actor}%")
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with get_appdb().session() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM audit_events{clause}", params).fetchone()[0]
        rows = conn.execute(f"SELECT id, ts, actor_email, actor_role, action, target, outcome, ip, details "
                            f"FROM audit_events{clause} ORDER BY id DESC LIMIT ? OFFSET ?",
                            (*params, limit, offset)).fetchall()
        actions = [r[0] for r in conn.execute("SELECT DISTINCT action FROM audit_events ORDER BY 1")]
    items = []
    for r in rows:
        d = dict(r)
        d["details"] = json.loads(d["details"] or "{}")
        items.append(d)
    out = {"total": total, "items": items, "actions": actions, "scope": scope}
    if scope == "all":
        out["integrity"] = audit.verify_chain()
    return out


# --------------------------------------------------------------------------- settings
class SettingsIn(BaseModel):
    nl_engine: str | None = None
    show_sql_by_default: bool | None = None
    page_size: int | None = None
    theme: str | None = None
    voice_input: bool | None = None


@router.get("/settings")
def get_user_settings(user: dict = Depends(require("dashboard.view"))):
    p = POLICIES[user["role"]]
    return {"settings": history.get_settings_for(user["id"]),
            "account": {k: user[k] for k in ("id", "email", "full_name", "role", "created_at", "last_login_at")},
            "access": {"description": p.description, "can_export": data_policy(user).can_export,
                       "restricted_columns": {t: sorted(c) for t, c in p.denied_columns.items()},
                       "table_count": len(p.tables)},
            "server": {"nl_engine": get_settings().nl_engine, "registration_mode": get_settings().registration_mode}}


@router.patch("/settings")
def update_user_settings(body: SettingsIn, request: Request, user: dict = Depends(require("dashboard.view"))):
    changes = {k: v for k, v in body.model_dump().items() if v is not None}
    try:
        updated = history.update_settings_for(user["id"], changes)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    audit.record("SETTINGS_UPDATE", "success", user=user, ip=client_ip(request), details={"changed": sorted(changes)})
    return {"settings": updated, "message": "Settings saved."}


@router.get("/roles")
def roles(user: dict = Depends(require("dashboard.view"))):
    return {"policies": policy_matrix()}


# --------------------------------------------------------------------------- system
def system_snapshot() -> dict:
    h = get_hospital()
    s = get_settings()
    info = {"database": {"available": h.available, "error": h.error,
                         "original_path": str(h.original_path) if h.original_path else None,
                         "original_sha256": h.original_sha256, "working_path": str(h.working_path),
                         "tables": len(h.catalog.tables) if h.catalog else 0},
            "model": llm.status(), "nl_engine": s.nl_engine}
    if h.available:
        info["database"]["original_unchanged"] = h.verify_original_unchanged()
        try:
            conn = h.connect_readonly()
            conn.execute("SELECT 1").fetchone()
            conn.close()
            info["database"]["connectivity"] = "ok"
        except Exception as e:  # noqa: BLE001 - reported, not raised
            info["database"]["connectivity"] = f"error: {type(e).__name__}"
    with get_appdb().session() as conn:
        info["accounts"] = {r["role"]: r["n"] for r in conn.execute(
            "SELECT role, COUNT(*) n FROM users WHERE is_active = 1 GROUP BY role")}
        info["failed_logins_24h"] = conn.execute(
            "SELECT COUNT(*) FROM audit_events WHERE action = 'LOGIN' AND outcome = 'failed' "
            "AND ts >= strftime('%Y-%m-%dT%H:%M:%fZ','now','-1 day')").fetchone()[0]
        info["imports"] = conn.execute("SELECT COUNT(*) FROM import_jobs WHERE status = 'committed'").fetchone()[0]
    return info


@router.get("/system/status")
def system_status(_: dict = Depends(require("system.status"))):
    return system_snapshot()


@router.get("/health")
def health():
    h = get_hospital()
    return {"status": "ok" if h.available else "degraded", "database": h.available}
