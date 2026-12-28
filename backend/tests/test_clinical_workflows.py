"""Accounts, reception, nursing, emergency, scheduling, referrals/sharing, portal and the central AI
client — end to end through the HTTP API (section 9 of the feature brief)."""

from __future__ import annotations

import itertools
import sqlite3
import threading
from datetime import date, timedelta

import pytest

from app.db.appdb import get_appdb
from tests.conftest import PASSWORD, direct, login_client

NEW_PW = "N3w!Secure-Pass"
_seq = itertools.count(5001)  # own ID range, so generated IDs (e.g. NUR-5001) never collide with other test files
RADIOLOGY, ONCOLOGY, EMERGENCY, CARDIOLOGY = "DEP011", "DEP004", "DEP001", "DEP002"


def admin(client_for):
    return client_for("ADMIN")


def make_staff(client_for, role: str, dept: str = CARDIOLOGY, **extra):
    """Super Admin creates the account; the employee signs in with the temporary password and must change it."""
    n = next(_seq)
    body = {"role": role, "full_name": f"Test {role.title()} {n}", "email": f"{role.lower()}{n}@wf.example.org",
            "username": f"{role.lower()}.{n}", "phone": "+91 98450 00000", "department_id": dept,
            "professional_id": f"{role[:3]}-{n:04d}", **extra}
    if role == "DOCTOR":
        body.setdefault("specialization", "General")
    if role == "NURSE":
        body.setdefault("shift", "Morning")
    r = admin(client_for).mutate("POST", "/api/admin/accounts", json=body)
    assert r.status_code == 201, r.text
    data = r.json()
    c = login_client(body["email"], data["temporary_password"])
    assert c.user["must_change_password"] == 1
    assert c.get("/api/notifications").status_code == 403  # blocked until the password is changed
    r = c.mutate("POST", "/api/auth/change-password", json={"current_password": data["temporary_password"],
                                                           "new_password": NEW_PW, "confirm_password": NEW_PW})
    assert r.status_code == 200, r.text
    c.user = c.get("/api/auth/me").json()["user"]
    return c


def receptionist(client_for, staff_id: str | None = None):
    c = client_for("RECEPTIONIST")
    sid = staff_id or f"REC-{next(_seq):03d}"
    r = admin(client_for).mutate("POST", "/api/admin/operators", json={"staff_identifier": sid, "full_name": f"Desk {sid}",
                                                                        "pin": "482916"})
    assert r.status_code == 201, r.text
    assert c.mutate("POST", "/api/reception/operator", json={"staff_identifier": sid, "pin": "482916"}).status_code == 200
    return c, sid


def hospital_patient(hosp, offset: int = 0):
    r = direct(hosp, "SELECT patient_id, first_name, last_name, date_of_birth FROM patients ORDER BY patient_id "
                     "LIMIT 1 OFFSET ?", (100 + offset,))[0]
    return dict(zip(("patient_id", "first_name", "last_name", "date_of_birth"), r))


def letters(n: int) -> str:
    out = ""
    while True:
        n, r = divmod(n, 26)
        out = chr(97 + r) + out
        if not n:
            return out


def register_patient(client_for, rec=None):
    rec = rec or receptionist(client_for)[0]
    n = next(_seq)
    r = rec.mutate("POST", "/api/patients", json={"first_name": "Meera", "last_name": f"Iyer-{letters(n)}",
                                                  "date_of_birth": "1980-05-17", "phone": f"+91 90000 {n:05d}",
                                                  "verification_method": "Aadhaar card checked at reception"})
    assert r.status_code == 201, r.text
    return r.json()["patient"]["patient_id"]


def set_hours(doc):
    weekly = [{"weekday": d, "start_time": "08:00", "end_time": "20:00", "slot_minutes": 30, "break_start": "13:00",
               "break_end": "14:00"} for d in range(7)]
    r = doc.mutate("PUT", f"/api/doctors/{doc.user['id']}/availability", json={"weekly": weekly})
    assert r.status_code == 200, r.text


def tomorrow(hhmm: str) -> str:
    return f"{(date.today() + timedelta(days=1)).isoformat()} {hhmm}"


def notifications(c, kind: str | None = None):
    items = c.get("/api/notifications").json()["notifications"]
    return [n for n in items if kind is None or n["kind"] == kind]


# ============================================================================ 1-5 accounts & reception
def test_1_super_admin_creates_individual_accounts(client_for):
    doc = make_staff(client_for, "DOCTOR", CARDIOLOGY, specialization="Interventional Cardiology",
                     qualifications="MBBS, MD")
    doc2 = make_staff(client_for, "DOCTOR", CARDIOLOGY, specialization="Interventional Cardiology")
    nurse = make_staff(client_for, "NURSE", CARDIOLOGY, shift="Night")
    assert doc.user["id"] != doc2.user["id"]  # several doctors, same department and specialization
    a = admin(client_for)
    for sub in ("CLINICAL", "FINANCIAL", "OPERATIONAL", "RESEARCH"):
        r = a.mutate("POST", "/api/admin/accounts", json={"role": "ANALYST", "analyst_subrole": sub,
                                                          "full_name": f"Analyst {sub.title()}",
                                                          "email": f"analyst.{sub.lower()}@wf.example.org"})
        assert r.status_code == 201 and r.json()["account"]["analyst_subrole"] == sub
    detail = a.get(f"/api/admin/accounts/{nurse.user['id']}").json()
    assert detail["profile"]["shift"] == "Night" and detail["profile"]["department_id"] == CARDIOLOGY
    # Nobody can create another administrator, and non-admins cannot create accounts at all.
    assert a.mutate("POST", "/api/admin/accounts", json={"role": "ADMIN", "full_name": "Second Admin",
                                                         "email": "admin2@wf.example.org"}).status_code == 403
    assert doc.mutate("POST", "/api/admin/accounts", json={"role": "NURSE", "full_name": "X Y",
                                                           "email": "x@wf.example.org"}).status_code == 403
    # Duplicate professional IDs are refused.
    r = a.mutate("POST", "/api/admin/accounts", json={"role": "NURSE", "full_name": "Dup Nurse", "email": "dup@wf.example.org",
                                                      "department_id": CARDIOLOGY, "shift": "Day",
                                                      "professional_id": detail["profile"]["professional_id"]})
    assert r.status_code == 409


def test_analyst_subroles_change_permissions(client_for):
    a = admin(client_for)
    r = a.mutate("POST", "/api/admin/accounts", json={"role": "ANALYST", "analyst_subrole": "FINANCIAL",
                                                      "full_name": "Fin Analyst", "email": "fin.switch@wf.example.org"})
    acct, temp = r.json()["account"], r.json()["temporary_password"]
    c = login_client(acct["email"], temp)
    c.mutate("POST", "/api/auth/change-password", json={"current_password": temp, "new_password": NEW_PW,
                                                        "confirm_password": NEW_PW})
    q = c.mutate("POST", "/api/query/ask", json={"question": "how many admissions are there"}).json()
    assert q["status"] == "cannot_answer" and q["error_code"] == "restricted"  # financial: no clinical tables
    assert c.mutate("POST", "/api/query/ask", json={"question": "total net amount of invoices"}).json()["status"] == "success"
    # Subrole change: authorised, reasoned, audited; sessions are revoked so the new policy applies.
    assert a.mutate("POST", f"/api/admin/accounts/{acct['id']}/subrole", json={"analyst_subrole": "RESEARCH"}).status_code == 400
    r = a.mutate("POST", f"/api/admin/accounts/{acct['id']}/subrole",
                 json={"analyst_subrole": "RESEARCH", "reason": "Moved to the research unit"})
    assert r.status_code == 200 and r.json()["analyst_subrole"] == "RESEARCH"
    assert c.get("/api/auth/me").status_code == 401
    c = login_client(acct["email"], NEW_PW)
    listing = c.mutate("POST", "/api/query/ask", json={"question": "list admissions with length of stay over 10 days"}).json()
    assert listing["status"] != "success" and listing["rows"] == []  # research: aggregated results only
    agg = c.mutate("POST", "/api/query/ask", json={"question": "how many admissions are there"}).json()
    assert agg["status"] == "success" and agg["rows"][0][0] > 0
    ev = a.get("/api/audit", params={"action": "ROLE_CHANGE", "outcome": "success"}).json()["items"]
    assert any(e["details"].get("new_role") == "ANALYST:RESEARCH" for e in ev)


def test_2_patient_self_registration_links_to_verified_identity(client_for, anon, hosp):
    p = hospital_patient(hosp)
    email = f"portal.{p['patient_id'].lower()}@wf.example.org"
    r = anon.post("/api/auth/register-patient", json={
        "first_name": p["first_name"], "last_name": p["last_name"], "date_of_birth": p["date_of_birth"],
        "email": email, "password": PASSWORD, "confirm_password": PASSWORD, "claimed_patient_id": p["patient_id"]})
    assert r.status_code == 201 and r.json()["user"]["is_active"] is False
    assert anon.post("/api/auth/login", json={"email": email, "password": PASSWORD}).status_code == 403
    a = admin(client_for)
    req = next(x for x in a.get("/api/admin/patient-requests").json()["requests"] if x["email"] == email)
    assert any(c["patient_id"] == p["patient_id"] for c in req["candidates"])
    # A mismatching identity is refused; verification is mandatory.
    other = hospital_patient(hosp, 1)
    assert a.mutate("POST", f"/api/admin/patient-requests/{req['id']}",
                    json={"approve": True, "patient_id": other["patient_id"], "verification": "ID card"}).status_code == 409
    assert a.mutate("POST", f"/api/admin/patient-requests/{req['id']}",
                    json={"approve": True, "patient_id": p["patient_id"]}).status_code == 400
    r = a.mutate("POST", f"/api/admin/patient-requests/{req['id']}",
                 json={"approve": True, "patient_id": p["patient_id"], "verification": "Aadhaar checked in person"})
    assert r.status_code == 200 and r.json()["patient_id"] == p["patient_id"]
    pc = login_client(email)
    assert pc.user["patient_id"] == p["patient_id"] and pc.get("/api/auth/me").json()["home"] == "portal.home"
    portal = pc.get("/api/portal").json()
    assert portal["patient"]["patient_id"] == p["patient_id"]
    # One portal account per patient identity: no duplicate.
    r = a.mutate("POST", "/api/admin/accounts", json={"role": "PATIENT", "full_name": "Dup Portal",
                                                      "email": "dup.portal@wf.example.org", "patient_id": p["patient_id"]})
    assert r.status_code == 409


def test_patient_registration_prevents_duplicates(client_for, hosp):
    rec, _ = receptionist(client_for)
    p = hospital_patient(hosp, 2)
    r = rec.mutate("POST", "/api/patients", json={"first_name": p["first_name"], "last_name": p["last_name"],
                                                  "date_of_birth": p["date_of_birth"]})
    assert r.status_code == 409 and p["patient_id"] in r.json()["detail"]
    pid = register_patient(client_for, rec)
    found = rec.get("/api/clinic/patients/search", params={"q": pid}).json()["patients"]
    assert found[0]["patient_id"] == pid and "allergies" not in found[0]


def test_3_exactly_one_shared_receptionist_account(client_for):
    client_for("RECEPTIONIST")
    r = admin(client_for).mutate("POST", "/api/admin/accounts", json={"role": "RECEPTIONIST", "full_name": "Second Desk",
                                                                      "email": "desk2@wf.example.org"})
    assert r.status_code == 409
    with get_appdb().session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM users WHERE role = 'RECEPTIONIST'").fetchone()[0] == 1
        with pytest.raises(sqlite3.IntegrityError):  # enforced by the database too
            conn.execute("INSERT INTO users (email, full_name, password_hash, role) VALUES "
                         "('x.desk@wf.example.org','X','h','RECEPTIONIST')")


def test_4_operators_identify_on_the_shared_account(client_for):
    rec = client_for("RECEPTIONIST")
    a = admin(client_for)
    for sid in ("DESK-A1", "DESK-B2"):
        a.mutate("POST", "/api/admin/operators", json={"staff_identifier": sid, "full_name": f"Operator {sid}", "pin": "730194"})
    rec.mutate("DELETE", "/api/reception/operator")
    body = {"first_name": "Ravi", "last_name": "Operatortest", "date_of_birth": "1975-02-02", "verification_method": "ID"}
    assert rec.mutate("POST", "/api/patients", json=body).status_code == 428  # must identify first
    assert rec.mutate("POST", "/api/reception/operator", json={"staff_identifier": "DESK-A1", "pin": "000000"}).status_code == 403
    assert rec.mutate("POST", "/api/reception/operator", json={"staff_identifier": "DESK-A1", "pin": "730194"}).status_code == 200
    pid1 = rec.mutate("POST", "/api/patients", json=body).json()["patient"]["patient_id"]
    rec.mutate("POST", "/api/reception/operator", json={"staff_identifier": "DESK-B2", "pin": "730194"})
    pid2 = rec.mutate("POST", "/api/patients", json={**body, "last_name": "Operatortwo"}).json()["patient"]["patient_id"]
    events = a.get("/api/audit", params={"action": "PATIENT_REGISTER"}).json()["items"]
    by_target = {e["target"]: e["details"].get("operator") for e in events}
    assert by_target[f"patient:{pid1}"] == "DESK-A1" and by_target[f"patient:{pid2}"] == "DESK-B2"
    with get_appdb().session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM users WHERE role = 'RECEPTIONIST'").fetchone()[0] == 1


def test_5_receptionist_has_no_clinical_access(client_for, hosp):
    rec, _ = receptionist(client_for)
    pid = hospital_patient(hosp)["patient_id"]
    rec_view = rec.get(f"/api/patients/{pid}").json()
    assert set(rec_view) & {"allergies", "diagnoses", "lab_results", "radiology", "prescriptions", "vitals"} == set()
    assert rec.get(f"/api/patients/{pid}/timeline").status_code == 403
    assert rec.mutate("POST", f"/api/patients/{pid}/vitals", json={"heart_rate": 80}).status_code == 403
    assert rec.mutate("POST", f"/api/patients/{pid}/orders", json={"order_type": "medication"}).status_code == 403
    assert rec.mutate("POST", f"/api/patients/{pid}/documents", json={"doc_type": "progress_note", "body": "x"}).status_code == 403
    assert rec.mutate("POST", "/api/query/ask", json={"question": "how many patients"}).status_code == 403
    assert rec.get("/api/workspace/patients/inpatients").status_code in {403, 404}
    assert rec.get("/api/explorer/tables/patients").status_code == 403


# ============================================================================ 6-7 nursing
def _cared_patient(client_for, doc, nurse):
    pid = register_patient(client_for)
    set_hours(doc)
    rec, _ = receptionist(client_for)
    r = rec.mutate("POST", "/api/appointments", json={"patient_id": pid, "doctor_user_id": doc.user["id"],
                                                      "start_at": tomorrow("09:00"), "appointment_type": "routine"})
    assert r.status_code == 201, r.text
    assert doc.mutate("POST", f"/api/patients/{pid}/assignments", json={"user_id": nurse.user["id"]}).status_code == 200
    return pid


def test_6_nurse_views_assigned_patient_and_records_vitals(client_for):
    doc, nurse = make_staff(client_for, "DOCTOR"), make_staff(client_for, "NURSE")
    other_nurse = make_staff(client_for, "NURSE", RADIOLOGY)
    pid = _cared_patient(client_for, doc, nurse)
    rec = nurse.get(f"/api/patients/{pid}").json()
    assert rec["access_basis"] == "assigned" and "vitals" in rec and "orders" in rec
    r = nurse.mutate("POST", f"/api/patients/{pid}/vitals", json={"systolic": 128, "diastolic": 82, "heart_rate": 76,
                                                                  "resp_rate": 16, "spo2": 98, "temperature": 36.8,
                                                                  "pain_score": 2, "consciousness": "Alert"})
    assert r.status_code == 201 and r.json()["red_flags"] == []
    assert other_nurse.get(f"/api/patients/{pid}").status_code == 403  # not assigned: no access
    assert other_nurse.mutate("POST", f"/api/patients/{pid}/vitals", json={"heart_rate": 70}).status_code == 403
    # Abnormal observations escalate to the doctor automatically.
    r = nurse.mutate("POST", f"/api/patients/{pid}/vitals", json={"spo2": 85, "heart_rate": 140})
    assert r.json()["red_flags"] and notifications(doc, "message_escalation")
    assert "nurse.home" in nurse.get("/api/auth/me").json()["pages"]
    dash = nurse.get("/api/nurse/dashboard").json()
    assert any(p["patient_id"] == pid for p in dash["assigned_patients"])


def test_7_nurse_documents_medication_but_cannot_prescribe(client_for):
    doc, nurse = make_staff(client_for, "DOCTOR"), make_staff(client_for, "NURSE")
    pid = _cared_patient(client_for, doc, nurse)
    assert nurse.mutate("POST", f"/api/patients/{pid}/orders", json={"order_type": "medication", "description": "x",
                                                                     "medication": "X", "dose": "1", "route": "PO"}).status_code == 403
    for forbidden in ("diagnosis", "treatment_plan", "examination", "radiology_report", "discharge_summary"):
        assert nurse.mutate("POST", f"/api/patients/{pid}/documents",
                            json={"doc_type": forbidden, "body": "not allowed"}).status_code == 403, forbidden
    o = doc.mutate("POST", f"/api/patients/{pid}/orders", json={"order_type": "medication", "description": "Analgesia",
                                                                "medication": "Paracetamol", "dose": "500 mg",
                                                                "route": "Oral", "frequency": "8-hourly"}).json()
    oid = o["order_id"]
    assert o["notified_nurses"] >= 1 and notifications(nurse, "order")
    r = nurse.mutate("POST", f"/api/orders/{oid}/administrations", json={"status": "Given", "administered_dose": "1000 mg"})
    assert r.status_code == 400  # dose differs from the prescription: needs a reason
    r = nurse.mutate("POST", f"/api/orders/{oid}/administrations", json={"status": "Given", "patient_response": "Settled"})
    assert r.status_code == 201 and r.json()["dose_variance"] is False
    r = nurse.mutate("POST", f"/api/orders/{oid}/administrations", json={"status": "Refused"})
    assert r.status_code == 400
    r = nurse.mutate("POST", f"/api/orders/{oid}/administrations", json={"status": "Withheld", "reason": "Vomiting"})
    assert r.status_code == 201 and notifications(doc, "medication")
    with get_appdb().session() as conn:  # the prescription itself is immutable at the database level
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE clinical_orders SET dose = '1000 mg' WHERE order_id = ?", (oid,))
    # A nursing note and a nursing procedure are allowed.
    assert nurse.mutate("POST", f"/api/patients/{pid}/documents", json={"doc_type": "progress_note",
                                                                        "body": "Comfortable overnight"}).status_code == 201
    assert nurse.mutate("POST", f"/api/patients/{pid}/documents", json={
        "doc_type": "nursing_procedure", "body": "Dressing changed", "data": {"procedure": "Dressing change"}}).status_code == 201


def test_corrections_preserve_the_original(client_for):
    doc, nurse = make_staff(client_for, "DOCTOR"), make_staff(client_for, "NURSE")
    nurse2 = make_staff(client_for, "NURSE")
    pid = _cared_patient(client_for, doc, nurse)
    doc.mutate("POST", f"/api/patients/{pid}/assignments", json={"user_id": nurse2.user["id"]})
    vid = nurse.mutate("POST", f"/api/patients/{pid}/vitals", json={"heart_rate": 72, "systolic": 120}).json()["id"]
    assert nurse2.mutate("POST", f"/api/vitals/{vid}/correct", json={"heart_rate": 70, "reason": "typo fix"}).status_code == 403
    assert nurse.mutate("POST", f"/api/vitals/{vid}/correct", json={"heart_rate": 27}).status_code == 400  # reason required
    r = nurse.mutate("POST", f"/api/vitals/{vid}/correct", json={"heart_rate": 92, "systolic": 120,
                                                                 "reason": "Entered 72 instead of 92"})
    assert r.status_code == 201
    vitals = {v["id"]: v for v in nurse.get(f"/api/patients/{pid}").json()["vitals"]}
    assert vitals[vid]["heart_rate"] == 72 and vitals[vid]["superseded_by"] == r.json()["id"]
    assert vitals[r.json()["id"]]["corrects_id"] == vid and vitals[r.json()["id"]]["correction_reason"]
    did = doc.mutate("POST", f"/api/patients/{pid}/documents", json={"doc_type": "examination", "body": "Chest clear"}).json()["id"]
    assert nurse.mutate("POST", f"/api/documents/{did}/correct", json={"body": "edited", "reason": "nurse edit"}).status_code == 403
    with get_appdb().session() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE clinical_documents SET body = 'tampered' WHERE id = ?", (did,))


# ============================================================================ 8-9 scheduling
def test_8_9_appointments_and_overlap_prevention(client_for):
    doc = make_staff(client_for, "DOCTOR", ONCOLOGY, specialization="Medical Oncology")
    set_hours(doc)
    rec, _ = receptionist(client_for)
    p1, p2 = register_patient(client_for, rec), register_patient(client_for, rec)
    slots = rec.get(f"/api/doctors/{doc.user['id']}/slots", params={"date": tomorrow('')[:10]}).json()["slots"]
    assert slots and all(not ("13:00" <= s["start_at"][11:] < "14:00") for s in slots)  # break respected
    a = rec.mutate("POST", "/api/appointments", json={"patient_id": p1, "doctor_user_id": doc.user["id"],
                                                      "start_at": tomorrow("10:00"), "appointment_type": "specialist",
                                                      "reason": "First consultation"})
    assert a.status_code == 201
    aid = a.json()["appointment_id"]
    clash = rec.mutate("POST", "/api/appointments", json={"patient_id": p2, "doctor_user_id": doc.user["id"],
                                                          "start_at": tomorrow("10:15")})
    assert clash.status_code == 409 and "already has appointment" in clash.json()["detail"]
    assert rec.mutate("POST", "/api/appointments", json={"patient_id": p2, "doctor_user_id": doc.user["id"],
                                                         "start_at": tomorrow("13:00")}).status_code == 409  # break
    assert rec.mutate("POST", "/api/appointments", json={"patient_id": p2, "doctor_user_id": doc.user["id"],
                                                         "start_at": tomorrow("21:00")}).status_code == 409  # off hours
    # Concurrent bookings of the same slot: exactly one wins.
    results = []

    def book(pid):
        results.append(rec.mutate("POST", "/api/appointments", json={"patient_id": pid, "doctor_user_id": doc.user["id"],
                                                                     "start_at": tomorrow("16:00")}).status_code)
    p3 = register_patient(client_for, rec)
    threads = [threading.Thread(target=book, args=(p,)) for p in (p2, p3)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == [201, 409]
    # Status flow, reschedule, cancellation reason; the doctor's dashboard reflects changes.
    assert rec.mutate("POST", f"/api/appointments/{aid}/status", json={"status": "Completed"}).status_code == 409
    assert rec.mutate("POST", f"/api/appointments/{aid}/status", json={"status": "Confirmed"}).json()["status"] == "Confirmed"
    new = rec.mutate("POST", f"/api/appointments/{aid}/reschedule", json={"start_at": tomorrow("11:00"),
                                                                          "reason": "Patient request"}).json()
    assert new["appointment_id"] != aid and new["start_at"].endswith("11:00")
    assert rec.mutate("POST", f"/api/appointments/{new['appointment_id']}/status",
                      json={"status": "Cancelled"}).status_code == 400
    assert rec.mutate("POST", f"/api/appointments/{new['appointment_id']}/status",
                      json={"status": "Cancelled", "reason": "Unwell"}).json()["status"] == "Cancelled"
    upcoming = doc.get("/api/doctor/dashboard").json()["upcoming"]
    assert all(x["appointment_id"] not in {aid, new["appointment_id"]} for x in upcoming)
    assert notifications(doc, "appointment_rescheduled") and notifications(doc, "appointment_cancelled")
    # Leave blocks booking and flags affected appointments.
    day = tomorrow("")[:10]
    r = doc.mutate("POST", f"/api/doctors/{doc.user['id']}/unavailability",
                   json={"start_at": f"{day} 15:00", "end_at": f"{day} 17:00", "kind": "leave"})
    assert r.status_code == 201 and r.json()["affected_appointments"]


# ============================================================================ 10-12 emergency
def test_10_12_emergency_workflow(client_for):
    e_nurse = make_staff(client_for, "NURSE", EMERGENCY)
    e_doc = make_staff(client_for, "DOCTOR", EMERGENCY, specialization="Emergency Medicine")
    rec, sid = receptionist(client_for)
    r = rec.mutate("POST", "/api/emergency/cases", json={"reason": "Road traffic accident, unconscious",
                                                         "description": "Adult male, ~40, no ID", "approx_age": 40,
                                                         "arrival_mode": "Ambulance"})
    assert r.status_code == 201, r.text
    case = r.json()
    assert case["temporary"] and case["patient_id"].startswith("TMP-")
    # 10 / 11: nurses and doctors of the emergency department are notified immediately.
    assert any(n["ref"] == case["case_id"] for n in notifications(e_nurse, "emergency_new"))
    assert any(n["ref"] == case["case_id"] for n in notifications(e_doc, "emergency_new"))
    # Reception sees the queue but no clinical observations.
    rq = next(c for c in rec.get("/api/emergency/cases").json()["cases"] if c["case_id"] == case["case_id"])
    assert "last_triage" not in rq
    # Triage by the nurse: critical -> doctor alerted; red flags are decision support only.
    t = e_nurse.mutate("POST", f"/api/emergency/cases/{case['case_id']}/triage", json={
        "priority": 1, "systolic": 82, "diastolic": 50, "heart_rate": 134, "resp_rate": 28, "spo2": 88,
        "temperature": 36.1, "consciousness": "Pain", "symptoms": "Head injury"}).json()
    assert t["critical"] and t["red_flags"] and notifications(e_doc, "triage_critical")
    assert rec.mutate("POST", f"/api/emergency/cases/{case['case_id']}/triage", json={"priority": 1}).status_code == 403
    # Doctor takes the case, records a provisional diagnosis and orders treatment.
    assert e_doc.mutate("POST", f"/api/emergency/cases/{case['case_id']}/assign", json={"doctor_id": "me"}).status_code == 200
    pid = case["patient_id"]
    assert e_doc.mutate("POST", f"/api/patients/{pid}/documents", json={
        "doc_type": "provisional_diagnosis", "body": "Traumatic brain injury, haemorrhagic shock", "case_id": case["case_id"]}).status_code == 201
    oid = e_doc.mutate("POST", f"/api/patients/{pid}/orders", json={
        "order_type": "medication", "description": "Fluid resuscitation", "medication": "Normal saline",
        "dose": "1000 mL", "route": "IV", "priority": "stat", "case_id": case["case_id"]}).json()["order_id"]
    # 12: the nurse receives, acknowledges, administers and completes.
    assert any(n["ref"] == oid for n in notifications(e_nurse, "order"))
    assert e_nurse.mutate("POST", f"/api/orders/{oid}/acknowledge").status_code == 200
    assert e_nurse.mutate("POST", f"/api/orders/{oid}/administrations", json={"status": "Given"}).status_code == 201
    assert e_nurse.mutate("POST", f"/api/orders/{oid}/complete", json={"note": "Bolus given"}).status_code == 200
    assert e_nurse.mutate("POST", f"/api/patients/{pid}/escalate", json={"body": "GCS dropping"}).json()["notified_doctors"] >= 1
    # Closure is a doctor decision.
    assert e_nurse.mutate("POST", f"/api/emergency/cases/{case['case_id']}/status",
                          json={"status": "Closed", "disposition": "Admitted", "closure_notes": "To ICU"}).status_code == 403
    # Temporary record linked to the verified permanent identity; documentation follows it.
    perm = register_patient(client_for, rec)
    r = rec.mutate("POST", f"/api/patients/{pid}/link", json={"patient_id": perm, "verification_method": "Relative identified"})
    assert r.status_code == 200
    detail = e_doc.get(f"/api/emergency/cases/{case['case_id']}").json()
    assert detail["case"]["patient_id"] == perm and detail["case"]["temp_patient_id"] == pid
    assert any(d["doc_type"] == "provisional_diagnosis" for d in detail["documents"])
    r = e_doc.mutate("POST", f"/api/emergency/cases/{case['case_id']}/status",
                     json={"status": "Closed", "disposition": "Admitted", "closure_notes": "Admitted to ICU, stable"})
    assert r.status_code == 200
    # Closing must not lock the treating team out of the record they just wrote; "Admitted" keeps them
    # on the inpatient's care team. A colleague who was not involved still has no access.
    for c in (e_doc, e_nurse):
        view = c.get(f"/api/patients/{perm}")
        assert view.status_code == 200 and view.json()["access_basis"] == "assigned", view.text
    assert any(p["patient_id"] == perm for p in e_doc.get("/api/clinical/my-patients").json()["patients"])
    closed = e_doc.get("/api/emergency/cases", params={"status": "Closed"}).json()["cases"]
    assert any(c["case_id"] == case["case_id"] for c in closed)  # the queue's "Closed" filter shows closed cases
    assert all(c["case_id"] != case["case_id"] for c in e_doc.get("/api/emergency/cases").json()["cases"])
    other_doc = make_staff(client_for, "DOCTOR", EMERGENCY, specialization="Emergency Medicine")
    assert other_doc.get(f"/api/patients/{perm}").status_code == 403
    events = admin(client_for).get("/api/audit", params={"action": "EMERGENCY_REGISTER"}).json()["items"]
    assert any(e["details"].get("operator") == sid for e in events)


# ============================================================================ 13-16 referrals & sharing
def test_13_16_radiology_to_oncology_referral(client_for):
    radiologist = make_staff(client_for, "DOCTOR", RADIOLOGY, specialization="Radiology")
    oncologist = make_staff(client_for, "DOCTOR", ONCOLOGY, specialization="Medical Oncology")
    outsider = make_staff(client_for, "DOCTOR", CARDIOLOGY)
    set_hours(radiologist)
    rec, _ = receptionist(client_for)
    pid = register_patient(client_for, rec)
    rec.mutate("POST", "/api/appointments", json={"patient_id": pid, "doctor_user_id": radiologist.user["id"],
                                                  "start_at": tomorrow("08:30")})
    pre = oncologist.get(f"/api/patients/{pid}")
    assert pre.status_code == 403, pre.json().get("access_basis")  # no relationship yet
    rep = radiologist.mutate("POST", f"/api/patients/{pid}/documents", json={
        "doc_type": "radiology_report", "title": "CT chest", "body": "3 cm spiculated mass, right upper lobe.",
        "release_to_patient": True}).json()
    note = radiologist.mutate("POST", f"/api/patients/{pid}/documents", json={
        "doc_type": "doctor_note", "body": "Internal: discuss at MDT"}).json()
    r = radiologist.mutate("POST", "/api/referrals", json={
        "patient_id": pid, "to_department_id": ONCOLOGY, "to_user_id": oncologist.user["id"],
        "reason": "Suspicious lung mass on CT", "urgency": "urgent", "categories": ["radiology", "notes", "history"],
        "handover_summary": "Smoker, 30 pack-years", "consent": {"method": "verbal", "given_by": "Patient"}})
    assert r.status_code == 201, r.text
    ref = r.json()
    assert notifications(oncologist, "referral_new")
    # Consent is mandatory.
    assert radiologist.mutate("POST", "/api/referrals", json={
        "patient_id": pid, "to_department_id": ONCOLOGY, "reason": "x reason", "categories": ["radiology"]}).status_code == 400
    # 14: oncologist sees the shared categories only.
    view = oncologist.get(f"/api/patients/{pid}").json()
    assert "referral" in view["access_basis"] and any(d["id"] == rep["id"] for d in view["documents"])
    assert "medications" not in view["categories"] and "prescriptions" not in view
    # Identity is shown, contact details are not: "Demographics & contacts" was not shared.
    assert view["patient"]["full_name"] and view["patient"]["phone"] is None
    assert view["patient"]["contacts_shared"] is False and "_identity_only" not in view["categories"]
    assert radiologist.get(f"/api/patients/{pid}").json()["patient"]["phone"]  # the treating doctor still sees it
    assert outsider.get(f"/api/patients/{pid}").status_code == 403
    assert oncologist.mutate("POST", f"/api/referrals/{ref['referral_id']}/accept", json={"note": "Will see Thursday"}).status_code == 200
    cons = oncologist.mutate("POST", f"/api/patients/{pid}/documents", json={
        "doc_type": "consultation", "body": "Biopsy planned; staging PET-CT.", "referral_id": ref["referral_id"]})
    assert cons.status_code == 201
    # 15: both consultations on the same central timeline.
    tl = radiologist.get(f"/api/patients/{pid}/timeline").json()["events"]
    docs = {(e["table"], e["record_id"]) for e in tl}
    assert ("clinical_documents", str(rep["id"])) in docs and ("clinical_documents", str(cons.json()["id"])) in docs
    assert any(e["kind"] == "referral" and e["record_id"] == ref["referral_id"] for e in tl)
    # Doctor-to-doctor, patient-linked communication; outsiders cannot be messaged about the patient.
    assert oncologist.mutate("POST", f"/api/patients/{pid}/messages", json={
        "to_user_id": radiologist.user["id"], "kind": "response", "body": "Thanks, biopsy booked",
        "referral_id": ref["referral_id"]}).status_code == 201
    assert oncologist.mutate("POST", f"/api/patients/{pid}/messages", json={
        "to_user_id": outsider.user["id"], "kind": "update", "body": "FYI"}).status_code == 403
    # 16: revocation and expiry block access; records are never deleted.
    grant = next(g for g in oncologist.get(f"/api/referrals/{ref['referral_id']}").json()["grants"] if g["state"] == "active")
    assert outsider.mutate("POST", f"/api/access-grants/{grant['id']}/revoke", json={"reason": "x"}).status_code == 403
    assert radiologist.mutate("POST", f"/api/access-grants/{grant['id']}/revoke", json={"reason": "MDT done"}).status_code == 200
    assert oncologist.get(f"/api/patients/{pid}").status_code == 403
    assert radiologist.get(f"/api/patients/{pid}").json()["documents"]  # still there
    # Expiry.
    r2 = radiologist.mutate("POST", "/api/referrals", json={
        "patient_id": pid, "to_department_id": ONCOLOGY, "to_user_id": oncologist.user["id"], "reason": "Second opinion",
        "categories": ["radiology"], "consent": {"method": "written", "given_by": "Patient"}}).json()
    assert oncologist.get(f"/api/patients/{pid}").status_code == 200
    with get_appdb().session() as conn:
        conn.execute("UPDATE access_grants SET expires_at = '2000-01-01T00:00:00.000000Z' WHERE source_id = ?",
                     (r2["referral_id"],))
    assert oncologist.get(f"/api/patients/{pid}").status_code == 403
    # Consent withdrawal revokes linked access.
    r3 = radiologist.mutate("POST", "/api/referrals", json={
        "patient_id": pid, "to_department_id": ONCOLOGY, "to_user_id": oncologist.user["id"], "reason": "Follow-up imaging",
        "categories": ["radiology"], "consent": {"method": "verbal", "given_by": "Patient"}}).json()
    assert oncologist.get(f"/api/patients/{pid}").status_code == 200
    assert radiologist.mutate("POST", f"/api/consents/{r3['consent']['id']}/withdraw").json()["access_revoked"] == 1
    assert oncologist.get(f"/api/patients/{pid}").status_code == 403
    audit_actions = {e["action"] for e in admin(client_for).get("/api/audit", params={"q": pid}).json()["items"]}
    assert {"RECORD_SHARE", "ACCESS_REVOKE", "CONSENT_WITHDRAW", "CLINICAL_RECORD_VIEW"} <= audit_actions
    return pid, rep["id"], note["id"]


def test_break_glass_is_justified_time_limited_and_audited(client_for):
    doc = make_staff(client_for, "DOCTOR", CARDIOLOGY)
    pid = register_patient(client_for)
    assert doc.get(f"/api/patients/{pid}").status_code == 403
    assert doc.mutate("POST", f"/api/patients/{pid}/break-glass", json={"justification": "urgent"}).status_code == 400
    r = doc.mutate("POST", f"/api/patients/{pid}/break-glass",
                   json={"justification": "Unresponsive in corridor, need allergy and medication history"})
    assert r.status_code == 200
    assert doc.get(f"/api/patients/{pid}").json()["access_basis"].startswith("break-glass")
    a = admin(client_for)
    assert any(n["kind"] == "break_glass" for n in notifications(a))
    assert a.get("/api/audit", params={"action": "BREAK_GLASS"}).json()["total"] >= 1
    with get_appdb().session() as conn:
        conn.execute("UPDATE access_grants SET expires_at = '2000-01-01T00:00:00.000000Z' WHERE patient_id = ? AND "
                     "source = 'break_glass'", (pid,))
    assert doc.get(f"/api/patients/{pid}").status_code == 403  # no permanent access
    nurse = make_staff(client_for, "NURSE")
    assert nurse.mutate("POST", f"/api/patients/{pid}/break-glass",
                        json={"justification": "x" * 30}).status_code == 403


# ============================================================================ 17-18 portal & isolation
def test_17_18_portal_shows_only_released_information(client_for, hosp):
    radiologist = make_staff(client_for, "DOCTOR", RADIOLOGY, specialization="Radiology")
    set_hours(radiologist)
    rec, _ = receptionist(client_for)
    pid = register_patient(client_for, rec)
    rec.mutate("POST", "/api/appointments", json={"patient_id": pid, "doctor_user_id": radiologist.user["id"],
                                                  "start_at": tomorrow("12:00")})
    released = radiologist.mutate("POST", f"/api/patients/{pid}/documents", json={
        "doc_type": "radiology_report", "body": "No acute findings.", "release_to_patient": True}).json()
    internal = radiologist.mutate("POST", f"/api/patients/{pid}/documents", json={
        "doc_type": "doctor_note", "body": "INTERNAL-ONLY-NOTE"}).json()
    a = admin(client_for)
    r = a.mutate("POST", "/api/admin/accounts", json={"role": "PATIENT", "patient_id": pid, "full_name": "Meera Iyer",
                                                      "email": f"meera.{pid.lower()}@wf.example.org"})
    assert r.status_code == 201
    pc = login_client(r.json()["account"]["email"], r.json()["temporary_password"])
    pc.mutate("POST", "/api/auth/change-password", json={"current_password": r.json()["temporary_password"],
                                                         "new_password": NEW_PW, "confirm_password": NEW_PW})
    portal = pc.get("/api/portal").json()
    ids = {d["id"] for d in portal["released_documents"]}
    assert released["id"] in ids and internal["id"] not in ids
    assert "INTERNAL-ONLY-NOTE" not in str(portal)
    assert portal["appointments"] and portal["appointments"][0]["doctor_name"]
    # 18: a patient cannot reach anyone else's record or any staff function.
    other = hospital_patient(hosp, 3)["patient_id"]
    assert pc.get(f"/api/patients/{other}").status_code == 403
    assert pc.get(f"/api/patients/{pid}").status_code == 403  # staff record API: not for patients either
    for path in ("/api/admin/accounts", "/api/emergency/cases", "/api/query/examples", "/api/explorer/tables",
                 "/api/doctor/dashboard", "/api/nurse/dashboard"):
        assert pc.get(path).status_code == 403, path
    assert pc.mutate("PATCH", f"/api/admin/users/{pc.user['id']}", json={"role": "ADMIN"}).status_code == 403
    assert pc.mutate("POST", "/api/admin/accounts", json={"role": "DOCTOR", "full_name": "Me Doctor",
                                                          "email": "me.doc@wf.example.org"}).status_code == 403


def test_suspension_and_session_revocation(client_for):
    nurse = make_staff(client_for, "NURSE")
    a = admin(client_for)
    assert a.mutate("POST", f"/api/admin/accounts/{nurse.user['id']}/suspend", json={"suspended": True}).status_code == 400
    assert a.mutate("POST", f"/api/admin/accounts/{nurse.user['id']}/suspend",
                    json={"suspended": True, "reason": "Investigation"}).status_code == 200
    assert nurse.get("/api/auth/me").status_code == 401
    assert login_client.__name__  # noqa: B018
    r = nurse.post("/api/auth/login", json={"email": nurse.user["email"], "password": NEW_PW})
    assert r.status_code == 403 and "suspended" in r.json()["detail"]
    a.mutate("POST", f"/api/admin/accounts/{nurse.user['id']}/suspend", json={"suspended": False})
    c = login_client(nurse.user["email"], NEW_PW)
    assert a.mutate("POST", f"/api/admin/accounts/{nurse.user['id']}/revoke-sessions").json()["revoked"] >= 1
    assert c.get("/api/auth/me").status_code == 401
    # Deactivation keeps authored history.
    assert a.mutate("PATCH", f"/api/admin/users/{nurse.user['id']}", json={"is_active": False}).status_code == 200
    assert a.get(f"/api/admin/accounts/{nurse.user['id']}").json()["deactivated_at"]
    assert a.mutate("POST", f"/api/admin/accounts/{a.user['id']}/suspend",
                    json={"suspended": True, "reason": "x"}).status_code == 403


# ============================================================================ 19 + central AI service
def test_19_nl2sql_still_works_for_staff(client_for):
    r = client_for("DOCTOR").mutate("POST", "/api/query/ask", json={"question": "How many patients are there?"}).json()
    assert r["status"] == "success" and r["rows"][0][0] == 1200


def test_central_ollama_client_handles_busy_downtime_and_loading(monkeypatch):
    import httpx

    from app.config import get_settings
    from app.nl2sql import llm
    s = get_settings()
    monkeypatch.setattr(s, "ollama_url", "http://10.20.0.5:11434")
    monkeypatch.setattr(llm, "status", lambda force=False: {"available": True, "provider": "x", "model": "m", "detail": ""})
    assert llm.endpoint_problem("http://10.20.0.5:11434") is None
    assert "public address" in (llm.endpoint_problem("http://8.8.8.8:11434") or "")
    assert llm.endpoint_problem("ftp://x") is not None
    calls = []

    class R:
        def __init__(self, code, body):
            self.status_code, self._b, self.text = code, body, str(body)

        def json(self):
            return self._b

    seq = iter([R(503, {"error": "model is loading"}), R(200, {"response": "SELECT 1"})])
    monkeypatch.setattr(llm.time, "sleep", lambda _s: None)
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: calls.append(k) or next(seq))
    assert llm.generate("p") == "SELECT 1" and len(calls) == 2  # retried while loading
    assert calls[0]["json"]["keep_alive"] == s.ollama_keep_alive

    def boom(*a, **k):
        raise httpx.ConnectError("down")
    monkeypatch.setattr(llm.httpx, "post", boom)
    with pytest.raises(llm.ModelUnavailable):
        llm.generate("p")
    # Busy: all slots taken -> refused quickly (the pipeline then answers with the rule engine).
    monkeypatch.setattr(s, "ollama_max_concurrency", 1)
    monkeypatch.setattr(s, "ollama_queue_timeout_seconds", 0.05)
    sem = llm._semaphore()
    sem.acquire()
    try:
        with pytest.raises(llm.ModelUnavailable, match="busy"):
            llm.generate("p")
    finally:
        sem.release()


def test_concurrent_model_requests_never_mix_results(monkeypatch, hosp):
    import json as _json

    from app.config import get_settings
    from app.nl2sql import llm
    from app.nl2sql.pipeline import run_question
    from app.security.permissions import DataPolicy
    monkeypatch.setattr(get_settings(), "nl_engine", "hybrid")
    monkeypatch.setattr(get_settings(), "ollama_max_concurrency", 2)
    monkeypatch.setattr(llm, "status", lambda force=False: {"available": True, "provider": "x", "model": "m", "detail": ""})

    def fake_post(url, json=None, **k):
        q = json["prompt"].rsplit("Q: ", 1)[1].split("\n")[0]
        table = "beds" if " beds " in f" {q} " else "wards"
        class R:
            status_code, text = 200, ""
            def json(self):
                return {"response": _json.dumps({"sql": f"SELECT COUNT(*) AS n FROM {table}"})}
        return R()
    monkeypatch.setattr(llm.httpx, "post", fake_post)
    out = {}

    def ask(word):
        out[word] = run_question(f"how are the {word} organised, count them please", hosp, DataPolicy("ADMIN"),
                                 engine_pref="llm")
    threads = [threading.Thread(target=ask, args=(w,)) for w in ("beds", "wards") * 3]
    [t.start() for t in threads]
    [t.join() for t in threads]
    beds = direct(hosp, "SELECT COUNT(*) FROM beds")[0][0]
    wards = direct(hosp, "SELECT COUNT(*) FROM wards")[0][0]
    assert out["beds"].status == "success", (out["beds"].error, out["beds"].normalized_question)
    assert out["beds"].mode == "llm" and out["wards"].mode == "llm"
    assert out["beds"].rows[0][0] == beds and out["wards"].rows[0][0] == wards and beds != wards


def test_record_pages_show_only_my_patients(client_for, hosp):
    """Table-style clinical pages: doctors and nurses see rows only for patients in their care,
    including tables linked indirectly (diagnoses via encounters, lab results via lab orders)."""
    from tests.conftest import assign_patient
    doc = make_staff(client_for, "DOCTOR")
    nurse = make_staff(client_for, "NURSE")
    for c in (doc, nurse):
        for table in ("encounters", "diagnoses", "lab_results", "observations", "allergies"):
            r = c.get(f"/api/explorer/tables/{table}/rows").json()
            assert r["total"] == 0 and r["patient_scoped"], (c.user["role"], table)
    pid = direct(hosp, "SELECT e.patient_id FROM encounters e JOIN diagnoses d ON d.encounter_id = e.encounter_id "
                       "JOIN lab_orders o ON o.patient_id = e.patient_id JOIN lab_results r ON r.lab_order_id = o.lab_order_id "
                       "GROUP BY e.patient_id ORDER BY e.patient_id LIMIT 1")[0][0]
    assign_patient(doc, pid)
    enc = doc.get("/api/explorer/tables/encounters/rows?page_size=100").json()
    assert enc["total"] == direct(hosp, "SELECT COUNT(*) FROM encounters WHERE patient_id = ?", (pid,))[0][0] > 0
    assert {r[enc["columns"].index("patient_id")] for r in enc["rows"]} == {pid}
    dx = doc.get("/api/explorer/tables/diagnoses/rows").json()
    assert dx["total"] == direct(hosp, "SELECT COUNT(*) FROM diagnoses d JOIN encounters e ON e.encounter_id = "
                                       "d.encounter_id WHERE e.patient_id = ?", (pid,))[0][0] > 0
    labs = doc.get("/api/explorer/tables/lab_results/rows").json()
    assert labs["total"] == direct(hosp, "SELECT COUNT(*) FROM lab_results r JOIN lab_orders o ON o.lab_order_id = "
                                         "r.lab_order_id WHERE o.patient_id = ?", (pid,))[0][0] > 0
    page = doc.get("/api/workspace/pages/clinical.encounters").json()
    assert next(t for t in page["tables"] if t["name"] == "encounters")["row_count"] == enc["total"]
    # Reference tables are not patient data and stay complete.
    depts = doc.get("/api/explorer/tables/departments/rows").json()
    assert depts["total"] == 12 and not depts["patient_scoped"]
    # Aggregate analytics are unchanged (not patient-identifying).
    q = doc.mutate("POST", "/api/query/ask", json={"question": "How many patients are there?"}).json()
    assert q["rows"][0][0] == 1200
    assert nurse.get("/api/explorer/tables/encounters/rows").json()["total"] == 0  # not the nurse's patient


def test_query_studio_listings_limited_to_my_patients(client_for, hosp):
    """Query Studio: counts and breakdowns stay hospital-wide; anything returning individual records
    (listings, per-patient groupings, edited SQL, exports) is limited to the clinician's own patients."""
    from tests.conftest import assign_patient
    doc = make_staff(client_for, "DOCTOR")
    total = direct(hosp, "SELECT COUNT(*) FROM encounters")[0][0]
    agg = doc.mutate("POST", "/api/query/ask", json={"question": "how many encounters are there"}).json()
    assert agg["rows"][0][0] == total and not any("patients in your care" in w for w in agg["warnings"])
    by_dept = doc.mutate("POST", "/api/query/ask", json={"question": "encounters by department"}).json()
    assert sum(r[1] for r in by_dept["rows"]) == total
    listing = doc.mutate("POST", "/api/query/ask", json={"question": "list encounters"}).json()
    assert listing["status"] == "success" and listing["rows"] == []
    assert any("patients in your care" in w for w in listing["warnings"])
    pid = direct(hosp, "SELECT patient_id FROM encounters GROUP BY patient_id ORDER BY COUNT(*) DESC LIMIT 1")[0][0]
    assign_patient(doc, pid)
    listing = doc.mutate("POST", "/api/query/ask", json={"question": "list encounters"}).json()
    idx = listing["columns"].index("patient_id")
    assert listing["rows"] and {r[idx] for r in listing["rows"]} == {pid}
    # Grouping by a person reveals individuals: limited as well.
    per_patient = doc.mutate("POST", "/api/query/sql", json={
        "sql": "SELECT patient_id, COUNT(*) AS n FROM encounters GROUP BY patient_id"}).json()
    assert per_patient["status"] == "success" and [r[0] for r in per_patient["rows"]] == [pid]
    # Indirect tables and subqueries cannot widen it.
    sneaky = doc.mutate("POST", "/api/query/sql", json={
        "sql": "SELECT d.diagnosis_id, e.patient_id FROM diagnoses d JOIN encounters e ON e.encounter_id = d.encounter_id"}).json()
    assert {r[1] for r in sneaky["rows"]} <= {pid}
    sub = doc.mutate("POST", "/api/query/sql", json={
        "sql": "SELECT * FROM patients WHERE patient_id IN (SELECT patient_id FROM encounters)"}).json()
    assert [r[0] for r in sub["rows"]] == [pid]
    # Export re-runs under the same scope.
    hid = listing["history_id"]
    csv = doc.mutate("POST", "/api/query/export", json={"history_id": hid}).text
    assert pid in csv and csv.count("\n") - 1 == direct(hosp, "SELECT COUNT(*) FROM encounters WHERE patient_id = ?", (pid,))[0][0]
    # Analysts and the Super Admin are unaffected (their own policies apply).
    admin_list = client_for("ADMIN").mutate("POST", "/api/query/ask", json={"question": "list encounters"}).json()
    assert len({r[admin_list["columns"].index("patient_id")] for r in admin_list["rows"]}) > 1
