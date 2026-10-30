"""Typo-tolerant, ranked, user-isolated history search; option ordering; system settings."""

import pytest

from app.lib.fuzzy import score
from app.lib.ordering import sort_values
from app.services import users
from tests.conftest import PASSWORD, login_client

QUESTIONS = ["Top 5 diagnoses", "How many patients are there?", "Encounters by department", "Beds by status",
             "Average SpO2 by ventilator status", "Monthly encounters", "Diagnoses by category"]


@pytest.fixture(scope="module")
def searcher(hosp):
    users.create_user("History Searcher", "searcher@example.org", PASSWORD, "DOCTOR", source="test")
    c = login_client("searcher@example.org")
    for q in QUESTIONS:
        assert c.mutate("POST", "/api/query/ask", json={"question": q}).status_code == 200
    return c


def search(c, term, **params):
    return c.get("/api/history", params={"search": term, **params}).json()


@pytest.mark.parametrize("term,expected", [
    ("Top 5 diagnoses", "Top 5 diagnoses"),            # exact
    ("diagnos", "Top 5 diagnoses"),                    # partial word
    ("diagnois", "Top 5 diagnoses"),                   # transposition
    ("diagnoss", "Top 5 diagnoses"),                   # missing character
    ("patint", "How many patients are there?"),        # missing character
    ("patiennts", "How many patients are there?"),     # extra character
    ("encountrs", "Encounters by department"),
    ("bed statuz", "Beds by status"),                  # multiple terms + typo
    ("BEDS", "Beds by status"),                        # case-insensitive
    ("bed", "Beds by status"),                         # singular/plural
])
def test_typo_tolerant_matches(searcher, term, expected):
    items = search(searcher, term)["items"]
    assert any(i["question"] == expected for i in items), [i["question"] for i in items]


def test_unrelated_terms_return_nothing(searcher):
    assert search(searcher, "zebra")["total"] == 0
    assert search(searcher, "xyz")["total"] == 0


def test_empty_search_returns_everything(searcher):
    assert search(searcher, "")["total"] >= len(QUESTIONS)


def test_ranking_exact_before_typo(searcher):
    items = search(searcher, "diagnoses")["items"]
    assert items[0]["match_score"] >= items[-1]["match_score"]
    exact = search(searcher, "Top 5 diagnoses")["items"]
    assert exact[0]["question"] == "Top 5 diagnoses"
    assert score("diagnoses", "Diagnoses by category") > score("diagnois", "Diagnoses by category") > 0


def test_status_filter_and_pagination(searcher):
    ok = search(searcher, "diagnoses", status="success")
    assert all(i["status"] == "success" for i in ok["items"])
    page = searcher.get("/api/history", params={"search": "encounters", "limit": 1}).json()
    assert len(page["items"]) == 1 and page["total"] >= 2


def test_search_is_user_isolated(searcher, client_for):
    other = client_for("NURSE")
    assert all(i["user_id"] == other.user["id"] for i in search(other, "diagnois")["items"])
    assert not any(i["user_email"] == "searcher@example.org" for i in search(other, "diagnoses")["items"])


# ----------------------------------------------------------------------------- ordering helper
def test_option_ordering():
    assert sort_values(None, None, ["b", "A", " a", "C"]) == ["A", "b", "C"]
    assert sort_values(None, None, ["Severe", "Mild", "Moderate"]) == ["Mild", "Moderate", "Severe"]
    assert sort_values(None, None, ["Red", "Blue", "Green", "Yellow", "Orange"]) == ["Red", "Orange", "Yellow",
                                                                                     "Green", "Blue"]
    assert sort_values(None, None, ["10", "2", "1"]) == ["1", "2", "10"]
    assert sort_values(None, None, ["2025-02", "2024-12"]) == ["2024-12", "2025-02"]
    assert sort_values(None, None, ["STAT", "Routine", "Urgent"]) == ["Routine", "Urgent", "STAT"]


def test_explorer_values_are_ordered(client_for):
    cols = client_for("ADMIN").get("/api/explorer/tables/emergency_visits").json()["columns"]
    triage = next(c for c in cols if c["name"] == "triage_category")["values"]
    assert triage == ["Red", "Orange", "Yellow", "Green", "Blue"]
    dept = next(c for c in client_for("ADMIN").get("/api/explorer/tables/departments").json()["columns"]
                if c["name"] == "department_name")["values"]
    assert dept == sorted(dept, key=str.casefold)


# ----------------------------------------------------------------------------- system settings
def test_system_settings_admin_only_and_effective(client_for, anon):
    admin = client_for("ADMIN")
    s = admin.get("/api/admin/system").json()
    assert {x["key"] for x in s["settings"]} == {"registration_mode", "invitation_expiry_hours", "hospital_name"}
    assert admin.mutate("PATCH", "/api/admin/system/settings", json={"values": {"registration_mode": "bogus"}}
                        ).status_code == 400
    assert admin.mutate("PATCH", "/api/admin/system/settings", json={"values": {"registration_mode": "disabled"}}
                        ).status_code == 200
    r = anon.post("/api/auth/register", json={"full_name": "Blocked", "email": "blocked@example.org",
                                              "password": PASSWORD, "confirm_password": PASSWORD})
    assert r.status_code == 403
    admin.mutate("PATCH", "/api/admin/system/settings", json={"values": {"registration_mode": "open"}})
    assert client_for("DOCTOR").mutate("PATCH", "/api/admin/system/settings",
                                       json={"values": {"registration_mode": "open"}}).status_code == 403


def test_last_sign_in_recorded_on_first_login(anon):
    users.create_user("First Login", "first.login@example.org", PASSWORD, "NURSE", source="test")
    r = anon.post("/api/auth/login", json={"email": "first.login@example.org", "password": PASSWORD})
    assert r.json()["user"]["last_login_at"] is not None
