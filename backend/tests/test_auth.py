"""Registration, login/logout, sessions, CSRF, password handling."""

from fastapi.testclient import TestClient

from app.db.appdb import get_appdb
from app.main import app
from tests.conftest import PASSWORD, login_client


def _register(c, email, password=PASSWORD, confirm=None, name="New Person", **extra):
    return c.post("/api/auth/register", json={"full_name": name, "email": email, "password": password,
                                              "confirm_password": confirm or password, **extra})


def test_register_login_access_logout(anon):
    r = _register(anon, "new.user@example.org")
    assert r.status_code == 201, r.text
    assert r.json()["user"]["role"] == "ANALYST"
    c = login_client("new.user@example.org")
    me = c.get("/api/auth/me").json()
    assert me["user"]["full_name"] == "New Person" and me["user"]["role"] == "ANALYST"
    assert c.get("/api/dashboard").status_code == 200
    assert c.get("/api/admin/users").status_code == 403
    assert c.mutate("POST", "/api/auth/logout").status_code == 200
    assert c.get("/api/auth/me").status_code == 401
    assert c.get("/api/dashboard").status_code == 401


def test_self_registration_cannot_choose_privileged_role(anon):
    r = _register(anon, "sneaky@example.org", role="ADMIN")
    assert r.status_code == 201
    assert r.json()["user"]["role"] == "ANALYST"
    c = login_client("sneaky@example.org")
    assert c.get("/api/admin/users").status_code == 403
    # Modified API calls cannot elevate either.
    assert c.mutate("PATCH", f"/api/admin/users/{c.user['id']}", json={"role": "ADMIN"}).status_code == 403
    assert c.mutate("PATCH", "/api/settings", json={"role": "ADMIN"}).status_code == 200  # unknown field ignored
    assert c.get("/api/auth/me").json()["user"]["role"] == "ANALYST"


def test_duplicate_email_rejected_case_insensitive(anon):
    assert _register(anon, "dup@example.org").status_code == 201
    r = _register(anon, "DUP@Example.org")
    assert r.status_code == 409
    assert r.json()["field"] == "email"


def test_validation_errors(anon):
    assert _register(anon, "not-an-email").json()["field"] == "email"
    r = _register(anon, "weak@example.org", password="short")
    assert r.status_code == 400 and r.json()["field"] == "password"
    r = _register(anon, "mismatch@example.org", confirm="Different!Passw0rd")
    assert r.status_code == 400 and r.json()["field"] == "confirm_password"
    r = _register(anon, "noname@example.org", name=" ")
    assert r.json()["field"] == "full_name"


def test_password_stored_as_argon2_hash(anon):
    _register(anon, "hashcheck@example.org")
    with get_appdb().session() as conn:
        h = conn.execute("SELECT password_hash FROM users WHERE email = 'hashcheck@example.org'").fetchone()[0]
    assert h.startswith("$argon2id$") and PASSWORD not in h


def test_invalid_credentials_and_lockout(anon):
    _register(anon, "locky@example.org")
    for _ in range(5):
        r = anon.post("/api/auth/login", json={"email": "locky@example.org", "password": "Wrong!Passw0rd1"})
        assert r.status_code == 401
        assert r.json()["detail"] == "Invalid email or password."
    r = anon.post("/api/auth/login", json={"email": "locky@example.org", "password": PASSWORD})
    assert r.status_code == 429
    # Unknown accounts get the same generic message.
    r = anon.post("/api/auth/login", json={"email": "nobody@example.org", "password": PASSWORD})
    assert r.status_code == 401 and r.json()["detail"] == "Invalid email or password."


def test_protected_endpoints_require_session(anon):
    for path in ["/api/dashboard", "/api/explorer/tables", "/api/analytics", "/api/history", "/api/audit",
                 "/api/settings", "/api/admin/users", "/api/admin/uploads", "/api/system/status"]:
        assert anon.get(path).status_code == 401, path
    assert anon.post("/api/query/ask", json={"question": "count patients"}).status_code == 401


def test_csrf_token_required_for_mutations(client_for):
    c = client_for("ANALYST")
    r = c.post("/api/query/ask", json={"question": "count patients"})  # no CSRF header
    assert r.status_code == 403
    r = c.post("/api/query/ask", json={"question": "count patients"}, headers={"X-CSRF-Token": "forged"})
    assert r.status_code == 403
    assert c.mutate("POST", "/api/query/ask", json={"question": "count patients"}).status_code == 200


def test_cross_origin_mutation_rejected(client_for):
    c = client_for("ANALYST")
    r = c.mutate("POST", "/api/query/ask", json={"question": "count patients"},
                 headers={"Origin": "https://evil.example", "X-CSRF-Token": c.csrf})
    assert r.status_code == 403


def test_session_cookie_flags(anon):
    _register(anon, "cookie@example.org")
    c = TestClient(app)
    r = c.post("/api/auth/login", json={"email": "cookie@example.org", "password": PASSWORD})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    assert "csrf_token" in r.json() and "password" not in r.text.lower().replace("must_change_password", "")


def test_change_password_flow(anon):
    _register(anon, "changer@example.org")
    c = login_client("changer@example.org")
    r = c.mutate("POST", "/api/auth/change-password", json={"current_password": "Wrong!Passw0rd1",
                                                            "new_password": "N3w!Password99", "confirm_password": "N3w!Password99"})
    assert r.status_code == 400 and r.json()["field"] == "current_password"
    r = c.mutate("POST", "/api/auth/change-password", json={"current_password": PASSWORD,
                                                            "new_password": "N3w!Password99", "confirm_password": "N3w!Password99"})
    assert r.status_code == 200
    login_client("changer@example.org", "N3w!Password99")


def test_admin_reset_forces_password_change(client_for, anon):
    _register(anon, "forgetful@example.org")
    admin = client_for("ADMIN")
    uid = next(u["id"] for u in admin.get("/api/admin/users").json()["users"] if u["email"] == "forgetful@example.org")
    temp = admin.mutate("POST", f"/api/admin/users/{uid}/reset-password").json()["temporary_password"]
    c = login_client("forgetful@example.org", temp)
    assert c.get("/api/auth/me").json()["user"]["must_change_password"] == 1
    assert c.mutate("POST", "/api/query/ask", json={"question": "count patients"}).status_code == 403
    c.mutate("POST", "/api/auth/change-password", json={"current_password": temp, "new_password": "Fresh!Passw0rd2",
                                                        "confirm_password": "Fresh!Passw0rd2"})
    c2 = login_client("forgetful@example.org", "Fresh!Passw0rd2")
    assert c2.mutate("POST", "/api/query/ask", json={"question": "count patients"}).status_code == 200


def test_approval_mode_creates_inactive_account(anon, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "registration_mode", "approval")
    r = _register(anon, "pending@example.org")
    assert r.status_code == 201 and r.json()["user"]["is_active"] is False
    r = anon.post("/api/auth/login", json={"email": "pending@example.org", "password": PASSWORD})
    assert r.status_code == 403
    monkeypatch.setattr(get_settings(), "registration_mode", "disabled")
    assert _register(anon, "blocked@example.org").status_code == 403
