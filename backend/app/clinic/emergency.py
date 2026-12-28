"""Emergency registration, triage, queue and case management.

Treatment is never blocked on paperwork: a case can be opened for an unidentified patient (temporary
record, linked to the permanent identity later). Triage categories follow the hospital's approved
5-level protocol; the system highlights abnormal observations as decision support only — the nurse
chooses the category and the doctor decides the next clinical action.
"""

from __future__ import annotations

from app.clinic import access
from app.clinic.care import _vitals, red_flags
from app.clinic.common import (ClinicError, department_name, emergency_department, next_id, notify, notify_role,
                               now_iso, require_department, role_recipients, rows, session, staff_profile, user_brief,
                               write)
from app.clinic.patients import register_temporary, resolve

TRIAGE_PROTOCOL = {
    1: {"name": "Resuscitation", "colour": "red", "target_minutes": 0},
    2: {"name": "Emergent", "colour": "orange", "target_minutes": 10},
    3: {"name": "Urgent", "colour": "yellow", "target_minutes": 30},
    4: {"name": "Less urgent", "colour": "green", "target_minutes": 60},
    5: {"name": "Non-urgent", "colour": "blue", "target_minutes": 120},
}
CASE_STATUSES = ["Awaiting triage", "Triaged", "Under treatment", "Observation", "Transferred", "Closed"]
DISPOSITIONS = {"Discharged home", "Admitted", "Transferred to another facility", "Transferred to department",
                "Left against medical advice", "Deceased"}


def register(user: dict, body: dict, operator_id: int | None) -> dict:
    reason = (body.get("reason") or "").strip()
    if len(reason) < 3:
        raise ClinicError("Record the emergency reason.", field="reason")
    dept = body.get("receiving_department_id") or emergency_department()
    require_department(dept, "receiving_department_id")
    pid = (body.get("patient_id") or "").strip()
    with write() as conn:
        if pid:
            p = resolve(pid)
            if not p:
                raise ClinicError("Patient not found — search again or register an unidentified patient.", status=404)
            if p.get("linked_patient_id"):
                pid = p["linked_patient_id"]
            open_case = conn.execute("SELECT case_id FROM emergency_cases WHERE patient_id = ? AND status <> 'Closed'",
                                     (pid,)).fetchone()
            if open_case:
                raise ClinicError(f"This patient already has an open emergency case ({open_case['case_id']}).", status=409)
        else:
            pid = register_temporary(body.get("description") or "Unidentified patient", sex=body.get("sex"),
                                     approx_age=body.get("approx_age"), user_id=user["id"], operator_id=operator_id,
                                     conn=conn)
        case_id = next_id(conn, "emergency", "EMG-", 6)
        conn.execute("INSERT INTO emergency_cases (case_id, patient_id, arrival_at, reason, arrival_mode,"
                     " receiving_department_id, registered_by, registered_by_operator) VALUES (?,?,?,?,?,?,?,?)",
                     (case_id, pid, body.get("arrival_at") or now_iso(), reason[:300],
                      (body.get("arrival_mode") or "").strip()[:60] or None, dept, user["id"], operator_id))
        n = notify_role(conn, "NURSE", "emergency_new", f"New emergency: {case_id}",
                        f"{reason[:200]} — awaiting triage in {department_name(dept)}", department_id=dept,
                        patient_id=pid, ref=case_id, priority="high", link="/emergency")
        notify_role(conn, "DOCTOR", "emergency_new", f"New emergency registered: {case_id}", reason[:200],
                    department_id=dept, patient_id=pid, ref=case_id, link="/emergency")
    return {"case_id": case_id, "patient_id": pid, "temporary": not bool(body.get("patient_id")), "nurses_notified": n}


def triage(user: dict, case_id: str, body: dict) -> dict:
    if user["role"] != "NURSE":
        raise ClinicError("Triage is recorded by nurses.", status=403)
    try:
        priority = int(body.get("priority"))
    except (TypeError, ValueError) as e:
        raise ClinicError("Choose a triage category (1–5) from the hospital protocol.", field="priority") from e
    if priority not in TRIAGE_PROTOCOL:
        raise ClinicError("Choose a triage category (1–5).", field="priority")
    v = _vitals(body)
    flags = red_flags(v)
    with write() as conn:
        case = _case(conn, case_id)
        if case["status"] == "Closed":
            raise ClinicError("This case is closed.", status=409)
        access.require_care(user, case["patient_id"], conn)
        conn.execute(
            "INSERT INTO triage_assessments (case_id, patient_id, nurse_id, systolic, diastolic, heart_rate, resp_rate,"
            " spo2, temperature, consciousness, symptoms, allergies, conditions, observations, priority, red_flags)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (case_id, case["patient_id"], user["id"], v["systolic"], v["diastolic"], v["heart_rate"], v["resp_rate"],
             v["spo2"], v["temperature"], v["consciousness"], (body.get("symptoms") or "").strip()[:1000] or None,
             (body.get("allergies") or "").strip()[:500] or None, (body.get("conditions") or "").strip()[:500] or None,
             (body.get("observations") or "").strip()[:2000] or None, priority, ", ".join(flags) or None))
        conn.execute("INSERT INTO vital_signs (patient_id, case_id, recorded_by, systolic, diastolic, heart_rate,"
                     " resp_rate, spo2, temperature, consciousness) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (case["patient_id"], case_id, user["id"], v["systolic"], v["diastolic"], v["heart_rate"],
                      v["resp_rate"], v["spo2"], v["temperature"], v["consciousness"]))
        critical = priority <= 2 or bool(flags)
        conn.execute("UPDATE emergency_cases SET status = CASE WHEN status = 'Awaiting triage' THEN 'Triaged' ELSE status END,"
                     " priority = ?, critical = ?, assigned_nurse_id = COALESCE(assigned_nurse_id, ?), updated_at = ? "
                     "WHERE case_id = ?", (priority, int(critical), user["id"], now_iso(), case_id))
        _ensure_assignment(conn, case["patient_id"], user["id"], "NURSE", case_id)
        p = TRIAGE_PROTOCOL[priority]
        title = f"{'CRITICAL ' if critical else ''}Triage {priority} ({p['name']}): {case_id}"
        targets = [case["assigned_doctor_id"]] if case["assigned_doctor_id"] else \
            role_recipients(conn, "DOCTOR", case["receiving_department_id"])
        notify(conn, targets, "triage_critical" if critical else "triage", title,
               (", ".join(flags) + ". " if flags else "") + (body.get("symptoms") or "")[:200],
               patient_id=case["patient_id"], ref=case_id, priority="high" if critical else "normal", link="/emergency")
    return {"case_id": case_id, "priority": priority, "critical": critical, "red_flags": flags,
            "protocol": p, "note": "Red flags are decision support only; the triage category is the nurse's clinical "
                                   "decision."}


def _ensure_assignment(conn, patient_id: str, user_id: int, role: str, case_id: str):
    if not conn.execute("SELECT 1 FROM patient_assignments WHERE patient_id = ? AND user_id = ? AND active = 1",
                        (patient_id, user_id)).fetchone():
        conn.execute("INSERT INTO patient_assignments (patient_id, user_id, role, reason, case_id) VALUES (?,?,?,?,?)",
                     (patient_id, user_id, role, f"Emergency case {case_id}", case_id))


def _case(conn, case_id: str) -> dict:
    c = conn.execute("SELECT * FROM emergency_cases WHERE case_id = ?", (case_id,)).fetchone()
    if not c:
        raise ClinicError("Emergency case not found.", status=404)
    return dict(c)


def assign(user: dict, case_id: str, doctor_id: int | None, nurse_id: int | None) -> dict:
    """Doctors take or assign cases; nurses take a case or assign a nurse."""
    with write() as conn:
        case = _case(conn, case_id)
        if case["status"] == "Closed":
            raise ClinicError("This case is closed.", status=409)
        access.require_care(user, case["patient_id"], conn)
        for uid, role, col in ((doctor_id, "DOCTOR", "assigned_doctor_id"), (nurse_id, "NURSE", "assigned_nurse_id")):
            if not uid:
                continue
            if role == "DOCTOR" and user["role"] != "DOCTOR":
                raise ClinicError("Doctor assignment follows the emergency staffing protocol: a doctor takes or "
                                  "assigns the case.", status=403)
            t = conn.execute("SELECT role, is_active, suspended FROM users WHERE id = ?", (uid,)).fetchone()
            if not t or t["role"] != role or not t["is_active"] or t["suspended"]:
                raise ClinicError(f"Choose an active {role.lower()}.", field=col)
            conn.execute(f"UPDATE emergency_cases SET {col} = ?, status = CASE WHEN status IN ('Awaiting triage','Triaged')"
                         f" AND ? = 'DOCTOR' THEN 'Under treatment' ELSE status END, updated_at = ? WHERE case_id = ?",
                         (uid, role, now_iso(), case_id))
            _ensure_assignment(conn, case["patient_id"], uid, role, case_id)
            notify(conn, [uid], "emergency_assigned", f"Emergency case {case_id} assigned to you", case["reason"],
                   patient_id=case["patient_id"], ref=case_id, priority="high", link="/emergency")
    return {"case_id": case_id}


def set_status(user: dict, case_id: str, body: dict) -> dict:
    status = body.get("status")
    if status not in CASE_STATUSES:
        raise ClinicError("Unknown status.", field="status")
    with write() as conn:
        case = _case(conn, case_id)
        if case["status"] == "Closed":
            raise ClinicError("This case is closed.", status=409)
        access.require_care(user, case["patient_id"], conn)
        if status in {"Closed", "Transferred"}:
            # Discharge / admission / transfer decisions belong to doctors.
            if user["role"] != "DOCTOR":
                raise ClinicError("Only a doctor can close, discharge or transfer an emergency case.", status=403)
            disp = body.get("disposition")
            notes = (body.get("closure_notes") or "").strip()
            if status == "Closed" and disp not in DISPOSITIONS:
                raise ClinicError("Choose a disposition.", field="disposition")
            if len(notes) < 5:
                raise ClinicError("Closing or transferring a case needs documentation.", field="closure_notes")
            transfer = (body.get("transfer_to") or "").strip() or None
            if status == "Transferred" and not transfer:
                raise ClinicError("Where is the patient transferred to?", field="transfer_to")
            conn.execute("UPDATE emergency_cases SET status = ?, disposition = ?, closure_notes = ?, transfer_to = ?, "
                         "closed_by = ?, closed_at = ?, updated_at = ? WHERE case_id = ?",
                         (status, disp or ("Transferred to department" if transfer else None), notes[:2000], transfer,
                          user["id"], now_iso(), now_iso(), case_id))
            conn.execute("INSERT INTO clinical_documents (patient_id, case_id, doc_type, author_id, author_role, title,"
                         " body, signed_at) VALUES (?,?,'doctor_note',?,?,?,?,?)",
                         (case["patient_id"], case_id, user["id"], user["role"], f"Emergency case {status.lower()}",
                          f"{disp or 'Transfer'}: {notes}" + (f" (to {transfer})" if transfer else ""), now_iso()))
            if status == "Closed":
                conn.execute("UPDATE patient_assignments SET active = 0, ended_at = ? WHERE case_id = ? AND active = 1",
                             (now_iso(), case_id))
                if disp == "Admitted":
                    # Continuity of care: the treating doctor and nurse stay on the inpatient's care team
                    # (an ordinary assignment, ended like any other when care is handed over).
                    for uid, role in ((case["assigned_doctor_id"] or user["id"], "DOCTOR"),
                                      (case["assigned_nurse_id"], "NURSE")):
                        if uid and not conn.execute("SELECT 1 FROM patient_assignments WHERE patient_id = ? AND "
                                                    "user_id = ? AND active = 1", (case["patient_id"], uid)).fetchone():
                            conn.execute("INSERT INTO patient_assignments (patient_id, user_id, role, reason, "
                                         "assigned_by) VALUES (?,?,?,?,?)",
                                         (case["patient_id"], uid, role, f"Admitted from {case_id}", user["id"]))
        else:
            conn.execute("UPDATE emergency_cases SET status = ?, updated_at = ? WHERE case_id = ?",
                         (status, now_iso(), case_id))
        team = [x for x in (case["assigned_doctor_id"], case["assigned_nurse_id"]) if x and x != user["id"]]
        notify(conn, team, "emergency_status", f"{case_id}: {status}", body.get("closure_notes"),
               patient_id=case["patient_id"], ref=case_id, link="/emergency")
    return {"case_id": case_id, "status": status}


def queue(user: dict, *, status: str | None = None, priority: int | None = None, department_id: str | None = None,
          doctor_id: int | None = None, include_closed: bool = False) -> list[dict]:
    clauses, params = [], []
    if not include_closed and not status:  # an explicit status filter (e.g. "Closed") wins over the default
        clauses.append("e.status <> 'Closed'")
    if status:
        clauses.append("e.status = ?"); params.append(status)
    if priority:
        clauses.append("e.priority = ?"); params.append(priority)
    if department_id:
        clauses.append("e.receiving_department_id = ?"); params.append(department_id)
    if doctor_id:
        clauses.append("e.assigned_doctor_id = ?"); params.append(doctor_id)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    clinical = user["role"] in {"DOCTOR", "NURSE"}
    with session() as conn:
        cases = rows(conn, f"SELECT e.*, d.full_name AS doctor_name, n.full_name AS nurse_name FROM emergency_cases e "
                           f"LEFT JOIN users d ON d.id = e.assigned_doctor_id LEFT JOIN users n ON n.id = e.assigned_nurse_id "
                           f"{where} ORDER BY e.status = 'Closed', COALESCE(e.priority, 9), e.arrival_at LIMIT 300", params)
        for c in cases:
            p = resolve(c["patient_id"]) or {}
            c["patient_name"] = p.get("full_name")
            c["temporary"] = bool(p.get("is_temporary"))
            c["department_name"] = department_name(c["receiving_department_id"])
            c["priority_name"] = TRIAGE_PROTOCOL.get(c["priority"] or 0, {}).get("name")
            if clinical:
                c["pending_orders"] = conn.execute("SELECT COUNT(*) FROM clinical_orders WHERE patient_id = ? AND status "
                                                   "IN ('Active','Acknowledged','Clarification requested')",
                                                   (c["patient_id"],)).fetchone()[0]
                c["pending_investigations"] = conn.execute(
                    "SELECT COUNT(*) FROM clinical_orders WHERE patient_id = ? AND order_type = 'investigation' AND "
                    "status <> 'Cancelled' AND reviewed_at IS NULL", (c["patient_id"],)).fetchone()[0]
                last = conn.execute("SELECT * FROM triage_assessments WHERE case_id = ? ORDER BY id DESC LIMIT 1",
                                    (c["case_id"],)).fetchone()
                c["last_triage"] = dict(last) if last else None
                upd = conn.execute("SELECT created_at, title, doc_type FROM clinical_documents WHERE case_id = ? "
                                   "ORDER BY id DESC LIMIT 1", (c["case_id"],)).fetchone()
                c["last_update"] = dict(upd) if upd else None
            else:
                # Reception sees administrative fields only: no triage observations or clinical updates.
                for k in ("closure_notes", "critical"):
                    c.pop(k, None)
    return cases


def case_detail(user: dict, case_id: str) -> dict:
    with session() as conn:
        case = _case(conn, case_id)
        access.require(user, case["patient_id"], "emergency" if user["role"] in {"DOCTOR", "NURSE"} else "demographics",
                       conn)
        out = {"case": case, "patient": resolve(case["patient_id"]),
               "doctor": user_brief(conn, case["assigned_doctor_id"]), "nurse": user_brief(conn, case["assigned_nurse_id"]),
               "department_name": department_name(case["receiving_department_id"]), "protocol": TRIAGE_PROTOCOL}
        if user["role"] in {"DOCTOR", "NURSE"}:
            out["triage"] = rows(conn, "SELECT t.*, u.full_name AS nurse_name FROM triage_assessments t JOIN users u "
                                       "ON u.id = t.nurse_id WHERE case_id = ? ORDER BY t.id DESC", (case_id,))
            out["documents"] = rows(conn, "SELECT d.*, u.full_name AS author_name FROM clinical_documents d JOIN users u "
                                          "ON u.id = d.author_id WHERE d.case_id = ? ORDER BY d.id DESC", (case_id,))
            out["orders"] = rows(conn, "SELECT * FROM clinical_orders WHERE patient_id = ? AND (case_id = ? OR "
                                       "status IN ('Active','Acknowledged','Clarification requested')) ORDER BY created_at DESC",
                                 (case["patient_id"], case_id))
            out["vitals"] = rows(conn, "SELECT * FROM vital_signs WHERE patient_id = ? ORDER BY recorded_at DESC LIMIT 20",
                                 (case["patient_id"],))
    return out


def awaiting_assessment(conn, department_id: str | None) -> list[dict]:
    q = "SELECT case_id, patient_id, arrival_at, reason, receiving_department_id FROM emergency_cases WHERE status = " \
        "'Awaiting triage'"
    params: tuple = ()
    if department_id:
        q += " AND receiving_department_id = ?"; params = (department_id,)
    return rows(conn, q + " ORDER BY arrival_at", params)


__all__ = ["register", "triage", "assign", "set_status", "queue", "case_detail", "TRIAGE_PROTOCOL", "staff_profile"]
