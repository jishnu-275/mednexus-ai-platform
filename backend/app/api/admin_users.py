"""User and role management (ADMIN only).

New employees are onboarded through invitations (``api/invitations.py``); there is no endpoint
that creates accounts with administrator-chosen passwords. Roles assignable here are the
employee roles only — ADMIN accounts are provisioned with the CLI and are protected from
role changes, deactivation and password resets through the API.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.security.deps import client_ip, require
from app.security.permissions import EMPLOYEE_ROLES, ROLE_LABELS, policy_matrix
from app.security.sessions import revoke_user_sessions
from app.services import audit, users
from app.services.users import UserError

router = APIRouter(prefix="/api/admin/users", tags=["admin"])


class UpdateUserIn(BaseModel):
    role: str | None = Field(default=None, max_length=20)
    is_active: bool | None = None
    full_name: str | None = Field(default=None, max_length=200)


def _err(e: UserError):
    return HTTPException(e.status, {"message": str(e), "field": e.field})


@router.get("")
def list_users(_: dict = Depends(require("users.manage"))):
    accounts = users.list_users()
    for u in accounts:
        u["protected"] = u["role"] == "ADMIN"
        u["role_label"] = ROLE_LABELS[u["role"]]
    return {"users": accounts, "assignable_roles": [{"value": r, "label": ROLE_LABELS[r]} for r in EMPLOYEE_ROLES],
            "policies": policy_matrix()}


@router.patch("/{user_id}")
def update_user(user_id: int, body: UpdateUserIn, request: Request, admin: dict = Depends(require("users.manage"))):
    before = users.get_user(user_id)
    if body.role is not None and not body.role.strip():
        raise HTTPException(400, {"message": "Role must not be empty.", "field": "role"})
    requested_role = body.role.strip().upper() if body.role else None
    try:
        user = users.update_user(user_id, role=requested_role, is_active=body.is_active,
                                 full_name=body.full_name, acting_user_id=admin["id"])
    except UserError as e:
        audit.record("ROLE_CHANGE" if requested_role else "USER_UPDATE", "denied" if e.status == 403 else "failed",
                     user=admin, ip=client_ip(request), target=f"user:{user_id}",
                     details={"target_email": before["email"] if before else None,
                              "previous_role": before["role"] if before else None,
                              "requested_role": requested_role, "requested_active": body.is_active,
                              "reason": str(e)})
        raise _err(e) from e
    changes = {k: {"from": before[k], "to": user[k]} for k in ("role", "is_active", "full_name")
               if before and before[k] != user[k]}
    if "role" in changes or "is_active" in changes:
        revoke_user_sessions(user_id)  # new permissions / deactivation take effect immediately
    if "role" in changes:
        audit.record("ROLE_CHANGE", "success", user=admin, ip=client_ip(request), target=f"user:{user_id}",
                     details={"target_email": user["email"], "previous_role": changes["role"]["from"],
                              "new_role": changes["role"]["to"], "sessions_revoked": True})
    if "is_active" in changes:
        audit.record("USER_ACTIVATE" if user["is_active"] else "USER_DEACTIVATE", "success", user=admin,
                     ip=client_ip(request), target=f"user:{user_id}", details={"target_email": user["email"]})
    if "full_name" in changes:
        audit.record("USER_UPDATE", "success", user=admin, ip=client_ip(request), target=f"user:{user_id}",
                     details={"target_email": user["email"], "changed": ["full_name"]})
    user["protected"] = user["role"] == "ADMIN"
    user["role_label"] = ROLE_LABELS[user["role"]]
    return {"user": user}


@router.post("/{user_id}/reset-password")
def reset_password(user_id: int, request: Request, admin: dict = Depends(require("users.manage"))):
    """Issue a temporary password for an existing employee account (forced change at next sign-in)."""
    target = users.get_user(user_id)
    if not target:
        raise HTTPException(404, "User not found.")
    if target["role"] == "ADMIN":
        audit.record("PASSWORD_RESET", "denied", user=admin, ip=client_ip(request), target=f"user:{user_id}",
                     details={"reason": "administrator account"})
        raise HTTPException(403, "Administrator passwords can only be reset with the command-line tool.")
    temp = users.generate_temporary_password()
    users.set_password(user_id, temp, must_change=True)
    revoke_user_sessions(user_id)
    audit.record("PASSWORD_RESET", "success", user=admin, ip=client_ip(request), target=f"user:{user_id}",
                 details={"target_email": target["email"]})
    return {"temporary_password": temp,
            "message": "Share this temporary password securely. The user must change it at next sign-in."}
