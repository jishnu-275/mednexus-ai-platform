"""Who may see which part of a patient's record — decided here, on the server, for every request.

* Doctors and nurses see a patient's clinical record only with a **care relationship** (an active
  assignment, an emergency case assigned to them or open in their department, or — for doctors — a
  booked appointment), or with an unexpired, unrevoked **access
  grant** limited to specific record categories (referral sharing with recorded consent, or
  break-glass emergency access).
* The shared Receptionist account and the Super Admin see demographics only (administration),
  never clinical categories.
* Patients see only their own released information (``portal.py``).
* Everything else is denied. Every record view is audited with its basis.
"""

from __future__ import annotations

from app.clinic.common import ClinicError, dumps, iso_in, loads, notify_role, now_iso, rows, session, staff_profile
from app.db.appdb import get_appdb
from app.services import audit

CATEGORIES = ["demographics", "allergies", "history", "medications", "notes", "labs", "radiology", "orders",
              "vitals", "emergency"]
CLINICAL_CATEGORIES = [c for c in CATEGORIES if c != "demographics"]
# Marker added to a category set when only identity (not contact details) may be shown.
IDENTITY_ONLY = "_identity_only"
CONTACT_FIELDS = ("phone", "email", "address", "city", "attendant_name", "attendant_phone")
NON_CLINICAL = {"demographics", IDENTITY_ONLY}


def visible_categories(cats: set[str]) -> list[str]:
    """Category list for API responses and audit details (internal markers removed)."""
    return sorted(c for c in cats if c != IDENTITY_ONLY)
CATEGORY_LABELS = {"demographics": "Demographics & contacts", "allergies": "Allergies",
                   "history": "Diagnoses, admissions, procedures & discharge summaries",
                   "medications": "Medications & prescriptions", "notes": "Clinical notes & consultations",
                   "labs": "Laboratory reports", "radiology": "Radiology reports & imaging",
                   "orders": "Orders & treatment plan", "vitals": "Vital signs & observations",
                   "emergency": "Emergency visits"}
BREAK_GLASS_HOURS = 4


def validate_categories(cats) -> list[str]:
    out = sorted({c for c in (cats or []) if c in CATEGORIES})
    if not out:
        raise ClinicError("Choose at least one record category to share.", field="categories")
    return out


RECENT_CASE_HOURS = 72


def care_basis(conn, user: dict, patient_id: str) -> str | None:
    """The care relationship that gives a clinician full access to this patient, if any."""
    uid, role = user["id"], user["role"]
    if role not in {"DOCTOR", "NURSE"}:
        return None
    if conn.execute("SELECT 1 FROM patient_assignments WHERE patient_id = ? AND user_id = ? AND active = 1",
                    (patient_id, uid)).fetchone():
        return "assigned"
    prof = staff_profile(conn, uid) or {}
    col = "assigned_doctor_id" if role == "DOCTOR" else "assigned_nurse_id"
    if conn.execute(f"SELECT 1 FROM emergency_cases WHERE patient_id = ? AND status <> 'Closed' AND "
                    f"({col} = ? OR receiving_department_id = ?)",
                    (patient_id, uid, prof.get("department_id") or "\0")).fetchone():
        return "emergency case"
    # The doctor/nurse who treated a now-closed case keep access for a short window to complete
    # documentation (discharge notes, late entries). Department colleagues do not.
    if conn.execute(f"SELECT 1 FROM emergency_cases WHERE patient_id = ? AND status = 'Closed' AND {col} = ? "
                    f"AND closed_at > ?", (patient_id, uid, iso_in(hours=-RECENT_CASE_HOURS))).fetchone():
        return "recent emergency case"
    if role == "DOCTOR":
        if conn.execute("SELECT 1 FROM scheduled_appointments WHERE patient_id = ? AND doctor_user_id = ? AND "
                        "status NOT IN ('Cancelled','Rescheduled')", (patient_id, uid)).fetchone():
            return "appointment"
    # Having written in the record before is deliberately NOT a care relationship: access obtained
    # through a referral or break-glass must end when that grant expires or is revoked.
    return None


def active_grants(conn, user: dict, patient_id: str) -> list[dict]:
    prof = staff_profile(conn, user["id"]) or {}
    found = rows(conn, "SELECT * FROM access_grants WHERE patient_id = ? AND revoked_at IS NULL AND expires_at > ? "
                       "AND (grantee_user_id = ? OR (grantee_user_id IS NULL AND grantee_department_id = ?))",
                 (patient_id, now_iso(), user["id"], prof.get("department_id") or "\0"))
    for g in found:
        g["categories"] = loads(g["categories"], [])
    return found


def allowed_categories(user: dict, patient_id: str, conn=None) -> tuple[set[str], str | None]:
    """(categories the user may see, basis) — empty set when there is no access at all."""
    own = conn is None
    c = get_appdb().connect() if own else conn
    try:
        role = user["role"]
        if role in {"RECEPTIONIST", "ADMIN"}:
            return {"demographics"}, "administrative"
        if role == "PATIENT":
            return (set(CATEGORIES), "self") if user.get("patient_id") == patient_id else (set(), None)
        if role not in {"DOCTOR", "NURSE"}:
            return set(), None
        basis = care_basis(c, user, patient_id)
        if basis:
            return set(CATEGORIES), basis
        cats: set[str] = set()
        sources = []
        for g in active_grants(c, user, patient_id):
            cats.update(CATEGORIES if "all" in g["categories"] else g["categories"])
            sources.append(f"{g['source'].replace('_', '-')} {g['source_id'] or ''}".strip())
        if cats:
            if "demographics" not in cats:
                # Identity (name, date of birth, sex) is always needed to identify the patient safely;
                # contact details stay hidden unless "Demographics & contacts" was actually shared.
                cats.add(IDENTITY_ONLY)
            cats.add("demographics")
            return cats, "; ".join(sorted(set(sources)))
        return set(), None
    finally:
        if own:
            c.close()


def require(user: dict, patient_id: str, category: str = "demographics", conn=None) -> str:
    cats, basis = allowed_categories(user, patient_id, conn)
    if category not in cats:
        raise ClinicError("You do not have access to this part of the patient's record. Clinical records are "
                          "available to the patient's care team, through an authorised referral, or through "
                          "audited emergency (break-glass) access.", status=403)
    return basis or ""


def require_care(user: dict, patient_id: str, conn) -> str:
    """Writing to the record needs a care relationship (a referral grant can be read-only)."""
    basis = care_basis(conn, user, patient_id)
    if basis:
        return basis
    if any(g["source"] in {"referral", "break_glass"} for g in active_grants(conn, user, patient_id)) \
            and user["role"] == "DOCTOR":
        return "authorised referral / emergency access"
    raise ClinicError("Only the patient's care team can add to this record.", status=403)


def log_view(user: dict, patient_id: str, categories, basis: str | None, ip: str | None, what: str = "record"):
    audit.record("CLINICAL_RECORD_VIEW", "success", user=user, ip=ip, target=f"patient:{patient_id}",
                 details={"what": what, "categories": visible_categories(set(categories)), "basis": basis})


def accessible_patient_ids(user: dict) -> set[str]:
    """Every patient the user may open right now (care relationship or active grant). Used to scope the
    hospital-wide patient search, chart and inpatient census to the user's own patients."""
    if user["role"] not in {"DOCTOR", "NURSE"}:
        return set()
    uid = user["id"]
    with get_appdb().session() as conn:
        dept = (staff_profile(conn, uid) or {}).get("department_id") or "\0"
        col = "assigned_doctor_id" if user["role"] == "DOCTOR" else "assigned_nurse_id"
        ids = {r[0] for r in conn.execute("SELECT patient_id FROM patient_assignments WHERE user_id = ? AND active = 1",
                                          (uid,))}
        ids |= {r[0] for r in conn.execute(f"SELECT patient_id FROM emergency_cases WHERE status <> 'Closed' AND "
                                           f"({col} = ? OR receiving_department_id = ?)", (uid, dept))}
        ids |= {r[0] for r in conn.execute(f"SELECT patient_id FROM emergency_cases WHERE status = 'Closed' AND {col} = ? "
                                           f"AND closed_at > ?", (uid, iso_in(hours=-RECENT_CASE_HOURS)))}
        if user["role"] == "DOCTOR":
            ids |= {r[0] for r in conn.execute("SELECT patient_id FROM scheduled_appointments WHERE doctor_user_id = ? "
                                               "AND status NOT IN ('Cancelled','Rescheduled')", (uid,))}
        ids |= {r[0] for r in conn.execute(
            "SELECT patient_id FROM access_grants WHERE revoked_at IS NULL AND expires_at > ? AND "
            "(grantee_user_id = ? OR (grantee_user_id IS NULL AND grantee_department_id = ?))", (now_iso(), uid, dept))}
    return ids


def _sql_list(ids: set[str]) -> str:
    return ", ".join("'" + i.replace("'", "''") + "'" for i in sorted(ids))


def patient_link(table, catalog) -> tuple[str, str | None, str | None] | None:
    """How rows of a hospital table belong to a patient: ("direct", None, None) for a patient_id column,
    or ("via", local_column, parent_table) through a foreign key to a table that has one."""
    if table.column("patient_id"):
        return ("direct", None, None)
    for c in table.columns:
        if c.references:
            parent = catalog.get(c.references[0])
            if parent is not None and parent.column("patient_id") and parent.name != table.name:
                return ("via", c.name, parent.name)
    return None


def care_scoped(policy, user: dict, catalog, listings_only: bool = False):
    """For doctors and nurses, restrict every patient-linked table to the patients in their care.
    Record pages use it for every read; Query Studio uses ``listings_only`` so that only answers that
    return individual records are limited, while counts and breakdowns stay hospital-wide."""
    target = policy.listing_row_filters if listings_only else policy.extra_row_filters
    if user["role"] not in {"DOCTOR", "NURSE"}:
        return policy
    ids = accessible_patient_ids(user)
    in_list = f"IN ({_sql_list(ids)})" if ids else None
    for t in catalog.tables.values():
        if not policy.can_read_table(t.name):
            continue
        link = patient_link(t, catalog)
        if link is None:
            continue
        if in_list is None:
            cond = "0"
        elif link[0] == "direct":
            cond = f'"patient_id" {in_list}'
        else:
            parent = catalog.get(link[2])
            cond = (f'"{link[1]}" IN (SELECT "{parent.primary_key}" FROM "{parent.name}" '
                    f'WHERE "patient_id" {in_list})')
        target[t.name] = cond
    return policy


# --------------------------------------------------------------------------- grants
def create_grant(conn, *, patient_id: str, categories: list[str], purpose: str, source: str, expires_at: str,
                 granted_by: int, grantee_user_id: int | None = None, grantee_department_id: str | None = None,
                 source_id: str | None = None, consent_id: int | None = None) -> int:
    if not grantee_user_id and not grantee_department_id:
        raise ClinicError("A grant needs a receiving doctor or department.")
    cur = conn.execute(
        "INSERT INTO access_grants (patient_id, grantee_user_id, grantee_department_id, categories, purpose, source,"
        " source_id, consent_id, granted_by, expires_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (patient_id, grantee_user_id, grantee_department_id, dumps(categories), purpose[:300], source, source_id,
         consent_id, granted_by, expires_at))
    return cur.lastrowid


def break_glass(user: dict, patient_id: str, justification: str, ip: str | None) -> dict:
    if user["role"] != "DOCTOR":
        raise ClinicError("Only doctors can use emergency access.", status=403)
    text = (justification or "").strip()
    if len(text) < 20:
        raise ClinicError("Give a clinical justification of at least 20 characters.", field="justification")
    from app.clinic.patients import resolve
    if not resolve(patient_id):
        raise ClinicError("Patient not found.", status=404)
    with session() as conn:
        expires = iso_in(hours=BREAK_GLASS_HOURS)
        gid = create_grant(conn, patient_id=patient_id, categories=["all"], purpose="Emergency access: " + text,
                           source="break_glass", expires_at=expires, granted_by=user["id"], grantee_user_id=user["id"],
                           source_id=f"BG-{user['id']}")
        notify_role(conn, "ADMIN", "break_glass", "Emergency (break-glass) record access",
                    f"{user['full_name']} opened patient {patient_id}'s record. Justification: {text[:300]}",
                    patient_id=patient_id, priority="high", ref=f"grant:{gid}")
    audit.record("BREAK_GLASS", "success", user=user, ip=ip, target=f"patient:{patient_id}",
                 details={"justification": text[:500], "grant_id": gid, "expires_at": expires,
                          "categories": ["all"]})
    return {"grant_id": gid, "expires_at": expires,
            "message": f"Emergency access granted for {BREAK_GLASS_HOURS} hours. Every view is audited and the "
                       "compliance administrator has been notified."}


def revoke_grant(user: dict, grant_id: int, reason: str, ip: str | None) -> dict:
    with session() as conn:
        g = conn.execute("SELECT * FROM access_grants WHERE id = ?", (grant_id,)).fetchone()
        if not g:
            raise ClinicError("Grant not found.", status=404)
        allowed = user["role"] == "ADMIN" or g["granted_by"] == user["id"] or \
            (user["role"] == "PATIENT" and user.get("patient_id") == g["patient_id"])
        if not allowed:
            raise ClinicError("Only the doctor who shared the record, the patient or the Super Admin can revoke it.",
                              status=403)
        if g["revoked_at"]:
            raise ClinicError("This access was already revoked.", status=409)
        conn.execute("UPDATE access_grants SET revoked_at = ?, revoked_by = ?, revoke_reason = ? WHERE id = ?",
                     (now_iso(), user["id"], (reason or "").strip()[:300] or None, grant_id))
    audit.record("ACCESS_REVOKE", "success", user=user, ip=ip, target=f"patient:{g['patient_id']}",
                 details={"grant_id": grant_id, "reason": reason})
    return {"revoked": True}


def renew_grant(user: dict, grant_id: int, days: int, ip: str | None) -> dict:
    if not 1 <= days <= 90:
        raise ClinicError("Renew for 1–90 days.", field="days")
    with session() as conn:
        g = conn.execute("SELECT * FROM access_grants WHERE id = ?", (grant_id,)).fetchone()
        if not g:
            raise ClinicError("Grant not found.", status=404)
        if g["granted_by"] != user["id"] or g["source"] != "referral":
            raise ClinicError("Only the referring doctor can renew referral access.", status=403)
        if g["revoked_at"]:
            raise ClinicError("Revoked access cannot be renewed; create a new referral.", status=409)
        consent = conn.execute("SELECT withdrawn_at FROM patient_consents WHERE id = ?", (g["consent_id"],)).fetchone()
        if consent and consent["withdrawn_at"]:
            raise ClinicError("The patient withdrew consent; access cannot be renewed.", status=409)
        expires = iso_in(days=days)
        conn.execute("UPDATE access_grants SET expires_at = ? WHERE id = ?", (expires, grant_id))
    audit.record("ACCESS_RENEW", "success", user=user, ip=ip, target=f"patient:{g['patient_id']}",
                 details={"grant_id": grant_id, "expires_at": expires})
    return {"expires_at": expires}


def grants_for_patient(conn, patient_id: str) -> list[dict]:
    out = rows(conn, "SELECT g.*, u.full_name AS grantee_name FROM access_grants g LEFT JOIN users u "
                     "ON u.id = g.grantee_user_id WHERE g.patient_id = ? ORDER BY g.id DESC", (patient_id,))
    now = now_iso()
    for g in out:
        g["categories"] = loads(g["categories"], [])
        g["state"] = "revoked" if g["revoked_at"] else "expired" if g["expires_at"] <= now else "active"
    return out
