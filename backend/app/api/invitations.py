"""Employee invitations: administrator management + public verify/accept endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.security.deps import client_ip, require
from app.security.permissions import EMPLOYEE_ROLES, ROLE_LABELS
from app.security.ratelimit import invitation_limiter
from app.services import audit, invitations
from app.services.invitations import InvitationError

admin_router = APIRouter(prefix="/api/admin/invitations", tags=["invitations"])
public_router = APIRouter(prefix="/api/invitations", tags=["invitations"])


class InviteIn(BaseModel):
    full_name: str = Field(max_length=200)
    email: str = Field(max_length=320)
    employee_id: str = Field(max_length=40)
    role: str = Field(max_length=20)
    department: str | None = Field(default=None, max_length=120)
    designation: str | None = Field(default=None, max_length=120)


class TokenIn(BaseModel):
    token: str = Field(max_length=200)


class AcceptIn(TokenIn):
    password: str = Field(max_length=256)
    confirm_password: str = Field(max_length=256)


def _err(e: InvitationError) -> HTTPException:
    return HTTPException(e.status, {"message": str(e), "field": e.field})


def _audit_details(inv: dict, **extra) -> dict:
    return {"invitation_id": inv["id"], "email": inv["email"], "employee_id": inv["employee_id"],
            "role": inv["role"], **extra}


@admin_router.get("")
def list_invitations(_: dict = Depends(require("invitations.manage")),
                     status: str | None = Query(None, pattern="^(pending|accepted|revoked|expired)$"),
                     role: str | None = Query(None, pattern="^(DOCTOR|NURSE|STAFF|ANALYST)$"),
                     search: str | None = Query(None, max_length=100)):
    return {"invitations": invitations.list_invitations(status, role, search),
            "roles": [{"value": r, "label": ROLE_LABELS[r]} for r in EMPLOYEE_ROLES]}


@admin_router.post("", status_code=201)
def create(body: InviteIn, request: Request, admin: dict = Depends(require("invitations.manage"))):
    try:
        out = invitations.create(admin, full_name=body.full_name, email_addr=body.email,
                                 employee_id=body.employee_id, role=body.role, department=body.department,
                                 designation=body.designation)
    except InvitationError as e:
        audit.record("INVITATION_CREATE", "failed", user=admin, ip=client_ip(request),
                     details={"email": (body.email or "")[:120], "role": body.role[:20], "reason": str(e)})
        raise _err(e) from e
    inv = out["invitation"]
    audit.record("INVITATION_CREATE", "success", user=admin, ip=client_ip(request), target=f"invitation:{inv['id']}",
                 details=_audit_details(inv, delivery=out["delivery"]["status"]))
    return out


@admin_router.post("/{inv_id}/revoke")
def revoke(inv_id: int, request: Request, admin: dict = Depends(require("invitations.manage"))):
    try:
        inv = invitations.revoke(inv_id, admin)
    except InvitationError as e:
        raise _err(e) from e
    audit.record("INVITATION_REVOKE", "success", user=admin, ip=client_ip(request), target=f"invitation:{inv_id}",
                 details=_audit_details(inv))
    return {"invitation": inv, "message": "Invitation revoked. The link no longer works."}


@admin_router.post("/{inv_id}/resend")
def resend(inv_id: int, request: Request, admin: dict = Depends(require("invitations.manage"))):
    try:
        out = invitations.resend(inv_id, admin)
    except InvitationError as e:
        raise _err(e) from e
    audit.record("INVITATION_RESEND", "success", user=admin, ip=client_ip(request), target=f"invitation:{inv_id}",
                 details=_audit_details(out["invitation"], delivery=out["delivery"]["status"]))
    return out


def _limit(request: Request) -> None:
    if not invitation_limiter.allow(client_ip(request) or "unknown"):
        raise HTTPException(429, "Too many invitation attempts. Try again in a few minutes.")


@public_router.post("/verify")
def verify(body: TokenIn, request: Request):
    _limit(request)
    try:
        return {"invitation": invitations.verify(body.token)}
    except InvitationError as e:
        audit.record("INVITATION_VERIFY", "rejected", ip=client_ip(request), details={"reason": e.code})
        raise HTTPException(e.status, {"message": str(e), "field": None}) from e


@public_router.post("/accept", status_code=201)
def accept(body: AcceptIn, request: Request):
    _limit(request)
    if body.password != body.confirm_password:
        raise HTTPException(400, {"message": "Passwords do not match.", "field": "confirm_password"})
    try:
        user, inv = invitations.accept(body.token, body.password)
    except InvitationError as e:
        audit.record("INVITATION_ACCEPT", "rejected", ip=client_ip(request), details={"reason": e.code})
        raise HTTPException(e.status, {"message": str(e), "field": e.field}) from e
    audit.record("INVITATION_ACCEPT", "success", user=user, ip=client_ip(request), target=f"user:{user['id']}",
                 details=_audit_details(inv))
    audit.record("REGISTER", "success", user=user, ip=client_ip(request), target=f"user:{user['id']}",
                 details={"assigned_role": user["role"], "via": "invitation", "invitation_id": inv["id"]})
    return {"message": "Your account has been created. Sign in with your new password.",
            "user": {"email": user["email"], "role": user["role"], "role_label": ROLE_LABELS[user["role"]]}}
