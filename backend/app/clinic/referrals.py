"""Specialist referrals and controlled record sharing.

A referral always records the patient's consent (or the legal basis), the receiving doctor or
department, the record categories shared, the purpose and an expiry. It creates an access grant
limited to exactly that; the receiving doctor reads the same central record (nothing is copied) and
adds their own consultation to the same timeline. Expiry, revocation or consent withdrawal ends the
access — the records themselves are never deleted.
"""

from __future__ import annotations

from app.clinic import access
from app.clinic.access import validate_categories
from app.clinic.care import _message
from app.clinic.common import (ClinicError, department_name, dumps, iso_in, loads, next_id, notify, notify_role, now_iso,
                               require_department, rows, session, staff_profile, write)
from app.clinic.patients import require_patient
from app.services import audit

DEFAULT_DAYS = 30


def create(user: dict, body: dict, ip: str | None) -> dict:
    if user["role"] != "DOCTOR":
        raise ClinicError("Only doctors create referrals.", status=403)
    patient = require_patient((body.get("patient_id") or "").strip())
    pid = patient["patient_id"]
    to_dept = require_department(body.get("to_department_id"), "to_department_id")
    reason = (body.get("reason") or "").strip()
    if len(reason) < 5:
        raise ClinicError("Give the referral reason.", field="reason")
    urgency = body.get("urgency") or "routine"
    if urgency not in {"routine", "urgent", "emergency"}:
        raise ClinicError("Urgency must be routine, urgent or emergency.", field="urgency")
    cats = validate_categories(body.get("categories"))
    days = int(body.get("access_days") or DEFAULT_DAYS)
    if not 1 <= days <= 90:
        raise ClinicError("Access can be granted for 1–90 days.", field="access_days")
    consent = body.get("consent") or {}
    method = consent.get("method")
    if method not in {"verbal", "written", "portal", "legal_basis"}:
        raise ClinicError("Record the patient's consent (verbal, written, portal) or the legal basis for sharing.",
                          field="consent")
    given_by = (consent.get("given_by") or "").strip()
    if method == "legal_basis" and len((consent.get("legal_basis") or "").strip()) < 5:
        raise ClinicError("Describe the legal basis for sharing without consent.", field="legal_basis")
    if method != "legal_basis" and len(given_by) < 2:
        raise ClinicError("Who gave consent (the patient, or their guardian/attendant)?", field="given_by")
    to_user = body.get("to_user_id")
    with write() as conn:
        # The referring doctor must be treating the patient (or hold access themselves).
        access.require(user, pid, "history", conn)
        if to_user:
            t = conn.execute("SELECT u.id, u.full_name, u.is_active, u.suspended, p.department_id FROM users u JOIN "
                             "staff_profiles p ON p.user_id = u.id WHERE u.id = ? AND u.role = 'DOCTOR'", (to_user,)).fetchone()
            if not t or not t["is_active"] or t["suspended"]:
                raise ClinicError("Choose an active receiving doctor.", field="to_user_id")
            if t["department_id"] != to_dept:
                raise ClinicError("The receiving doctor is not in the selected department.", field="to_user_id")
            if t["id"] == user["id"]:
                raise ClinicError("You cannot refer a patient to yourself.", field="to_user_id")
        rid = next_id(conn, "referral", "REF-", 6)
        purpose = f"Referral {rid} to {department_name(to_dept)}: {reason[:200]}"
        expires = iso_in(days=days)
        cid = conn.execute(
            "INSERT INTO patient_consents (patient_id, recipient_user_id, recipient_department_id, categories, purpose,"
            " method, given_by, legal_basis, recorded_by, expires_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (pid, to_user, to_dept, dumps(cats), purpose, method, given_by or "n/a",
             (consent.get("legal_basis") or "").strip()[:300] or None, user["id"], expires)).lastrowid
        prof = staff_profile(conn, user["id"]) or {}
        conn.execute("INSERT INTO clinical_referrals (referral_id, patient_id, from_user_id, from_department_id, to_user_id,"
                     " to_department_id, reason, urgency, handover_summary, shared_categories, shared_items, consent_id)"
                     " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (rid, pid, user["id"], prof.get("department_id"), to_user, to_dept, reason[:1000], urgency,
                      (body.get("handover_summary") or "").strip()[:4000] or None, dumps(cats),
                      dumps(body.get("shared_items") or []), cid))
        gid = access.create_grant(conn, patient_id=pid, categories=cats, purpose=purpose, source="referral",
                                  expires_at=expires, granted_by=user["id"], grantee_user_id=to_user,
                                  grantee_department_id=None if to_user else to_dept, source_id=rid, consent_id=cid)
        title = f"{'URGENT ' if urgency != 'routine' else ''}Incoming referral {rid}"
        text = f"From {user['full_name']}: {reason[:200]}"
        if to_user:
            notify(conn, [to_user], "referral_new", title, text, patient_id=pid, ref=rid, link="/referrals",
                   priority="high" if urgency != "routine" else "normal")
        else:
            notify_role(conn, "DOCTOR", "referral_new", title, text, department_id=to_dept, patient_id=pid, ref=rid,
                        link="/referrals")
    audit.record("RECORD_SHARE", "success", user=user, ip=ip, target=f"patient:{pid}",
                 details={"referral_id": rid, "to_user_id": to_user, "to_department": to_dept, "categories": cats,
                          "consent_method": method, "expires_at": expires, "grant_id": gid})
    return get(user, rid)


def _ref(conn, rid: str) -> dict:
    r = conn.execute("SELECT * FROM clinical_referrals WHERE referral_id = ?", (rid,)).fetchone()
    if not r:
        raise ClinicError("Referral not found.", status=404)
    return dict(r)


def _is_receiver(conn, user: dict, r: dict) -> bool:
    if user["role"] != "DOCTOR":
        return False
    if r["to_user_id"]:
        return r["to_user_id"] == user["id"] or r["accepted_by"] == user["id"]
    return (staff_profile(conn, user["id"]) or {}).get("department_id") == r["to_department_id"]


def get(user: dict, rid: str) -> dict:
    with session() as conn:
        r = _ref(conn, rid)
        sender = r["from_user_id"] == user["id"]
        if not (sender or _is_receiver(conn, user, r) or user["role"] == "RECEPTIONIST"):
            raise ClinicError("This referral is not addressed to you.", status=403)
        r["shared_categories"] = loads(r["shared_categories"], [])
        r["shared_items"] = loads(r["shared_items"], [])
        r["to_department_name"] = department_name(r["to_department_id"])
        r["from_department_name"] = department_name(r["from_department_id"])
        for k, col in (("from_name", "from_user_id"), ("to_name", "to_user_id"), ("accepted_by_name", "accepted_by")):
            u = conn.execute("SELECT full_name FROM users WHERE id = ?", (r[col],)).fetchone() if r[col] else None
            r[k] = u[0] if u else None
        consent = conn.execute("SELECT * FROM patient_consents WHERE id = ?", (r["consent_id"],)).fetchone()
        r["consent"] = dict(consent) if consent else None
        r["grants"] = [g for g in access.grants_for_patient(conn, r["patient_id"]) if g["source_id"] == rid]
        if user["role"] == "RECEPTIONIST":
            # Scheduling only: no clinical content.
            r = {k: r[k] for k in ("referral_id", "patient_id", "status", "urgency", "to_department_id",
                                   "to_department_name", "to_user_id", "to_name", "accepted_by", "accepted_by_name",
                                   "appointment_id", "created_at")}
    from app.clinic.patients import resolve
    r["patient_name"] = (resolve(r["patient_id"]) or {}).get("full_name")
    return r


def respond(user: dict, rid: str, action: str, note: str | None, ip: str | None) -> dict:
    """accept | reject | request_info | complete — by the receiving doctor."""
    note = (note or "").strip()
    with write() as conn:
        r = _ref(conn, rid)
        if not _is_receiver(conn, user, r):
            raise ClinicError("Only the receiving doctor can respond to this referral.", status=403)
        if r["status"] in {"Rejected", "Completed", "Cancelled"}:
            raise ClinicError(f"This referral is {r['status'].lower()}.", status=409)
        if action == "accept":
            conn.execute("UPDATE clinical_referrals SET status = 'Accepted', accepted_by = ?, to_user_id = COALESCE(to_user_id, ?),"
                         " response = ?, updated_at = ? WHERE referral_id = ?",
                         (user["id"], user["id"], note or None, now_iso(), rid))
            if not r["to_user_id"]:
                # A department-level share becomes a share with the doctor who took the referral.
                g = conn.execute("SELECT * FROM access_grants WHERE source_id = ? AND grantee_user_id IS NULL AND "
                                 "revoked_at IS NULL", (rid,)).fetchone()
                if g:
                    conn.execute("UPDATE access_grants SET revoked_at = ?, revoked_by = ?, revoke_reason = ? WHERE id = ?",
                                 (now_iso(), user["id"], "accepted by a specific doctor", g["id"]))
                    access.create_grant(conn, patient_id=r["patient_id"], categories=loads(g["categories"], []),
                                        purpose=g["purpose"], source="referral", expires_at=g["expires_at"],
                                        granted_by=r["from_user_id"], grantee_user_id=user["id"], source_id=rid,
                                        consent_id=g["consent_id"])
            status = "Accepted"
        elif action == "reject":
            if len(note) < 5:
                raise ClinicError("Give a reason for rejecting the referral.", field="note")
            conn.execute("UPDATE clinical_referrals SET status = 'Rejected', response = ?, updated_at = ? WHERE referral_id = ?",
                         (note, now_iso(), rid))
            conn.execute("UPDATE access_grants SET revoked_at = ?, revoked_by = ?, revoke_reason = 'referral rejected' "
                         "WHERE source_id = ? AND revoked_at IS NULL", (now_iso(), user["id"], rid))
            status = "Rejected"
        elif action == "request_info":
            if len(note) < 5:
                raise ClinicError("What information do you need?", field="note")
            conn.execute("UPDATE clinical_referrals SET status = 'Information requested', updated_at = ? WHERE referral_id = ?",
                         (now_iso(), rid))
            status = "Information requested"
        elif action == "complete":
            conn.execute("UPDATE clinical_referrals SET status = 'Completed', response = COALESCE(?, response), "
                         "updated_at = ? WHERE referral_id = ?", (note or None, now_iso(), rid))
            status = "Completed"
        else:
            raise ClinicError("Unknown action.")
        _message(conn, user, r["from_user_id"], r["patient_id"], "info_request" if action == "request_info" else "response",
                 f"Referral {rid}: {status}", note or status, referral_id=rid)
    audit.record("REFERRAL_" + action.upper(), "success", user=user, ip=ip, target=f"referral:{rid}")
    return get(user, rid)


def cancel(user: dict, rid: str, reason: str, ip: str | None) -> dict:
    with write() as conn:
        r = _ref(conn, rid)
        if r["from_user_id"] != user["id"]:
            raise ClinicError("Only the referring doctor can cancel a referral.", status=403)
        if r["status"] in {"Completed", "Cancelled", "Rejected"}:
            raise ClinicError(f"This referral is {r['status'].lower()}.", status=409)
        conn.execute("UPDATE clinical_referrals SET status = 'Cancelled', response = ?, updated_at = ? WHERE referral_id = ?",
                     ((reason or "").strip()[:300] or None, now_iso(), rid))
        conn.execute("UPDATE access_grants SET revoked_at = ?, revoked_by = ?, revoke_reason = 'referral cancelled' "
                     "WHERE source_id = ? AND revoked_at IS NULL", (now_iso(), user["id"], rid))
    audit.record("REFERRAL_CANCEL", "success", user=user, ip=ip, target=f"referral:{rid}")
    return {"cancelled": True}


def withdraw_consent(user: dict, consent_id: int, ip: str | None) -> dict:
    """The patient (portal) or the doctor who recorded it withdraws consent; linked access ends now."""
    with write() as conn:
        c = conn.execute("SELECT * FROM patient_consents WHERE id = ?", (consent_id,)).fetchone()
        if not c:
            raise ClinicError("Consent not found.", status=404)
        if not ((user["role"] == "PATIENT" and user.get("patient_id") == c["patient_id"]) or c["recorded_by"] == user["id"]):
            raise ClinicError("Only the patient or the doctor who recorded the consent can withdraw it.", status=403)
        if c["withdrawn_at"]:
            raise ClinicError("Consent was already withdrawn.", status=409)
        if c["method"] == "legal_basis":
            raise ClinicError("This sharing is based on a legal obligation, not consent; contact the hospital.", status=409)
        conn.execute("UPDATE patient_consents SET withdrawn_at = ?, withdrawn_by = ? WHERE id = ?",
                     (now_iso(), user["id"], consent_id))
        n = conn.execute("UPDATE access_grants SET revoked_at = ?, revoked_by = ?, revoke_reason = 'consent withdrawn' "
                         "WHERE consent_id = ? AND revoked_at IS NULL", (now_iso(), user["id"], consent_id)).rowcount
    audit.record("CONSENT_WITHDRAW", "success", user=user, ip=ip, target=f"patient:{c['patient_id']}",
                 details={"consent_id": consent_id, "grants_revoked": n})
    return {"withdrawn": True, "access_revoked": n}


def lists(user: dict) -> dict:
    with session() as conn:
        dept = (staff_profile(conn, user["id"]) or {}).get("department_id") or "\0"
        incoming = rows(conn, "SELECT referral_id FROM clinical_referrals WHERE to_user_id = ? OR accepted_by = ? OR "
                              "(to_user_id IS NULL AND to_department_id = ?) ORDER BY created_at DESC",
                        (user["id"], user["id"], dept))
        outgoing = rows(conn, "SELECT referral_id FROM clinical_referrals WHERE from_user_id = ? ORDER BY created_at DESC",
                        (user["id"],))
    return {"incoming": [get(user, r["referral_id"]) for r in incoming[:100]],
            "outgoing": [get(user, r["referral_id"]) for r in outgoing[:100]]}
