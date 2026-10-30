"""Query Studio: natural-language questions, edited SQL, history, rerun and export."""

from __future__ import annotations

import re
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.config import get_settings
from app.db.hospital import HospitalDatabaseUnavailable, get_hospital
from app.nl2sql import llm
from app.nl2sql.pipeline import QuestionError, run_question, run_sql_text
from app.security.deps import client_ip, data_policy, require
from app.security.permissions import has_capability
from app.services import audit, history
from app.services.exporting import to_csv
from app.sql.executor import QueryExecutionError, run_sql
from app.sql.validator import SQLValidationError

router = APIRouter(prefix="/api", tags=["query"])


class AskIn(BaseModel):
    question: str = Field(max_length=2000)
    clarified: bool = False
    # Set only when the user explicitly chose "Run this interpretation anyway" for a partially
    # understood question. Never applies to contradictory instructions.
    accept_interpretation: bool = False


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


def _hospital():
    h = get_hospital()
    if not h.available:
        raise HTTPException(503, "The hospital database is unavailable. An administrator should check the "
                                 "system status page.")
    return h


def _audit_query(user, request, result, origin):
    audit.record("QUERY_RUN", "success" if result["status"] == "success" else result["status"], user=user,
                 ip=client_ip(request), target=origin,
                 details={"engine": result.get("engine"), "tables": result.get("tables"),
                          "row_count": result.get("row_count"), "error_code": result.get("error_code")})


@router.get("/query/examples")
def examples(user: dict = Depends(require("query.run"))):
    policy = data_policy(user)
    return {"examples": [q for q, tables in SUGGESTIONS if all(policy.can_read_table(t) for t in tables)][:10]}


@router.get("/query/model-status")
def model_status(user: dict = Depends(require("query.run"))):
    s = get_settings()
    st = llm.status(force=True)
    pref = history.get_settings_for(user["id"])["nl_engine"]
    return {**st, "server_engine": s.nl_engine, "user_engine": pref if s.nl_engine != "rules" else "rules"}


@router.post("/query/ask")
def ask(body: AskIn, request: Request, user: dict = Depends(require("query.run"))):
    h = _hospital()
    prefs = history.get_settings_for(user["id"])
    try:
        result = run_question(body.question, h, data_policy(user), engine_pref=prefs["nl_engine"],
                              skip_ambiguity=body.clarified or body.accept_interpretation,
                              accept_interpretation=body.accept_interpretation).to_dict()
    except QuestionError as e:
        raise HTTPException(400, str(e)) from e
    except HospitalDatabaseUnavailable as e:
        raise HTTPException(503, "The hospital database is unavailable.") from e
    if result["status"] != "needs_clarification":
        result["history_id"] = history.save(user["id"], result)
        _audit_query(user, request, result, "query_studio")
    result["can_export"] = data_policy(user).can_export and result["status"] == "success"
    return result


@router.post("/query/sql")
def run_edited_sql(body: SqlIn, request: Request, user: dict = Depends(require("query.edit_sql"))):
    h = _hospital()
    result = run_sql_text(body.sql, h, data_policy(user)).to_dict()
    result["history_id"] = history.save(user["id"], result, origin="edited_sql")
    _audit_query(user, request, result, "edited_sql")
    result["can_export"] = data_policy(user).can_export and result["status"] == "success"
    return result


@router.get("/history")
def list_history(user: dict = Depends(require("history.view_own")), scope: str = "mine",
                 limit: int = Query(25, ge=1, le=200), offset: int = Query(0, ge=0), status: str | None = None,
                 search: str | None = Query(None, max_length=100)):
    if scope == "all" and not has_capability(user["role"], "history.view_all"):
        raise HTTPException(403, "Only administrators can view all users' history.")
    owner = None if scope == "all" else user["id"]
    data = history.list_history(owner, limit, offset, status, search)
    data["stats"] = history.stats(owner)
    return data


@router.post("/history/{entry_id}/rerun")
def rerun(entry_id: int, request: Request, user: dict = Depends(require("query.run"))):
    entry = history.get_entry(entry_id)
    if not entry or (entry["user_id"] != user["id"] and not has_capability(user["role"], "history.view_all")):
        raise HTTPException(404, "History entry not found.")
    h = _hospital()
    policy = data_policy(user)
    # Re-run the original question when there is one; edited SQL is re-validated as SQL.
    if entry["origin"] == "edited_sql":
        if not has_capability(user["role"], "query.edit_sql"):
            raise HTTPException(403, "Your role cannot run edited SQL.")
        result = run_sql_text(entry["sql"] or "", h, policy).to_dict()
    else:
        prefs = history.get_settings_for(user["id"])
        try:
            result = run_question(entry["question"], h, policy, engine_pref=prefs["nl_engine"],
                                  skip_ambiguity=True).to_dict()
        except QuestionError as e:
            raise HTTPException(400, str(e)) from e
    result["history_id"] = history.save(user["id"], result, origin="rerun" if entry["origin"] != "edited_sql"
                                        else "edited_sql")
    _audit_query(user, request, result, f"rerun:{entry_id}")
    result["can_export"] = policy.can_export and result["status"] == "success"
    return result


@router.post("/query/export")
def export(body: ExportIn, request: Request, user: dict = Depends(require("export.results"))):
    """Re-executes the query server-side under the caller's permissions; client rows are never trusted."""
    h = _hospital()
    policy = data_policy(user)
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
