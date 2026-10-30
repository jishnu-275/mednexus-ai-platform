"""Employee invitations.

Security properties:
* Tokens are 256-bit ``secrets.token_urlsafe`` values. Only their SHA-256 hash is stored; the
  plaintext exists only in the email (or, in development mode, the administrator's response).
* Links carry the token in the URL fragment (``/invite#token=…``), which browsers never send to
  the server, so tokens do not appear in access logs. Tokens are never written to the audit log.
* An invitation is bound to one email, employee ID and role (DOCTOR/NURSE/STAFF/ANALYST — never
  ADMIN). The employee cannot change any of them.
* Single use: acceptance flips ``pending → accepted`` with a conditional UPDATE inside a
  ``BEGIN IMMEDIATE`` transaction that also creates the account, so concurrent submissions
  cannot both succeed. Expired and revoked invitations are rejected.
* Partial unique indexes allow only one pending invitation per email and per employee ID.
* Resending rotates the token (the old link stops working) and resets the expiry.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from app.config import get_settings
from app.db.appdb import get_appdb
from app.security.permissions import EMPLOYEE_ROLES, ROLE_LABELS
from app.services import app_settings, email, users
from app.services.users import UserError

TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-]{30,100}$")
PUBLIC_FIELDS = ("id, email, full_name, employee_id, department, designation, role, status, created_by, created_at, "
                 "expires_at, accepted_at, accepted_user_id, revoked_at, revoked_by, send_count, last_sent_at, "
                 "delivery_status, delivery_detail")


class InvitationError(ValueError):
    def __init__(self, message: str, status: int = 400, field: str | None = None, code: str = "invalid"):
        super().__init__(message)
        self.status = status
        self.field = field
        self.code = code


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def expire_stale(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE invitations SET status = 'expired' WHERE status = 'pending' AND expires_at < ?",
                 (_iso(_now()),))


def invitation_link(token: str) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}/invite#token={token}"


def _send(inv: dict, token: str) -> email.DeliveryResult:
    hospital = app_settings.get("hospital_name")
    expires = datetime.strptime(inv["expires_at"], "%Y-%m-%dT%H:%M:%S.%fZ").strftime("%d %b %Y %H:%M UTC")
    body = (
        f"Hello {inv['full_name']},\n\n"
        f"{hospital} has invited you to MEDNEXUS AI as {ROLE_LABELS[inv['role']]} "
        f"(employee ID {inv['employee_id']}).\n\n"
        f"Open this link to verify your invitation and create your password:\n{invitation_link(token)}\n\n"
        f"The link can be used once and expires on {expires}.\n"
        "If you were not expecting this invitation, ignore this email.\n\n"
        "MEDNEXUS AI never asks for your password by email."
    )
    return email.send(inv["email"], f"Your MEDNEXUS AI invitation — {hospital}", body)


def _row(conn, inv_id: int) -> dict | None:
    r = conn.execute(f"SELECT {PUBLIC_FIELDS} FROM invitations WHERE id = ?", (inv_id,)).fetchone()
    return dict(r) if r else None


def _deliver(inv_id: int, token: str) -> tuple[dict, email.DeliveryResult]:
    db = get_appdb()
    with db.session() as conn:
        inv = _row(conn, inv_id)
    result = _send(inv, token)
    with db.session() as conn:
        conn.execute("UPDATE invitations SET send_count = send_count + 1, last_sent_at = ?, delivery_status = ?, "
                     "delivery_detail = ? WHERE id = ?", (_iso(_now()), result.status, result.detail, inv_id))
        inv = _row(conn, inv_id)
    return inv, result


def _delivery_payload(inv: dict, result: email.DeliveryResult, token: str) -> dict:
    out = {"invitation": inv, "delivery": {"status": result.status, "detail": result.detail,
                                           "delivered": result.delivered}}
    if result.status == "not_sent_dev":
        # Development only: the link is returned so it can be shared manually. It is clearly not
        # a delivered email and is not persisted anywhere except the local outbox file.
        out["dev_link"] = invitation_link(token)
    return out


def create(admin: dict, *, full_name: str, email_addr: str, employee_id: str, role: str,
           department: str | None = None, designation: str | None = None) -> dict:
    role = (role or "").upper()
    if role not in EMPLOYEE_ROLES:
        raise InvitationError("Invitations can assign Doctor, Nurse, Operations Staff or Analyst only.", 403, "role")
    try:
        name, addr = users.validate_profile(full_name, email_addr)
        emp = users.validate_employee_id(employee_id)
    except UserError as e:
        raise InvitationError(str(e), 400, e.field) from e
    department = (department or "").strip() or None
    designation = (designation or "").strip() or None
    for label, v in (("Department", department), ("Designation", designation)):
        if v and (len(v) > 80 or any(ch in v for ch in "<>{}")):
            raise InvitationError(f"{label} must be at most 80 plain characters.", 400, label.lower())
    token = secrets.token_urlsafe(32)
    now = _now()
    expires = now + timedelta(hours=int(app_settings.get("invitation_expiry_hours")))
    db = get_appdb()
    with db.write_lock, db.session() as conn:
        expire_stale(conn)
        if conn.execute("SELECT 1 FROM users WHERE email = ?", (addr,)).fetchone():
            raise InvitationError("An account with this email already exists.", 409, "email")
        if conn.execute("SELECT 1 FROM users WHERE employee_id = ?", (emp,)).fetchone():
            raise InvitationError("An account with this employee ID already exists.", 409, "employee_id")
        if conn.execute("SELECT 1 FROM invitations WHERE email = ? AND status = 'pending'", (addr,)).fetchone():
            raise InvitationError("A pending invitation already exists for this email. Resend or revoke it.",
                                  409, "email")
        if conn.execute("SELECT 1 FROM invitations WHERE employee_id = ? AND status = 'pending'", (emp,)).fetchone():
            raise InvitationError("A pending invitation already exists for this employee ID.", 409, "employee_id")
        cur = conn.execute(
            "INSERT INTO invitations (email, full_name, employee_id, department, designation, role, token_hash,"
            " status, created_by, created_at, expires_at) VALUES (?,?,?,?,?,?,?, 'pending', ?,?,?)",
            (addr, name, emp, department, designation, role, hash_token(token), admin["id"], _iso(now),
             _iso(expires)))
        inv_id = cur.lastrowid
    inv, result = _deliver(inv_id, token)
    return _delivery_payload(inv, result, token)


def list_invitations(status: str | None = None, role: str | None = None, search: str | None = None) -> list[dict]:
    db = get_appdb()
    where, params = [], []
    if status:
        where.append("i.status = ?"); params.append(status)
    if role:
        where.append("i.role = ?"); params.append(role)
    if search:
        where.append("(i.full_name LIKE ? OR i.email LIKE ? OR i.employee_id LIKE ?)")
        params.extend([f"%{search}%"] * 3)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with db.session() as conn:
        expire_stale(conn)
        rows = conn.execute(
            f"SELECT i.*, u.email AS created_by_email FROM invitations i LEFT JOIN users u ON u.id = i.created_by"
            f"{clause} ORDER BY i.created_at DESC LIMIT 500", params).fetchall()
    return [{k: r[k] for k in r.keys() if k != "token_hash"} for r in rows]


def revoke(inv_id: int, admin: dict) -> dict:
    db = get_appdb()
    with db.write_lock, db.session() as conn:
        expire_stale(conn)
        cur = conn.execute("UPDATE invitations SET status = 'revoked', revoked_at = ?, revoked_by = ? "
                           "WHERE id = ? AND status = 'pending'", (_iso(_now()), admin["id"], inv_id))
        inv = _row(conn, inv_id)
    if not inv:
        raise InvitationError("Invitation not found.", 404)
    if cur.rowcount != 1:
        raise InvitationError(f"Only pending invitations can be revoked (this one is {inv['status']}).", 409)
    return inv


def resend(inv_id: int, admin: dict) -> dict:
    """Rotate the token, reset the expiry and send again. Works for pending or expired invitations."""
    token = secrets.token_urlsafe(32)
    expires = _now() + timedelta(hours=int(app_settings.get("invitation_expiry_hours")))
    db = get_appdb()
    with db.write_lock, db.session() as conn:
        expire_stale(conn)
        inv = _row(conn, inv_id)
        if not inv:
            raise InvitationError("Invitation not found.", 404)
        if inv["status"] not in {"pending", "expired"}:
            raise InvitationError(f"A {inv['status']} invitation cannot be resent.", 409)
        if conn.execute("SELECT 1 FROM users WHERE email = ? OR employee_id = ?",
                        (inv["email"], inv["employee_id"])).fetchone():
            raise InvitationError("An account already exists for this email or employee ID.", 409)
        try:
            conn.execute("UPDATE invitations SET token_hash = ?, status = 'pending', expires_at = ? WHERE id = ?",
                         (hash_token(token), _iso(expires), inv_id))
        except sqlite3.IntegrityError as e:
            raise InvitationError("Another pending invitation exists for this email or employee ID.", 409) from e
    inv, result = _deliver(inv_id, token)
    return _delivery_payload(inv, result, token)


def _lookup(conn, token: str) -> dict:
    if not token or not TOKEN_RE.match(token):
        raise InvitationError("This invitation link is invalid.", 400, code="invalid")
    h = hash_token(token)
    row = conn.execute(f"SELECT {PUBLIC_FIELDS}, token_hash FROM invitations WHERE token_hash = ?", (h,)).fetchone()
    if not row or not hmac.compare_digest(row["token_hash"], h):
        raise InvitationError("This invitation link is invalid or has been replaced by a newer one.", 404,
                              code="invalid")
    inv = dict(row)
    inv.pop("token_hash")
    if inv["status"] == "accepted":
        raise InvitationError("This invitation has already been used. Sign in instead.", 410, code="used")
    if inv["status"] == "revoked":
        raise InvitationError("This invitation has been revoked. Contact your administrator.", 410, code="revoked")
    if inv["status"] == "expired" or inv["expires_at"] < _iso(_now()):
        raise InvitationError("This invitation has expired. Ask your administrator to resend it.", 410,
                              code="expired")
    return inv


def public_view(inv: dict) -> dict:
    return {"full_name": inv["full_name"], "email": inv["email"], "employee_id": inv["employee_id"],
            "department": inv["department"], "designation": inv["designation"], "role": inv["role"],
            "role_label": ROLE_LABELS[inv["role"]], "expires_at": inv["expires_at"],
            "hospital_name": app_settings.get("hospital_name")}


def verify(token: str) -> dict:
    db = get_appdb()
    with db.session() as conn:
        expire_stale(conn)
        inv = _lookup(conn, token)
    return public_view(inv)


def accept(token: str, password: str) -> tuple[dict, dict]:
    """Consume the invitation and create the account atomically. Returns (user, invitation)."""
    db = get_appdb()
    conn = sqlite3.connect(db.path, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            expire_stale(conn)
            inv = _lookup(conn, token)
            claimed = conn.execute(
                "UPDATE invitations SET status = 'accepted', accepted_at = ? "
                "WHERE id = ? AND status = 'pending' AND expires_at >= ?",
                (_iso(_now()), inv["id"], _iso(_now()))).rowcount
            if claimed != 1:
                raise InvitationError("This invitation is no longer valid.", 410, code="used")
            try:
                user = users.create_user(inv["full_name"], inv["email"], password, inv["role"], source="invitation",
                                         created_by=inv["created_by"], employee_id=inv["employee_id"],
                                         department=inv["department"], designation=inv["designation"], conn=conn)
            except UserError as e:
                raise InvitationError(str(e), e.status, "password" if e.field == "password" else e.field,
                                      code="account") from e
            conn.execute("UPDATE invitations SET accepted_user_id = ? WHERE id = ?", (user["id"], inv["id"]))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
    return user, inv
