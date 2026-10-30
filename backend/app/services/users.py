"""Account management. Roles are only ever assigned here, from server-side decisions."""

from __future__ import annotations

import re
import secrets
import string

from app.db.appdb import get_appdb
from app.security.passwords import hash_password, password_problems
from app.security.permissions import ALL_ROLES, EMPLOYEE_ROLES

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
EMPLOYEE_ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9\-_/]{1,31}$")
PUBLIC_FIELDS = "id, email, full_name, role, is_active, must_change_password, registration_source, created_at, " \
                "updated_at, last_login_at, employee_id, department, designation"
ADMIN_SOURCES = {"cli", "cli-demo", "test"}


class UserError(ValueError):
    def __init__(self, message: str, field: str | None = None, status: int = 400):
        super().__init__(message)
        self.field = field
        self.status = status


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def validate_profile(full_name: str, email: str) -> tuple[str, str]:
    name = re.sub(r"\s+", " ", (full_name or "").strip())
    if len(name) < 2 or len(name) > 100:
        raise UserError("Full name must be between 2 and 100 characters.", "full_name")
    if any(ch in name for ch in "<>{}"):
        raise UserError("Full name contains invalid characters.", "full_name")
    email = normalize_email(email)
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise UserError("Enter a valid email address.", "email")
    return name, email


def get_user(user_id: int) -> dict | None:
    with get_appdb().session() as conn:
        row = conn.execute(f"SELECT {PUBLIC_FIELDS} FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def get_user_with_hash(email: str) -> dict | None:
    with get_appdb().session() as conn:
        row = conn.execute(f"SELECT {PUBLIC_FIELDS}, password_hash FROM users WHERE email = ?",
                           (normalize_email(email),)).fetchone()
    return dict(row) if row else None


def list_users() -> list[dict]:
    with get_appdb().session() as conn:
        return [dict(r) for r in conn.execute(f"SELECT {PUBLIC_FIELDS} FROM users ORDER BY created_at")]


def count_admins(active_only: bool = True) -> int:
    with get_appdb().session() as conn:
        q = "SELECT COUNT(*) FROM users WHERE role = 'ADMIN'" + (" AND is_active = 1" if active_only else "")
        return conn.execute(q).fetchone()[0]


def validate_employee_id(employee_id: str) -> str:
    v = (employee_id or "").strip().upper()
    if not EMPLOYEE_ID_RE.match(v):
        raise UserError("Employee ID must be 2–32 letters, digits, '-', '_' or '/'.", "employee_id")
    return v


def create_user(full_name: str, email: str, password: str, role: str, *, source: str,
                created_by: int | None = None, is_active: bool = True, must_change_password: bool = False,
                employee_id: str | None = None, department: str | None = None, designation: str | None = None,
                conn=None) -> dict:
    """Create an account. ``conn`` lets the invitation flow create the user inside its own
    transaction (atomic token consumption + account creation)."""
    name, email = validate_profile(full_name, email)
    if role not in ALL_ROLES:
        raise UserError("Unknown role.", "role")
    if role == "ADMIN" and source not in ADMIN_SOURCES:
        # Administrators are provisioned only through the CLI, never through an API.
        raise UserError("Administrator accounts can only be provisioned by the command-line tool.", "role", 403)
    problems = password_problems(password, email, name)
    if problems:
        raise UserError(" ".join(problems), "password")
    if employee_id is not None:
        employee_id = validate_employee_id(employee_id)

    def _insert(c) -> int:
        if c.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
            raise UserError("An account with this email already exists.", "email", status=409)
        if employee_id and c.execute("SELECT 1 FROM users WHERE employee_id = ?", (employee_id,)).fetchone():
            raise UserError("An account with this employee ID already exists.", "employee_id", status=409)
        cur = c.execute(
            "INSERT INTO users (email, full_name, password_hash, role, is_active, must_change_password,"
            " registration_source, created_by, employee_id, department, designation) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (email, name, hash_password(password), role, int(is_active), int(must_change_password), source,
             created_by, employee_id, department, designation),
        )
        return cur.lastrowid

    if conn is not None:
        user_id = _insert(conn)
        row = conn.execute(f"SELECT {PUBLIC_FIELDS} FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row)
    db = get_appdb()
    with db.write_lock, db.session() as c:
        user_id = _insert(c)
    return get_user(user_id)  # type: ignore[return-value]


def update_user(user_id: int, *, role: str | None = None, is_active: bool | None = None,
                full_name: str | None = None, acting_user_id: int | None = None) -> dict:
    user = get_user(user_id)
    if not user:
        raise UserError("User not found.", status=404)
    if acting_user_id == user_id and (is_active is False or (role is not None and role != user["role"])):
        raise UserError("You cannot change your own role or deactivate your own account.", status=409)
    if role is not None and role not in EMPLOYEE_ROLES:
        # Covers the escalation path (employee -> ADMIN) and unknown roles alike.
        raise UserError("Role must be one of Doctor, Nurse, Operations Staff or Analyst. Administrator "
                        "accounts are provisioned only with the command-line tool.", "role", 403)
    if user["role"] == "ADMIN" and ((role is not None and role != "ADMIN") or is_active is not None):
        raise UserError("Administrator accounts are protected: their role and status cannot be changed here.",
                        "role", 403)
    sets, params = [], []
    if role is not None:
        sets.append("role = ?"); params.append(role)
    if is_active is not None:
        sets.append("is_active = ?"); params.append(int(is_active))
    if full_name is not None:
        name, _ = validate_profile(full_name, user["email"])
        sets.append("full_name = ?"); params.append(name)
    if sets:
        sets.append("updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')")
        with get_appdb().session() as conn:
            conn.execute(f"UPDATE users SET {', '.join(sets)} WHERE id = ?", (*params, user_id))
    return get_user(user_id)  # type: ignore[return-value]


def set_password(user_id: int, new_password: str, *, must_change: bool = False) -> None:
    user = get_user(user_id)
    if not user:
        raise UserError("User not found.", status=404)
    problems = password_problems(new_password, user["email"], user["full_name"])
    if problems:
        raise UserError(" ".join(problems), "new_password")
    with get_appdb().session() as conn:
        conn.execute("UPDATE users SET password_hash = ?, must_change_password = ?,"
                     " updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?",
                     (hash_password(new_password), int(must_change), user_id))


def record_login(user_id: int) -> None:
    with get_appdb().session() as conn:
        conn.execute("UPDATE users SET last_login_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?", (user_id,))


def generate_temporary_password() -> str:
    """Random password that satisfies the policy (shown once to the administrator)."""
    alphabet = string.ascii_letters + string.digits
    while True:
        core = "".join(secrets.choice(alphabet) for _ in range(14))
        pw = core + secrets.choice("!@#$%^&*-_") + secrets.choice(string.digits)
        if not password_problems(pw):
            return pw
