"""Patient portal: one account, one permanent patient identity, released information only.

Released = finalised results and summaries from the hospital record (completed consultations,
diagnoses of completed encounters, resulted laboratory tests, reported radiology studies,
prescriptions, discharge summaries, emergency visits) plus documents a doctor explicitly released.
Never shown: clinical/nursing notes, internal orders, messages, triage observations, access grants
of other patients, or anything still pending.
"""

from __future__ import annotations

from app.clinic.common import ClinicError, department_name, hq, loads, rows, session
from app.clinic.patients import resolve

UNRELEASED_RADIOLOGY = ("Ordered", "Scheduled", "Pending", "Cancelled", "In progress")


def overview(user: dict) -> dict:
    pid = user.get("patient_id")
    if user["role"] != "PATIENT" or not pid:
        raise ClinicError("Your portal account is not linked to a verified patient record yet. The hospital links it "
                          "after checking your identity.", status=409)
    p = resolve(pid) or {}
    with session() as conn:
        appts = rows(conn, "SELECT a.appointment_id, a.start_at, a.end_at, a.appointment_type, a.status, a.department_id, "
                           "u.full_name AS doctor_name, sp.specialization FROM scheduled_appointments a JOIN users u "
                           "ON u.id = a.doctor_user_id LEFT JOIN staff_profiles sp ON sp.user_id = u.id "
                           "WHERE a.patient_id = ? ORDER BY a.start_at DESC", (pid,))
        refs = rows(conn, "SELECT r.referral_id, r.status, r.urgency, r.to_department_id, r.created_at, r.appointment_id, "
                          "r.consent_id FROM clinical_referrals r WHERE r.patient_id = ? ORDER BY r.created_at DESC", (pid,))
        docs = rows(conn, "SELECT d.id, d.doc_type, d.title, d.body, d.released_at, u.full_name AS author_name FROM "
                          "clinical_documents d JOIN users u ON u.id = d.author_id WHERE d.patient_id = ? AND "
                          "d.released_to_patient = 1 AND d.status = 'signed' AND d.superseded_by IS NULL "
                          "ORDER BY d.released_at DESC", (pid,))
        cases = rows(conn, "SELECT case_id, arrival_at, reason, status, disposition, closed_at, receiving_department_id "
                           "FROM emergency_cases WHERE patient_id = ? ORDER BY arrival_at DESC", (pid,))
        consents = rows(conn, "SELECT id, recipient_department_id, categories, purpose, method, given_at, expires_at, "
                              "withdrawn_at FROM patient_consents WHERE patient_id = ? ORDER BY id DESC", (pid,))
        meds = rows(conn, "SELECT order_id, medication, dose, route, frequency, created_at, status FROM clinical_orders "
                          "WHERE patient_id = ? AND order_type = 'medication' AND status <> 'Cancelled' "
                          "ORDER BY created_at DESC", (pid,))
    doctors = sorted({(a["doctor_name"], department_name(a["department_id"])) for a in appts})
    for a in appts:
        a["department_name"] = department_name(a["department_id"])
    for r in refs:
        r["to_department_name"] = department_name(r["to_department_id"])
    for c in cases:
        c["department_name"] = department_name(c["receiving_department_id"])
    for c in consents:
        c["categories"] = loads(c["categories"], [])
        c["department_name"] = department_name(c["recipient_department_id"])
    hospital = {
        "consultations": hq("SELECT e.encounter_id, e.arrival_datetime, e.encounter_type, e.department_id, "
                            "s.first_name || ' ' || s.last_name AS doctor FROM encounters e LEFT JOIN doctors d "
                            "ON d.doctor_id = e.doctor_id LEFT JOIN staff s ON s.staff_id = d.staff_id "
                            "WHERE e.patient_id = ? AND e.status = 'Completed' ORDER BY e.arrival_datetime DESC", (pid,)),
        "diagnoses": hq("SELECT c.diagnosis_name, d.status, e.arrival_datetime FROM diagnoses d JOIN encounters e "
                        "ON e.encounter_id = d.encounter_id LEFT JOIN diagnosis_catalog c ON c.diagnosis_code = d.diagnosis_code "
                        "WHERE e.patient_id = ? AND e.status = 'Completed' ORDER BY e.arrival_datetime DESC", (pid,)),
        "lab_results": hq("SELECT c.test_name, r.result_value, r.result_text, r.unit, r.flag, r.resulted_at FROM lab_results r "
                          "JOIN lab_orders o ON o.lab_order_id = r.lab_order_id LEFT JOIN lab_test_catalog c "
                          "ON c.test_code = o.test_code WHERE o.patient_id = ? AND r.resulted_at IS NOT NULL "
                          "ORDER BY r.resulted_at DESC LIMIT 200", (pid,)),
        "radiology": hq("SELECT study_id, modality, body_region, performed_at, status, report_text FROM radiology_studies "
                        f"WHERE patient_id = ? AND status NOT IN {UNRELEASED_RADIOLOGY} ORDER BY performed_at DESC", (pid,)),
        "prescriptions": hq("SELECT p.prescribed_at, m.medicine_name, i.dose, i.route, i.frequency, i.duration_days "
                            "FROM prescriptions p JOIN prescription_items i ON i.prescription_id = p.prescription_id "
                            "LEFT JOIN medicine_catalog m ON m.medicine_id = i.medicine_id WHERE p.patient_id = ? "
                            "ORDER BY p.prescribed_at DESC LIMIT 200", (pid,)),
        "discharge_summaries": hq("SELECT discharge_date, final_diagnosis_summary, follow_up_days FROM discharge_summaries "
                                  "WHERE patient_id = ? ORDER BY discharge_date DESC", (pid,)),
        "emergency_visits": hq("SELECT arrival_datetime, presenting_problem, disposition FROM emergency_visits "
                               "WHERE patient_id = ? ORDER BY arrival_datetime DESC", (pid,)),
    }
    for c in hospital["consultations"]:
        c["department_name"] = department_name(c.pop("department_id"))
    return {"patient": {k: p.get(k) for k in ("patient_id", "full_name", "date_of_birth", "sex", "blood_group", "phone",
                                               "email", "city")},
            "appointments": appts, "doctors": [{"name": n, "department": d} for n, d in doctors], "referrals": refs,
            "released_documents": docs, "medications": meds, "emergency_cases": cases, "consents": consents, **hospital}
