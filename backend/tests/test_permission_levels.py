"""The six permission levels, one test each, end to end through the HTTP API.

| Level        | Example                                                            |
|--------------|--------------------------------------------------------------------|
| Role         | Nurses cannot issue prescriptions.                                 |
| Subrole      | Financial analysts access financial information (and nothing else). |
| Table        | Doctors cannot access staff payroll.                               |
| Column       | Analysts cannot see patient names.                                 |
| Row          | Patients can access their own records only.                        |
| Patient      | Doctors see individual records only within their care scope.       |
"""

from __future__ import annotations

import itertools

from app.nl2sql.pipeline import run_sql_text
from app.security.permissions import DataPolicy
from tests.conftest import assign_patient, login_client
from tests.test_clinical_workflows import NEW_PW, admin, hospital_patient, make_staff, register_patient

_n = itertools.count(1)
PRESCRIPTION = {"order_type": "medication", "description": "Analgesia", "medication": "Paracetamol",
                "dose": "500 mg", "route": "Oral", "frequency": "8-hourly"}


def _ask(c, question: str) -> dict:
    return c.mutate("POST", "/api/query/ask", json={"question": question}).json()


def _sql(c, sql: str) -> dict:
    return c.mutate("POST", "/api/query/sql", json={"sql": sql}).json()


def _refused(r: dict) -> bool:
    return r.get("status") != "success" and not r.get("rows")


def _analyst(client_for, sub: str):
    a = admin(client_for)
    r = a.mutate("POST", "/api/admin/accounts", json={"role": "ANALYST", "analyst_subrole": sub,
                                                      "full_name": f"Level {sub.title()} Analyst",
                                                      "email": f"level.{sub.lower()}{next(_n)}@perm.example.org"})
    assert r.status_code == 201, r.text
    acct, temp = r.json()["account"], r.json()["temporary_password"]
    c = login_client(acct["email"], temp)
    c.mutate("POST", "/api/auth/change-password", json={"current_password": temp, "new_password": NEW_PW,
                                                        "confirm_password": NEW_PW})
    return c


# ----------------------------------------------------------------------------- 1. role level
def test_role_level_nurse_cannot_prescribe(client_for):
    doc, nurse = make_staff(client_for, "DOCTOR"), make_staff(client_for, "NURSE")
    pid = register_patient(client_for)
    assign_patient(doc, pid)
    assign_patient(nurse, pid)
    # Same patient, same care relationship: only the role differs.
    assert nurse.mutate("POST", f"/api/patients/{pid}/orders", json=PRESCRIPTION).status_code == 403
    assert doc.mutate("POST", f"/api/patients/{pid}/orders", json=PRESCRIPTION).status_code == 201


# ----------------------------------------------------------------------------- 2. subrole level
def test_subrole_level_financial_analyst_gets_finance_only(client_for):
    fin, clin = _analyst(client_for, "FINANCIAL"), _analyst(client_for, "CLINICAL")
    q_fin, q_clin = "total net amount of invoices", "how many admissions are there"
    assert _ask(fin, q_fin)["status"] == "success"
    r = _ask(fin, q_clin)
    assert _refused(r) and r.get("error_code") == "restricted"
    # Same role (ANALYST), other subrole: the permissions are reversed.
    assert _ask(clin, q_clin)["status"] == "success"
    assert _refused(_ask(clin, q_fin))


# ----------------------------------------------------------------------------- 3. table level
def test_table_level_doctor_cannot_read_payroll(client_for):
    doc = client_for("DOCTOR")
    assert _refused(_ask(doc, "what is the total salary in staff payroll"))
    assert _refused(_sql(doc, "SELECT * FROM staff_payroll"))          # even hand-written SQL is blocked
    assert _refused(_sql(doc, "SELECT COUNT(*) FROM staff_payroll"))
    assert _sql(client_for("ADMIN"), "SELECT COUNT(*) FROM staff_payroll")["status"] == "success"


# ----------------------------------------------------------------------------- 4. column level
def test_column_level_analyst_cannot_see_patient_names(client_for):
    an = _analyst(client_for, "CLINICAL")
    for col in ("first_name", "last_name", "date_of_birth"):
        assert _refused(_sql(an, f"SELECT {col} FROM patients LIMIT 5")), col
    # SELECT * expands only to permitted columns: no identifiers come back.
    r = _sql(an, "SELECT * FROM patients LIMIT 5")
    assert r["status"] == "success" and r["rows"]
    assert not {"first_name", "last_name", "date_of_birth"} & {c.lower() for c in r["columns"]}
    # Non-identifying columns of the same table are fine; a doctor does see names.
    assert _sql(an, "SELECT sex_at_birth, COUNT(*) FROM patients GROUP BY sex_at_birth")["status"] == "success"
    assert _sql(client_for("DOCTOR"), "SELECT first_name FROM patients LIMIT 1")["status"] == "success"


# ----------------------------------------------------------------------------- 5. row level
def test_row_level_patient_sees_only_own_record(client_for, hosp):
    pid = register_patient(client_for)
    a = admin(client_for)
    r = a.mutate("POST", "/api/admin/accounts", json={"role": "PATIENT", "patient_id": pid, "full_name": "Row Level",
                                                      "email": f"row.{pid.lower()}@perm.example.org"})
    assert r.status_code == 201, r.text
    temp = r.json()["temporary_password"]
    pc = login_client(r.json()["account"]["email"], temp)
    pc.mutate("POST", "/api/auth/change-password", json={"current_password": temp, "new_password": NEW_PW,
                                                         "confirm_password": NEW_PW})
    portal = pc.get("/api/portal")
    assert portal.status_code == 200 and portal.json()["patient"]["patient_id"] == pid
    other = hospital_patient(hosp, 7)["patient_id"]
    assert pc.get(f"/api/patients/{other}").status_code == 403
    assert pc.get(f"/api/patients/{other}/timeline").status_code == 403
    assert pc.mutate("POST", "/api/query/ask", json={"question": "list all patients"}).status_code == 403


def test_row_level_nurse_sees_only_nursing_notes(hosp):
    """Row filter inside the query engine: nurses get nursing note types only."""
    r = run_sql_text("SELECT DISTINCT note_type FROM clinical_notes", hosp, DataPolicy("NURSE")).to_dict()
    nurse_types = {row[0] for row in r["rows"]}
    r = run_sql_text("SELECT DISTINCT note_type FROM clinical_notes", hosp, DataPolicy("DOCTOR")).to_dict()
    doctor_types = {row[0] for row in r["rows"]}
    assert nurse_types and nurse_types <= {"Initial assessment", "Progress note", "Discharge summary"}
    assert doctor_types > nurse_types


# ----------------------------------------------------------------------------- 6. patient level
def test_patient_level_doctor_limited_to_care_scope(client_for, hosp):
    doc_a, doc_b = make_staff(client_for, "DOCTOR"), make_staff(client_for, "DOCTOR")
    pid = hospital_patient(hosp, 11)["patient_id"]
    assign_patient(doc_a, pid)
    assert doc_a.get(f"/api/patients/{pid}").status_code == 200
    assert doc_b.get(f"/api/patients/{pid}").status_code == 403          # no care relationship
    # Query Studio: listings are limited to patients in care; aggregates stay hospital-wide.
    listing = _ask(doc_a, "list all patients")
    ids = {str(v) for row in listing.get("rows", []) for v in row if str(v).startswith("PAT")}
    assert ids <= {pid}
    assert _ask(doc_a, "How many patients are there?")["rows"][0][0] == 1200
    # Break-glass: a doctor outside the care scope can get audited emergency access with a reason.
    r = doc_b.mutate("POST", f"/api/patients/{pid}/break-glass",
                     json={"justification": "Patient collapsed in corridor, treating doctor unavailable"})
    assert r.status_code in (200, 201), r.text
    assert doc_b.get(f"/api/patients/{pid}").status_code == 200
