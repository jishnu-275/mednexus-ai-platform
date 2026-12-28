"""Role workspaces: page definitions, current-inpatient census and the patient chart.

Every endpoint re-checks the caller's role server-side. Page content is executed under the
caller's DataPolicy, so a page never exposes a table, column or row the role may not read.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.db.hospital import get_hospital
from app.lib.ordering import sort_values
from app.security.deps import client_ip, current_user, data_policy, deny, require
from app.security.permissions import ROLE_LABELS, DataPolicy, can_open_page
from app.services import audit
from app.services.analytics import ANALYSES, METRICS, analysis_available, run_metric
from app.services.workspaces import PAGE_DEFS, analyses_for_role, nav_for_role
from app.sql.executor import QueryExecutionError, run_sql
from app.sql.validator import SQLValidationError

router = APIRouter(prefix="/api", tags=["workspace"])
PATIENT_ID_RE = re.compile(r"^[A-Z]{3}\d{5}$")


def _hospital():
    h = get_hospital()
    if not h.available:
        raise HTTPException(503, "The hospital database is unavailable.")
    return h


def table_summary(h, policy, name: str) -> dict:
    t = h.require().get(name)
    if not t or not policy.can_read_table(name):
        return {"name": name, "accessible": False}
    rows = t.row_count
    if policy.row_filter(name):  # counts must reflect row-level restrictions
        rows = run_sql(h, f'SELECT COUNT(*) FROM "{name}"', policy, max_rows=1).rows[0][0]
    return {"name": name, "accessible": True, "row_count": rows,
            "restricted_columns": sorted(policy.denied_columns(name)),
            "row_filtered": bool(policy.row_filter(name)),
            "patient_scoped": name in getattr(policy, "extra_row_filters", {})}


@router.get("/workspace/nav")
def nav(user: dict = Depends(current_user)):
    return {"role": user["role"], "role_label": ROLE_LABELS[user["role"]], "nav": nav_for_role(user["role"])}


@router.get("/workspace/pages/{page_id}")
def page(page_id: str, request: Request, user: dict = Depends(require("workspace.pages"))):
    p = PAGE_DEFS.get(page_id)
    if not p or not can_open_page(user["role"], page_id):
        deny(request, user, f"page:{page_id}", "This page is not part of your workspace.")
    h = _hospital()
    policy = data_policy(user)
    from app.clinic.access import care_scoped
    records_policy = care_scoped(DataPolicy(user["role"], user.get("analyst_subrole")), user, h.require())
    return {
        "id": p.id, "title": p.title, "description": p.description, "kind": p.kind,
        # Record counts follow the same "my patients" scope as the records themselves.
        "tables": [table_summary(h, records_policy, t) for t in p.tables],
        "metrics": [run_metric(h, policy, METRICS[m]) for m in p.metrics],
        "analyses": [{"id": a, "title": ANALYSES[a].title, "category": ANALYSES[a].category,
                      "available": analysis_available(policy, ANALYSES[a], h)} for a in p.analyses],
        "can_export": policy.can_export,
    }


# ----------------------------------------------------------------------- patients
def _section(h, policy, title: str, sql: str, params: tuple) -> dict:
    try:
        r = run_sql(h, sql, policy, params=params, max_rows=50)
        return {"title": title, "status": "ok" if r.rows else "empty", "columns": r.columns, "rows": r.rows}
    except SQLValidationError as e:
        return {"title": title, "status": "restricted" if e.code == "restricted" else "unavailable",
                "message": str(e) if e.code != "restricted" else "Not available to your role.", "columns": [],
                "rows": []}
    except QueryExecutionError:
        return {"title": title, "status": "unavailable", "message": "Could not be loaded.", "columns": [],
                "rows": []}


SCOPE_NOTE = ("Only patients in your care are listed: active assignments, your appointments, emergency cases "
              "assigned to you or open in your department, and authorised referrals. Doctors can request audited "
              "emergency access from the patient record.")


def _scope_clause(ids: set[str], column: str) -> tuple[str, tuple]:
    if not ids:
        return "0", ()
    return f"{column} IN ({','.join('?' * len(ids))})", tuple(sorted(ids))


@router.get("/patients/search")
def patient_search(q: str = Query("", max_length=60), user: dict = Depends(require("patients.chart"))):
    from app.clinic.access import accessible_patient_ids
    h = _hospital()
    policy = data_policy(user)
    scope_sql, scope_params = _scope_clause(accessible_patient_ids(user), "patient_id")
    cols = [c for c in ("patient_id", "first_name", "last_name", "date_of_birth", "sex_at_birth", "blood_group",
                        "city") if policy.can_read_column("patients", c)]
    term = q.strip()
    where, params = "", ()
    if term:
        searchable = [c for c in ("patient_id", "first_name", "last_name") if c in cols]
        where = " WHERE " + " OR ".join(f'"{c}" LIKE ?' for c in searchable)
        if {"first_name", "last_name"} <= set(cols):
            where += " OR (first_name || ' ' || last_name) LIKE ?"
            searchable.append("full")
        params = tuple(f"%{term}%" for _ in searchable)
    where = f" WHERE ({where[7:]}) AND {scope_sql}" if where else f" WHERE {scope_sql}"
    sql = f'SELECT {", ".join(chr(34) + c + chr(34) for c in cols)} FROM patients{where} ORDER BY patient_id LIMIT 25'
    r = run_sql(h, sql, policy, params=params + scope_params, max_rows=25)
    return {"columns": r.columns, "rows": r.rows, "scope": SCOPE_NOTE}


@router.get("/patients/inpatients")
def inpatients(request: Request, user: dict = Depends(require("patients.chart"))):
    if not (can_open_page(user["role"], "care.inpatients") or can_open_page(user["role"], "clinical.patients")):
        deny(request, user, "patients:inpatients")
    from app.clinic.access import accessible_patient_ids
    h = _hospital()
    policy = data_policy(user)
    scope_sql, scope_params = _scope_clause(accessible_patient_ids(user), "a.patient_id")
    sql = ("SELECT a.admission_id, a.patient_id, p.first_name, p.last_name, a.admission_type, "
           "a.admission_datetime, a.discharge_datetime AS planned_discharge, w.ward_name, w.ward_type, b.bed_number "
           "FROM admissions a JOIN patients p ON p.patient_id = a.patient_id "
           "LEFT JOIN wards w ON w.ward_id = a.ward_id LEFT JOIN beds b ON b.bed_id = a.bed_id "
           "WHERE a.admission_datetime <= datetime('now') AND a.discharge_datetime > datetime('now') "
           f"AND {scope_sql} ORDER BY a.admission_datetime")
    r = run_sql(h, sql, policy, params=scope_params, max_rows=500)
    return {"columns": r.columns, "rows": r.rows, "as_of": run_sql(h, "SELECT datetime('now')", policy).rows[0][0],
            "scope": SCOPE_NOTE}


@router.get("/patients/{patient_id}/chart")
def patient_chart(patient_id: str, request: Request, user: dict = Depends(require("patients.chart"))):
    pid = patient_id.strip().upper()
    if not PATIENT_ID_RE.match(pid):
        raise HTTPException(400, "Invalid patient ID.")
    from app.clinic.access import CONTACT_FIELDS, IDENTITY_ONLY, NON_CLINICAL, allowed_categories, visible_categories
    cats, basis = allowed_categories(user, pid)
    h = _hospital()
    policy = data_policy(user)
    demo_cols = [c.name for c in h.require().get("patients").columns if policy.can_read_column("patients", c.name)]
    demo = run_sql(h, f'SELECT {", ".join(chr(34) + c + chr(34) for c in demo_cols)} FROM patients '
                      "WHERE patient_id = ?", policy, params=(pid,), max_rows=1)
    if not demo.rows:
        raise HTTPException(404, "Patient not found.")
    if not cats - NON_CLINICAL:
        deny(request, user, f"patient:{pid}", "This patient is not in your care. Charts open for your assigned "
                                              "patients, appointments, emergency cases and authorised referrals; "
                                              "doctors can request audited emergency access from the patient record.")
    p = (pid,)
    sections = [
        _section(h, policy, "Allergies", "SELECT substance, reaction, severity, status FROM allergies "
                 "WHERE patient_id = ? ORDER BY CASE severity WHEN 'Severe' THEN 1 WHEN 'Moderate' THEN 2 ELSE 3 END",
                 p),
        _section(h, policy, "Admissions", "SELECT a.admission_id, a.admission_type, a.admission_datetime, "
                 "a.discharge_datetime, w.ward_name, a.length_of_stay_days, a.discharge_disposition FROM admissions a "
                 "LEFT JOIN wards w ON w.ward_id = a.ward_id WHERE a.patient_id = ? ORDER BY a.admission_datetime DESC",
                 p),
        _section(h, policy, "Encounters", "SELECT e.encounter_id, e.arrival_datetime, e.encounter_type, "
                 "d.department_name, e.chief_complaint, e.triage_level, e.status FROM encounters e "
                 "LEFT JOIN departments d ON d.department_id = e.department_id WHERE e.patient_id = ? "
                 "ORDER BY e.arrival_datetime DESC LIMIT 20", p),
        _section(h, policy, "Diagnoses", "SELECT e.arrival_datetime, c.diagnosis_name, c.category, dg.diagnosis_role, "
                 "dg.status FROM diagnoses dg JOIN encounters e ON e.encounter_id = dg.encounter_id "
                 "LEFT JOIN diagnosis_catalog c ON c.diagnosis_code = dg.diagnosis_code WHERE e.patient_id = ? "
                 "ORDER BY e.arrival_datetime DESC LIMIT 25", p),
        _section(h, policy, "Recent vital signs", "SELECT observed_at, observation_type, value, unit, flag "
                 "FROM observations WHERE patient_id = ? ORDER BY observed_at DESC LIMIT 25", p),
        _section(h, policy, "Laboratory results", f"SELECT r.resulted_at, {LAB_TEST_NAME}, "
                 "r.result_value, r.unit, r.result_text, r.flag FROM lab_results r "
                 "JOIN lab_orders o ON o.lab_order_id = r.lab_order_id "
                 "LEFT JOIN lab_test_catalog c ON c.test_code = r.test_code WHERE o.patient_id = ? "
                 "ORDER BY r.resulted_at DESC LIMIT 25", p),
        _section(h, policy, "Prescriptions", "SELECT pr.prescribed_at, m.medicine_name, i.dose, i.route, i.frequency, "
                 "i.duration_days, pr.status FROM prescriptions pr JOIN prescription_items i "
                 "ON i.prescription_id = pr.prescription_id LEFT JOIN medicine_catalog m ON m.medicine_id = "
                 "i.medicine_id WHERE pr.patient_id = ? ORDER BY pr.prescribed_at DESC LIMIT 25", p),
        _section(h, policy, "Imaging", "SELECT performed_at, modality, body_region, status, report_text "
                 "FROM radiology_studies WHERE patient_id = ? ORDER BY performed_at DESC LIMIT 15", p),
        _section(h, policy, "Clinical notes", "SELECT note_datetime, note_type, note_text FROM clinical_notes "
                 "WHERE patient_id = ? ORDER BY note_datetime DESC LIMIT 15", p),
    ]
    # A referral share covers only the categories it names; other sections are withheld.
    category = {"Allergies": "allergies", "Admissions": "history", "Encounters": "history", "Diagnoses": "history",
                "Recent vital signs": "vitals", "Laboratory results": "labs", "Prescriptions": "medications",
                "Imaging": "radiology", "Clinical notes": "notes"}
    for s in sections:
        if category.get(s["title"]) not in cats:
            s.update(status="restricted", columns=[], rows=[], message="Not shared with you for this patient.")
    # Access to an identified record is itself audit-worthy (patient ID only — no clinical content).
    audit.record("PATIENT_CHART_VIEW", "success", user=user, ip=client_ip(request), target=f"patient:{pid}",
                 details={"basis": basis, "categories": visible_categories(cats)})
    patient = dict(zip(demo.columns, demo.rows[0]))
    if IDENTITY_ONLY in cats:  # contact details were not part of the share
        patient = {k: (None if k in CONTACT_FIELDS else v) for k, v in patient.items()}
    return {"patient": patient, "sections": sections, "access_basis": basis}


# ----------------------------------------------------------------------- lab results by test and flag
# Sodium is the one catalog test without a code, so its results carry no code either.
LAB_TEST_NAME = "COALESCE(c.test_name, 'Sodium') AS test"
FLAG_ORDER = ["Normal", "Low", "High", "Critical"]  # clinical order; anything else (e.g. "Not applicable") follows


@router.get("/labs/flag-summary")
def lab_flag_summary(request: Request, test: str | None = Query(None, max_length=80),
                     flag: str | None = Query(None, max_length=40), user: dict = Depends(require("analytics.view"))):
    """Lab results counted by test and flag. ``test`` and/or ``flag`` narrow the view:
    neither → every test broken down by flag; flag only → each test's count for that flag;
    test only → that test's flag distribution; both → a single count."""
    if "lab_flags" not in analyses_for_role(user["role"]):
        deny(request, user, "labs:flag-summary", "Laboratory results are not part of your workspace.")
    h = _hospital()
    policy = data_policy(user)
    try:
        r = run_sql(h, f"SELECT {LAB_TEST_NAME}, r.flag, COUNT(*) AS results FROM lab_results r "
                       "LEFT JOIN lab_test_catalog c ON c.test_code = r.test_code GROUP BY 1, 2", policy, max_rows=5000)
    except SQLValidationError as e:
        if e.code == "restricted":
            deny(request, user, "labs:flag-summary", "Laboratory results are not available to your role.")
        raise HTTPException(400, str(e)) from e
    counts = {(t, f or "Not recorded"): n for t, f, n in r.rows}
    tests = sort_values("lab_test_catalog", "test_name", {t for t, _ in counts})
    present = {f for _, f in counts}
    flags = [f for f in FLAG_ORDER if f in present] + sort_values("lab_results", "flag", present - set(FLAG_ORDER))
    if test is not None and test not in tests:
        raise HTTPException(400, "Unknown laboratory test.")
    if flag is not None and flag not in flags:
        raise HTTPException(400, "Unknown result flag.")

    if test and flag:
        title, columns = f"{test} results flagged {flag}", ["test", "results"]
        rows = [[test, counts.get((test, flag), 0)]]
    elif test:
        title, columns = f"{test} results by flag", ["flag", "results"]
        rows = [[f, counts.get((test, f), 0)] for f in flags]
    elif flag:
        title, columns = f"{flag} results by test", ["test", "results"]
        rows = sorted(([t, counts.get((t, flag), 0)] for t in tests), key=lambda x: -x[1])
    else:
        title, columns = "Lab results by test and flag", ["test", *flags]
        rows = [[t, *(counts.get((t, f), 0) for f in flags)] for t in tests]
    total = sum(n for (t, f), n in counts.items() if (not test or t == test) and (not flag or f == flag))
    return {"tests": tests, "flags": flags, "test": test, "flag": flag, "title": title, "columns": columns,
            "rows": rows, "total": total}
