"""Query Studio: natural-language questions, follow-ups, edited SQL, history, rerun and export.

Response contract (see docs/NL2SQL.md): every answer carries the query id, the question as it was read,
the interpreted plan, the validated SQL, separate validation / permission / execution / verification
statuses, timing, row count, column metadata, the rows actually returned by the database, the
natural-language answer, chart metadata, and which engine produced the SQL (model or rule fallback).
A failure carries ``error``, ``error_code``, ``error_category`` and a ``hint`` — never rows.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.config import PROJECT_DIR, get_settings
from app.db.hospital import HospitalDatabaseUnavailable, get_hospital
from app.nl2sql import llm
from app.nl2sql.pipeline import QuestionError, run_question, run_sql_text
from app.security.deps import client_ip, data_policy, require
from app.security.permissions import has_capability
from app.services import audit, history
from app.services.exporting import to_csv
from app.sql.executor import QueryExecutionError, run_sql
from app.sql.validator import SQLValidationError, validate_sql

router = APIRouter(prefix="/api", tags=["query"])


class AskIn(BaseModel):
    question: str = Field(max_length=2000)
    clarified: bool = False
    # Set only when the user explicitly chose "Run this interpretation anyway" for a partially
    # understood question. Never applies to contradictory instructions.
    accept_interpretation: bool = False
    # History id of the question this one follows up on ("only those above 50").
    follow_up_of: int | None = Field(default=None, ge=1)


class SqlIn(BaseModel):
    sql: str = Field(max_length=10000)


class ExportIn(BaseModel):
    history_id: int | None = None
    sql: str | None = Field(default=None, max_length=10000)
    filename: str | None = Field(default=None, max_length=80)


# Suggested questions, written against the verified schema. Shown only if the role can read
# every table they need (checked at request time).
SUGGESTIONS = [
    ("How many patients are there?", ["patients"]),
    ("Encounters by department", ["encounters", "departments"]),
    ("Monthly encounters", ["encounters"]),
    ("Top 5 diagnoses", ["diagnoses", "diagnosis_catalog"]),
    ("Average length of stay by admission type", ["admissions"]),
    ("How many critical lab results in 2026", ["lab_results"]),
    ("Average SpO2 by ventilator status", ["icu_observations"]),
    ("Medication administration by status", ["medication_administration"]),
    ("Severe allergies by substance", ["allergies"]),
    ("Beds by status", ["beds"]),
    ("No-show rate by booking channel", ["appointments"]),
    ("Average appointment wait by status", ["appointments"]),
    ("Low stock medicines", ["pharmacy_inventory", "medicine_catalog"]),
    ("Equipment by status", ["medical_equipment"]),
    ("Total net amount by payment status", ["invoices"]),
    ("Insurance claims by status", ["insurance_claims"]),
    ("Hospital acquired infection rate by infection type", ["infection_control_events"]),
    ("Average overall rating by category", ["patient_feedback"]),
    ("Emergency visits by triage category", ["emergency_visits"]),
    ("Surgeries by outcome", ["surgeries"]),
    ("Staff attendance by status", ["staff_attendance"]),
]

# What the engine supports, shown in Query Studio and documented in docs/NL2SQL.md.
CAPABILITIES = {
    "natural_language": [
        "Different phrasings of the same request (show / list / find / retrieve …)",
        "Synonyms grounded in the schema (physician → doctors, billing total → invoice net amount)",
        "Singular / plural forms and common spelling mistakes (corrections are shown)",
        "Number words (top five) and comparison symbols (>= 50)",
        "Follow-up questions that build on the previous one",
    ],
    "sql": [
        "SELECT, DISTINCT, column selection, aliases, LIMIT, OFFSET",
        "WHERE with =, !=, >, >=, <, <=, BETWEEN, IN / NOT IN, LIKE / NOT LIKE, IS NULL / IS NOT NULL",
        "AND / OR / NOT between numeric conditions; AND between conditions of different kinds",
        "ORDER BY one or several columns, each ascending or descending",
        "COUNT, COUNT DISTINCT, SUM, AVG, MIN, MAX, percentages (CASE WHEN)",
        "GROUP BY a column, a joined lookup table, month / quarter / year or age group; HAVING",
        "INNER / LEFT JOIN along relationships found in the schema",
        "EXISTS / NOT EXISTS and scalar subqueries (compare with the average)",
        "Window functions: RANK, share of total, running total",
        "Dates: years, ISO ranges, before/after, today, last month, past N days, quarters",
    ],
    "sql_editor_only": [
        "UNION / INTERSECT / EXCEPT, CTEs (WITH), LAG / LEAD and other window functions, arbitrary CASE "
        "expressions — accepted by the validator when written in the SQL editor or by the AI model, but not "
        "produced by the rule engine",
    ],
    "not_supported": [
        "Any statement that changes data or the schema (INSERT, UPDATE, DELETE, DROP, ALTER, PRAGMA, ATTACH)",
        "Median, percentiles, standard deviation (no SQLite function)",
        "OR between conditions of different kinds in rule mode (e.g. an age condition OR a city)",
        "Cancelling a running query (queries are stopped automatically at the time limit)",
    ],
}


def _query_policy(user: dict):
    """Query Studio policy: doctors' and nurses' row-level answers are limited to patients in their care
    (aggregates stay hospital-wide). Applies to questions, edited SQL, reruns and exports alike."""
    from app.clinic.access import care_scoped
    h = get_hospital()
    policy = data_policy(user)
    return care_scoped(policy, user, h.require(), listings_only=True) if h.available else policy


def _hospital():
    h = get_hospital()
    if not h.available:
        raise HTTPException(503, "The hospital database is unavailable. An administrator should check the "
                                 "system status page.")
    return h


def _audit_query(user, request, result, origin):
    """Every query attempt is audited — including failed, refused and access-denied ones — with an
    outcome that can be filtered on the audit page. Question text and rows are never written here."""
    status, code = result["status"], result.get("error_code")
    outcome = ("success" if status == "success" else "denied" if code == "restricted" else
               "clarification" if status == "needs_clarification" else
               "blocked" if code in {"prompt_injection", "unsupported_operation"} else
               "failed" if status == "error" else "not_answered")
    details = {"tables": result.get("tables"), "row_count": result.get("row_count"), "error_code": code,
               "error_category": result.get("error_category"), "intent": result.get("intent"),
               "mode": result.get("mode"), "fallback_used": bool(result.get("fallback_used")),
               "duration_ms": result.get("duration_ms"),
               "verification": (result.get("verification") or {}).get("status"),
               "history_id": result.get("history_id")}
    if (result.get("duration_ms") or 0) > get_settings().slow_query_ms:
        details["slow"] = True
    audit.record("QUERY_RUN", outcome, user=user, ip=client_ip(request), target=origin, details=details)
    if code == "restricted":
        audit.record("ACCESS_DENIED", "denied", user=user, ip=client_ip(request), target=f"query:{origin}",
                     details={"path": request.url.path, "reason": "restricted data requested in a query",
                              "history_id": result.get("history_id")})


def _finish(result: dict, user: dict, request: Request, origin: str, context_id: str | None = None,
            parent_id: int | None = None) -> dict:
    policy = _query_policy(user)
    result["context_id"] = context_id
    if result["status"] != "needs_clarification":
        result["history_id"] = history.save(user["id"], result, origin=origin, context_id=context_id,
                                            parent_id=parent_id)
    result["query_id"] = result.get("history_id")
    _audit_query(user, request, result, origin)
    # Internal labels stay server-side; the client gets mode / model / fallback_used / fallback_reason.
    result.pop("engine", None)
    result.pop("engine_detail", None)
    result["can_export"] = policy.can_export and result["status"] == "success"
    return result


@router.get("/query/examples")
def examples(user: dict = Depends(require("query.run"))):
    policy = _query_policy(user)
    return {"examples": [q for q, tables in SUGGESTIONS if all(policy.can_read_table(t) for t in tables)][:10]}


@router.get("/query/capabilities")
def capabilities(user: dict = Depends(require("query.run"))):
    """Supported operations, limits and the engine currently answering questions (model or rules)."""
    s = get_settings()
    st = llm.status()
    mode = "rules" if s.nl_engine == "rules" else ("hybrid" if st["available"] else "rules_fallback")
    return {
        "engine": {
            "configured": s.nl_engine, "mode": mode, "model": st.get("model"), "model_available": bool(st["available"]),
            "description": ("Deterministic rule engine first; the local AI model handles what the rules do not."
                            if mode == "hybrid" else
                            "The local AI model is not available: the built-in rule engine is answering. Questions "
                            "outside the supported shapes are reported as not supported."
                            if mode == "rules_fallback" else "Rule engine only (the AI model is switched off)."),
        },
        "limits": {"max_rows": s.max_result_rows, "timeout_seconds": s.query_timeout_seconds,
                   "max_question_length": s.max_question_length, "timezone": s.timezone},
        "dialect": "SQLite (read-only)",
        "supported": CAPABILITIES,
    }


@router.get("/query/evaluation")
def evaluation(_: dict = Depends(require("system.status"))):
    """Latest NL2SQL evaluation report (written by ``python -m app.cli evaluate``). Administrators only."""
    import json
    path = PROJECT_DIR / "docs" / "evaluation" / "nl2sql_eval_report.json"
    if not path.is_file():
        return {"available": False, "detail": "No evaluation has been run yet."}
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {"available": False, "detail": "The evaluation report could not be read."}
    return {"available": True, **report}


@router.post("/query/ask")
def ask(body: AskIn, request: Request, user: dict = Depends(require("query.run"))):
    h = _hospital()
    previous = context_id = None
    if body.follow_up_of is not None:
        entry = history.get_entry(body.follow_up_of)
        if not entry or entry["user_id"] != user["id"]:
            raise HTTPException(404, "The question this follows up on was not found in your history.")
        if entry["origin"] == "edited_sql":
            raise HTTPException(400, "A follow-up needs a question to build on, not edited SQL.")
        previous = entry.get("normalized_question") or entry["question"]
        context_id = entry.get("context_id") or uuid.uuid4().hex
    try:
        # A follow-up is merged into one stand-alone question and run through the *whole* pipeline again,
        # so today's permissions apply to every part of it.
        result = run_question(body.question, h, _query_policy(user),
                              skip_ambiguity=body.clarified or body.accept_interpretation,
                              accept_interpretation=body.accept_interpretation,
                              previous_question=previous).to_dict()
    except QuestionError as e:
        raise HTTPException(400, str(e)) from e
    except HospitalDatabaseUnavailable as e:
        raise HTTPException(503, "The hospital database is unavailable.") from e
    result["follow_up_of"] = body.follow_up_of
    return _finish(result, user, request, "follow_up" if previous else "query_studio",
                   context_id or uuid.uuid4().hex, body.follow_up_of)


@router.post("/query/sql")
def run_edited_sql(body: SqlIn, request: Request, user: dict = Depends(require("query.edit_sql"))):
    h = _hospital()
    result = run_sql_text(body.sql, h, _query_policy(user)).to_dict()
    return _finish(result, user, request, "edited_sql")


@router.get("/history")
def list_history(user: dict = Depends(require("history.view_own")), scope: str = "mine",
                 limit: int = Query(25, ge=1, le=200), offset: int = Query(0, ge=0), status: str | None = None,
                 search: str | None = Query(None, max_length=100),
                 date_from: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
                 date_to: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$")):
    if scope == "all" and not has_capability(user["role"], "history.view_all"):
        raise HTTPException(403, "Only administrators can view all users' history.")
    owner = None if scope == "all" else user["id"]
    data = history.list_history(owner, limit, offset, status, search, date_from, date_to)
    data["stats"] = history.stats(owner)
    return data


def _owned_entry(entry_id: int, user: dict) -> dict:
    entry = history.get_entry(entry_id)
    if not entry or (entry["user_id"] != user["id"] and not has_capability(user["role"], "history.view_all")):
        raise HTTPException(404, "History entry not found.")
    return entry


@router.get("/history/{entry_id}")
def history_detail(entry_id: int, user: dict = Depends(require("history.view_own"))):
    """Stored details of one query. No rows are stored, and the one stored figure (a KPI such as a count)
    is returned only if the viewer's *current* permissions still allow the query; otherwise it is withheld."""
    entry = history.detail(_owned_entry(entry_id, user))
    meta = entry["result_meta"]
    permitted = False
    if entry.get("sql") and entry["status"] == "success":
        try:
            validate_sql(entry["sql"], _hospital().require(), _query_policy(user), get_settings().max_result_rows,
                         strict_joins=False)
            permitted = True
        except SQLValidationError:
            permitted = False
    if not permitted:
        meta.pop("kpi", None)
        meta.pop("answer", None)
    entry["result_available"] = permitted
    entry["result_note"] = ("Result rows are not stored. Rerun the query to see current data."
                            if permitted or entry["status"] != "success" else
                            "Your current permissions no longer allow this query, so its stored summary is withheld.")
    entry["can_delete"] = entry["user_id"] == user["id"]
    return entry


@router.delete("/history/{entry_id}")
def history_delete(entry_id: int, request: Request, user: dict = Depends(require("history.view_own"))):
    """Users may remove entries from their own history. The audit trail is not affected."""
    if not history.delete_entry(entry_id, user["id"]):
        raise HTTPException(404, "History entry not found.")
    audit.record("HISTORY_DELETE", "success", user=user, ip=client_ip(request), target=f"history:{entry_id}")
    return {"deleted": True}


@router.post("/history/{entry_id}/rerun")
def rerun(entry_id: int, request: Request, user: dict = Depends(require("query.run"))):
    """Run a past query again. Nothing is reused: the question (or edited SQL) goes through validation,
    permission checks and execution against current data under the caller's *current* role."""
    entry = _owned_entry(entry_id, user)
    h = _hospital()
    policy = _query_policy(user)
    # Re-run the original question when there is one; edited SQL is re-validated as SQL.
    if entry["origin"] == "edited_sql":
        if not has_capability(user["role"], "query.edit_sql"):
            raise HTTPException(403, "Your role cannot run edited SQL.")
        result = run_sql_text(entry["sql"] or "", h, policy).to_dict()
    else:
        try:
            result = run_question(entry.get("normalized_question") or entry["question"], h, policy,
                                  skip_ambiguity=True).to_dict()
        except QuestionError as e:
            raise HTTPException(400, str(e)) from e
    result["rerun_of"] = entry_id
    origin = "rerun" if entry["origin"] != "edited_sql" else "edited_sql"
    out = _finish(result, user, request, origin, entry.get("context_id"), entry_id)
    return out


@router.post("/query/export")
def export(body: ExportIn, request: Request, user: dict = Depends(require("export.results"))):
    """Re-executes the query server-side under the caller's permissions; client rows are never trusted."""
    h = _hospital()
    policy = _query_policy(user)
    if not policy.can_export:
        raise HTTPException(403, "Your role cannot export data.")
    sql = body.sql
    if body.history_id is not None:
        entry = history.get_entry(body.history_id)
        if not entry or entry["user_id"] != user["id"] or not entry["sql"] or entry["status"] != "success":
            raise HTTPException(404, "No exportable result found for this history entry.")
        sql = entry["sql"]
    elif sql and not has_capability(user["role"], "analytics.builder") and \
            not has_capability(user["role"], "query.edit_sql"):
        raise HTTPException(403, "Your role can only export results of your own queries.")
    if not sql:
        raise HTTPException(400, "Nothing to export.")
    try:
        out = run_sql(h, sql, policy, max_rows=get_settings().max_result_rows * 10)
    except (SQLValidationError, QueryExecutionError) as e:
        audit.record("EXPORT", "failed", user=user, ip=client_ip(request), details={"reason": str(e)[:200]})
        raise HTTPException(400, str(e)) from e
    name = re.sub(r"[^A-Za-z0-9_\-]+", "_", body.filename or "mednexus_export")[:60]
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    audit.record("EXPORT", "success", user=user, ip=client_ip(request), target=f"history:{body.history_id}",
                 details={"rows": out.row_count, "columns": len(out.columns), "truncated": out.truncated})
    return Response(content=to_csv(out.columns, out.rows), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}_{stamp}.csv"',
                             "X-Row-Count": str(out.row_count), "X-Truncated": str(out.truncated).lower()})
