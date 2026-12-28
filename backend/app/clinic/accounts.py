"""Account creation by the single Super Admin, staff profiles, analyst subroles, the one shared
Receptionist account with per-operator PIN identification, and patient portal sign-ups.

Passwords chosen by the Super Admin are never used: every account created here gets a random
temporary password shown once, and must change it at first sign-in.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from app.clinic.common import ClinicError, department_name, departments, now_iso, rows, session, write
from app.security.passwords import hash_password, verify_password
from app.security.permissions import ANALYST_SUBROLES, CREATABLE_ROLES
from app.services import users
from app.services.users import UserError

PROF_ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9\-_/]{1,31}$")
EMPLOYMENT = {"Active", "On leave", "Inactive", "Terminated"}
SHIFTS = {"Morning", "Evening", "Night", "Rotating", "Day"}
PIN_RE = re.compile(r"^\d{4,8}$")
OPERATOR_SESSION_HOURS = 8
PIN_MAX_FAILURES = 5
PIN_LOCK_MINUTES = 15


def _prof_id(v: str, field: str) -> str:
    v = (v or "").strip().upper()
    if not PROF_ID_RE.match(v):
        raise ClinicError("IDs are 2–32 letters, digits, '-', '_' or '/'.", field=field)
    return v


def create_account(admin: dict, body: dict) -> tuple[dict, str]:
    role = (body.get("role") or "").upper()
    if role == "ADMIN":
        raise ClinicError("There is exactly one Super Admin; additional administrator accounts cannot be created.",
                          status=403, field="role")
    if role not in CREATABLE_ROLES:
        raise ClinicError("Choose a role: " + ", ".join(CREATABLE_ROLES) + ".", field="role")
    profile = None
    dept = body.get("department_id") or None
    if role in {"DOCTOR", "NURSE"}:
        if not dept or dept not in departments():
            raise ClinicError("Choose the department.", field="department_id")
        status = body.get("employment_status") or "Active"
        if status not in EMPLOYMENT:
            raise ClinicError("Employment status must be one of: " + ", ".join(sorted(EMPLOYMENT)), field="employment_status")
        shift = body.get("shift") or None
        if role == "NURSE" and shift not in SHIFTS:
            raise ClinicError("Choose the nurse's shift.", field="shift")
        if role == "DOCTOR" and len((body.get("specialization") or "").strip()) < 2:
            raise ClinicError("Enter the doctor's specialization.", field="specialization")
        profile = {"kind": role, "professional_id": _prof_id(body.get("professional_id"), "professional_id"),
                   "department_id": dept, "specialization": (body.get("specialization") or "").strip()[:100] or None,
                   "qualifications": (body.get("qualifications") or "").strip()[:300] or None, "shift": shift,
                   "employment_status": status,
                   "hospital_doctor_id": (body.get("hospital_doctor_id") or "").strip().upper() or None}
    sub = body.get("analyst_subrole") or None
    if role == "ANALYST" and sub not in ANALYST_SUBROLES:
        raise ClinicError("Choose the analyst subrole.", field="analyst_subrole")
    patient_id = None
    if role == "PATIENT":
        from app.clinic.patients import resolve
        patient_id = (body.get("patient_id") or "").strip()
        p = resolve(patient_id)
        if not p or p.get("is_temporary") or p.get("linked_patient_id"):
            raise ClinicError("Link the account to the patient's verified permanent ID.", field="patient_id")
        if p.get("source") == "registered" and not p.get("identity_verified"):
            raise ClinicError("Verify the patient's identity before creating a portal account.", field="patient_id")
    temp = users.generate_temporary_password()
    db_user = None
    try:
        with write() as conn:
            if profile and conn.execute("SELECT 1 FROM staff_profiles WHERE professional_id = ?",
                                        (profile["professional_id"],)).fetchone():
                raise ClinicError(f"{profile['professional_id']} is already used by another account.", status=409,
                                  field="professional_id")
            db_user = users.create_user(
                body.get("full_name", ""), body.get("email", ""), temp, role, source="admin", created_by=admin["id"],
                must_change_password=True, employee_id=profile["professional_id"] if profile else
                (users.validate_employee_id(body["employee_id"]) if body.get("employee_id") else None),
                department=department_name(dept) if dept else None,
                designation=(profile or {}).get("specialization") or (ANALYST_SUBROLES.get(sub) if sub else None),
                username=body.get("username"), phone=body.get("phone"), analyst_subrole=sub if role == "ANALYST" else None,
                patient_id=patient_id, conn=conn)
            if profile:
                conn.execute("INSERT INTO staff_profiles (user_id, kind, professional_id, hospital_doctor_id, department_id,"
                             " specialization, qualifications, shift, employment_status) VALUES (?,?,?,?,?,?,?,?,?)",
                             (db_user["id"], profile["kind"], profile["professional_id"], profile["hospital_doctor_id"],
                              profile["department_id"], profile["specialization"], profile["qualifications"],
                              profile["shift"], profile["employment_status"]))
    except UserError as e:
        raise ClinicError(str(e), status=e.status, field=e.field) from e
    return account(db_user["id"]), temp


def account(user_id: int) -> dict:
    u = users.get_user(user_id)
    if not u:
        raise ClinicError("Account not found.", status=404)
    with session() as conn:
        p = conn.execute("SELECT * FROM staff_profiles WHERE user_id = ?", (user_id,)).fetchone()
    u["profile"] = dict(p) if p else None
    if u["profile"]:
        u["profile"]["department_name"] = department_name(u["profile"]["department_id"])
    u["analyst_subrole_label"] = ANALYST_SUBROLES.get(u.get("analyst_subrole") or "")
    return u


def update_profile(user_id: int, body: dict) -> dict:
    with write() as conn:
        p = conn.execute("SELECT * FROM staff_profiles WHERE user_id = ?", (user_id,)).fetchone()
        if not p:
            raise ClinicError("This account has no clinical staff profile.", status=404)
        sets, params = [], []
        if body.get("department_id") is not None:
            if body["department_id"] not in departments():
                raise ClinicError("Choose a valid department.", field="department_id")
            sets.append("department_id = ?"); params.append(body["department_id"])
        if body.get("specialization") is not None:
            sets.append("specialization = ?"); params.append(body["specialization"].strip()[:100] or None)
        if body.get("qualifications") is not None:
            sets.append("qualifications = ?"); params.append(body["qualifications"].strip()[:300] or None)
        if body.get("shift") is not None:
            if body["shift"] not in SHIFTS:
                raise ClinicError("Unknown shift.", field="shift")
            sets.append("shift = ?"); params.append(body["shift"])
        if body.get("employment_status") is not None:
            if body["employment_status"] not in EMPLOYMENT:
                raise ClinicError("Unknown employment status.", field="employment_status")
            sets.append("employment_status = ?"); params.append(body["employment_status"])
        if sets:
            conn.execute(f"UPDATE staff_profiles SET {', '.join(sets)}, updated_at = ? WHERE user_id = ?",
                         (*params, now_iso(), user_id))
            if body.get("department_id"):
                conn.execute("UPDATE users SET department = ? WHERE id = ?", (department_name(body["department_id"]), user_id))
    return account(user_id)


def activity(user_id: int, limit: int = 50) -> list[dict]:
    with session() as conn:
        return rows(conn, "SELECT id, ts, action, outcome, target, details FROM audit_events WHERE actor_user_id = ? "
                          "ORDER BY id DESC LIMIT ?", (user_id, limit))


# --------------------------------------------------------------------------- reception operators
def create_operator(admin: dict, staff_identifier: str, full_name: str, pin: str) -> dict:
    sid = _prof_id(staff_identifier, "staff_identifier")
    name = re.sub(r"\s+", " ", (full_name or "").strip())
    if len(name) < 2:
        raise ClinicError("Enter the operator's name.", field="full_name")
    if not PIN_RE.match(pin or "") or len(set(pin)) == 1 or pin in "0123456789" or pin in "9876543210":
        raise ClinicError("The PIN must be 4–8 digits and not trivial (e.g. 1111 or 1234).", field="pin")
    with write() as conn:
        if conn.execute("SELECT 1 FROM reception_operators WHERE staff_identifier = ?", (sid,)).fetchone():
            raise ClinicError("An operator with this staff identifier exists.", status=409, field="staff_identifier")
        oid = conn.execute("INSERT INTO reception_operators (staff_identifier, full_name, pin_hash, created_by) "
                           "VALUES (?,?,?,?)", (sid, name, hash_password(pin), admin["id"])).lastrowid
    return {"id": oid, "staff_identifier": sid, "full_name": name, "is_active": 1}


def list_operators() -> list[dict]:
    with session() as conn:
        return rows(conn, "SELECT id, staff_identifier, full_name, is_active, failed_attempts, locked_until, created_at "
                          "FROM reception_operators ORDER BY full_name")


def set_operator(admin: dict, operator_id: int, *, is_active: bool | None = None, pin: str | None = None) -> dict:
    with write() as conn:
        if not conn.execute("SELECT 1 FROM reception_operators WHERE id = ?", (operator_id,)).fetchone():
            raise ClinicError("Operator not found.", status=404)
        if is_active is not None:
            conn.execute("UPDATE reception_operators SET is_active = ? WHERE id = ?", (int(is_active), operator_id))
        if pin is not None:
            if not PIN_RE.match(pin) or len(set(pin)) == 1:
                raise ClinicError("The PIN must be 4–8 digits and not trivial.", field="pin")
            conn.execute("UPDATE reception_operators SET pin_hash = ?, failed_attempts = 0, locked_until = NULL WHERE id = ?",
                         (hash_password(pin), operator_id))
    return next(o for o in list_operators() if o["id"] == operator_id)


def verify_operator(staff_identifier: str, pin: str) -> dict:
    sid = (staff_identifier or "").strip().upper()
    now = datetime.now(timezone.utc)
    with write() as conn:
        op = conn.execute("SELECT * FROM reception_operators WHERE staff_identifier = ?", (sid,)).fetchone()
        if not op or not op["is_active"]:
            # 403, not 401: a wrong PIN must not look like an expired session of the shared account.
            raise ClinicError("Unknown or inactive staff identifier.", status=403)
        if op["locked_until"] and op["locked_until"] > now.isoformat():
            raise ClinicError("Too many wrong PINs. Try again later or ask the Super Admin to reset the PIN.", status=429)
        if not verify_password(op["pin_hash"], pin or ""):
            fails = op["failed_attempts"] + 1
            locked = (now + timedelta(minutes=PIN_LOCK_MINUTES)).isoformat() if fails >= PIN_MAX_FAILURES else None
            conn.execute("UPDATE reception_operators SET failed_attempts = ?, locked_until = ? WHERE id = ?",
                         (0 if locked else fails, locked, op["id"]))
            raise ClinicError("Incorrect PIN.", status=403)
        conn.execute("UPDATE reception_operators SET failed_attempts = 0, locked_until = NULL WHERE id = ?", (op["id"],))
    return {"id": op["id"], "staff_identifier": op["staff_identifier"], "full_name": op["full_name"]}


def session_operator(user: dict) -> dict | None:
    """The verified operator of a reception session (expires after OPERATOR_SESSION_HOURS)."""
    oid, at = user.get("operator_id"), user.get("operator_verified_at")
    if not oid or not at:
        return None
    if at < (datetime.now(timezone.utc) - timedelta(hours=OPERATOR_SESSION_HOURS)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"):
        return None
    with session() as conn:
        op = conn.execute("SELECT id, staff_identifier, full_name, is_active FROM reception_operators WHERE id = ?",
                          (oid,)).fetchone()
    return dict(op) if op and op["is_active"] else None


# --------------------------------------------------------------------------- patient sign-ups
def patient_signup(full: dict, *, source: str, user_id: int | None = None, operator_id: int | None = None) -> dict:
    from app.clinic.patients import _clean_dob, _clean_name, find_duplicates
    first = _clean_name(full.get("first_name", ""), "first_name")
    last = _clean_name(full.get("last_name", ""), "last_name")
    dob = _clean_dob(full.get("date_of_birth"))
    email = users.normalize_email(full.get("email", ""))
    with write() as conn:
        if conn.execute("SELECT 1 FROM patient_signups WHERE lower(email) = ? AND status = 'pending'", (email,)).fetchone():
            raise ClinicError("A portal request for this email is already pending.", status=409, field="email")
        sid = conn.execute(
            "INSERT INTO patient_signups (user_id, source, first_name, last_name, date_of_birth, phone, email,"
            " claimed_patient_id, patient_id, requested_by_operator) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (user_id, source, first, last, dob, (full.get("phone") or "").strip() or None, email,
             (full.get("claimed_patient_id") or "").strip() or None, full.get("patient_id"), operator_id)).lastrowid
    return {"id": sid, "candidates": find_duplicates(first, last, dob, full.get("phone"))}


def list_signups(status: str = "pending") -> list[dict]:
    from app.clinic.patients import find_duplicates
    with session() as conn:
        out = rows(conn, "SELECT * FROM patient_signups WHERE status = ? ORDER BY id DESC", (status,))
    for s in out:
        s["candidates"] = find_duplicates(s["first_name"], s["last_name"], s["date_of_birth"], s["phone"])
    return out


def review_signup(admin: dict, signup_id: int, *, approve: bool, patient_id: str | None, verification: str | None,
                  note: str | None) -> dict:
    """Super Admin links a verified identity to a portal account (or rejects the request)."""
    from app.clinic.patients import resolve
    with session() as conn:
        s = conn.execute("SELECT * FROM patient_signups WHERE id = ?", (signup_id,)).fetchone()
    if not s or s["status"] != "pending":
        raise ClinicError("Request not found or already reviewed.", status=404)
    temp = None
    if not approve:
        with write() as conn:
            conn.execute("UPDATE patient_signups SET status = 'rejected', review_note = ?, reviewed_by = ?, reviewed_at = ? "
                         "WHERE id = ?", ((note or "").strip()[:300] or None, admin["id"], now_iso(), signup_id))
        return {"status": "rejected"}
    if len((verification or "").strip()) < 3:
        raise ClinicError("Record how the patient's identity was verified (e.g. ID document checked at reception).",
                          field="verification")
    p = resolve((patient_id or s["patient_id"] or "").strip())
    if not p or p.get("is_temporary") or p.get("linked_patient_id"):
        raise ClinicError("Choose the patient's permanent ID.", field="patient_id")
    # The identity on the request must match the record being linked.
    if (p.get("date_of_birth") or "") != s["date_of_birth"] or \
            (p.get("last_name") or "").lower() != s["last_name"].lower():
        raise ClinicError("Name or date of birth does not match the selected patient record.", status=409,
                          field="patient_id")
    pid = p["patient_id"]
    try:
        with write() as conn:
            if s["user_id"]:
                if conn.execute("SELECT 1 FROM users WHERE patient_id = ?", (pid,)).fetchone():
                    raise ClinicError("This patient already has a portal account.", status=409)
                conn.execute("UPDATE users SET patient_id = ?, is_active = 1, updated_at = ? WHERE id = ? AND role = 'PATIENT'",
                             (pid, now_iso(), s["user_id"]))
                uid = s["user_id"]
            else:
                temp = users.generate_temporary_password()
                uid = users.create_user(f"{s['first_name']} {s['last_name']}", s["email"], temp, "PATIENT", source="admin",
                                        created_by=admin["id"], must_change_password=True, phone=s["phone"],
                                        patient_id=pid, conn=conn)["id"]
            if p.get("source") == "registered":
                conn.execute("UPDATE patient_registry SET identity_verified = 1, verification_method = ?, verified_at = ? "
                             "WHERE patient_id = ?", (verification.strip()[:200], now_iso(), pid))
            conn.execute("UPDATE patient_signups SET status = 'approved', patient_id = ?, review_note = ?, reviewed_by = ?, "
                         "reviewed_at = ? WHERE id = ?", (pid, verification.strip()[:300], admin["id"], now_iso(), signup_id))
    except UserError as e:
        raise ClinicError(str(e), status=e.status, field=e.field) from e
    return {"status": "approved", "user_id": uid, "patient_id": pid, "temporary_password": temp}
