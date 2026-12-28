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
from app.nl2sql.rules import _label_column
from app.lib.ordering import sort_values
from app.security.deps import client_ip, data_policy, deny, require
from app.security.permissions import PAGES, POLICIES, ROLE_LABELS, can_open_page, has_capability, policy_matrix
from app.services import app_settings, audit, history, users
from app.services.analytics import ANALYSES, DASHBOARDS, METRICS, analysis_available, run_analysis, run_metric
from app.services.workspaces import PAGE_DEFS, analyses_for_role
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
            out["recent_audit"] = [_readable_event(r) for r in conn.execute(
                "SELECT id, ts, actor_email, action, outcome, target, details FROM audit_events ORDER BY id DESC LIMIT 8")]
            out["recent_admin_activity"] = [_readable_event(r) for r in conn.execute(
                "SELECT id, ts, actor_email, action, outcome, target, details FROM audit_events WHERE action IN "
                "('ROLE_CHANGE','USER_ACTIVATE','USER_DEACTIVATE','PASSWORD_RESET','INVITATION_CREATE',"
                "'INVITATION_REVOKE','INVITATION_RESEND','IMPORT_COMMIT','SETTINGS_SYSTEM_UPDATE','USER_CREATE') "
                "ORDER BY id DESC LIMIT 8")]
            out["invitations"] = {r["status"]: r["n"] for r in conn.execute(
                "SELECT CASE WHEN status = 'pending' AND expires_at < strftime('%Y-%m-%dT%H:%M:%fZ','now') "
                "THEN 'expired' ELSE status END AS status, COUNT(*) n FROM invitations GROUP BY 1")}
            out["imports"] = {r["status"]: r["n"] for r in conn.execute(
                "SELECT status, COUNT(*) n FROM import_jobs GROUP BY status")}
    return out


# --------------------------------------------------------------------------- analytics
def _allowed_analysis(request: Request, user: dict, analysis_id: str):
    a = ANALYSES.get(analysis_id)
    if not a:
        raise HTTPException(404, "Unknown analysis.")
    if analysis_id not in analyses_for_role(user["role"]):
        deny(request, user, f"analysis:{analysis_id}", "This analysis is not part of your workspace.")
    return a


@router.get("/analytics")
def analytics_catalog(request: Request, page: str = Query(..., max_length=40),
                      user: dict = Depends(require("analytics.view"))):
    """Analyses for one analytics page of the caller's workspace."""
    p = PAGE_DEFS.get(page)
    if not p or p.kind != "analytics" or not can_open_page(user["role"], page):
        deny(request, user, f"page:{page}", "This analytics page is not part of your workspace.")
    h = _hospital()
    policy = data_policy(user)
    items = [{"id": a, "title": ANALYSES[a].title, "category": ANALYSES[a].category,
              "description": ANALYSES[a].description, "available": analysis_available(policy, ANALYSES[a], h)}
             for a in p.analyses]
    return {"title": p.title, "description": p.description, "analyses": items,
            # Every role may build charts, but only on its own domain tables (policy.builder_tables).
            "can_build": has_capability(user["role"], "analytics.builder"),
            "can_export": policy.can_export, "data_period": _data_period(h, policy)}


@router.get("/analytics/{analysis_id}")
def analytics_run(analysis_id: str, request: Request, user: dict = Depends(require("analytics.view"))):
    a = _allowed_analysis(request, user, analysis_id)
    return run_analysis(_hospital(), data_policy(user), a)


def _csv_response(name: str, columns, rows) -> Response:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe = re.sub(r"[^A-Za-z0-9_\-]+", "_", name)[:60]
    return Response(to_csv(columns, rows), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{safe}_{stamp}.csv"'})


@router.post("/analytics/{analysis_id}/export")
def analytics_export(analysis_id: str, request: Request, user: dict = Depends(require("export.results"))):
    a = _allowed_analysis(request, user, analysis_id)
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
    split_by: str | None = Field(default=None, max_length=64)
    limit: int = Field(default=25, ge=1, le=200)


NUMERIC_TYPES = {"INTEGER", "REAL", "NUMERIC", "FLOAT", "DOUBLE", "DECIMAL"}


def _is_measure(c) -> bool:
    """A column that can be averaged or summed: a number that is not an identifier."""
    return (c.type or "").upper() in NUMERIC_TYPES and not c.name.endswith("_id")


def builder_metrics(cols: list) -> list[str]:
    """Metrics that have at least one valid measure column in this table (count always does)."""
    out = ["count"]
    if cols:
        out.append("count_distinct")
    if any(_is_measure(c) for c in cols):
        out += ["avg", "sum"]
    if any(_is_measure(c) or c.is_date for c in cols):
        out += ["min", "max"]
    return out


def build_custom_sql(body: CustomIn, h, policy) -> tuple[str, tuple, str, str]:
    catalog = h.require()
    t = catalog.get(body.table)
    if not t or not policy.can_read_table(t.name) or not policy.can_build_on(t.name):
        raise HTTPException(403, "This table is not available in your role's chart builder.")

    def col(name: str | None, *, numeric: bool = False, orderable: bool = False, what: str = "column"):
        if not name:
            return None
        c = t.column(name)
        if not c or not policy.can_read_column(t.name, c.name):
            raise HTTPException(400, f"Unknown or restricted {what}: {name}")
        if numeric and not _is_measure(c):
            raise HTTPException(400, f"{what} must be numeric.")
        if orderable and not (_is_measure(c) or c.is_date):
            raise HTTPException(400, f"{what} must be numeric or a date.")
        return c

    metric = body.metric.lower()
    if metric not in {"count", "count_distinct", "avg", "sum", "min", "max"}:
        raise HTTPException(400, "Unsupported metric.")
    # MIN/MAX also work on dates (earliest / latest); AVG/SUM need a number.
    measure = col(body.measure, numeric=metric in {"avg", "sum"}, orderable=metric in {"min", "max"}, what="measure")
    if metric != "count" and not measure:
        raise HTTPException(400, "This metric needs a measure column.")
    group = col(body.group_by, what="group-by column")
    split = col(body.split_by, what="split-by column")
    if split and (body.time_bucket not in {"none", "month", "year"} or (not group and body.time_bucket == "none")):
        raise HTTPException(400, "Choose a breakdown before adding a second split.")
    if split and group and split.name == group.name:
        raise HTTPException(400, "The split column must differ from the breakdown column.")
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
    if label_expr and split:
        # Two dimensions (e.g. ward type x status) for grouped/stacked bars and heatmaps.
        order = f'"{label}", "{split.name}"'
        sql = (f'SELECT {label_expr} AS "{label}", t."{split.name}" AS "{split.name}", {value} AS "{vlabel}" '
               f'FROM "{t.name}" t{joins}{where} GROUP BY {label_expr}, t."{split.name}" ORDER BY {order} '
               f"LIMIT {body.limit * 20}")
    elif label_expr:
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
        res = run_sql(h, sql, policy, params=params, max_rows=body.limit * 20 if body.split_by else body.limit)
    except (SQLValidationError, QueryExecutionError) as e:
        raise HTTPException(400, str(e)) from e
    audit.record("ANALYTICS_CUSTOM", "success", user=user, ip=client_ip(request), target=body.table,
                 details={"metric": body.metric, "group_by": body.group_by, "split_by": body.split_by,
                          "time_bucket": body.time_bucket})
    return {"status": "ok" if res.rows else "empty", "columns": res.columns, "rows": res.rows, "sql": res.sql,
            "params": list(params), "x": label, "y": [vlabel], "split": body.split_by}


@router.get("/analytics/builder/tables")
def builder_tables(user: dict = Depends(require("analytics.builder"))):
    """Tables (and their permitted columns) the caller's chart builder may use, A→Z."""
    h = _hospital()
    policy = data_policy(user)
    out = []
    for t in h.require().tables.values():
        if not (policy.can_read_table(t.name) and policy.can_build_on(t.name)):
            continue
        cols = []
        readable = [c for c in t.columns if policy.can_read_column(t.name, c.name)]
        for c in readable:
            values = c.categorical_values
            if values and policy.row_filter(t.name):
                values = [r[0] for r in run_sql(h, f'SELECT DISTINCT "{c.name}" FROM "{t.name}" WHERE "{c.name}" '
                                                   "IS NOT NULL", policy, max_rows=100).rows]
            cols.append({"name": c.name, "type": c.type or "TEXT", "is_date": c.is_date, "is_measure": _is_measure(c),
                         "references": c.references[0] if c.references and policy.can_read_table(c.references[0])
                         else None,
                         "values": sort_values(t.name, c.name, values) if values else None})
        out.append({"name": t.name, "columns": sorted(cols, key=lambda c: c["name"].casefold()),
                    "metrics": builder_metrics(readable)})
    return {"tables": sorted(out, key=lambda x: x["name"].casefold())}


@router.post("/analytics/custom/export")
def analytics_custom_export(body: CustomIn, request: Request, user: dict = Depends(require("analytics.builder"))):
    policy = data_policy(user)
    if not policy.can_export:
        raise HTTPException(403, "Your role cannot export data.")
    h = _hospital()
    sql, params, _, _ = build_custom_sql(body, h, policy)
    res = run_sql(h, sql, policy, params=params, max_rows=body.limit * 20 if body.split_by else body.limit)
    audit.record("EXPORT", "success", user=user, ip=client_ip(request), target=f"custom:{body.table}",
                 details={"rows": res.row_count})
    return _csv_response(f"custom_{body.table}", res.columns, res.rows)


# --------------------------------------------------------------------------- audit
@router.get("/audit")
def audit_list(user: dict = Depends(require("audit.view_all")),
               limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
               action: str | None = Query(None, max_length=40), outcome: str | None = Query(None, max_length=20),
               actor: str | None = Query(None, max_length=120), q: str | None = Query(None, max_length=120),
               role: str | None = Query(None, max_length=20)):
    """Administrator audit trail. Non-administrators have no audit access (they see their own
    query history only)."""
    where, params = [], []
    if action:
        where.append("action = ?"); params.append(action)
    if outcome:
        where.append("outcome = ?"); params.append(outcome)
    if actor:
        where.append("actor_email LIKE ?"); params.append(f"%{actor}%")
    if role:
        where.append("actor_role = ?"); params.append(role)
    if q:
        where.append("(action LIKE ? OR target LIKE ? OR details LIKE ? OR actor_email LIKE ?)")
        params.extend([f"%{q}%"] * 4)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with get_appdb().session() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM audit_events{clause}", params).fetchone()[0]
        rows = conn.execute(f"SELECT id, ts, actor_email, actor_role, action, target, outcome, ip, details "
                            f"FROM audit_events{clause} ORDER BY id DESC LIMIT ? OFFSET ?",
                            (*params, limit, offset)).fetchall()
        actions = [r[0] for r in conn.execute("SELECT DISTINCT action FROM audit_events ORDER BY 1")]
        outcomes = [r[0] for r in conn.execute("SELECT DISTINCT outcome FROM audit_events ORDER BY 1")]
    items = [_readable_event(r) for r in rows]
    return {"total": total, "items": items, "actions": actions, "outcomes": outcomes,
            "integrity": audit.verify_chain()}


# --------------------------------------------------------------------------- settings
class SettingsIn(BaseModel):
    show_sql_by_default: bool | None = None
    page_size: int | None = None
    theme: str | None = None
    voice_input: bool | None = None


@router.get("/settings")
def get_user_settings(user: dict = Depends(require("settings.own"))):
    p = data_policy(user).policy
    acct = users.get_user(user["id"])
    return {"settings": history.get_settings_for(user["id"]),
            "account": {**{k: acct[k] for k in ("id", "email", "full_name", "role", "created_at", "last_login_at",
                                                 "is_active", "employee_id", "department", "designation",
                                                 "registration_source")},
                        "role_label": ROLE_LABELS[acct["role"]]},
            "access": {"description": p.description, "can_export": data_policy(user).can_export,
                       "restricted_columns": {t: sorted(c) for t, c in p.denied_columns.items()},
                       "row_filters": dict(p.row_filters),
                       "table_count": len(p.tables), "pages": [PAGE_DEFS[x].title for x in PAGES[acct["role"]]]},
            "server": {"registration_mode": app_settings.get("registration_mode")}}


@router.patch("/settings")
def update_user_settings(body: SettingsIn, request: Request, user: dict = Depends(require("settings.own"))):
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
    """Plain-language status for administrators. Technical details (file paths, checksums, the
    question-answering engine) are deliberately left out; ``python -m app.cli status`` shows them."""
    h = get_hospital()
    info = {"records_available": False, "integrity_verified": None}
    if h.available:
        info["integrity_verified"] = h.verify_original_unchanged()
        try:
            conn = h.connect_readonly()
            conn.execute("SELECT 1").fetchone()
            conn.close()
            info["records_available"] = True
        except Exception:  # noqa: BLE001 - reported as unavailable, not raised
            info["records_available"] = False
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


class SystemSettingsIn(BaseModel):
    values: dict[str, str | int]


@router.get("/admin/system")
def system_settings(_: dict = Depends(require("system.settings"))):
    s = get_settings()
    emails_sent = s.email_mode == "smtp" and bool(s.smtp_host)
    return {"settings": app_settings.all_settings(), "status": system_snapshot(),
            "invitation_delivery": "email" if emails_sent else "on_screen"}


@router.patch("/admin/system/settings")
def update_system_settings(body: SystemSettingsIn, request: Request, admin: dict = Depends(require("system.settings"))):
    before = {k: app_settings.get(k) for k in body.values if k in app_settings.EDITABLE}
    try:
        for k in body.values:
            app_settings.validate(k, body.values[k])
        for k, v in body.values.items():
            app_settings.set_value(k, v, admin["id"])
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    audit.record("SETTINGS_SYSTEM_UPDATE", "success", user=admin, ip=client_ip(request),
                 details={"changes": {k: {"from": before.get(k), "to": app_settings.get(k)} for k in body.values}})
    return {"settings": app_settings.all_settings(), "message": "System settings saved."}


EVENT_TEXT = {
    "LOGIN": "Sign-in", "LOGOUT": "Sign-out", "REGISTER": "Account registration", "QUERY_RUN": "Query executed",
    "EXPORT": "Data export", "ACCESS_DENIED": "Access denied", "ROLE_CHANGE": "Role change",
    "USER_ACTIVATE": "Account activated", "USER_DEACTIVATE": "Account deactivated", "USER_UPDATE": "Account updated",
    "USER_CREATE": "Account created", "PASSWORD_RESET": "Temporary password issued",
    "PASSWORD_CHANGE": "Password changed", "INVITATION_CREATE": "Invitation created",
    "INVITATION_REVOKE": "Invitation revoked", "INVITATION_RESEND": "Invitation resent",
    "INVITATION_VERIFY": "Invitation link checked", "INVITATION_ACCEPT": "Invitation accepted",
    "UPLOAD": "File uploaded", "UPLOAD_CANCEL": "Upload cancelled", "IMPORT_PREVIEW": "Import previewed",
    "IMPORT_COMMIT": "Import committed", "ANALYTICS_CUSTOM": "Custom chart built",
    "SETTINGS_UPDATE": "Preferences updated", "SETTINGS_SYSTEM_UPDATE": "System settings changed",
    "PATIENT_CHART_VIEW": "Patient chart opened", "HISTORY_DELETE": "Query history entry removed",
}


# Server-side tools record their actor as "cli"; staff see who did it, not how.
ACTOR_LABELS = {"cli": "IT administrator"}


def _readable_event(row) -> dict:
    """An audit row as shown to administrators: parsed details, a plain description and a readable
    actor. Display only — the stored, hash-chained event is unchanged."""
    d = dict(row)
    d["details"] = json.loads(d.get("details") or "{}")
    d["details"].pop("engine", None)  # internal generator name is not shown (older events stored it)
    d["details"].pop("via", None)
    d["actor_email"] = ACTOR_LABELS.get(d.get("actor_email"), d.get("actor_email"))
    d["description"] = describe_event(d)
    return d


def describe_event(e: dict) -> str:
    d = e.get("details") or {}
    base = EVENT_TEXT.get(e["action"], e["action"].replace("_", " ").title())
    if e["action"] == "ROLE_CHANGE" and "previous_role" in d:
        to = d.get("new_role") or d.get("requested_role")
        return f"{base}: {d.get('target_email')} {d['previous_role']} → {to}" + \
            ("" if e["outcome"] == "success" else f" ({e['outcome']})")
    if (e["action"].startswith("INVITATION_") or e["action"] == "USER_CREATE") and d.get("email"):
        return f"{base}: {d['email']} as {ROLE_LABELS.get(d.get('role'), d.get('role', '?'))}"
    if e["action"] == "QUERY_RUN":
        tables = ", ".join(d.get("tables") or []) or "no tables"
        return f"{base} on {tables}: {d.get('row_count') or 0} rows"
    if e["action"] == "ACCESS_DENIED":
        return f"{base}: {e.get('target') or d.get('path')}"
    if e["action"] == "LOGIN" and e["outcome"] != "success":
        return f"{base} {e['outcome']}" + (f" ({d['reason']})" if d.get("reason") else "")
    return base + (f": {e['target']}" if e.get("target") else "")


@router.get("/health")
def health():
    h = get_hospital()
    return {"status": "ok" if h.available else "degraded", "database": h.available}
