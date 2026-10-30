"""Audit trail: coverage, append-only protection, integrity chain, no secrets."""

import sqlite3

import pytest

from app.db.appdb import get_appdb
from app.services import audit
from tests.conftest import PASSWORD


def test_security_events_are_recorded(client_for, anon):
    anon.post("/api/auth/login", json={"email": "admin@test.mednexus.local", "password": "Wrong!Passw0rd1"})
    c = client_for("ANALYST")
    c.mutate("POST", "/api/query/ask", json={"question": "count patients"})
    c.get("/api/admin/users")  # denied
    with get_appdb().session() as conn:
        actions = {(r["action"], r["outcome"]) for r in conn.execute("SELECT action, outcome FROM audit_events")}
    for expected in [("LOGIN", "failed"), ("LOGIN", "success"), ("QUERY_RUN", "success"), ("ACCESS_DENIED", "denied")]:
        assert expected in actions


def test_audit_log_is_append_only():
    audit.record("TEST_EVENT", "success", actor_email="tester")
    with get_appdb().session() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE audit_events SET outcome = 'tampered'")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM audit_events")


def test_hash_chain_verifies():
    audit.record("TEST_EVENT", "success", actor_email="tester", details={"n": 1})
    assert audit.verify_chain()["valid"]


def test_no_passwords_or_tokens_in_audit():
    audit.record("TEST_EVENT", "success", actor_email="tester", details={"password": PASSWORD, "token": "abc"})
    with get_appdb().session() as conn:
        blob = " ".join(r[0] or "" for r in conn.execute("SELECT details FROM audit_events"))
    assert PASSWORD not in blob and '"token": "abc"' not in blob


def test_audit_api_is_admin_only(client_for):
    for role in ["DOCTOR", "NURSE", "STAFF", "ANALYST"]:
        assert client_for(role).get("/api/audit").status_code == 403
    full = client_for("ADMIN").get("/api/audit").json()
    assert full["integrity"]["valid"] and full["total"] > 0
    assert all(i["description"] for i in full["items"])
    nurse_email = client_for("NURSE").user["email"]
    filtered = client_for("ADMIN").get(f"/api/audit?actor={nurse_email}&action=LOGIN").json()
    assert filtered["items"] and all(i["actor_email"] == nurse_email for i in filtered["items"])
    assert client_for("ADMIN").get("/api/audit?q=ACCESS_DENIED").json()["total"] >= 1


def test_refused_role_change_audit_is_readable(client_for):
    from app.services import users
    u = users.create_user("Audit Target", "audit.target@example.org", "Str0ng!Passw0rd", "DOCTOR", source="test")
    admin = client_for("ADMIN")
    assert admin.mutate("PATCH", f"/api/admin/users/{u['id']}", json={"role": "NURSE"}).status_code == 403
    ev = admin.get("/api/audit?action=ROLE_CHANGE").json()["items"][0]
    assert ev["outcome"] == "denied"
    assert ev["details"]["previous_role"] == "DOCTOR" and ev["details"]["requested_role"] == "NURSE"
    assert ev["details"]["target_email"] == "audit.target@example.org"
    assert "DOCTOR" in ev["description"] and "NURSE" in ev["description"] and "denied" in ev["description"]


def test_audit_details_contain_no_patient_rows(client_for):
    c = client_for("DOCTOR")
    c.mutate("POST", "/api/query/ask", json={"question": "list allergies severe"})
    with get_appdb().session() as conn:
        d = conn.execute("SELECT details FROM audit_events WHERE action = 'QUERY_RUN' ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert "PAT0" not in d  # only metadata (tables, row count)
