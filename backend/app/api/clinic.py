"""HTTP API for the clinical workflows. Capability checks happen here; patient-level access, document
types, order rules and corrections are enforced in ``app.clinic`` services."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.clinic import access, accounts, assist, care, emergency, patients, portal, referrals, scheduling
from app.clinic.common import ClinicError, department_name, departments, rows, session, staff_profile
from app.security.deps import client_ip, current_user, require
from app.security.permissions import ANALYST_SUBROLES, CREATABLE_ROLES, ROLE_LABELS
from app.security.sessions import list_user_sessions, revoke_user_sessions, set_session_operator
from app.services import audit, users
from app.services.users import UserError

router = APIRouter(prefix="/api", tags=["clinical"])
Body = dict[str, Any]


class AnyIn(BaseModel):
    model_config = {"extra": "allow"}


def signed_in(user: dict = Depends(current_user)) -> dict:
    """Any signed-in account, but never during a forced password change (temporary passwords)."""
    if user.get("must_change_password"):
        raise HTTPException(403, "You must change your temporary password first.")
    return user


def _b(body: AnyIn | None) -> Body:
    return body.model_dump() if body is not None else {}


def _user_err(e: UserError):
    return HTTPException(e.status, {"message": str(e), "field": e.field})


# =========================================================================== reference data
@router.get("/clinic/reference")
def reference(user: dict = Depends(signed_in)):
    return {"departments": [{"id": k, "name": v} for k, v in departments().items()],
            "categories": [{"id": c, "label": access.CATEGORY_LABELS[c]} for c in access.CATEGORIES],
            "triage_protocol": emergency.TRIAGE_PROTOCOL, "dispositions": sorted(emergency.DISPOSITIONS),
            "doctor_doc_types": sorted(care.DOCTOR_DOC_TYPES), "nurse_doc_types": sorted(care.NURSE_DOC_TYPES),
            "nurse_procedures": sorted(care.NURSE_PROCEDURES), "analyst_subroles": ANALYST_SUBROLES,
            "roles": [{"value": r, "label": ROLE_LABELS[r]} for r in CREATABLE_ROLES],
            "shifts": sorted(accounts.SHIFTS), "employment_statuses": sorted(accounts.EMPLOYMENT)}


# =========================================================================== Super Admin: accounts
@router.get("/admin/accounts")
def list_accounts(_: dict = Depends(require("users.manage"))):
    with session() as conn:
        profiles = {r["user_id"]: r for r in rows(conn, "SELECT * FROM staff_profiles")}
    out = []
    for u in users.list_users():
        p = profiles.get(u["id"])
        if p:
            p["department_name"] = department_name(p["department_id"])
        out.append({**u, "role_label": ROLE_LABELS[u["role"]], "profile": p,
                    "analyst_subrole_label": ANALYST_SUBROLES.get(u.get("analyst_subrole") or ""),
                    "protected": u["role"] == "ADMIN"})
    return {"accounts": out, "pending_patient_requests": len(accounts.list_signups("pending")),
            "operators": accounts.list_operators()}


@router.post("/admin/accounts", status_code=201)
def create_account(request: Request, body: AnyIn | None = None, admin: dict = Depends(require("accounts.create"))):
    data = _b(body)
    try:
        acct, temp = accounts.create_account(admin, data)
    except ClinicError as e:
        audit.record("USER_CREATE", "denied" if e.status == 403 else "failed", user=admin, ip=client_ip(request),
                     details={"requested_role": data.get("role"), "reason": str(e)})
        raise
    audit.record("USER_CREATE", "success", user=admin, ip=client_ip(request), target=f"user:{acct['id']}",
                 details={"email": acct["email"], "role": acct["role"], "subrole": acct.get("analyst_subrole"),
                          "department": acct.get("department")})
    return {"account": acct, "temporary_password": temp,
            "message": "Account created. Share the temporary password securely; it must be changed at first sign-in."}


@router.get("/admin/accounts/{user_id}")
def account_detail(user_id: int, _: dict = Depends(require("users.manage"))):
    acct = accounts.account(user_id)
    acct["sessions"] = list_user_sessions(user_id)
    acct["activity"] = accounts.activity(user_id)
    return acct


@router.patch("/admin/accounts/{user_id}/profile")
def update_profile(user_id: int, request: Request, body: AnyIn | None = None, admin: dict = Depends(require("users.manage"))):
    data = _b(body)
    before = accounts.account(user_id)
    try:
        if any(k in data for k in ("phone", "username")):
            users.update_contact(user_id, phone=data.get("phone"), username=data.get("username"))
    except UserError as e:
        raise _user_err(e) from e
    acct = accounts.update_profile(user_id, data) if before.get("profile") and \
        any(k in data for k in ("department_id", "specialization", "qualifications", "shift", "employment_status")) \
        else accounts.account(user_id)
    audit.record("USER_UPDATE", "success", user=admin, ip=client_ip(request), target=f"user:{user_id}",
                 details={"target_email": acct["email"], "changed": sorted(data)})
    return acct


@router.post("/admin/accounts/{user_id}/subrole")
def change_subrole(user_id: int, request: Request, body: AnyIn | None = None, admin: dict = Depends(require("users.manage"))):
    data = _b(body)
    before = accounts.account(user_id)
    if len((data.get("reason") or "").strip()) < 5:
        raise HTTPException(400, {"message": "Give a reason for the subrole change (it is audited).", "field": "reason"})
    try:
        after = users.set_analyst_subrole(user_id, data.get("analyst_subrole"))
    except UserError as e:
        audit.record("ROLE_CHANGE", "denied", user=admin, ip=client_ip(request), target=f"user:{user_id}",
                     details={"requested_subrole": data.get("analyst_subrole"), "reason": str(e)})
        raise _user_err(e) from e
    revoke_user_sessions(user_id)  # new permissions apply from the next sign-in
    audit.record("ROLE_CHANGE", "success", user=admin, ip=client_ip(request), target=f"user:{user_id}",
                 details={"target_email": after["email"], "previous_role": f"ANALYST:{before.get('analyst_subrole')}",
                          "new_role": f"ANALYST:{after['analyst_subrole']}", "reason": data["reason"].strip()})
    return accounts.account(user_id)


@router.post("/admin/accounts/{user_id}/suspend")
def suspend(user_id: int, request: Request, body: AnyIn | None = None, admin: dict = Depends(require("users.manage"))):
    data = _b(body)
    try:
        u = users.set_suspended(user_id, bool(data.get("suspended", True)), data.get("reason"))
    except UserError as e:
        raise _user_err(e) from e
    if u["suspended"]:
        revoke_user_sessions(user_id)
    audit.record("USER_SUSPEND" if u["suspended"] else "USER_REACTIVATE", "success", user=admin, ip=client_ip(request),
                 target=f"user:{user_id}", details={"target_email": u["email"], "reason": data.get("reason")})
    return accounts.account(user_id)


@router.post("/admin/accounts/{user_id}/revoke-sessions")
def revoke_sessions(user_id: int, request: Request, admin: dict = Depends(require("users.manage"))):
    if not users.get_user(user_id):
        raise HTTPException(404, "User not found.")
    n = len(list_user_sessions(user_id))
    revoke_user_sessions(user_id, except_session_id=admin["session_id"] if user_id == admin["id"] else None)
    audit.record("SESSIONS_REVOKE", "success", user=admin, ip=client_ip(request), target=f"user:{user_id}",
                 details={"sessions": n})
    return {"revoked": n}


# --- reception operators (people who use the one shared Receptionist account)
@router.post("/admin/operators", status_code=201)
def create_operator(request: Request, body: AnyIn | None = None, admin: dict = Depends(require("operators.manage"))):
    d = _b(body)
    op = accounts.create_operator(admin, d.get("staff_identifier", ""), d.get("full_name", ""), str(d.get("pin", "")))
    audit.record("OPERATOR_CREATE", "success", user=admin, ip=client_ip(request), target=f"operator:{op['id']}",
                 details={"staff_identifier": op["staff_identifier"]})
    return op


@router.patch("/admin/operators/{operator_id}")
def update_operator(operator_id: int, request: Request, body: AnyIn | None = None, admin: dict = Depends(require("operators.manage"))):
    d = _b(body)
    op = accounts.set_operator(admin, operator_id, is_active=d.get("is_active"),
                               pin=str(d["pin"]) if d.get("pin") else None)
    audit.record("OPERATOR_UPDATE", "success", user=admin, ip=client_ip(request), target=f"operator:{operator_id}",
                 details={"is_active": d.get("is_active"), "pin_reset": bool(d.get("pin"))})
    return op


# --- patient portal requests
@router.get("/admin/patient-requests")
def patient_requests(status: str = "pending", _: dict = Depends(require("accounts.create"))):
    return {"requests": accounts.list_signups(status)}


@router.post("/admin/patient-requests/{signup_id}")
def review_patient_request(signup_id: int, request: Request, body: AnyIn | None = None, admin: dict = Depends(require("accounts.create"))):
    d = _b(body)
    out = accounts.review_signup(admin, signup_id, approve=bool(d.get("approve")), patient_id=d.get("patient_id"),
                                 verification=d.get("verification"), note=d.get("note"))
    audit.record("PATIENT_ACCOUNT_LINK" if out["status"] == "approved" else "PATIENT_ACCOUNT_REJECT", "success",
                 user=admin, ip=client_ip(request), target=f"signup:{signup_id}",
                 details={"patient_id": out.get("patient_id"), "verification": d.get("verification")})
    return out


# =========================================================================== reception operator
def _operator(user: dict) -> dict | None:
    return accounts.session_operator(user) if user["role"] == "RECEPTIONIST" else None


def require_operator(user: dict) -> int | None:
    """The shared reception account must identify the person at the desk before acting."""
    if user["role"] != "RECEPTIONIST":
        return None
    op = _operator(user)
    if not op:
        raise HTTPException(428, "Identify yourself first: enter your staff identifier and PIN (shared reception "
                                 "account).")
    return op["id"]


def _op_details(user: dict) -> dict:
    op = _operator(user)
    return {"operator": op["staff_identifier"], "operator_name": op["full_name"]} if op else {}


@router.get("/reception/operator")
def current_operator(user: dict = Depends(require("patients.register"))):
    return {"operator": _operator(user), "shared_account": user["role"] == "RECEPTIONIST"}


@router.post("/reception/operator")
def identify_operator(request: Request, body: AnyIn | None = None, user: dict = Depends(require("patients.register"))):
    if user["role"] != "RECEPTIONIST":
        raise HTTPException(400, "Operator identification is for the shared reception account.")
    d = _b(body)
    try:
        op = accounts.verify_operator(d.get("staff_identifier", ""), str(d.get("pin", "")))
    except ClinicError as e:
        audit.record("OPERATOR_VERIFY", "failed", user=user, ip=client_ip(request),
                     details={"operator": (d.get("staff_identifier") or "")[:32], "reason": str(e)})
        raise
    set_session_operator(user["session_id"], op["id"])
    audit.record("OPERATOR_VERIFY", "success", user=user, ip=client_ip(request), target=f"operator:{op['id']}",
                 details={"operator": op["staff_identifier"], "operator_name": op["full_name"]})
    return {"operator": op}


@router.delete("/reception/operator")
def end_operator(request: Request, user: dict = Depends(require("patients.register"))):
    if user["role"] == "RECEPTIONIST":
        audit.record("OPERATOR_END", "success", user=user, ip=client_ip(request), details=_op_details(user))
        set_session_operator(user["session_id"], None)
    return {"operator": None}


@router.get("/reception/dashboard")
def reception_dashboard(user: dict = Depends(require("patients.register"))):
    from app.nl2sql.dates import today
    day = today().isoformat()
    appts = scheduling.list_appointments(day=day)
    return {"operator": _operator(user), "today": day, "appointments": appts,
            "checked_in": [a for a in appts if a["status"] == "Checked in"],
            "emergency_queue": emergency.queue(user),
            "pending_referrals": _referrals_to_schedule()}


def _referrals_to_schedule() -> list[dict]:
    with session() as conn:
        refs = rows(conn, "SELECT referral_id, patient_id, to_department_id, urgency, accepted_by, to_user_id, created_at "
                          "FROM clinical_referrals WHERE status = 'Accepted' AND appointment_id IS NULL ORDER BY created_at")
    for r in refs:
        r["to_department_name"] = department_name(r["to_department_id"])
        r["patient_name"] = (patients.resolve(r["patient_id"]) or {}).get("full_name")
    return refs


# =========================================================================== patients
@router.get("/clinic/patients/search")
def search_patients(q: str | None = Query(None, max_length=100), date_of_birth: str | None = None,
                    phone: str | None = Query(None, max_length=30), user: dict = Depends(require("patients.search"))):
    return {"patients": patients.search(q, date_of_birth=date_of_birth, phone=phone)}


@router.post("/patients", status_code=201)
def register_patient(request: Request, body: AnyIn | None = None, user: dict = Depends(require("patients.register"))):
    op = require_operator(user)
    d = _b(body)
    p = patients.register(d, user_id=user["id"], operator_id=op, verification_method=d.get("verification_method"))
    audit.record("PATIENT_REGISTER", "success", user=user, ip=client_ip(request), target=f"patient:{p['patient_id']}",
                 details={**_op_details(user), "identity_verified": bool(p.get("identity_verified"))})
    out = {"patient": p}
    if d.get("request_portal_account") and d.get("email"):
        out["portal_request"] = accounts.patient_signup(
            {**d, "patient_id": p["patient_id"]}, source="reception", operator_id=op)
    return out


@router.patch("/patients/{patient_id}/admin")
def update_patient_admin(patient_id: str, request: Request, body: AnyIn | None = None,
                         user: dict = Depends(require("patients.admin_update"))):
    require_operator(user)
    p = patients.update_admin_details(patient_id, _b(body))
    audit.record("PATIENT_ADMIN_UPDATE", "success", user=user, ip=client_ip(request), target=f"patient:{patient_id}",
                 details={**_op_details(user), "fields": sorted(k for k in _b(body) if k in patients.ADMIN_FIELDS)})
    return {"patient": p}


@router.post("/patients/{temp_id}/link")
def link_temporary(temp_id: str, request: Request, body: AnyIn | None = None, user: dict = Depends(require("patients.admin_update"))):
    require_operator(user)
    d = _b(body)
    out = patients.link_temporary(temp_id, d.get("patient_id", ""), user_id=user["id"],
                                  method=d.get("verification_method", ""))
    audit.record("PATIENT_LINK", "success", user=user, ip=client_ip(request), target=f"patient:{out['patient_id']}",
                 details={**_op_details(user), "temporary_id": temp_id, "method": d.get("verification_method")})
    return out


@router.post("/patients/{patient_id}/portal-request", status_code=201)
def portal_request(patient_id: str, request: Request, body: AnyIn | None = None, user: dict = Depends(require("patients.register"))):
    op = require_operator(user)
    p = patients.require_patient(patient_id)
    d = _b(body)
    out = accounts.patient_signup({"first_name": p.get("first_name"), "last_name": p.get("last_name"),
                                   "date_of_birth": p.get("date_of_birth"), "phone": d.get("phone") or p.get("phone"),
                                   "email": d.get("email"), "patient_id": patient_id}, source="reception", operator_id=op)
    audit.record("PATIENT_PORTAL_REQUEST", "success", user=user, ip=client_ip(request), target=f"patient:{patient_id}",
                 details=_op_details(user))
    return out


@router.get("/patients/{patient_id}")
def patient_record(patient_id: str, request: Request, user: dict = Depends(signed_in)):
    cats, basis = access.allowed_categories(user, patient_id)
    if not cats or user["role"] == "PATIENT":
        raise HTTPException(403, "You do not have access to this patient's record.")
    out = patients.record(patient_id, cats)
    access.log_view(user, patient_id, cats, basis, client_ip(request))
    out["access_basis"] = basis
    out["can_document"] = user["role"] in {"DOCTOR", "NURSE"} and cats >= set(access.CATEGORIES) or \
        (user["role"] == "DOCTOR" and bool(cats - access.NON_CLINICAL))
    if user["role"] in {"DOCTOR", "NURSE"}:
        out["care_team"] = care.care_team(patient_id)
        out["doc_types"] = sorted(care.doc_types_for(user["role"]))
        with session() as conn:
            out["grants"] = access.grants_for_patient(conn, patient_id) if user["role"] == "DOCTOR" else []
    return out


@router.get("/patients/{patient_id}/timeline")
def patient_timeline(patient_id: str, request: Request, user: dict = Depends(require("clinical.view"))):
    cats, basis = access.allowed_categories(user, patient_id)
    if not cats - access.NON_CLINICAL:
        raise HTTPException(403, "You do not have access to this patient's record.")
    events = patients.timeline(patient_id, cats)
    access.log_view(user, patient_id, cats, basis, client_ip(request), what="timeline")
    return {"patient_id": patient_id, "events": events, "access_basis": basis,
            "categories": access.visible_categories(cats)}


@router.post("/patients/{patient_id}/ai-assist")
def ai_clinical_assist(patient_id: str, request: Request, body: AnyIn | None = None,
                       user: dict = Depends(require("orders.create"))):
    """AI Clinical Assistance (doctors, authorised patients only). Suggestions only — nothing is created."""
    return assist.generate(user, patient_id, _b(body).get("observations"), client_ip(request))


@router.post("/patients/{patient_id}/ai-assist/actions")
def ai_clinical_assist_action(patient_id: str, request: Request, body: AnyIn | None = None,
                              user: dict = Depends(require("orders.create"))):
    return assist.record_action(user, patient_id, _b(body), client_ip(request))


@router.post("/patients/{patient_id}/break-glass")
def break_glass(patient_id: str, request: Request, body: AnyIn | None = None, user: dict = Depends(require("break_glass"))):
    return access.break_glass(user, patient_id, _b(body).get("justification", ""), client_ip(request))


@router.post("/access-grants/{grant_id}/revoke")
def revoke_grant(grant_id: int, request: Request, body: AnyIn | None = None, user: dict = Depends(signed_in)):
    return access.revoke_grant(user, grant_id, _b(body).get("reason", ""), client_ip(request))


@router.post("/access-grants/{grant_id}/renew")
def renew_grant(grant_id: int, request: Request, body: AnyIn | None = None, user: dict = Depends(require("referrals.manage"))):
    return access.renew_grant(user, grant_id, int(_b(body).get("days") or 0), client_ip(request))


# =========================================================================== care documentation
def _audit_clinical(user, request, action, patient_id, details=None):
    audit.record(action, "success", user=user, ip=client_ip(request), target=f"patient:{patient_id}", details=details or {})


@router.post("/patients/{patient_id}/assignments")
def assign_patient(patient_id: str, request: Request, body: AnyIn | None = None, user: dict = Depends(require("patients.assign"))):
    d = _b(body)
    out = care.assign(user, patient_id, int(d.get("user_id") or 0), d.get("reason"))
    _audit_clinical(user, request, "PATIENT_ASSIGN", patient_id, {"assignee": d.get("user_id")})
    return out


@router.delete("/patients/{patient_id}/assignments/{assignee_id}")
def end_assignment(patient_id: str, assignee_id: int, request: Request, user: dict = Depends(require("patients.assign"))):
    out = care.end_assignment(user, patient_id, assignee_id)
    _audit_clinical(user, request, "PATIENT_UNASSIGN", patient_id, {"assignee": assignee_id})
    return out


@router.post("/patients/{patient_id}/documents", status_code=201)
def add_document(patient_id: str, request: Request, body: AnyIn | None = None, user: dict = Depends(require("clinical.document"))):
    d = _b(body)
    try:
        out = care.add_document(user, patient_id, d)
    except ClinicError as e:
        if e.status == 403:
            audit.record("CLINICAL_WRITE", "denied", user=user, ip=client_ip(request), target=f"patient:{patient_id}",
                         details={"doc_type": d.get("doc_type"), "reason": str(e)})
        raise
    _audit_clinical(user, request, "CLINICAL_DOCUMENT", patient_id, {"doc_type": d.get("doc_type"), "id": out["id"]})
    return out


@router.post("/documents/{doc_id}/correct", status_code=201)
def correct_document(doc_id: int, request: Request, body: AnyIn | None = None, user: dict = Depends(require("clinical.document"))):
    d = _b(body)
    out = care.correct_document(user, doc_id, d.get("body", ""), d.get("reason", ""))
    audit.record("CLINICAL_CORRECTION", "success", user=user, ip=client_ip(request), target=f"document:{doc_id}",
                 details={"new_id": out["id"], "reason": d.get("reason")})
    return out


@router.post("/documents/{doc_id}/sign")
def sign_document(doc_id: int, user: dict = Depends(require("clinical.document"))):
    return care.sign_document(user, doc_id)


@router.post("/documents/{doc_id}/release")
def release_document(doc_id: int, request: Request, user: dict = Depends(require("orders.create"))):
    out = care.release_document(user, doc_id)
    audit.record("RECORD_RELEASE", "success", user=user, ip=client_ip(request), target=f"document:{doc_id}")
    return out


@router.post("/patients/{patient_id}/vitals", status_code=201)
def record_vitals(patient_id: str, request: Request, body: AnyIn | None = None, user: dict = Depends(require("clinical.document"))):
    out = care.record_vitals(user, patient_id, _b(body))
    _audit_clinical(user, request, "VITALS_RECORD", patient_id, {"id": out["id"], "red_flags": out["red_flags"]})
    return out


@router.post("/vitals/{vital_id}/correct", status_code=201)
def correct_vitals(vital_id: int, request: Request, body: AnyIn | None = None, user: dict = Depends(require("clinical.document"))):
    d = _b(body)
    out = care.correct_vitals(user, vital_id, d, d.get("reason", ""))
    audit.record("CLINICAL_CORRECTION", "success", user=user, ip=client_ip(request), target=f"vitals:{vital_id}",
                 details={"new_id": out["id"], "reason": d.get("reason")})
    return out


@router.post("/patients/{patient_id}/orders", status_code=201)
def create_order(patient_id: str, request: Request, body: AnyIn | None = None, user: dict = Depends(signed_in)):
    if user["role"] != "DOCTOR":
        audit.record("CLINICAL_WRITE", "denied", user=user, ip=client_ip(request), target=f"patient:{patient_id}",
                     details={"action": "create order", "role": user["role"]})
        raise HTTPException(403, "Only doctors can write clinical orders and prescriptions.")
    out = care.create_order(user, patient_id, _b(body))
    _audit_clinical(user, request, "ORDER_CREATE", patient_id, {"order_id": out["order_id"]})
    return out


@router.post("/orders/{order_id}/administrations", status_code=201)
def administer(order_id: str, request: Request, body: AnyIn | None = None, user: dict = Depends(require("medication.administer"))):
    out = care.administer(user, order_id, _b(body))
    audit.record("MEDICATION_ADMINISTER", "success", user=user, ip=client_ip(request), target=f"order:{order_id}",
                 details={"status": _b(body).get("status"), "dose_variance": out["dose_variance"]})
    return out


@router.post("/orders/{order_id}/{action}")
def order_action(order_id: str, action: str, request: Request, body: AnyIn | None = None, user: dict = Depends(signed_in)):
    note = _b(body).get("note")
    if action in {"acknowledge", "complete", "clarify", "delay"}:
        if user["role"] != "NURSE":
            raise HTTPException(403, "Only nurses perform this action.")
        out = care.nurse_order_action(user, order_id, action, note)
    elif action in {"cancel", "review", "resolve"}:
        out = care.doctor_order_action(user, order_id, action, note)
    else:
        raise HTTPException(404, "Unknown action.")
    audit.record("ORDER_" + action.upper(), "success", user=user, ip=client_ip(request), target=f"order:{order_id}",
                 details={"note": (note or "")[:200]})
    return out


@router.post("/administrations/{admin_id}/correct", status_code=201)
def correct_administration(admin_id: int, request: Request, body: AnyIn | None = None,
                           user: dict = Depends(require("medication.administer"))):
    d = _b(body)
    out = care.correct_administration(user, admin_id, d, d.get("reason", ""))
    audit.record("CLINICAL_CORRECTION", "success", user=user, ip=client_ip(request), target=f"administration:{admin_id}",
                 details={"new_id": out["id"], "reason": d.get("reason")})
    return out


@router.post("/patients/{patient_id}/escalate")
def escalate(patient_id: str, request: Request, body: AnyIn | None = None, user: dict = Depends(require("messages.clinical"))):
    d = _b(body)
    out = care.escalate(user, patient_id, d.get("body", ""), d.get("case_id"))
    _audit_clinical(user, request, "ESCALATION", patient_id, out)
    return out


@router.post("/patients/{patient_id}/messages", status_code=201)
def send_message(patient_id: str, request: Request, body: AnyIn | None = None, user: dict = Depends(require("messages.clinical"))):
    d = _b(body)
    out = care.send_message(user, patient_id, int(d.get("to_user_id") or 0), d.get("kind", "update"),
                            d.get("subject", ""), d.get("body", ""), referral_id=d.get("referral_id"),
                            order_id=d.get("order_id"), case_id=d.get("case_id"))
    _audit_clinical(user, request, "CLINICAL_MESSAGE", patient_id, {"to": d.get("to_user_id"), "kind": d.get("kind")})
    return out


@router.get("/messages")
def my_messages(user: dict = Depends(require("messages.clinical"))):
    return {"messages": care.messages_for(user)}


@router.get("/clinicians")
def clinicians(role: str | None = None, department_id: str | None = None, user: dict = Depends(require("clinical.view"))):
    clauses, params = ["u.is_active = 1", "u.suspended = 0", "u.role IN ('DOCTOR','NURSE')"], []
    if role in {"DOCTOR", "NURSE"}:
        clauses.append("u.role = ?"); params.append(role)
    if department_id:
        clauses.append("p.department_id = ?"); params.append(department_id)
    with session() as conn:
        out = rows(conn, f"SELECT u.id, u.full_name, u.role, p.professional_id, p.department_id, p.specialization, p.shift "
                         f"FROM users u JOIN staff_profiles p ON p.user_id = u.id WHERE {' AND '.join(clauses)} "
                         f"ORDER BY u.full_name", params)
    for c in out:
        c["department_name"] = department_name(c["department_id"])
    return {"clinicians": out}


# =========================================================================== dashboards
def _patient_cards(conn, ids: list[str]) -> list[dict]:
    out = []
    for pid in ids:
        p = patients.resolve(pid) or {"patient_id": pid}
        v = conn.execute("SELECT systolic, diastolic, heart_rate, resp_rate, spo2, temperature, consciousness, recorded_at "
                         "FROM vital_signs WHERE patient_id = ? AND superseded_by IS NULL ORDER BY recorded_at DESC LIMIT 1",
                         (pid,)).fetchone()
        case = conn.execute("SELECT case_id, status, priority, critical FROM emergency_cases WHERE patient_id = ? AND "
                            "status <> 'Closed' LIMIT 1", (pid,)).fetchone()
        out.append({"patient_id": pid, "full_name": p.get("full_name"), "date_of_birth": p.get("date_of_birth"),
                    "sex": p.get("sex"), "temporary": bool(p.get("is_temporary")),
                    "latest_vitals": dict(v) if v else None, "emergency_case": dict(case) if case else None,
                    "flags": care.red_flags(dict(v)) if v else []})
    return out


@router.get("/nurse/dashboard")
def nurse_dashboard(user: dict = Depends(require("emergency.triage"))):
    with session() as conn:
        prof = staff_profile(conn, user["id"]) or {}
        ids = care.assigned_patient_ids(conn, user["id"])
        orders = rows(conn, f"SELECT o.*, u.full_name AS doctor_name FROM clinical_orders o JOIN users u ON u.id = o.doctor_id "
                            f"WHERE o.patient_id IN ({','.join('?' * len(ids)) or 'NULL'}) AND o.status IN "
                            f"('Active','Acknowledged','Clarification requested') ORDER BY CASE o.priority WHEN 'stat' "
                            f"THEN 0 WHEN 'urgent' THEN 1 ELSE 2 END, o.created_at", ids)
        last_admin = {r["order_id"]: dict(r) for r in conn.execute(
            "SELECT order_id, MAX(administered_at) AS last_at, status FROM medication_administrations WHERE nurse_id IS NOT NULL "
            "AND superseded_by IS NULL GROUP BY order_id")}
        handovers = rows(conn, "SELECT m.*, f.full_name AS from_name FROM clinical_messages m JOIN users f ON "
                               "f.id = m.from_user_id WHERE m.to_user_id = ? AND m.kind = 'handover' AND m.read_at IS NULL",
                         (user["id"],))
        from_doctors = rows(conn, "SELECT n.* FROM notifications n WHERE n.user_id = ? AND n.read_at IS NULL "
                                  "ORDER BY n.id DESC LIMIT 30", (user["id"],))
        transfers = rows(conn, "SELECT case_id, patient_id, transfer_to, closed_at FROM emergency_cases WHERE "
                               "status = 'Transferred' AND assigned_nurse_id = ? ORDER BY closed_at DESC LIMIT 20", (user["id"],))
        cards = _patient_cards(conn, ids)
        awaiting = emergency.awaiting_assessment(conn, prof.get("department_id"))
    meds = [o | {"last_administration": last_admin.get(o["order_id"])} for o in orders if o["order_type"] == "medication"]
    return {"profile": {**accounts.account(user["id"]), "department_name": department_name(prof.get("department_id"))},
            "assigned_patients": cards, "emergency_cases": emergency.queue(user, department_id=prof.get("department_id")),
            "awaiting_assessment": awaiting, "pending_orders": orders, "medication_schedule": meds,
            "nursing_tasks": [o for o in orders if o["order_type"] in {"nursing", "observation", "procedure"}],
            "transfers": transfers, "pending_handovers": handovers, "notifications": from_doctors}


@router.get("/doctor/dashboard")
def doctor_dashboard(user: dict = Depends(require("orders.create"))):
    from app.nl2sql.dates import today
    scheduling.send_due_reminders()
    with session() as conn:
        ids = care.assigned_patient_ids(conn, user["id"])
        reviews = rows(conn, "SELECT m.*, f.full_name AS from_name FROM clinical_messages m JOIN users f ON f.id = m.from_user_id "
                             "WHERE m.to_user_id = ? AND m.read_at IS NULL AND m.kind IN ('escalation','clarification',"
                             "'info_request','response') ORDER BY m.id DESC", (user["id"],))
        results = rows(conn, "SELECT * FROM clinical_orders WHERE doctor_id = ? AND order_type = 'investigation' AND "
                             "status = 'Completed' AND reviewed_at IS NULL ORDER BY completed_at", (user["id"],))
        drafts = rows(conn, "SELECT id, patient_id, doc_type, title, created_at FROM clinical_documents WHERE author_id = ? "
                            "AND status = 'draft'", (user["id"],))
        clar = rows(conn, "SELECT * FROM clinical_orders WHERE doctor_id = ? AND status = 'Clarification requested'",
                    (user["id"],))
        recent = rows(conn, f"SELECT d.id, d.patient_id, d.doc_type, d.created_at, u.full_name AS author FROM clinical_documents d "
                            f"JOIN users u ON u.id = d.author_id WHERE d.patient_id IN ({','.join('?' * len(ids)) or 'NULL'}) "
                            f"AND d.author_id <> ? ORDER BY d.id DESC LIMIT 20", (*ids, user["id"]))
        cards = _patient_cards(conn, ids)
        prof = staff_profile(conn, user["id"]) or {}
    refs = referrals.lists(user)
    return {"profile": {**accounts.account(user["id"]), "department_name": department_name(prof.get("department_id"))},
            "today": scheduling.list_appointments(doctor_id=user["id"], day=today().isoformat()),
            "upcoming": scheduling.list_appointments(doctor_id=user["id"], upcoming=True, limit=50),
            "assigned_patients": cards, "emergency_cases": emergency.queue(user, doctor_id=user["id"]),
            "department_emergencies": emergency.queue(user, department_id=prof.get("department_id")),
            "pending_reviews": reviews, "clarifications": clar, "results_to_review": results,
            "incoming_referrals": refs["incoming"], "outgoing_referrals": refs["outgoing"],
            "recent_updates": recent, "pending_documentation": drafts}


@router.get("/clinical/my-patients")
def my_patients(user: dict = Depends(require("clinical.view"))):
    with session() as conn:
        ids = care.assigned_patient_ids(conn, user["id"])
        if user["role"] == "DOCTOR":
            ids += [r[0] for r in conn.execute("SELECT DISTINCT patient_id FROM scheduled_appointments WHERE doctor_user_id = ? "
                                               "AND status NOT IN ('Cancelled','Rescheduled')", (user["id"],))]
            ids += [r[0] for r in conn.execute("SELECT DISTINCT patient_id FROM access_grants WHERE grantee_user_id = ? AND "
                                               "revoked_at IS NULL AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ','now')",
                                               (user["id"],))]
        return {"patients": _patient_cards(conn, list(dict.fromkeys(ids)))}


# =========================================================================== emergency
@router.post("/emergency/cases", status_code=201)
def emergency_register(request: Request, body: AnyIn | None = None, user: dict = Depends(require("emergency.register"))):
    op = require_operator(user)
    out = emergency.register(user, _b(body), op)
    audit.record("EMERGENCY_REGISTER", "success", user=user, ip=client_ip(request), target=f"case:{out['case_id']}",
                 details={**_op_details(user), "patient_id": out["patient_id"], "temporary": out["temporary"]})
    return out


@router.get("/emergency/cases")
def emergency_queue(status: str | None = None, priority: int | None = None, department_id: str | None = None,
                    doctor_id: int | None = None, include_closed: bool = False,
                    user: dict = Depends(require("emergency.view"))):
    return {"cases": emergency.queue(user, status=status, priority=priority, department_id=department_id,
                                     doctor_id=doctor_id, include_closed=include_closed),
            "protocol": emergency.TRIAGE_PROTOCOL}


@router.get("/emergency/cases/{case_id}")
def emergency_case(case_id: str, request: Request, user: dict = Depends(require("emergency.view"))):
    out = emergency.case_detail(user, case_id)
    if user["role"] in {"DOCTOR", "NURSE"}:
        access.log_view(user, out["case"]["patient_id"], ["emergency"], "emergency case", client_ip(request), "case")
    return out


@router.post("/emergency/cases/{case_id}/triage", status_code=201)
def emergency_triage(case_id: str, request: Request, body: AnyIn | None = None, user: dict = Depends(require("emergency.triage"))):
    out = emergency.triage(user, case_id, _b(body))
    audit.record("TRIAGE", "success", user=user, ip=client_ip(request), target=f"case:{case_id}",
                 details={"priority": out["priority"], "critical": out["critical"]})
    return out


@router.post("/emergency/cases/{case_id}/assign")
def emergency_assign(case_id: str, request: Request, body: AnyIn | None = None, user: dict = Depends(signed_in)):
    if user["role"] not in {"DOCTOR", "NURSE"}:
        raise HTTPException(403, "Only clinicians assign emergency cases.")
    d = _b(body)
    doctor = d.get("doctor_id") if d.get("doctor_id") != "me" else user["id"]
    nurse = d.get("nurse_id") if d.get("nurse_id") != "me" else user["id"]
    out = emergency.assign(user, case_id, int(doctor) if doctor else None, int(nurse) if nurse else None)
    audit.record("EMERGENCY_ASSIGN", "success", user=user, ip=client_ip(request), target=f"case:{case_id}",
                 details={"doctor_id": doctor, "nurse_id": nurse})
    return out


@router.post("/emergency/cases/{case_id}/status")
def emergency_status(case_id: str, request: Request, body: AnyIn | None = None, user: dict = Depends(signed_in)):
    if user["role"] not in {"DOCTOR", "NURSE"}:
        raise HTTPException(403, "Only clinicians change an emergency case's clinical status.")
    out = emergency.set_status(user, case_id, _b(body))
    audit.record("EMERGENCY_STATUS", "success", user=user, ip=client_ip(request), target=f"case:{case_id}",
                 details={"status": out["status"], "disposition": _b(body).get("disposition")})
    return out


# =========================================================================== scheduling
@router.get("/directory/doctors")
def doctor_directory(department_id: str | None = None, specialization: str | None = None, q: str | None = None,
                     user: dict = Depends(require("directory.view"))):
    return {"doctors": scheduling.directory(department_id, specialization, q)}


@router.get("/doctors/{doctor_id}/availability")
def get_availability(doctor_id: int, user: dict = Depends(require("appointments.manage"))):
    return scheduling.availability(doctor_id)


@router.put("/doctors/{doctor_id}/availability")
def put_availability(doctor_id: int, request: Request, body: AnyIn | None = None, user: dict = Depends(require("availability.manage"))):
    out = scheduling.set_availability(user, doctor_id, _b(body).get("weekly") or [])
    audit.record("AVAILABILITY_UPDATE", "success", user=user, ip=client_ip(request), target=f"doctor:{doctor_id}")
    return out


@router.post("/doctors/{doctor_id}/unavailability", status_code=201)
def add_unavailability(doctor_id: int, request: Request, body: AnyIn | None = None, user: dict = Depends(require("availability.manage"))):
    d = _b(body)
    out = scheduling.add_unavailability(user, doctor_id, d.get("start_at", ""), d.get("end_at", ""),
                                        d.get("kind", "leave"), d.get("reason"))
    audit.record("AVAILABILITY_UPDATE", "success", user=user, ip=client_ip(request), target=f"doctor:{doctor_id}",
                 details={"unavailable": [d.get("start_at"), d.get("end_at")]})
    return out


@router.get("/doctors/{doctor_id}/slots")
def slots(doctor_id: int, date: str, user: dict = Depends(require("appointments.manage"))):
    return {"slots": scheduling.free_slots(doctor_id, date)}


@router.get("/appointments")
def appointments(day: str | None = None, doctor_id: int | None = None, patient_id: str | None = None,
                 upcoming: bool = False, user: dict = Depends(require("appointments.manage"))):
    if user["role"] == "DOCTOR":
        doctor_id = user["id"]
    return {"appointments": scheduling.list_appointments(doctor_id=doctor_id, patient_id=patient_id, day=day,
                                                         upcoming=upcoming)}


@router.post("/appointments", status_code=201)
def book(request: Request, body: AnyIn | None = None, user: dict = Depends(require("appointments.manage"))):
    op = require_operator(user)
    out = scheduling.book(user, _b(body), op)
    audit.record("APPOINTMENT_BOOK", "success", user=user, ip=client_ip(request), target=f"appointment:{out['appointment_id']}",
                 details={**_op_details(user), "patient_id": out["patient_id"], "doctor_id": out["doctor_user_id"]})
    return out


@router.post("/appointments/{aid}/status")
def appointment_status(aid: str, request: Request, body: AnyIn | None = None, user: dict = Depends(require("appointments.manage"))):
    require_operator(user)
    d = _b(body)
    out = scheduling.change_status(user, aid, d.get("status", ""), d.get("reason"))
    audit.record("APPOINTMENT_STATUS", "success", user=user, ip=client_ip(request), target=f"appointment:{aid}",
                 details={**_op_details(user), "status": out["status"], "reason": d.get("reason")})
    return out


@router.post("/appointments/{aid}/reschedule")
def reschedule(aid: str, request: Request, body: AnyIn | None = None, user: dict = Depends(require("appointments.manage"))):
    op = require_operator(user)
    d = _b(body)
    out = scheduling.reschedule(user, aid, d.get("start_at", ""), d.get("doctor_user_id"), d.get("reason"), op)
    audit.record("APPOINTMENT_RESCHEDULE", "success", user=user, ip=client_ip(request), target=f"appointment:{aid}",
                 details={**_op_details(user), "new_appointment": out["appointment_id"]})
    return out


# =========================================================================== referrals
@router.get("/referrals")
def list_referrals(user: dict = Depends(require("referrals.manage"))):
    return referrals.lists(user)


@router.post("/referrals", status_code=201)
def create_referral(request: Request, body: AnyIn | None = None, user: dict = Depends(require("referrals.manage"))):
    return referrals.create(user, _b(body), client_ip(request))


@router.get("/referrals/{rid}")
def get_referral(rid: str, user: dict = Depends(signed_in)):
    if user["role"] not in {"DOCTOR", "RECEPTIONIST"}:
        raise HTTPException(403, "Not permitted.")
    return referrals.get(user, rid)


@router.post("/referrals/{rid}/{action}")
def referral_action(rid: str, action: str, request: Request, body: AnyIn | None = None, user: dict = Depends(require("referrals.manage"))):
    note = _b(body).get("note")
    if action == "cancel":
        return referrals.cancel(user, rid, note or "", client_ip(request))
    if action not in {"accept", "reject", "request_info", "complete"}:
        raise HTTPException(404, "Unknown action.")
    return referrals.respond(user, rid, action, note, client_ip(request))


@router.post("/consents/{consent_id}/withdraw")
def withdraw_consent(consent_id: int, request: Request, user: dict = Depends(signed_in)):
    return referrals.withdraw_consent(user, consent_id, client_ip(request))


# =========================================================================== central AI service
@router.get("/admin/ai-service")
def ai_service(_: dict = Depends(require("system.status"))):
    """Health of the central Ollama + Qwen server, for the Super Admin. Users never contact it directly."""
    from app.config import get_settings
    from app.nl2sql import llm
    s = get_settings()
    st = llm.status(force=True)
    return {"available": st["available"], "detail": st["detail"], "model": s.ollama_model,
            "endpoint_host": __import__("urllib.parse").parse.urlparse(s.ollama_url).hostname,
            "endpoint_problem": llm.endpoint_problem(), "max_concurrency": s.ollama_max_concurrency,
            "queue_timeout_seconds": s.ollama_queue_timeout_seconds, "keep_alive": s.ollama_keep_alive,
            "fallback": "rule engine answers when the central model is unavailable"}


# =========================================================================== notifications & portal
@router.get("/notifications")
def notifications(unread: bool = False, user: dict = Depends(require("notifications.view"))):
    if user["role"] in {"DOCTOR", "PATIENT", "RECEPTIONIST"}:
        scheduling.send_due_reminders()
    with session() as conn:
        q = "SELECT * FROM notifications WHERE user_id = ?" + (" AND read_at IS NULL" if unread else "")
        items = rows(conn, q + " ORDER BY id DESC LIMIT 200", (user["id"],))
        count = conn.execute("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND read_at IS NULL",
                             (user["id"],)).fetchone()[0]
    return {"notifications": items, "unread": count}


@router.post("/notifications/read")
def mark_read(body: AnyIn | None = None, user: dict = Depends(require("notifications.view"))):
    ids = [int(i) for i in (_b(body).get("ids") or [])][:500]
    with session() as conn:
        if ids:
            conn.execute(f"UPDATE notifications SET read_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE user_id = ? AND "
                         f"id IN ({','.join('?' * len(ids))})", (user["id"], *ids))
        else:
            conn.execute("UPDATE notifications SET read_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE user_id = ? AND "
                         "read_at IS NULL", (user["id"],))
        if user["role"] in {"DOCTOR", "NURSE"}:
            conn.execute("UPDATE clinical_messages SET read_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE to_user_id = ? "
                         "AND read_at IS NULL" + (" AND id IN (SELECT CAST(substr(ref, 5) AS INTEGER) FROM notifications "
                                                  f"WHERE id IN ({','.join('?' * len(ids))}) AND ref LIKE 'msg:%')" if ids else ""),
                         (user["id"], *ids))
    return {"ok": True}


@router.get("/portal")
def portal_overview(request: Request, user: dict = Depends(require("portal.view"))):
    out = portal.overview(user)
    audit.record("PORTAL_VIEW", "success", user=user, ip=client_ip(request), target=f"patient:{user.get('patient_id')}")
    return out
