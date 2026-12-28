"""Doctor availability and appointments.

Times are local to the hospital (``MEDNEXUS_TIMEZONE``) as 'YYYY-MM-DD HH:MM'. Booking runs in a
serialised write transaction, so two simultaneous bookings can never overlap for the same doctor or
the same patient, and every appointment must fall inside the doctor's consultation hours, outside
breaks and leave.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from app.clinic.common import (ClinicError, department_name, next_id, notify, now_iso, rows, session, staff_profile,
                               write)
from app.clinic.patients import require_patient
from app.nl2sql.dates import today

FMT = "%Y-%m-%d %H:%M"
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
TYPES = {"routine", "follow_up", "specialist", "referral"}
# Allowed status transitions.
FLOW = {
    "Scheduled": {"Confirmed", "Checked in", "Cancelled", "No-show"},
    "Confirmed": {"Checked in", "Cancelled", "No-show"},
    "Checked in": {"In consultation", "Cancelled"},
    "In consultation": {"Completed"},
}
ACTIVE = ("Scheduled", "Confirmed", "Checked in", "In consultation")


def _dt(v: str, field: str) -> datetime:
    try:
        return datetime.strptime((v or "").replace("T", " ")[:16], FMT)
    except ValueError as e:
        raise ClinicError("Use the format YYYY-MM-DD HH:MM.", field=field) from e


def _doctor(conn, doctor_id: int) -> dict:
    d = conn.execute("SELECT u.id, u.full_name, u.is_active, u.suspended, p.department_id, p.specialization, "
                     "p.employment_status FROM users u JOIN staff_profiles p ON p.user_id = u.id "
                     "WHERE u.id = ? AND u.role = 'DOCTOR'", (doctor_id,)).fetchone()
    if not d or not d["is_active"] or d["suspended"] or d["employment_status"] != "Active":
        raise ClinicError("Choose an active doctor.", field="doctor_user_id", status=404)
    return dict(d)


def set_availability(actor: dict, doctor_id: int, weekly: list[dict]) -> dict:
    if actor["role"] == "DOCTOR" and actor["id"] != doctor_id:
        raise ClinicError("Doctors manage their own availability.", status=403)
    clean = []
    for w in weekly:
        wd = int(w.get("weekday", -1))
        start, end = w.get("start_time", ""), w.get("end_time", "")
        if wd not in range(7) or not TIME_RE.match(start) or not TIME_RE.match(end) or start >= end:
            raise ClinicError("Each working day needs a weekday (0=Mon) and a start time before the end time (HH:MM).",
                              field="weekly")
        slot = int(w.get("slot_minutes") or 15)
        if slot not in {10, 15, 20, 30, 45, 60}:
            raise ClinicError("Appointment duration must be 10, 15, 20, 30, 45 or 60 minutes.", field="slot_minutes")
        bs, be = w.get("break_start") or None, w.get("break_end") or None
        if (bs or be) and not (bs and be and TIME_RE.match(bs) and TIME_RE.match(be) and start <= bs < be <= end):
            raise ClinicError("A break must lie within the consultation hours.", field="break_start")
        clean.append((doctor_id, wd, start, end, slot, bs, be))
    with write() as conn:
        _doctor(conn, doctor_id)
        conn.execute("DELETE FROM doctor_availability WHERE doctor_user_id = ?", (doctor_id,))
        conn.executemany("INSERT INTO doctor_availability (doctor_user_id, weekday, start_time, end_time, slot_minutes,"
                         " break_start, break_end) VALUES (?,?,?,?,?,?,?)", clean)
    return availability(doctor_id)


def add_unavailability(actor: dict, doctor_id: int, start: str, end: str, kind: str, reason: str | None) -> dict:
    if actor["role"] == "DOCTOR" and actor["id"] != doctor_id:
        raise ClinicError("Doctors manage their own availability.", status=403)
    s, e = _dt(start, "start_at"), _dt(end, "end_at")
    if s >= e:
        raise ClinicError("The end must be after the start.", field="end_at")
    if kind not in {"leave", "absence", "break", "other"}:
        raise ClinicError("Kind must be leave, absence, break or other.", field="kind")
    with write() as conn:
        _doctor(conn, doctor_id)
        conn.execute("INSERT INTO doctor_unavailability (doctor_user_id, start_at, end_at, kind, reason, created_by) "
                     "VALUES (?,?,?,?,?,?)", (doctor_id, s.strftime(FMT), e.strftime(FMT), kind,
                                              (reason or "").strip()[:200] or None, actor["id"]))
        clashes = rows(conn, f"SELECT appointment_id, patient_id, start_at FROM scheduled_appointments WHERE doctor_user_id = ?"
                             f" AND status IN {ACTIVE} AND start_at < ? AND end_at > ?",
                       (doctor_id, e.strftime(FMT), s.strftime(FMT)))
        if clashes:
            notify(conn, _reception(conn), "doctor_unavailable",
                   f"Doctor unavailable: {len(clashes)} appointment(s) need rescheduling",
                   ", ".join(c["appointment_id"] for c in clashes), link="/reception/appointments")
    return {"affected_appointments": clashes}


def _reception(conn) -> list[int]:
    return [r[0] for r in conn.execute("SELECT id FROM users WHERE role = 'RECEPTIONIST' AND is_active = 1")]


def availability(doctor_id: int) -> dict:
    with session() as conn:
        return {"weekly": rows(conn, "SELECT weekday, start_time, end_time, slot_minutes, break_start, break_end FROM "
                                     "doctor_availability WHERE doctor_user_id = ? ORDER BY weekday", (doctor_id,)),
                "unavailable": rows(conn, "SELECT id, start_at, end_at, kind, reason FROM doctor_unavailability WHERE "
                                          "doctor_user_id = ? AND end_at >= ? ORDER BY start_at",
                                    (doctor_id, today().isoformat()))}


def free_slots(doctor_id: int, day: str) -> list[dict]:
    try:
        d = date.fromisoformat(day)
    except ValueError as e:
        raise ClinicError("Date must be YYYY-MM-DD.", field="date") from e
    with session() as conn:
        _doctor(conn, doctor_id)
        windows = rows(conn, "SELECT * FROM doctor_availability WHERE doctor_user_id = ? AND weekday = ?",
                       (doctor_id, d.weekday()))
        busy = [(r["start_at"], r["end_at"]) for r in conn.execute(
            f"SELECT start_at, end_at FROM scheduled_appointments WHERE doctor_user_id = ? AND status IN {ACTIVE} "
            f"AND substr(start_at, 1, 10) = ?", (doctor_id, d.isoformat()))]
        off = [(r["start_at"], r["end_at"]) for r in conn.execute(
            "SELECT start_at, end_at FROM doctor_unavailability WHERE doctor_user_id = ? AND start_at < ? AND end_at > ?",
            (doctor_id, (d + timedelta(days=1)).isoformat(), d.isoformat()))]
    now = datetime.now().strftime(FMT)
    out = []
    for w in windows:
        t = datetime.combine(d, datetime.strptime(w["start_time"], "%H:%M").time())
        end = datetime.combine(d, datetime.strptime(w["end_time"], "%H:%M").time())
        step = timedelta(minutes=w["slot_minutes"])
        while t + step <= end:
            s, e = t.strftime(FMT), (t + step).strftime(FMT)
            in_break = w["break_start"] and s[11:] < w["break_end"] and e[11:] > w["break_start"]
            clash = any(s < b2 and e > b1 for b1, b2 in busy + off)
            if not in_break and not clash and s > now:
                out.append({"start_at": s, "end_at": e})
            t += step
    return out


def _check_slot(conn, doctor_id: int, patient_id: str, s: datetime, e: datetime, ignore: str | None = None):
    ss, es = s.strftime(FMT), e.strftime(FMT)
    if ss[:10] != es[:10]:
        raise ClinicError("An appointment must start and end on the same day.", field="end_at")
    win = conn.execute("SELECT * FROM doctor_availability WHERE doctor_user_id = ? AND weekday = ? AND start_time <= ? "
                       "AND end_time >= ?", (doctor_id, s.weekday(), ss[11:], es[11:])).fetchone()
    if not win:
        raise ClinicError("The doctor has no consultation hours at that time.", status=409, field="start_at")
    if win["break_start"] and ss[11:] < win["break_end"] and es[11:] > win["break_start"]:
        raise ClinicError("That time is in the doctor's break.", status=409, field="start_at")
    if conn.execute("SELECT 1 FROM doctor_unavailability WHERE doctor_user_id = ? AND start_at < ? AND end_at > ?",
                    (doctor_id, es, ss)).fetchone():
        raise ClinicError("The doctor is on leave or unavailable then.", status=409, field="start_at")
    clash = conn.execute(f"SELECT appointment_id FROM scheduled_appointments WHERE doctor_user_id = ? AND status IN {ACTIVE}"
                         f" AND start_at < ? AND end_at > ? AND appointment_id IS NOT ?", (doctor_id, es, ss, ignore)).fetchone()
    if clash:
        raise ClinicError(f"The doctor already has appointment {clash[0]} at that time.", status=409, field="start_at")
    clash = conn.execute(f"SELECT appointment_id FROM scheduled_appointments WHERE patient_id = ? AND status IN {ACTIVE}"
                         f" AND start_at < ? AND end_at > ? AND appointment_id IS NOT ?", (patient_id, es, ss, ignore)).fetchone()
    if clash:
        raise ClinicError(f"The patient already has appointment {clash[0]} at that time.", status=409, field="start_at")


def book(actor: dict, body: dict, operator_id: int | None) -> dict:
    patient = require_patient((body.get("patient_id") or "").strip())
    if patient.get("is_temporary"):
        raise ClinicError("Link the temporary emergency record to the patient's permanent ID before booking.", status=409)
    atype = body.get("appointment_type") or "routine"
    if atype not in TYPES:
        raise ClinicError("Appointment type must be routine, follow-up, specialist or referral.", field="appointment_type")
    doctor_id = int(body.get("doctor_user_id") or 0)
    s = _dt(body.get("start_at", ""), "start_at")
    if s.strftime(FMT) <= datetime.now().strftime(FMT):
        raise ClinicError("Choose a time in the future.", field="start_at")
    with write() as conn:
        doc = _doctor(conn, doctor_id)
        slot = conn.execute("SELECT slot_minutes FROM doctor_availability WHERE doctor_user_id = ? AND weekday = ?",
                            (doctor_id, s.weekday())).fetchone()
        e = s + timedelta(minutes=int(body.get("duration_minutes") or (slot[0] if slot else 15)))
        _check_slot(conn, doctor_id, patient["patient_id"], s, e)
        aid = next_id(conn, "appointment", "APT-", 6)
        conn.execute("INSERT INTO scheduled_appointments (appointment_id, patient_id, doctor_user_id, department_id, start_at,"
                     " end_at, appointment_type, reason, notes, referral_id, created_by, created_by_operator)"
                     " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (aid, patient["patient_id"], doctor_id, doc["department_id"], s.strftime(FMT), e.strftime(FMT), atype,
                      (body.get("reason") or "").strip()[:300] or None, (body.get("notes") or "").strip()[:500] or None,
                      body.get("referral_id"), actor["id"], operator_id))
        if body.get("referral_id"):
            conn.execute("UPDATE clinical_referrals SET status = 'Scheduled', appointment_id = ?, updated_at = ? "
                         "WHERE referral_id = ?", (aid, now_iso(), body["referral_id"]))
        _notify_parties(conn, aid, "appointment_booked", f"Appointment {aid} booked",
                        f"{s.strftime(FMT)} with {doc['full_name']} ({department_name(doc['department_id'])})")
    return get(aid)


def _notify_parties(conn, aid: str, kind: str, title: str, body: str):
    a = conn.execute("SELECT patient_id, doctor_user_id FROM scheduled_appointments WHERE appointment_id = ?", (aid,)).fetchone()
    patient_user = conn.execute("SELECT id FROM users WHERE patient_id = ? AND is_active = 1", (a["patient_id"],)).fetchone()
    notify(conn, [a["doctor_user_id"]] + ([patient_user[0]] if patient_user else []), kind, title, body,
           patient_id=a["patient_id"], ref=aid, link="/schedule")


def get(aid: str) -> dict:
    with session() as conn:
        a = conn.execute("SELECT a.*, u.full_name AS doctor_name, p.specialization FROM scheduled_appointments a "
                         "JOIN users u ON u.id = a.doctor_user_id LEFT JOIN staff_profiles p ON p.user_id = a.doctor_user_id "
                         "WHERE appointment_id = ?", (aid,)).fetchone()
    if not a:
        raise ClinicError("Appointment not found.", status=404)
    d = dict(a)
    d["department_name"] = department_name(d["department_id"])
    return d


def change_status(actor: dict, aid: str, status: str, reason: str | None) -> dict:
    with write() as conn:
        a = conn.execute("SELECT * FROM scheduled_appointments WHERE appointment_id = ?", (aid,)).fetchone()
        if not a:
            raise ClinicError("Appointment not found.", status=404)
        if actor["role"] == "DOCTOR" and a["doctor_user_id"] != actor["id"]:
            raise ClinicError("You can only update your own appointments.", status=403)
        if status not in FLOW.get(a["status"], set()):
            raise ClinicError(f"An appointment that is {a['status']} cannot become {status}.", status=409)
        if status == "Cancelled" and len((reason or "").strip()) < 3:
            raise ClinicError("Give a reason for cancelling.", field="reason")
        conn.execute("UPDATE scheduled_appointments SET status = ?, cancel_reason = COALESCE(?, cancel_reason), "
                     "updated_at = ? WHERE appointment_id = ?",
                     (status, (reason or "").strip()[:300] if status == "Cancelled" else None, now_iso(), aid))
        kind = {"Cancelled": "appointment_cancelled", "Confirmed": "appointment_confirmed",
                "Checked in": "patient_checked_in"}.get(status, "appointment_status")
        _notify_parties(conn, aid, kind, f"Appointment {aid}: {status}", reason or "")
    return get(aid)


def reschedule(actor: dict, aid: str, start_at: str, doctor_user_id: int | None, reason: str | None,
               operator_id: int | None) -> dict:
    with write() as conn:
        a = conn.execute("SELECT * FROM scheduled_appointments WHERE appointment_id = ?", (aid,)).fetchone()
        if not a:
            raise ClinicError("Appointment not found.", status=404)
        if a["status"] not in ("Scheduled", "Confirmed"):
            raise ClinicError(f"An appointment that is {a['status']} cannot be rescheduled.", status=409)
        if actor["role"] == "DOCTOR" and a["doctor_user_id"] != actor["id"]:
            raise ClinicError("You can only reschedule your own appointments.", status=403)
        doctor_id = int(doctor_user_id or a["doctor_user_id"])
        doc = _doctor(conn, doctor_id)
        s = _dt(start_at, "start_at")
        if s.strftime(FMT) <= datetime.now().strftime(FMT):
            raise ClinicError("Choose a time in the future.", field="start_at")
        dur = _dt(a["end_at"], "end_at") - _dt(a["start_at"], "start_at")
        _check_slot(conn, doctor_id, a["patient_id"], s, s + dur, ignore=aid)
        new_id = next_id(conn, "appointment", "APT-", 6)
        conn.execute("INSERT INTO scheduled_appointments (appointment_id, patient_id, doctor_user_id, department_id, start_at,"
                     " end_at, appointment_type, reason, notes, referral_id, created_by, created_by_operator)"
                     " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (new_id, a["patient_id"], doctor_id, doc["department_id"], s.strftime(FMT), (s + dur).strftime(FMT),
                      a["appointment_type"], a["reason"], a["notes"], a["referral_id"], actor["id"], operator_id))
        conn.execute("UPDATE scheduled_appointments SET status = 'Rescheduled', rescheduled_to = ?, cancel_reason = ?, "
                     "updated_at = ? WHERE appointment_id = ?", (new_id, (reason or "").strip()[:300] or None, now_iso(), aid))
        if doctor_id != a["doctor_user_id"]:
            notify(conn, [a["doctor_user_id"]], "appointment_reassigned", f"Appointment {aid} reassigned",
                   f"Moved to {doc['full_name']}", patient_id=a["patient_id"], ref=aid)
        _notify_parties(conn, new_id, "appointment_rescheduled", f"Appointment rescheduled ({aid} → {new_id})",
                        f"New time {s.strftime(FMT)} with {doc['full_name']}")
    return get(new_id)


def list_appointments(*, doctor_id: int | None = None, patient_id: str | None = None, day: str | None = None,
                      upcoming: bool = False, limit: int = 200) -> list[dict]:
    clauses, params = [], []
    if doctor_id:
        clauses.append("a.doctor_user_id = ?"); params.append(doctor_id)
    if patient_id:
        clauses.append("a.patient_id = ?"); params.append(patient_id)
    if day:
        clauses.append("substr(a.start_at, 1, 10) = ?"); params.append(day)
    if upcoming:
        clauses.append(f"a.start_at >= ? AND a.status IN {ACTIVE}"); params.append(datetime.now().strftime(FMT))
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with session() as conn:
        out = rows(conn, f"SELECT a.*, u.full_name AS doctor_name, p.specialization FROM scheduled_appointments a "
                         f"JOIN users u ON u.id = a.doctor_user_id LEFT JOIN staff_profiles p ON p.user_id = a.doctor_user_id "
                         f"{where} ORDER BY a.start_at LIMIT ?", (*params, limit))
    from app.clinic.patients import resolve
    for a in out:
        a["department_name"] = department_name(a["department_id"])
        a["patient_name"] = (resolve(a["patient_id"]) or {}).get("full_name")
    return out


def send_due_reminders() -> int:
    """Reminder notifications for appointments in the next 24 hours (sent once each)."""
    start = datetime.now().strftime(FMT)
    end = (datetime.now() + timedelta(hours=24)).strftime(FMT)
    sent = 0
    with write() as conn:
        due = rows(conn, f"SELECT appointment_id, start_at FROM scheduled_appointments WHERE reminder_sent = 0 AND status IN "
                         f"('Scheduled','Confirmed') AND start_at BETWEEN ? AND ?", (start, end))
        for a in due:
            _notify_parties(conn, a["appointment_id"], "appointment_reminder", f"Reminder: appointment {a['appointment_id']}",
                            f"Starts {a['start_at']}")
            conn.execute("UPDATE scheduled_appointments SET reminder_sent = 1 WHERE appointment_id = ?", (a["appointment_id"],))
            sent += 1
    return sent


def directory(department_id: str | None = None, specialization: str | None = None, q: str | None = None) -> list[dict]:
    clauses, params = ["u.role = 'DOCTOR'", "u.is_active = 1", "u.suspended = 0"], []
    if department_id:
        clauses.append("p.department_id = ?"); params.append(department_id)
    if specialization:
        clauses.append("p.specialization LIKE ?"); params.append(f"%{specialization}%")
    if q:
        clauses.append("u.full_name LIKE ?"); params.append(f"%{q}%")
    with session() as conn:
        out = rows(conn, f"SELECT u.id, u.full_name, p.professional_id, p.department_id, p.specialization, "
                         f"p.qualifications, p.employment_status FROM users u JOIN staff_profiles p ON p.user_id = u.id "
                         f"WHERE {' AND '.join(clauses)} ORDER BY p.department_id, u.full_name", params)
        for d in out:
            d["department_name"] = department_name(d["department_id"])
            d["has_hours"] = bool(conn.execute("SELECT 1 FROM doctor_availability WHERE doctor_user_id = ?",
                                               (d["id"],)).fetchone())
    return out


__all__ = ["book", "change_status", "reschedule", "free_slots", "set_availability", "staff_profile"]
