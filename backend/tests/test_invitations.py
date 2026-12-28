"""Employee invitation workflow: creation, delivery, verification, acceptance and token security."""

import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import pytest

from app.db.appdb import get_appdb
from app.services import invitations
from tests.conftest import PASSWORD, login_client

NEW_PW = "Inv1te!Passw0rd"


def invite(admin, email, role="NURSE", employee_id=None, **extra):
    body = {"full_name": "Asha Rao", "email": email, "employee_id": employee_id or email.split("@")[0][:20].upper(),
            "role": role, "department": "Cardiology", "designation": "Staff nurse", **extra}
    return admin.mutate("POST", "/api/admin/invitations", json=body)


def token_of(resp) -> str:
    return re.search(r"#token=([A-Za-z0-9_\-]+)", resp.json()["dev_link"]).group(1)


def test_full_invitation_flow(client_for, anon):
    admin = client_for("ADMIN")
    r = invite(admin, "asha.rao@hospital.example", role="NURSE", employee_id="NUR-0042")
    assert r.status_code == 201, r.text
    body = r.json()
    # Development mode: clearly not delivered; link returned for manual sharing.
    assert body["delivery"]["status"] == "not_sent_dev" and body["delivery"]["delivered"] is False
    assert "/invite#token=" in body["dev_link"]
    token = token_of(r)
    # Only a hash is stored.
    with get_appdb().session() as conn:
        stored = conn.execute("SELECT token_hash, status FROM invitations WHERE email = ?",
                              ("asha.rao@hospital.example",)).fetchone()
        blob = " ".join(str(v) for row in conn.execute("SELECT * FROM invitations") for v in tuple(row))
        audit_blob = " ".join(r[0] or "" for r in conn.execute("SELECT details FROM audit_events"))
    assert stored["token_hash"] == invitations.hash_token(token) and token not in blob and token not in audit_blob
    assert stored["status"] == "pending"
    # Verify shows bound details.
    v = anon.post("/api/invitations/verify", json={"token": token}).json()["invitation"]
    assert v["role"] == "NURSE" and v["employee_id"] == "NUR-0042" and v["email"] == "asha.rao@hospital.example"
    # Accept: role, employee ID and email cannot be changed by the employee.
    a = anon.post("/api/invitations/accept", json={"token": token, "password": NEW_PW, "confirm_password": NEW_PW,
                                                   "role": "ADMIN", "email": "evil@example.org",
                                                   "employee_id": "ADM-1"})
    assert a.status_code == 201, a.text
    c = login_client("asha.rao@hospital.example", NEW_PW)
    me = c.get("/api/auth/me").json()
    assert me["user"]["role"] == "NURSE" and me["user"]["employee_id"] == "NUR-0042"
    assert me["user"]["must_change_password"] == 0  # created their own password: no forced change
    assert me["pages"][0] == "dashboard" and "care.vitals" in me["pages"]
    # Single use.
    again = anon.post("/api/invitations/accept", json={"token": token, "password": NEW_PW, "confirm_password": NEW_PW})
    assert again.status_code == 410
    assert anon.post("/api/invitations/verify", json={"token": token}).status_code == 410
    with get_appdb().session() as conn:
        ph = conn.execute("SELECT password_hash FROM users WHERE email='asha.rao@hospital.example'").fetchone()[0]
        actions = {r[0] for r in conn.execute("SELECT action FROM audit_events")}
    assert ph.startswith("$argon2id$") and NEW_PW not in ph
    assert {"INVITATION_CREATE", "INVITATION_ACCEPT", "REGISTER"} <= actions


@pytest.mark.parametrize("role", ["ADMIN", "admin", "SUPERUSER"])
def test_cannot_invite_administrators(client_for, role):
    r = invite(client_for("ADMIN"), f"x-{role.lower()}@hospital.example", role=role)
    assert r.status_code == 403


@pytest.mark.parametrize("role", ["DOCTOR", "NURSE", "STAFF", "ANALYST"])
def test_each_employee_role_can_be_invited(client_for, anon, role):
    email = f"{role.lower()}.invitee@hospital.example"
    r = invite(client_for("ADMIN"), email, role=role, employee_id=f"EMP-{role}")
    assert r.status_code == 201
    anon.post("/api/invitations/accept", json={"token": token_of(r), "password": NEW_PW, "confirm_password": NEW_PW})
    assert login_client(email, NEW_PW).get("/api/auth/me").json()["user"]["role"] == role


@pytest.mark.parametrize("role", ["DOCTOR", "NURSE", "STAFF", "ANALYST"])
def test_non_admins_cannot_manage_invitations(client_for, role):
    c = client_for(role)
    assert invite(c, f"blocked-{role}@hospital.example").status_code == 403
    assert c.get("/api/admin/invitations").status_code == 403


def test_duplicates_and_validation(client_for):
    admin = client_for("ADMIN")
    assert invite(admin, "dup.invite@hospital.example", employee_id="DUP-1").status_code == 201
    r = invite(admin, "DUP.INVITE@hospital.example", employee_id="DUP-2")
    assert r.status_code == 409 and r.json()["field"] == "email"
    r = invite(admin, "dup.other@hospital.example", employee_id="dup-1")
    assert r.status_code == 409 and r.json()["field"] == "employee_id"
    existing = client_for("DOCTOR").user["email"]
    assert invite(admin, existing, employee_id="DOC-X").status_code == 409
    assert invite(admin, "not-an-email", employee_id="X-1").json()["field"] == "email"
    assert invite(admin, "bad.id@hospital.example", employee_id="x").json()["field"] == "employee_id"
    assert invite(admin, "bad.id2@hospital.example", employee_id="<script>").json()["field"] == "employee_id"


def test_revoked_and_expired_invitations_rejected(client_for, anon):
    admin = client_for("ADMIN")
    r = invite(admin, "revoke.me@hospital.example", employee_id="REV-1")
    token, inv_id = token_of(r), r.json()["invitation"]["id"]
    assert admin.mutate("POST", f"/api/admin/invitations/{inv_id}/revoke").status_code == 200
    assert admin.mutate("POST", f"/api/admin/invitations/{inv_id}/revoke").status_code == 409
    res = anon.post("/api/invitations/accept", json={"token": token, "password": NEW_PW, "confirm_password": NEW_PW})
    assert res.status_code == 410 and "revoked" in res.json()["detail"]

    r = invite(admin, "expire.me@hospital.example", employee_id="EXP-1")
    token, inv_id = token_of(r), r.json()["invitation"]["id"]
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    with get_appdb().session() as conn:
        conn.execute("UPDATE invitations SET expires_at = ? WHERE id = ?", (past, inv_id))
    res = anon.post("/api/invitations/verify", json={"token": token})
    assert res.status_code == 410 and "expired" in res.json()["detail"]
    listed = admin.get("/api/admin/invitations?status=expired").json()["invitations"]
    assert any(i["id"] == inv_id for i in listed) and all("token_hash" not in i for i in listed)
    # Resend rotates the token: the old link stays dead, the new one works.
    rr = admin.mutate("POST", f"/api/admin/invitations/{inv_id}/resend")
    assert rr.status_code == 200 and rr.json()["invitation"]["status"] == "pending"
    new_token = token_of(rr)
    assert new_token != token
    assert anon.post("/api/invitations/verify", json={"token": token}).status_code == 404
    assert anon.post("/api/invitations/verify", json={"token": new_token}).status_code == 200


def test_invalid_tokens(anon):
    assert anon.post("/api/invitations/verify", json={"token": "short"}).status_code == 400
    assert anon.post("/api/invitations/verify", json={"token": "A" * 43}).status_code == 404
    r = anon.post("/api/invitations/accept", json={"token": "A" * 43, "password": NEW_PW, "confirm_password": NEW_PW})
    assert r.status_code == 404


def test_weak_or_mismatched_password_keeps_invitation_usable(client_for, anon):
    r = invite(client_for("ADMIN"), "weak.pw@hospital.example", employee_id="WPW-1")
    token = token_of(r)
    assert anon.post("/api/invitations/accept", json={"token": token, "password": "weak", "confirm_password": "weak"}
                     ).json()["field"] == "password"
    assert anon.post("/api/invitations/accept", json={"token": token, "password": NEW_PW, "confirm_password": "x"}
                     ).json()["field"] == "confirm_password"
    assert anon.post("/api/invitations/verify", json={"token": token}).status_code == 200


def test_concurrent_acceptance_creates_one_account(client_for, hosp):
    from fastapi.testclient import TestClient

    from app.main import app
    r = invite(client_for("ADMIN"), "race@hospital.example", employee_id="RACE-1")
    token = token_of(r)
    results = []

    def go():
        results.append(TestClient(app).post("/api/invitations/accept", json={
            "token": token, "password": NEW_PW, "confirm_password": NEW_PW}).status_code)

    threads = [threading.Thread(target=go) for _ in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(201) == 1 and all(s in {201, 410, 409} for s in results)
    with get_appdb().session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM users WHERE email='race@hospital.example'").fetchone()[0] == 1


def test_rate_limited(anon):
    codes = [anon.post("/api/invitations/verify", json={"token": "B" * 43}).status_code for _ in range(25)]
    assert 429 in codes


def test_failed_smtp_is_reported_not_delivered(client_for, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "email_mode", "smtp")
    monkeypatch.setattr(get_settings(), "smtp_host", "127.0.0.1")
    monkeypatch.setattr(get_settings(), "smtp_port", 9)  # nothing listens here
    monkeypatch.setattr(get_settings(), "smtp_timeout_seconds", 2.0)
    r = invite(client_for("ADMIN"), "smtp.fail@hospital.example", employee_id="SMTP-1")
    assert r.status_code == 201
    body = r.json()
    assert body["delivery"]["status"] == "failed" and body["delivery"]["delivered"] is False
    assert "dev_link" not in body
    assert body["invitation"]["delivery_status"] == "failed"


def test_public_registration_is_analyst_only(anon):
    for role in ["DOCTOR", "NURSE", "STAFF", "ADMIN"]:
        email = f"public-{role.lower()}@example.org"
        r = anon.post("/api/auth/register", json={"full_name": "Public User", "email": email, "password": PASSWORD,
                                                  "confirm_password": PASSWORD, "role": role})
        assert r.status_code == 201 and r.json()["user"]["role"] == "ANALYST"


def test_migrations_preserve_existing_accounts(tmp_dir):
    """A database created before migrations existed upgrades without losing users."""
    from app.db.appdb import SCHEMA, AppDB
    path = tmp_dir / "legacy.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO users (email, full_name, password_hash, role) VALUES ('old@x.org','Old','h','DOCTOR')")
    conn.commit()
    conn.close()
    db = AppDB(path)
    assert db.applied_migrations == [1, 2, 3, 4]  # 3 = query history details, 4 = roles & clinical workflows
    assert AppDB(path).applied_migrations == []
    with db.session() as c:
        assert c.execute("SELECT email, role, employee_id FROM users").fetchall()[0][:] == ("old@x.org", "DOCTOR", None)
        assert c.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 4
