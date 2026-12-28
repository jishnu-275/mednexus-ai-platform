"""Test configuration.

The supplied database is used read-only as the source of truth. Each test session gets its own
working copy and application database in a temporary directory, so tests that import data never
touch the project's working copy (and can never touch the original).
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from pathlib import Path

import pytest

_TMP = Path(tempfile.mkdtemp(prefix="mednexus_test_"))
os.environ.update({
    "MEDNEXUS_WORKING_DB": str(_TMP / "working.sqlite"),
    "MEDNEXUS_APP_DB": str(_TMP / "app.sqlite"),
    "MEDNEXUS_BACKUP_DIR": str(_TMP / "backups"),
    "MEDNEXUS_UPLOAD_DIR": str(_TMP / "uploads"),
    "MEDNEXUS_OUTBOX_DIR": str(_TMP / "outbox"),
    "MEDNEXUS_EMAIL_MODE": "dev",
    "MEDNEXUS_NL_ENGINE": os.environ.get("MEDNEXUS_TEST_NL_ENGINE", "rules"),
    "MEDNEXUS_REGISTRATION_MODE": "open",
    "MEDNEXUS_LOGIN_MAX_FAILURES": "5",
    "MEDNEXUS_DEMO_ASSIGNMENTS": "false",
})

from fastapi.testclient import TestClient  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db import appdb, hospital  # noqa: E402

get_settings.cache_clear()
appdb.set_appdb(None)
hospital.set_hospital(None)

from app.main import app  # noqa: E402
from app.security.sessions import throttle  # noqa: E402
from app.services import users  # noqa: E402

PASSWORD = "Str0ng!Passw0rd"


@pytest.fixture(scope="session")
def hosp():
    h = hospital.get_hospital()
    assert h.available, h.error
    return h


@pytest.fixture(scope="session")
def original_conn(hosp):
    conn = hospital.open_readonly(hosp.original_path)
    yield conn
    conn.close()


def _ensure_user(role: str, email: str | None = None, active: bool = True) -> dict:
    email = email or f"{role.lower()}@test.mednexus.local"
    existing = users.get_user_with_hash(email)
    if existing:
        return existing
    return users.create_user(f"Test {role.title()}", email, PASSWORD, role, source="test", is_active=active)


class RoleClient(TestClient):
    csrf: str = ""
    user: dict = {}

    def mutate(self, method: str, url: str, **kw):
        headers = kw.pop("headers", {}) or {}
        headers.setdefault("X-CSRF-Token", self.csrf)
        return self.request(method, url, headers=headers, **kw)


def login_client(email: str, password: str = PASSWORD) -> RoleClient:
    c = RoleClient(app)
    r = c.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    c.csrf = r.json()["csrf_token"]
    c.user = r.json()["user"]
    return c


@pytest.fixture(scope="session")
def client_for(hosp):
    cache: dict[str, RoleClient] = {}

    def make(role: str) -> RoleClient:
        if role not in cache:
            u = _ensure_user(role)
            cache[role] = login_client(u["email"])
        return cache[role]

    return make


@pytest.fixture
def anon(hosp):
    return TestClient(app)


@pytest.fixture(autouse=True)
def _reset_throttle():
    from app.security.ratelimit import invitation_limiter, login_failure_limiter
    throttle._failures.clear()
    invitation_limiter.reset()
    login_failure_limiter.reset()
    yield


@pytest.fixture
def tmp_dir():
    d = Path(tempfile.mkdtemp(prefix="mnx_case_", dir=_TMP))
    yield d
    shutil.rmtree(d, ignore_errors=True)


def assign_patient(client, patient_id: str) -> None:
    """Give a test clinician a care relationship with a patient (as a ward assignment would)."""
    from app.db.appdb import get_appdb
    with get_appdb().session() as conn:
        if not conn.execute("SELECT 1 FROM patient_assignments WHERE patient_id = ? AND user_id = ? AND active = 1",
                            (patient_id, client.user["id"])).fetchone():
            conn.execute("INSERT INTO patient_assignments (patient_id, user_id, role, reason) VALUES (?,?,?,'test')",
                         (patient_id, client.user["id"], client.user["role"]))


def count_rows(h, table: str) -> int:
    conn = h.connect_readonly()
    try:
        return conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    finally:
        conn.close()


def direct(h, sql: str, params=()):
    conn = sqlite3.connect(f"{h.working_path.as_uri()}?mode=ro", uri=True)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()
