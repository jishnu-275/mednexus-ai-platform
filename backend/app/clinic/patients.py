"""One central patient identity and record.

Identities come from the supplied hospital database (historical patients, read-only) and from the
application's ``patient_registry`` (patients registered at reception, by the portal, or as temporary
emergency records). A patient keeps one permanent ID; every department adds to the same record and
timeline. Duplicate identities are refused (same name + date of birth, or same phone + date of birth).
"""

from __future__ import annotations

import re
from datetime import date

from app.clinic.access import CATEGORIES
from app.clinic.common import (ClinicError, department_name, hq, loads, next_id, now_iso, rows, session, user_brief,
                               write)

NAME_RE = re.compile(r"^[A-Za-z][A-Za-z .'\-]{0,59}$")


def _clean_name(v: str, field: str) -> str:
    v = re.sub(r"\s+", " ", (v or "").strip())
    if not NAME_RE.match(v):
        raise ClinicError("Enter a valid name (letters, spaces, apostrophes and hyphens).", field=field)
    return v


def _clean_dob(v: str | None, required: bool = True) -> str | None:
    if not v:
        if required:
            raise ClinicError("Date of birth is required.", field="date_of_birth")
        return None
    try:
        d = date.fromisoformat(v)
    except ValueError as e:
        raise ClinicError("Date of birth must be YYYY-MM-DD.", field="date_of_birth") from e
    if d > date.today() or d.year < 1900:
        raise ClinicError("Date of birth is not plausible.", field="date_of_birth")
    return d.isoformat()


def resolve(patient_id: str) -> dict | None:
    """Demographics for a patient ID (registry first, then the hospital database)."""
    if not patient_id:
        return None
    with session() as conn:
        r = conn.execute("SELECT * FROM patient_registry WHERE patient_id = ?", (patient_id,)).fetchone()
    if r:
        d = dict(r)
        d["full_name"] = " ".join(x for x in (d.get("first_name"), d.get("last_name")) if x) or \
            (d.get("temp_description") or "Unidentified patient")
        return d
    h = hq("SELECT patient_id, first_name, last_name, date_of_birth, sex_at_birth AS sex, blood_group, city "
           "FROM patients WHERE patient_id = ?", (patient_id,))
    if not h:
        return None
    d = {**h[0], "source": "hospital", "is_temporary": 0, "identity_verified": 1}
    d["full_name"] = f"{d['first_name']} {d['last_name']}"
    return d


def require_patient(patient_id: str) -> dict:
    p = resolve(patient_id)
    if not p:
        raise ClinicError("Patient not found.", status=404)
    if p.get("linked_patient_id"):
        raise ClinicError(f"This temporary record was linked to patient {p['linked_patient_id']}.", status=409)
    return p


def search(q: str | None = None, *, date_of_birth: str | None = None, phone: str | None = None,
           limit: int = 25) -> list[dict]:
    """Search both identity sources. Administrative fields only."""
    q = re.sub(r"\s+", " ", (q or "").strip())
    if len(q) < 2 and not date_of_birth and not phone:
        raise ClinicError("Enter at least 2 characters of a name or an ID, a date of birth or a phone number.")
    like = f"%{q}%"
    out: list[dict] = []
    with session() as conn:
        clauses, params = ["linked_patient_id IS NULL"], []
        if q:
            clauses.append("(patient_id LIKE ? OR (first_name || ' ' || last_name) LIKE ? OR temp_description LIKE ?)")
            params += [like, like, like]
        if date_of_birth:
            clauses.append("date_of_birth = ?"); params.append(date_of_birth)
        if phone:
            clauses.append("phone = ?"); params.append(phone.strip())
        for r in rows(conn, f"SELECT patient_id, first_name, last_name, date_of_birth, sex, phone, city, is_temporary,"
                            f" identity_verified, source FROM patient_registry WHERE {' AND '.join(clauses)} "
                            f"ORDER BY created_at DESC LIMIT ?", (*params, limit)):
            out.append(r)
    if not phone:
        clauses, params = [], []
        if q:
            clauses.append("(patient_id LIKE ? OR (first_name || ' ' || last_name) LIKE ?)"); params += [like, like]
        if date_of_birth:
            clauses.append("date_of_birth = ?"); params.append(date_of_birth)
        for r in hq(f"SELECT patient_id, first_name, last_name, date_of_birth, sex_at_birth AS sex, city FROM patients "
                    f"WHERE {' AND '.join(clauses)} ORDER BY last_name, first_name LIMIT ?", (*params, limit)):
            out.append({**r, "phone": None, "is_temporary": 0, "identity_verified": 1, "source": "hospital"})
    seen, unique = set(), []
    for r in out:
        if r["patient_id"] not in seen:
            seen.add(r["patient_id"])
            r["full_name"] = " ".join(x for x in (r.get("first_name"), r.get("last_name")) if x) or "Unidentified"
            unique.append(r)
    return unique[:limit]


def find_duplicates(first: str, last: str, dob: str, phone: str | None = None) -> list[dict]:
    with session() as conn:
        found = rows(conn, "SELECT patient_id, first_name, last_name, date_of_birth, phone FROM patient_registry "
                           "WHERE linked_patient_id IS NULL AND is_temporary = 0 AND date_of_birth = ? AND "
                           "((lower(first_name) = lower(?) AND lower(last_name) = lower(?)) OR (phone IS NOT NULL AND phone = ?))",
                     (dob, first, last, phone or "\0"))
    found += hq("SELECT patient_id, first_name, last_name, date_of_birth FROM patients WHERE date_of_birth = ? AND "
                "lower(first_name) = lower(?) AND lower(last_name) = lower(?)", (dob, first, last))
    return found


def register(data: dict, *, user_id: int, operator_id: int | None, verification_method: str | None) -> dict:
    """Hospital-assisted registration of a new permanent patient identity (reception / Super Admin)."""
    first = _clean_name(data.get("first_name", ""), "first_name")
    last = _clean_name(data.get("last_name", ""), "last_name")
    dob = _clean_dob(data.get("date_of_birth"))
    phone = (data.get("phone") or "").strip() or None
    dups = find_duplicates(first, last, dob, phone)
    if dups and not data.get("confirm_not_duplicate"):
        raise ClinicError("A patient with the same name and date of birth (or phone) already exists: "
                          + ", ".join(d["patient_id"] for d in dups[:5]) + ". Use the existing record.", status=409)
    if dups:
        raise ClinicError("Duplicate identities are not allowed. Use the existing patient ID: "
                          + ", ".join(d["patient_id"] for d in dups[:5]) + ".", status=409)
    method = (verification_method or "").strip()
    with write() as conn:
        pid = next_id(conn, "patient", "MNX-P", 6)
        conn.execute(
            "INSERT INTO patient_registry (patient_id, source, first_name, last_name, date_of_birth, sex, phone, email,"
            " address, city, attendant_name, attendant_phone, identity_verified, verification_method, verified_at,"
            " created_by, created_by_operator) VALUES (?,'registered',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, first, last, dob, (data.get("sex") or None), phone, (data.get("email") or None),
             (data.get("address") or None), (data.get("city") or None), (data.get("attendant_name") or None),
             (data.get("attendant_phone") or None), int(bool(method)), method or None, now_iso() if method else None,
             user_id, operator_id))
    return resolve(pid)  # type: ignore[return-value]


def register_temporary(description: str, *, sex: str | None, approx_age: int | None, user_id: int,
                       operator_id: int | None, conn) -> str:
    """Unidentified / unconscious emergency patient. Treatment never waits for identification."""
    pid = next_id(conn, "temp_patient", "TMP-", 6)
    desc = (description or "Unidentified patient").strip()[:200]
    if approx_age:
        desc += f" (approx. {approx_age} y)"
    conn.execute("INSERT INTO patient_registry (patient_id, source, sex, is_temporary, temp_description, created_by,"
                 " created_by_operator) VALUES (?,'emergency',?,1,?,?,?)", (pid, sex, desc, user_id, operator_id))
    return pid


TEMP_LINKED_TABLES = ["emergency_cases", "triage_assessments", "vital_signs", "clinical_documents", "clinical_orders",
                      "medication_administrations", "clinical_messages", "notifications", "patient_assignments",
                      "scheduled_appointments", "clinical_referrals", "access_grants", "patient_consents"]


def link_temporary(temp_id: str, permanent_id: str, *, user_id: int, method: str) -> dict:
    """Attach a temporary emergency record to the verified permanent identity. Clinical content is not
    changed: entries are re-pointed to the permanent ID and the temporary ID stays on record."""
    temp = resolve(temp_id)
    if not temp or not temp.get("is_temporary"):
        raise ClinicError("That is not a temporary emergency record.", status=404)
    if temp.get("linked_patient_id"):
        raise ClinicError(f"Already linked to {temp['linked_patient_id']}.", status=409)
    target = resolve(permanent_id)
    if not target or target.get("is_temporary"):
        raise ClinicError("Choose the patient's permanent record.", status=404)
    if not (method or "").strip():
        raise ClinicError("Record how identity was verified.", field="verification_method")
    with write() as conn:
        conn.execute("UPDATE emergency_cases SET temp_patient_id = ? WHERE patient_id = ?", (temp_id, temp_id))
        for t in TEMP_LINKED_TABLES:
            conn.execute(f"UPDATE {t} SET patient_id = ? WHERE patient_id = ?", (permanent_id, temp_id))
        conn.execute("UPDATE patient_registry SET linked_patient_id = ?, verification_method = ?, verified_at = ?, "
                     "updated_at = ? WHERE patient_id = ?", (permanent_id, method.strip()[:200], now_iso(), now_iso(),
                                                              temp_id))
    return {"temporary_id": temp_id, "patient_id": permanent_id}


ADMIN_FIELDS = ("phone", "email", "address", "city", "attendant_name", "attendant_phone", "sex")


def update_admin_details(patient_id: str, changes: dict) -> dict:
    """Administrative details only (contacts, attendant). Hospital-database patients get a registry
    entry so their contacts can be kept without touching the supplied dataset."""
    p = require_patient(patient_id)
    vals = {k: (str(v).strip()[:200] or None) for k, v in changes.items() if k in ADMIN_FIELDS and v is not None}
    if not vals:
        raise ClinicError("Nothing to update.")
    with write() as conn:
        if p["source"] == "hospital" and not conn.execute("SELECT 1 FROM patient_registry WHERE patient_id = ?",
                                                          (patient_id,)).fetchone():
            conn.execute("INSERT INTO patient_registry (patient_id, source, first_name, last_name, date_of_birth, sex,"
                         " city, identity_verified) VALUES (?,'hospital',?,?,?,?,?,1)",
                         (patient_id, p["first_name"], p["last_name"], p["date_of_birth"], p.get("sex"), p.get("city")))
        sets = ", ".join(f"{k} = ?" for k in vals)
        conn.execute(f"UPDATE patient_registry SET {sets}, updated_at = ? WHERE patient_id = ?",
                     (*vals.values(), now_iso(), patient_id))
    return resolve(patient_id)  # type: ignore[return-value]


# --------------------------------------------------------------------------- record & timeline
def _hospital_record(pid: str, cats: set[str]) -> dict:
    out: dict = {}
    if "allergies" in cats:
        out["allergies"] = hq("SELECT allergy_id, substance, reaction, severity, status FROM allergies "
                              "WHERE patient_id = ? ORDER BY severity DESC", (pid,))
    if "history" in cats:
        out["diagnoses"] = hq(
            "SELECT d.diagnosis_id, c.diagnosis_name, c.category, d.diagnosis_role, d.status, e.arrival_datetime AS at, "
            "e.encounter_id FROM diagnoses d JOIN encounters e ON e.encounter_id = d.encounter_id "
            "LEFT JOIN diagnosis_catalog c ON c.diagnosis_code = d.diagnosis_code WHERE e.patient_id = ? "
            "ORDER BY e.arrival_datetime DESC", (pid,))
        out["admissions"] = hq("SELECT admission_id, admission_datetime, discharge_datetime, admission_type, "
                               "discharge_disposition, length_of_stay_days FROM admissions WHERE patient_id = ? "
                               "ORDER BY admission_datetime DESC", (pid,))
        out["procedures"] = hq("SELECT procedure_id, procedure_name, performed_at, status FROM clinical_procedures "
                               "WHERE patient_id = ? ORDER BY performed_at DESC", (pid,))
        out["discharge_summaries"] = hq("SELECT discharge_summary_id, admission_id, discharge_date, "
                                        "final_diagnosis_summary, follow_up_days FROM discharge_summaries "
                                        "WHERE patient_id = ? ORDER BY discharge_date DESC", (pid,))
    if "medications" in cats:
        out["prescriptions"] = hq(
            "SELECT p.prescription_id, p.prescribed_at, p.status, m.medicine_name, i.dose, i.route, i.frequency, "
            "i.duration_days FROM prescriptions p JOIN prescription_items i ON i.prescription_id = p.prescription_id "
            "LEFT JOIN medicine_catalog m ON m.medicine_id = i.medicine_id WHERE p.patient_id = ? "
            "ORDER BY p.prescribed_at DESC LIMIT 200", (pid,))
    if "labs" in cats:
        out["lab_results"] = hq(
            "SELECT o.lab_order_id, c.test_name, o.ordered_at, o.status, r.result_value, r.result_text, r.unit, "
            "r.flag, r.resulted_at FROM lab_orders o LEFT JOIN lab_results r ON r.lab_order_id = o.lab_order_id "
            "LEFT JOIN lab_test_catalog c ON c.test_code = o.test_code WHERE o.patient_id = ? "
            "ORDER BY o.ordered_at DESC LIMIT 200", (pid,))
    if "radiology" in cats:
        out["radiology"] = hq("SELECT study_id, modality, body_region, performed_at, status, report_text "
                              "FROM radiology_studies WHERE patient_id = ? ORDER BY performed_at DESC", (pid,))
    if "notes" in cats:
        out["hospital_notes"] = hq("SELECT note_id, note_type, note_datetime, note_text FROM clinical_notes "
                                   "WHERE patient_id = ? ORDER BY note_datetime DESC LIMIT 100", (pid,))
    if "vitals" in cats:
        out["observations"] = hq("SELECT observation_type, value, unit, observed_at, flag FROM observations "
                                 "WHERE patient_id = ? ORDER BY observed_at DESC LIMIT 100", (pid,))
    if "emergency" in cats:
        out["emergency_visits"] = hq("SELECT emergency_visit_id, arrival_datetime, triage_category, presenting_problem,"
                                     " disposition FROM emergency_visits WHERE patient_id = ? "
                                     "ORDER BY arrival_datetime DESC", (pid,))
    return out


def _app_record(conn, pid: str, cats: set[str]) -> dict:
    out: dict = {}
    if "notes" in cats or "history" in cats:
        docs = rows(conn, "SELECT d.*, u.full_name AS author_name FROM clinical_documents d JOIN users u "
                          "ON u.id = d.author_id WHERE d.patient_id = ? ORDER BY d.created_at DESC", (pid,))
        for d in docs:
            d["data"] = loads(d["data"], None)
        out["documents"] = docs
    if "vitals" in cats:
        out["vitals"] = rows(conn, "SELECT v.*, u.full_name AS recorded_by_name FROM vital_signs v JOIN users u "
                                   "ON u.id = v.recorded_by WHERE v.patient_id = ? ORDER BY v.recorded_at DESC", (pid,))
    if "orders" in cats or "medications" in cats:
        out["orders"] = rows(conn, "SELECT o.*, u.full_name AS doctor_name FROM clinical_orders o JOIN users u "
                                   "ON u.id = o.doctor_id WHERE o.patient_id = ? ORDER BY o.created_at DESC", (pid,))
    if "medications" in cats:
        out["medication_administrations"] = rows(
            conn, "SELECT m.*, u.full_name AS nurse_name FROM medication_administrations m JOIN users u "
                  "ON u.id = m.nurse_id WHERE m.patient_id = ? ORDER BY m.administered_at DESC", (pid,))
    if "emergency" in cats:
        out["emergency_cases"] = rows(conn, "SELECT * FROM emergency_cases WHERE patient_id = ? ORDER BY arrival_at DESC",
                                      (pid,))
        out["triage"] = rows(conn, "SELECT t.*, u.full_name AS nurse_name FROM triage_assessments t JOIN users u "
                                   "ON u.id = t.nurse_id WHERE t.patient_id = ? ORDER BY t.assessed_at DESC", (pid,))
    out["appointments"] = rows(conn, "SELECT a.*, u.full_name AS doctor_name FROM scheduled_appointments a JOIN users u "
                                     "ON u.id = a.doctor_user_id WHERE a.patient_id = ? ORDER BY a.start_at DESC", (pid,))
    out["referrals"] = rows(conn, "SELECT r.referral_id, r.status, r.urgency, r.reason, r.to_department_id, "
                                  "r.from_department_id, r.created_at, f.full_name AS from_name, t.full_name AS to_name "
                                  "FROM clinical_referrals r JOIN users f ON f.id = r.from_user_id LEFT JOIN users t "
                                  "ON t.id = r.to_user_id WHERE r.patient_id = ? ORDER BY r.created_at DESC", (pid,))
    for r in out["referrals"]:
        r["to_department_name"] = department_name(r["to_department_id"])
        r["from_department_name"] = department_name(r["from_department_id"])
    return out


def record(pid: str, cats: set[str]) -> dict:
    p = require_patient(pid)
    demo = {k: p.get(k) for k in ("patient_id", "full_name", "first_name", "last_name", "date_of_birth", "sex",
                                  "blood_group", "city", "phone", "email", "address", "attendant_name",
                                  "attendant_phone", "is_temporary", "identity_verified", "source")}
    from app.clinic.access import CONTACT_FIELDS, IDENTITY_ONLY, NON_CLINICAL, visible_categories
    if IDENTITY_ONLY in cats:
        for k in CONTACT_FIELDS:
            demo[k] = None
        demo["contacts_shared"] = False
    out = {"patient": demo, "categories": visible_categories(cats)}
    if cats - NON_CLINICAL:
        out.update(_hospital_record(pid, cats))
        with session() as conn:
            out.update(_app_record(conn, pid, cats))
    return out


def timeline(pid: str, cats: set[str]) -> list[dict]:
    """Chronological events from the whole hospital, each linked to its database record."""
    require_patient(pid)
    ev: list[dict] = []

    def add(at, kind, category, title, summary, table, record_id, source, department=None, author=None):
        if category in cats and at:
            ev.append({"at": str(at), "kind": kind, "category": category, "title": title, "summary": summary,
                       "table": table, "record_id": str(record_id), "source": source, "department": department,
                       "author": author})

    for r in hq("SELECT e.encounter_id, e.arrival_datetime, e.encounter_type, e.chief_complaint, e.department_id, "
                "s.first_name || ' ' || s.last_name AS doctor FROM encounters e LEFT JOIN doctors d "
                "ON d.doctor_id = e.doctor_id LEFT JOIN staff s ON s.staff_id = d.staff_id WHERE e.patient_id = ?", (pid,)):
        add(r["arrival_datetime"], "consultation", "history", f"{r['encounter_type']} encounter", r["chief_complaint"],
            "encounters", r["encounter_id"], "hospital", department_name(r["department_id"]), r["doctor"])
    for r in hq("SELECT o.lab_order_id, o.ordered_at, c.test_name, r.flag FROM lab_orders o LEFT JOIN lab_results r "
                "ON r.lab_order_id = o.lab_order_id LEFT JOIN lab_test_catalog c ON c.test_code = o.test_code "
                "WHERE o.patient_id = ?", (pid,)):
        add(r["ordered_at"], "investigation", "labs", f"Lab: {r['test_name'] or 'test'}",
            f"Result flag: {r['flag']}" if r["flag"] else None, "lab_orders", r["lab_order_id"], "hospital")
    for r in hq("SELECT study_id, performed_at, modality, body_region, status FROM radiology_studies WHERE patient_id = ?",
                (pid,)):
        add(r["performed_at"], "report", "radiology", f"{r['modality']} {r['body_region']}", r["status"],
            "radiology_studies", r["study_id"], "hospital", "Radiology")
    for r in hq("SELECT admission_id, admission_datetime, admission_type FROM admissions WHERE patient_id = ?", (pid,)):
        add(r["admission_datetime"], "admission", "history", f"{r['admission_type']} admission", None, "admissions",
            r["admission_id"], "hospital")
    for r in hq("SELECT referral_id, referral_date, reason, target_department_id, status FROM referrals WHERE patient_id = ?",
                (pid,)):
        add(r["referral_date"], "referral", "history", f"Referral to {department_name(r['target_department_id'])}",
            r["reason"], "referrals", r["referral_id"], "hospital")
    for r in hq("SELECT emergency_visit_id, arrival_datetime, presenting_problem, triage_category FROM emergency_visits "
                "WHERE patient_id = ?", (pid,)):
        add(r["arrival_datetime"], "emergency", "emergency", f"Emergency visit ({r['triage_category']})",
            r["presenting_problem"], "emergency_visits", r["emergency_visit_id"], "hospital", "Emergency")
    for r in hq("SELECT discharge_summary_id, discharge_date, final_diagnosis_summary FROM discharge_summaries "
                "WHERE patient_id = ?", (pid,)):
        add(r["discharge_date"], "discharge", "history", "Discharge summary", None, "discharge_summaries",
            r["discharge_summary_id"], "hospital")
    with session() as conn:
        for r in rows(conn, "SELECT d.id, d.created_at, d.doc_type, d.title, d.status, d.superseded_by, d.author_role, "
                            "u.full_name, p.department_id FROM clinical_documents d JOIN users u ON u.id = d.author_id "
                            "LEFT JOIN staff_profiles p ON p.user_id = d.author_id WHERE d.patient_id = ?", (pid,)):
            title = r["title"] or r["doc_type"].replace("_", " ").capitalize()
            if r["superseded_by"]:
                title += " (corrected)"
            add(r["created_at"], r["doc_type"], "notes", title, None, "clinical_documents", r["id"], "mednexus",
                department_name(r["department_id"]), r["full_name"])
        for r in rows(conn, "SELECT o.order_id, o.created_at, o.order_type, o.description, o.status, u.full_name "
                            "FROM clinical_orders o JOIN users u ON u.id = o.doctor_id WHERE o.patient_id = ?", (pid,)):
            add(r["created_at"], "order", "orders", f"{r['order_type'].capitalize()} order: {r['description']}",
                r["status"], "clinical_orders", r["order_id"], "mednexus", None, r["full_name"])
        for r in rows(conn, "SELECT case_id, arrival_at, reason, status, priority, receiving_department_id FROM "
                            "emergency_cases WHERE patient_id = ?", (pid,)):
            add(r["arrival_at"], "emergency", "emergency", f"Emergency case {r['case_id']}",
                f"{r['reason']} — {r['status']}", "emergency_cases", r["case_id"], "mednexus",
                department_name(r["receiving_department_id"]))
        for r in rows(conn, "SELECT a.appointment_id, a.start_at, a.appointment_type, a.status, a.department_id, "
                            "u.full_name FROM scheduled_appointments a JOIN users u ON u.id = a.doctor_user_id "
                            "WHERE a.patient_id = ?", (pid,)):
            add(r["start_at"], "appointment", "demographics" if "history" not in cats else "history",
                f"{r['appointment_type'].replace('_', ' ').capitalize()} appointment", r["status"],
                "scheduled_appointments", r["appointment_id"], "mednexus", department_name(r["department_id"]),
                r["full_name"])
        for r in rows(conn, "SELECT r.referral_id, r.created_at, r.from_department_id, r.to_department_id, r.status, "
                            "r.reason, u.full_name FROM clinical_referrals r JOIN users u ON u.id = r.from_user_id "
                            "WHERE r.patient_id = ?", (pid,)):
            add(r["created_at"], "referral", "history", f"Referral to {department_name(r['to_department_id'])}",
                f"{r['reason']} — {r['status']}", "clinical_referrals", r["referral_id"], "mednexus",
                department_name(r["from_department_id"]) if r["from_department_id"] else None, r["full_name"])
        for r in rows(conn, "SELECT v.id, v.recorded_at, v.systolic, v.diastolic, v.heart_rate, v.spo2, u.full_name "
                            "FROM vital_signs v JOIN users u ON u.id = v.recorded_by WHERE v.patient_id = ? "
                            "AND v.superseded_by IS NULL", (pid,)):
            add(r["recorded_at"], "vitals", "vitals", "Vital signs",
                f"BP {r['systolic']}/{r['diastolic']}, HR {r['heart_rate']}, SpO2 {r['spo2']}", "vital_signs", r["id"],
                "mednexus", None, r["full_name"])
    ev.sort(key=lambda e: e["at"], reverse=True)
    return ev


__all__ = ["CATEGORIES", "resolve", "search", "register", "record", "timeline", "user_brief"]
