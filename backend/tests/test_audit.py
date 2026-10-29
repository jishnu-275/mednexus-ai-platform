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


def test_audit_api_scopes(client_for):
    nurse = client_for("NURSE")
    mine = nurse.get("/api/audit").json()
    assert mine["items"] and all(i["actor_email"] == nurse.user["email"] for i in mine["items"])
    assert nurse.get("/api/audit?scope=all").status_code == 403
    full = client_for("ADMIN").get("/api/audit?scope=all").json()
    assert full["integrity"]["valid"] and full["total"] >= len(mine["items"])


def test_audit_details_contain_no_patient_rows(client_for):
    c = client_for("DOCTOR")
    c.mutate("POST", "/api/query/ask", json={"question": "list allergies severe"})
    with get_appdb().session() as conn:
        d = conn.execute("SELECT details FROM audit_events WHERE action = 'QUERY_RUN' ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert "PAT0" not in d  # only metadata (engine, tables, row count)
