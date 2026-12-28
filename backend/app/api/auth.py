"""Registration, login, logout, current user and password change."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from app.config import get_settings
from app.security.deps import client_ip, current_user
from app.security.passwords import DUMMY_HASH, MIN_LENGTH, verify_password
from app.security.permissions import (ANALYST_SUBROLES, HOME_PAGE, PAGES, ROLE_LABELS, SELF_REGISTRATION_ROLE,
                                      capabilities_for, policy_for)
from app.security.ratelimit import login_failure_limiter
from app.security.sessions import create_session, revoke_session, revoke_user_sessions, throttle
from app.services import app_settings, audit, users
from app.services.users import UserError

router = APIRouter(prefix="/api/auth", tags=["auth"])


class RegisterIn(BaseModel):
    full_name: str = Field(max_length=200)
    email: str = Field(max_length=320)
    password: str = Field(max_length=256)
    confirm_password: str = Field(max_length=256)
    # Accepted only so that a submitted role can be detected and ignored; never used.
    role: str | None = None


class LoginIn(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=256)


class ChangePasswordIn(BaseModel):
    current_password: str = Field(max_length=256)
    new_password: str = Field(max_length=256)
    confirm_password: str = Field(max_length=256)


def user_payload(user: dict, csrf: str | None = None) -> dict:
    """Everything the frontend needs to render the workspace — decided server-side from the
    role stored in the application database, never from anything the client sends."""
    policy = policy_for(user["role"], user.get("analyst_subrole"))
    sub = user.get("analyst_subrole")
    return {
        "user": {**{k: user.get(k) for k in ("id", "email", "full_name", "role", "is_active", "must_change_password",
                                              "created_at", "last_login_at", "employee_id", "department",
                                              "designation", "username", "phone", "analyst_subrole", "patient_id")},
                 "role_label": ANALYST_SUBROLES[sub] if user["role"] == "ANALYST" and sub else ROLE_LABELS[user["role"]]},
        "home": HOME_PAGE.get(user["role"], "dashboard"),
        "csrf_token": csrf,
        "capabilities": capabilities_for(user["role"]),
        "pages": PAGES[user["role"]],
        "data_access": {"description": policy.description, "deidentified": policy.deidentified,
                        "can_export": policy.row_export},
    }


def _registration_mode() -> str:
    return app_settings.get("registration_mode")


@router.get("/registration-info")
def registration_info():
    return {
        "mode": _registration_mode(),
        "default_role": SELF_REGISTRATION_ROLE.value,
        "password_rules": [f"At least {MIN_LENGTH} characters", "Upper- and lowercase letters", "A digit",
                           "A symbol", "Not a common password"],
        "password_reset": "Self-service email reset is not configured. An administrator can issue a temporary "
                          "password from Users & Roles; you will be asked to change it at next sign-in.",
        "employee_note": "Doctors, nurses and operations staff join through an invitation sent by a hospital "
                         "administrator.",
    }


@router.post("/register", status_code=201)
def register(body: RegisterIn, request: Request):
    mode = _registration_mode()
    ip = client_ip(request)
    if mode == "disabled":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Public registration is disabled. Contact an administrator.")
    if body.password != body.confirm_password:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, {"message": "Passwords do not match.",
                                                          "field": "confirm_password"})
    try:
        user = users.create_user(body.full_name, body.email, body.password, SELF_REGISTRATION_ROLE.value,
                                 source="self", is_active=(mode == "open"))
    except UserError as e:
        audit.record("REGISTER", "failed", actor_email=users.normalize_email(body.email), ip=ip,
                     details={"reason": str(e) if e.field != "password" else "weak password"})
        raise HTTPException(e.status, {"message": str(e), "field": e.field}) from e
    details = {"assigned_role": user["role"], "mode": mode}
    if body.role and body.role.upper() != SELF_REGISTRATION_ROLE.value:
        details["ignored_requested_role"] = body.role[:20]
    audit.record("REGISTER", "success", user=user, ip=ip, target=f"user:{user['id']}", details=details)
    msg = ("Account created. You can now sign in." if user["is_active"] else
           "Account created and awaiting administrator approval.")
    return {"message": msg, "user": {"id": user["id"], "email": user["email"], "role": user["role"],
                                     "is_active": bool(user["is_active"])}}


class PatientRegisterIn(BaseModel):
    first_name: str = Field(max_length=60)
    last_name: str = Field(max_length=60)
    date_of_birth: str = Field(max_length=10)
    phone: str | None = Field(default=None, max_length=30)
    email: str = Field(max_length=320)
    password: str = Field(max_length=256)
    confirm_password: str = Field(max_length=256)
    claimed_patient_id: str | None = Field(default=None, max_length=40)


@router.post("/register-patient", status_code=201)
def register_patient(body: PatientRegisterIn, request: Request):
    """Patient portal self-registration. The account stays inactive and unlinked until the Super Admin
    verifies the patient's identity and links it to their one permanent patient ID."""
    from app.clinic import accounts as clinic_accounts
    from app.clinic.common import ClinicError
    ip = client_ip(request)
    if body.password != body.confirm_password:
        raise HTTPException(400, {"message": "Passwords do not match.", "field": "confirm_password"})
    try:
        user = users.create_user(f"{body.first_name} {body.last_name}", body.email, body.password, "PATIENT",
                                 source="patient-portal", is_active=False, phone=body.phone)
    except UserError as e:
        audit.record("REGISTER", "failed", actor_email=users.normalize_email(body.email), ip=ip,
                     details={"role": "PATIENT", "reason": str(e) if e.field != "password" else "weak password"})
        raise HTTPException(e.status, {"message": str(e), "field": e.field}) from e
    try:
        clinic_accounts.patient_signup(body.model_dump(), source="self", user_id=user["id"])
    except ClinicError as e:
        raise HTTPException(e.status, {"message": str(e), "field": e.field}) from e
    audit.record("REGISTER", "success", user=user, ip=ip, target=f"user:{user['id']}",
                 details={"assigned_role": "PATIENT", "status": "awaiting identity verification"})
    return {"message": "Registration received. The hospital will verify your identity and link your account to your "
                       "patient record; you can sign in once it is activated.",
            "user": {"id": user["id"], "email": user["email"], "role": "PATIENT", "is_active": False}}


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response):
    s = get_settings()
    ip = client_ip(request)
    email = users.normalize_email(body.email)
    if throttle.is_locked(email):
        audit.record("LOGIN", "locked", actor_email=email, ip=ip)
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            f"Too many failed attempts. Try again in {s.login_lockout_minutes} minutes.")
    if ip and login_failure_limiter.blocked(ip):
        audit.record("LOGIN", "locked", actor_email=email, ip=ip, details={"reason": "too many failures from this address"})
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            "Too many failed sign-in attempts from this network. Try again in a few minutes.")
    user = users.get_user_with_hash(email)
    ok = verify_password(user["password_hash"] if user else DUMMY_HASH, body.password)
    if not user or not ok:
        throttle.fail(email)
        if ip:
            login_failure_limiter.record(ip)
        audit.record("LOGIN", "failed", actor_email=email, ip=ip, details={"reason": "invalid credentials"})
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password.")
    if user.get("suspended"):
        audit.record("LOGIN", "denied", user=user, ip=ip, details={"reason": "suspended account"})
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This account is suspended. Contact the hospital administrator.")
    if not user["is_active"]:
        audit.record("LOGIN", "denied", user=user, ip=ip, details={"reason": "inactive account"})
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "This account is not active. An administrator must activate it.")
    throttle.reset(email)
    token, csrf = create_session(user["id"], ip, request.headers.get("user-agent"))
    users.record_login(user["id"])
    response.set_cookie(s.cookie_name, token, httponly=True, samesite="lax", secure=s.cookie_secure,
                        max_age=s.session_hours * 3600, path="/")
    audit.record("LOGIN", "success", user=user, ip=ip)
    # Re-read so the response carries this sign-in's timestamp (was "—" after a first login).
    return user_payload(users.get_user(user["id"]), csrf)


@router.post("/logout")
def logout(request: Request, response: Response, user: dict = Depends(current_user)):
    s = get_settings()
    token = request.cookies.get(s.cookie_name)
    if token:
        revoke_session(token)
    response.delete_cookie(s.cookie_name, path="/")
    audit.record("LOGOUT", "success", user=user, ip=client_ip(request))
    return {"message": "Signed out."}


@router.get("/me")
def me(user: dict = Depends(current_user)):
    return user_payload(user, user["csrf_token"])


@router.post("/change-password")
def change_password(body: ChangePasswordIn, request: Request, user: dict = Depends(current_user)):
    ip = client_ip(request)
    if body.new_password != body.confirm_password:
        raise HTTPException(400, {"message": "New passwords do not match.", "field": "confirm_password"})
    full = users.get_user_with_hash(user["email"])
    if not full or not verify_password(full["password_hash"], body.current_password):
        audit.record("PASSWORD_CHANGE", "failed", user=user, ip=ip, details={"reason": "wrong current password"})
        raise HTTPException(400, {"message": "Current password is incorrect.", "field": "current_password"})
    if body.new_password == body.current_password:
        raise HTTPException(400, {"message": "New password must differ from the current one.",
                                  "field": "new_password"})
    try:
        users.set_password(user["id"], body.new_password)
    except UserError as e:
        raise HTTPException(e.status, {"message": str(e), "field": e.field}) from e
    revoke_user_sessions(user["id"], except_session_id=user["session_id"])
    audit.record("PASSWORD_CHANGE", "success", user=user, ip=ip)
    return {"message": "Password changed. Other sessions were signed out."}
