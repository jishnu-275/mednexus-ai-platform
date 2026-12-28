"""FastAPI dependencies for authentication, CSRF and capability checks."""

from __future__ import annotations

import hmac

from fastapi import Depends, HTTPException, Request, status

from app.config import get_settings
from app.security.permissions import DataPolicy, can_open_page, has_capability
from app.security.sessions import lookup_session
from app.services import audit

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def current_user(request: Request) -> dict:
    token = request.cookies.get(get_settings().cookie_name)
    session = lookup_session(token) if token else None
    if not session:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not signed in or session expired.")
    if request.method not in SAFE_METHODS:
        sent = request.headers.get("X-CSRF-Token", "")
        if not hmac.compare_digest(sent, session["csrf_token"]):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Missing or invalid CSRF token.")
    request.state.user = session
    return session


def require(capability: str):
    """Dependency factory: 401 if signed out, 403 (and audited) if the role lacks the capability."""

    def dep(request: Request, user: dict = Depends(current_user)) -> dict:
        if user.get("must_change_password") and capability not in {"dashboard.view"}:
            # Allow only the endpoints that let the user change the password.
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You must change your temporary password first.")
        if not has_capability(user["role"], capability):
            audit.record("ACCESS_DENIED", "denied", user=user, target=capability, ip=client_ip(request),
                         details={"path": request.url.path})
            raise HTTPException(status.HTTP_403_FORBIDDEN,
                                f"Your role ({user['role']}) is not permitted to perform this action.")
        return user

    return dep


def require_page(page: str):
    """Dependency factory: the role must be allowed to open this workspace page."""

    def dep(request: Request, user: dict = Depends(current_user)) -> dict:
        if user.get("must_change_password"):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You must change your temporary password first.")
        if not can_open_page(user["role"], page):
            deny(request, user, f"page:{page}")
        return user

    return dep


def deny(request: Request, user: dict, target: str, message: str | None = None):
    """Audit and raise a 403 that never echoes restricted data."""
    audit.record("ACCESS_DENIED", "denied", user=user, target=target, ip=client_ip(request),
                 details={"path": request.url.path, "method": request.method})
    raise HTTPException(status.HTTP_403_FORBIDDEN,
                        message or f"Your role ({user['role']}) is not permitted to access this resource.")


def data_policy(user: dict) -> DataPolicy:
    return DataPolicy(user["role"], user.get("analyst_subrole"))
