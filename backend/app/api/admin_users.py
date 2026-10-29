"""User and role management (ADMIN only)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.security.deps import client_ip, require
from app.security.permissions import ALL_ROLES, policy_matrix
from app.security.sessions import revoke_user_sessions
from app.services import audit, users
from app.services.users import UserError

router = APIRouter(prefix="/api/admin/users", tags=["admin"])


class CreateUserIn(BaseModel):
    full_name: str = Field(max_length=200)
    email: str = Field(max_length=320)
    role: str
    password: str | None = Field(default=None, max_length=256)  # omitted => temporary password generated


class UpdateUserIn(BaseModel):
    role: str | None = None
    is_active: bool | None = None
    full_name: str | None = Field(default=None, max_length=200)


def _err(e: UserError):
    return HTTPException(e.status, {"message": str(e), "field": e.field})


@router.get("")
def list_users(_: dict = Depends(require("users.manage"))):
    return {"users": users.list_users(), "roles": ALL_ROLES, "policies": policy_matrix()}


@router.post("", status_code=201)
def create_user(body: CreateUserIn, request: Request, admin: dict = Depends(require("users.manage"))):
    temp = body.password is None
    password = body.password or users.generate_temporary_password()
    try:
        user = users.create_user(body.full_name, body.email, password, body.role.upper(), source="admin",
                                 created_by=admin["id"], must_change_password=temp)
    except UserError as e:
        audit.record("USER_CREATE", "failed", user=admin, ip=client_ip(request), details={"reason": str(e)})
        raise _err(e) from e
    audit.record("USER_CREATE", "success", user=admin, ip=client_ip(request), target=f"user:{user['id']}",
                 details={"email": user["email"], "role": user["role"]})
    return {"user": user, "temporary_password": password if temp else None}


@router.patch("/{user_id}")
def update_user(user_id: int, body: UpdateUserIn, request: Request, admin: dict = Depends(require("users.manage"))):
    before = users.get_user(user_id)
    try:
        user = users.update_user(user_id, role=body.role.upper() if body.role else None, is_active=body.is_active,
                                 full_name=body.full_name, acting_user_id=admin["id"])
    except UserError as e:
        audit.record("USER_UPDATE", "failed", user=admin, ip=client_ip(request), target=f"user:{user_id}",
                     details={"reason": str(e)})
        raise _err(e) from e
    changes = {k: {"from": before[k], "to": user[k]} for k in ("role", "is_active", "full_name")
               if before and before[k] != user[k]}
    if "role" in changes or user["is_active"] == 0:
        revoke_user_sessions(user_id)  # new role / deactivation takes effect immediately
    audit.record("USER_UPDATE", "success", user=admin, ip=client_ip(request), target=f"user:{user_id}",
                 details={"changes": changes})
    return {"user": user}


@router.post("/{user_id}/reset-password")
def reset_password(user_id: int, request: Request, admin: dict = Depends(require("users.manage"))):
    target = users.get_user(user_id)
    if not target:
        raise HTTPException(404, "User not found.")
    temp = users.generate_temporary_password()
    users.set_password(user_id, temp, must_change=True)
    revoke_user_sessions(user_id)
    audit.record("PASSWORD_RESET", "success", user=admin, ip=client_ip(request), target=f"user:{user_id}")
    return {"temporary_password": temp,
            "message": "Share this temporary password securely. The user must change it at next sign-in."}
