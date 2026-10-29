"""Role-based authorization across API endpoints and data."""

import pytest

from app.security.permissions import ALL_ROLES, POLICIES, DataPolicy

ADMIN_ONLY = [("GET", "/api/admin/users"), ("GET", "/api/admin/uploads"), ("GET", "/api/system/status"),
              ("GET", "/api/history?scope=all"), ("GET", "/api/audit?scope=all")]


@pytest.mark.parametrize("role", [r for r in ALL_ROLES if r != "ADMIN"])
@pytest.mark.parametrize("method,path", ADMIN_ONLY)
def test_admin_endpoints_forbidden_for_other_roles(client_for, role, method, path):
    assert client_for(role).request(method, path).status_code == 403


@pytest.mark.parametrize("method,path", ADMIN_ONLY)
def test_admin_endpoints_allowed_for_admin(client_for, method, path):
    assert client_for("ADMIN").request(method, path).status_code == 200


@pytest.mark.parametrize("role", ALL_ROLES)
def test_common_pages_available_to_all_roles(client_for, role):
    c = client_for(role)
    for path in ["/api/dashboard", "/api/explorer/tables", "/api/analytics", "/api/history", "/api/audit",
                 "/api/settings", "/api/query/examples"]:
        assert c.get(path).status_code == 200, (role, path)


def test_nurse_cannot_export(client_for):
    c = client_for("NURSE")
    r = c.mutate("POST", "/api/query/ask", json={"question": "beds by status"}).json()
    assert r["status"] == "success" and r["can_export"] is False
    assert c.mutate("POST", "/api/query/export", json={"history_id": r["history_id"]}).status_code == 403
    assert c.mutate("POST", "/api/analytics/beds_by_status/export").status_code == 403


def test_staff_can_export_own_results(client_for):
    c = client_for("STAFF")
    r = c.mutate("POST", "/api/query/ask", json={"question": "beds by status"}).json()
    resp = c.mutate("POST", "/api/query/export", json={"history_id": r["history_id"]})
    assert resp.status_code == 200 and resp.text.startswith("status,")
    # Another user's history entry is not exportable.
    other = client_for("ANALYST")
    assert other.mutate("POST", "/api/query/export", json={"history_id": r["history_id"]}).status_code == 404


def test_edited_sql_capability(client_for):
    assert client_for("STAFF").mutate("POST", "/api/query/sql", json={"sql": "SELECT 1"}).status_code == 403
    assert client_for("NURSE").mutate("POST", "/api/query/sql", json={"sql": "SELECT 1"}).status_code == 403
    r = client_for("ANALYST").mutate("POST", "/api/query/sql", json={"sql": "SELECT COUNT(*) AS n FROM patients"})
    assert r.json()["rows"] == [[1200]]


def test_explorer_hides_tables_by_role(client_for):
    staff = {t["name"] for t in client_for("STAFF").get("/api/explorer/tables").json()["tables"]}
    assert "invoices" in staff and "diagnoses" not in staff and "staff_payroll" not in staff
    nurse = {t["name"] for t in client_for("NURSE").get("/api/explorer/tables").json()["tables"]}
    assert "icu_observations" in nurse and "invoices" not in nurse
    analyst = {t["name"] for t in client_for("ANALYST").get("/api/explorer/tables").json()["tables"]}
    assert "audit_logs" not in analyst and "clinical_notes" not in analyst and "diagnoses" in analyst
    admin = client_for("ADMIN").get("/api/explorer/tables").json()
    assert len(admin["tables"]) == 57 and admin["hidden_table_count"] == 0
    assert client_for("STAFF").get("/api/explorer/tables/diagnoses").status_code == 404
    assert client_for("STAFF").get("/api/explorer/tables/diagnoses/rows").status_code == 404


def test_explorer_never_returns_restricted_columns(client_for):
    r = client_for("ANALYST").get("/api/explorer/tables/patients/rows?page_size=5").json()
    assert "first_name" not in r["columns"] and "date_of_birth" not in r["columns"]
    assert set(r["restricted_columns"]) == {"first_name", "last_name", "date_of_birth"}
    detail = client_for("ANALYST").get("/api/explorer/tables/patients").json()
    fn = next(c for c in detail["columns"] if c["name"] == "first_name")
    assert fn["restricted"] and fn["values"] is None
    # Cannot sort, filter or search on restricted columns to infer values.
    assert client_for("ANALYST").get("/api/explorer/tables/patients/rows?sort=first_name").status_code == 400
    assert client_for("ANALYST").get(
        "/api/explorer/tables/patients/rows?filter_column=last_name&filter_value=Patel").status_code == 400
    s = client_for("ANALYST").get("/api/explorer/tables/patients/rows?search=Patel").json()
    assert s["total"] == 0  # search covers permitted text columns only
    assert client_for("DOCTOR").get("/api/explorer/tables/patients/rows?search=Patel").json()["total"] > 0


def test_staff_column_restrictions(client_for):
    r = client_for("STAFF").get("/api/explorer/tables/patients/rows?page_size=2").json()
    assert "first_name" in r["columns"] and "date_of_birth" not in r["columns"]


def test_query_history_is_private(client_for):
    d = client_for("DOCTOR")
    d.mutate("POST", "/api/query/ask", json={"question": "count patients"})
    mine = d.get("/api/history").json()["items"]
    assert mine and all(i["user_id"] == d.user["id"] for i in mine)
    n = client_for("NURSE").get("/api/history").json()["items"]
    assert all(i["user_id"] != d.user["id"] for i in n)
    entry = mine[0]["id"]
    assert client_for("NURSE").mutate("POST", f"/api/history/{entry}/rerun").status_code == 404
    everyone = client_for("ADMIN").get("/api/history?scope=all").json()["items"]
    assert any(i["user_id"] == d.user["id"] for i in everyone)


def test_role_change_takes_effect_and_revokes_sessions(client_for, anon):
    from tests.conftest import PASSWORD, login_client
    anon.post("/api/auth/register", json={"full_name": "Promote Me", "email": "promote@example.org",
                                          "password": PASSWORD, "confirm_password": PASSWORD})
    c = login_client("promote@example.org")
    assert c.get("/api/explorer/tables/clinical_notes").status_code == 404
    admin = client_for("ADMIN")
    r = admin.mutate("PATCH", f"/api/admin/users/{c.user['id']}", json={"role": "DOCTOR"})
    assert r.status_code == 200 and r.json()["user"]["role"] == "DOCTOR"
    assert c.get("/api/auth/me").status_code == 401  # old session revoked
    c2 = login_client("promote@example.org")
    assert c2.get("/api/explorer/tables/clinical_notes").status_code == 200
    admin.mutate("PATCH", f"/api/admin/users/{c.user['id']}", json={"is_active": False})
    r = anon.post("/api/auth/login", json={"email": "promote@example.org", "password": PASSWORD})
    assert r.status_code == 403


def test_admin_cannot_lock_themselves_out(client_for):
    admin = client_for("ADMIN")
    r = admin.mutate("PATCH", f"/api/admin/users/{admin.user['id']}", json={"role": "ANALYST"})
    assert r.status_code == 409
    r = admin.mutate("PATCH", f"/api/admin/users/{admin.user['id']}", json={"is_active": False})
    assert r.status_code == 409


def test_admin_creates_staff_account_with_temporary_password(client_for):
    admin = client_for("ADMIN")
    r = admin.mutate("POST", "/api/admin/users", json={"full_name": "Ward Nurse", "email": "ward.nurse@example.org",
                                                       "role": "NURSE"})
    assert r.status_code == 201
    assert r.json()["user"]["role"] == "NURSE" and r.json()["user"]["must_change_password"] == 1
    assert r.json()["temporary_password"]
    bad = admin.mutate("POST", "/api/admin/users", json={"full_name": "X Y", "email": "x@example.org", "role": "ROOT"})
    assert bad.status_code == 400


def test_policies_are_least_privilege():
    assert POLICIES["ADMIN"].tables > POLICIES["DOCTOR"].tables
    for role in ["DOCTOR", "NURSE", "STAFF", "ANALYST"]:
        p = DataPolicy(role)
        assert not p.can_read_table("staff_payroll"), role
        assert not p.can_read_table("user_access_roles"), role
    assert not DataPolicy("STAFF").can_read_table("clinical_notes")
    assert not DataPolicy("NURSE").can_read_table("invoices")
    assert not DataPolicy("ANALYST").can_read_column("patients", "first_name")
    assert DataPolicy("ANALYST").can_read_column("patients", "city")


def test_staff_and_analyst_dashboards_differ(client_for):
    s = client_for("STAFF").get("/api/dashboard").json()
    a = client_for("ANALYST").get("/api/dashboard").json()
    assert s["title"] != a["title"]
    assert {m["id"] for m in s["metrics"]}.isdisjoint({m["id"] for m in a["metrics"]})
    assert "dataset" in a and "dataset" not in s
    assert s["table"] and s["table"]["id"] == "low_stock"
