"""Account management. Roles are only ever assigned here, from server-side decisions."""

from __future__ import annotations

import re
import secrets
import string

from app.db.appdb import get_appdb
from app.security.passwords import hash_password, password_problems
from app.security.permissions import ALL_ROLES, ANALYST_SUBROLES, SINGLETON_ROLES

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
EMPLOYEE_ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9\-_/]{1,31}$")
PUBLIC_FIELDS = "id, email, full_name, role, is_active, must_change_password, registration_source, created_at, " \
                "updated_at, last_login_at, employee_id, department, designation, username, phone, " \
                "analyst_subrole, suspended, suspended_reason, deactivated_at, patient_id"
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._\-]{2,31}$")
PHONE_RE = re.compile(r"^\+?[0-9][0-9 \-]{6,19}$")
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


def validate_username(username: str | None) -> str | None:
    if username is None or not str(username).strip():
        return None
    v = str(username).strip().lower()
    if not USERNAME_RE.match(v):
        raise UserError("Username must be 3–32 lowercase letters, digits, '.', '_' or '-'.", "username")
    return v


def validate_phone(phone: str | None) -> str | None:
    if phone is None or not str(phone).strip():
        return None
    v = str(phone).strip()
    if not PHONE_RE.match(v):
        raise UserError("Enter a valid phone number.", "phone")
    return v


def create_user(full_name: str, email: str, password: str, role: str, *, source: str,
                created_by: int | None = None, is_active: bool = True, must_change_password: bool = False,
                employee_id: str | None = None, department: str | None = None, designation: str | None = None,
                username: str | None = None, phone: str | None = None, analyst_subrole: str | None = None,
                patient_id: str | None = None, conn=None) -> dict:
    """Create an account. ``conn`` lets the invitation flow create the user inside its own
    transaction (atomic token consumption + account creation)."""
    name, email = validate_profile(full_name, email)
    if role not in ALL_ROLES:
        raise UserError("Unknown role.", "role")
    if role == "ADMIN" and source not in ADMIN_SOURCES:
        # Administrators are provisioned only through the CLI, never through an API.
        raise UserError("Administrator accounts can only be provisioned by the command-line tool.", "role", 403)
    if analyst_subrole is not None and (role != "ANALYST" or analyst_subrole not in ANALYST_SUBROLES):
        raise UserError("Analyst subrole must be one of: " + ", ".join(ANALYST_SUBROLES) + ".", "analyst_subrole")
    if patient_id is not None and role != "PATIENT":
        raise UserError("Only patient accounts are linked to a patient ID.", "patient_id")
    username = validate_username(username)
    phone = validate_phone(phone)
    problems = password_problems(password, email, name)
    if problems:
        raise UserError(" ".join(problems), "password")
    if employee_id is not None:
        employee_id = validate_employee_id(employee_id)

    def _insert(c) -> int:
        if role in SINGLETON_ROLES and c.execute("SELECT 1 FROM users WHERE role = ?", (role,)).fetchone():
            # One Super Admin and one shared Receptionist account for the whole hospital.
            what = "Super Admin" if role == "ADMIN" else "shared Receptionist"
            raise UserError(f"The {what} account already exists; only one is allowed.", "role", status=409)
        if username and c.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
            raise UserError("This username is already taken.", "username", status=409)
        if patient_id and c.execute("SELECT 1 FROM users WHERE patient_id = ?", (patient_id,)).fetchone():
            raise UserError("This patient already has a portal account.", "patient_id", status=409)
        if c.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
            raise UserError("An account with this email already exists.", "email", status=409)
        if employee_id and c.execute("SELECT 1 FROM users WHERE employee_id = ?", (employee_id,)).fetchone():
            raise UserError("An account with this employee ID already exists.", "employee_id", status=409)
        cur = c.execute(
            "INSERT INTO users (email, full_name, password_hash, role, is_active, must_change_password,"
            " registration_source, created_by, employee_id, department, designation, username, phone,"
            " analyst_subrole, patient_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (email, name, hash_password(password), role, int(is_active), int(must_change_password), source,
             created_by, employee_id, department, designation, username, phone, analyst_subrole, patient_id),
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
    if role is not None and role != user["role"]:
        # Roles are fixed when the account is created (invitation or CLI). Nobody — administrators
        # included — can change a role afterwards; this also closes every escalation path.
        raise UserError("Roles cannot be changed. An account keeps the role it was created with; invite the "
                        "employee again with the correct role if needed.", "role", 403)
    if acting_user_id == user_id and is_active is False:
        raise UserError("You cannot deactivate your own account.", status=409)
    if user["role"] == "ADMIN" and is_active is not None:
        raise UserError("Administrator accounts are protected: their status cannot be changed here.",
                        "role", 403)
    sets, params = [], []
    if is_active is not None:
        sets.append("is_active = ?"); params.append(int(is_active))
        # Deactivation keeps the account row (and everything it authored); it only blocks sign-in.
        sets.append("deactivated_at = " + ("NULL" if is_active else "strftime('%Y-%m-%dT%H:%M:%fZ','now')"))
    if full_name is not None:
        name, _ = validate_profile(full_name, user["email"])
        sets.append("full_name = ?"); params.append(name)
    if sets:
        sets.append("updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')")
        with get_appdb().session() as conn:
            conn.execute(f"UPDATE users SET {', '.join(sets)} WHERE id = ?", (*params, user_id))
    return get_user(user_id)  # type: ignore[return-value]


def set_suspended(user_id: int, suspended: bool, reason: str | None = None) -> dict:
    user = get_user(user_id)
    if not user:
        raise UserError("User not found.", status=404)
    if user["role"] == "ADMIN":
        raise UserError("The Super Admin account cannot be suspended.", "role", 403)
    if suspended and not (reason or "").strip():
        raise UserError("A reason is required to suspend an account.", "reason")
    with get_appdb().session() as conn:
        conn.execute("UPDATE users SET suspended = ?, suspended_reason = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')"
                     " WHERE id = ?", (int(suspended), (reason or "").strip()[:300] if suspended else None, user_id))
    return get_user(user_id)  # type: ignore[return-value]


def set_analyst_subrole(user_id: int, subrole: str | None) -> dict:
    user = get_user(user_id)
    if not user:
        raise UserError("User not found.", status=404)
    if user["role"] != "ANALYST":
        raise UserError("Only analyst accounts have a subrole.", "analyst_subrole")
    if subrole is not None and subrole not in ANALYST_SUBROLES:
        raise UserError("Analyst subrole must be one of: " + ", ".join(ANALYST_SUBROLES) + ".", "analyst_subrole")
    with get_appdb().session() as conn:
        conn.execute("UPDATE users SET analyst_subrole = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') "
                     "WHERE id = ?", (subrole, user_id))
    return get_user(user_id)  # type: ignore[return-value]


def update_contact(user_id: int, *, phone: str | None = None, department: str | None = None,
                   username: str | None = None) -> dict:
    sets, params = [], []
    if phone is not None:
        sets.append("phone = ?"); params.append(validate_phone(phone))
    if department is not None:
        sets.append("department = ?"); params.append(department.strip()[:80] or None)
    if username is not None:
        u = validate_username(username)
        with get_appdb().session() as conn:
            if u and conn.execute("SELECT 1 FROM users WHERE username = ? AND id <> ?", (u, user_id)).fetchone():
                raise UserError("This username is already taken.", "username", status=409)
        sets.append("username = ?"); params.append(u)
    if sets:
        with get_appdb().session() as conn:
            conn.execute(f"UPDATE users SET {', '.join(sets)}, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') "
                         "WHERE id = ?", (*params, user_id))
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
