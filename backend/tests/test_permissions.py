"""Role-based access control: pages, endpoints, data, escalation and session revalidation."""

import pytest

from app.security.permissions import ALL_ROLES, INTERNAL_ROLES, PAGES, POLICIES, DataPolicy
from tests.conftest import PASSWORD, login_client

ADMIN_ONLY = [("GET", "/api/admin/users"), ("GET", "/api/admin/uploads"), ("GET", "/api/system/status"),
              ("GET", "/api/history?scope=all"), ("GET", "/api/audit"), ("GET", "/api/admin/invitations"),
              ("GET", "/api/admin/system")]
NON_ADMIN = [r for r in ALL_ROLES if r != "ADMIN"]


# ----------------------------------------------------------------------------- endpoints
@pytest.mark.parametrize("role", NON_ADMIN)
@pytest.mark.parametrize("method,path", ADMIN_ONLY)
def test_admin_endpoints_forbidden_for_other_roles(client_for, role, method, path):
    assert client_for(role).request(method, path).status_code == 403


@pytest.mark.parametrize("method,path", ADMIN_ONLY)
def test_admin_endpoints_allowed_for_admin(client_for, method, path):
    assert client_for("ADMIN").request(method, path).status_code == 200


@pytest.mark.parametrize("role", ALL_ROLES)
def test_shared_endpoints_available_to_every_role(client_for, role):
    c = client_for(role)
    for path in ["/api/settings", "/api/workspace/nav", "/api/notifications"]:
        assert c.get(path).status_code == 200, (role, path)
    # Analytics and Query Studio over the whole hospital dataset are for the internal staff roles only;
    # the shared reception account and patients must never reach them.
    internal = role in INTERNAL_ROLES
    for path in ["/api/dashboard", "/api/history", "/api/query/examples"]:
        assert c.get(path).status_code == (200 if internal else 403), (role, path)


@pytest.mark.parametrize("role", ALL_ROLES)
def test_me_reports_server_side_pages(client_for, role):
    me = client_for(role).get("/api/auth/me").json()
    assert me["user"]["role"] == role and me["pages"] == PAGES[role]
    assert me["user"]["role_label"]


# ----------------------------------------------------------------------------- workspaces
def test_each_role_has_a_distinct_workspace():
    navs = {r: tuple(PAGES[r]) for r in ALL_ROLES}
    assert len(set(navs.values())) == len(ALL_ROLES)
    assert "admin.users" in PAGES["ADMIN"] and all("admin.users" not in PAGES[r] for r in NON_ADMIN)
    assert "clinical.patients" in PAGES["DOCTOR"] and "care.vitals" in PAGES["NURSE"]
    assert "ops.billing" in PAGES["STAFF"] and "analytics.financial" in PAGES["ANALYST"]


@pytest.mark.parametrize("role", ALL_ROLES)
def test_every_own_page_loads(client_for, role):
    c = client_for(role)
    for page in PAGES[role]:
        r = c.get(f"/api/workspace/pages/{page}")
        assert r.status_code == 200, (role, page, r.text)
        body = r.json()
        for m in body["metrics"]:
            assert m["status"] == "ok", (role, page, m)
        for t in body["tables"]:
            assert t["accessible"], (role, page, t)


@pytest.mark.parametrize("role", ALL_ROLES)
def test_foreign_pages_are_denied(client_for, role):
    c = client_for(role)
    others = {p for r in ALL_ROLES for p in PAGES[r]} - set(PAGES[role])
    for page in others:
        assert c.get(f"/api/workspace/pages/{page}").status_code == 403, (role, page)


@pytest.mark.parametrize("role,page", [("DOCTOR", "analytics.financial"), ("NURSE", "analytics.operations"),
                                       ("STAFF", "analytics.clinical"), ("ANALYST", "analytics.care")])
def test_analytics_pages_gated(client_for, role, page):
    assert client_for(role).get(f"/api/analytics?page={page}").status_code == 403


@pytest.mark.parametrize("role,analysis,expected", [
    ("DOCTOR", "invoices_by_status", 403), ("NURSE", "claims_by_insurer", 403), ("STAFF", "top_diagnoses", 403),
    ("STAFF", "invoices_by_status", 200), ("ANALYST", "claims_by_insurer", 200), ("DOCTOR", "top_diagnoses", 200),
    ("NURSE", "allergies_by_severity", 200)])
def test_analysis_access_follows_workspace(client_for, role, analysis, expected):
    assert client_for(role).get(f"/api/analytics/{analysis}").status_code == expected


# ----------------------------------------------------------------------------- data matrix
@pytest.mark.parametrize("role,table,allowed", [
    ("DOCTOR", "patients", True), ("DOCTOR", "radiology_studies", True), ("DOCTOR", "invoices", False),
    ("DOCTOR", "staff_payroll", False), ("DOCTOR", "staff", False), ("DOCTOR", "medical_equipment", False),
    ("DOCTOR", "audit_logs", False), ("NURSE", "observations", True), ("NURSE", "medication_administration", True),
    ("NURSE", "allergies", True), ("NURSE", "radiology_studies", False), ("NURSE", "surgeries", False),
    ("NURSE", "invoices", False), ("NURSE", "staff_payroll", False), ("STAFF", "appointments", True),
    ("STAFF", "medical_equipment", True), ("STAFF", "purchase_orders", True), ("STAFF", "invoices", True),
    ("STAFF", "patients", False), ("STAFF", "encounters", False), ("STAFF", "clinical_notes", False),
    ("STAFF", "insurance_preauthorizations", False), ("STAFF", "staff_payroll", False), ("STAFF", "audit_logs", False),
    ("ANALYST", "diagnoses", True), ("ANALYST", "invoices", True), ("ANALYST", "staff_payroll", False),
    ("ANALYST", "user_access_roles", False), ("ADMIN", "staff_payroll", True), ("ADMIN", "audit_logs", True)])
def test_table_matrix(client_for, role, table, allowed):
    assert DataPolicy(role).can_read_table(table) is allowed
    r = client_for(role).get(f"/api/explorer/tables/{table}/rows?page_size=1")
    assert r.status_code == (200 if allowed else 403), r.text


def test_forbidden_table_access_is_audited_without_data(client_for):
    from app.db.appdb import get_appdb
    c = client_for("NURSE")
    r = c.get("/api/explorer/tables/invoices/rows")
    assert r.status_code == 403 and "INV" not in r.text
    with get_appdb().session() as conn:
        row = conn.execute("SELECT target FROM audit_events WHERE action='ACCESS_DENIED' ORDER BY id DESC LIMIT 1").fetchone()
    assert row["target"] == "table:invoices"


def test_restricted_columns_never_exposed_in_explorer(client_for):
    c = client_for("ANALYST")
    detail = c.get("/api/explorer/tables/patients").json()
    names = {col["name"] for col in detail["columns"]}
    assert not names & {"first_name", "last_name", "date_of_birth"} and detail["hidden_column_count"] == 3
    rows = c.get("/api/explorer/tables/patients/rows?page_size=5").json()
    assert "first_name" not in rows["columns"]
    assert c.get("/api/explorer/tables/patients/rows?sort=first_name").status_code == 400
    assert c.get("/api/explorer/tables/patients/rows?filter_column=last_name&filter_value=x").status_code == 400
    assert c.get("/api/explorer/tables/patients/rows?search=Patel").json()["total"] == 0
    # Doctors see identified rows only for patients in their care.
    from tests.conftest import assign_patient, direct
    from app.db.hospital import get_hospital
    doc = client_for("DOCTOR")
    patel = direct(get_hospital(), "SELECT patient_id FROM patients WHERE last_name = 'Patel' ORDER BY patient_id LIMIT 1")[0][0]
    before = doc.get("/api/explorer/tables/patients/rows?search=Patel").json()
    assert all(r[0] != patel for r in before["rows"]) and before["patient_scoped"]
    assign_patient(doc, patel)
    after = doc.get("/api/explorer/tables/patients/rows?search=Patel").json()
    assert any(r[0] == patel for r in after["rows"])
    notes = c.get("/api/explorer/tables/clinical_notes/rows?page_size=1").json()
    assert "note_text" not in notes["columns"]
    dictionary = c.get("/api/explorer/tables/schema_dictionary/rows?page_size=1").json()
    assert "example_value" not in dictionary["columns"]


def test_limited_columns(client_for):
    assert "booking_channel" not in client_for("DOCTOR").get("/api/explorer/tables/appointments/rows").json()["columns"]
    assert "unit_cost_inr" not in client_for("NURSE").get("/api/explorer/tables/pharmacy_inventory/rows").json()["columns"]
    assert "city" not in client_for("NURSE").get("/api/explorer/tables/patients/rows").json()["columns"]
    assert "first_name" in client_for("NURSE").get("/api/explorer/tables/patients/rows").json()["columns"]
    staff = client_for("STAFF").get("/api/explorer/tables/staff/rows").json()["columns"]
    assert "qualification" not in staff and "first_name" in staff


def test_nurse_note_row_filter_everywhere(client_for, hosp):
    """The nursing note-type filter and the "patients in my care" scope apply together."""
    from tests.conftest import assign_patient, direct
    c = client_for("NURSE")
    pids = [r[0] for r in direct(hosp, "SELECT patient_id FROM clinical_notes GROUP BY patient_id "
                                       "ORDER BY COUNT(DISTINCT note_type) DESC, patient_id LIMIT 3")]
    for pid in pids:
        assign_patient(c, pid)
    detail = c.get("/api/explorer/tables/clinical_notes").json()
    nt = next(col for col in detail["columns"] if col["name"] == "note_type")
    assert nt["values"] and set(nt["values"]) <= {"Initial assessment", "Progress note", "Discharge summary"}
    mine = direct(hosp, "SELECT COUNT(*) FROM clinical_notes WHERE note_type IN "
                        "('Initial assessment','Progress note','Discharge summary') AND patient_id IN (?,?,?)", tuple(pids))[0][0]
    assert detail["row_count"] == mine and detail["patient_scoped"]
    rows = c.get("/api/explorer/tables/clinical_notes/rows?page_size=100").json()
    assert rows["total"] == mine
    assert c.get("/api/explorer/tables/clinical_notes/rows?filter_column=note_type&filter_value=Consultation")\
        .json()["total"] == 0
    q = c.mutate("POST", "/api/query/ask", json={"question": "clinical notes by note type"}).json()
    assert q["status"] == "success" and {r[0] for r in q["rows"]} <= {"Initial assessment", "Progress note",
                                                                         "Discharge summary"}


def test_generic_explorer_listing_is_admin_and_analyst_only(client_for):
    assert client_for("ADMIN").get("/api/explorer/tables").status_code == 200
    # 57 tables minus payroll and the two security tables.
    assert len(client_for("ANALYST").get("/api/explorer/tables").json()["tables"]) == 54
    for role in ["DOCTOR", "NURSE", "STAFF"]:
        assert client_for(role).get("/api/explorer/tables").status_code == 403


def test_nurse_cannot_export(client_for):
    c = client_for("NURSE")
    r = c.mutate("POST", "/api/query/ask", json={"question": "beds by status"}).json()
    assert r["status"] == "success" and r["can_export"] is False
    assert c.mutate("POST", "/api/query/export", json={"history_id": r["history_id"]}).status_code == 403
    assert c.mutate("POST", "/api/analytics/beds_by_ward_type/export").status_code == 403


def test_staff_can_export_own_results(client_for):
    c = client_for("STAFF")
    r = c.mutate("POST", "/api/query/ask", json={"question": "beds by status"}).json()
    resp = c.mutate("POST", "/api/query/export", json={"history_id": r["history_id"]})
    assert resp.status_code == 200 and resp.text.startswith("status,")
    assert client_for("ANALYST").mutate("POST", "/api/query/export", json={"history_id": r["history_id"]}).status_code == 404


def test_edited_sql_capability(client_for):
    assert client_for("STAFF").mutate("POST", "/api/query/sql", json={"sql": "SELECT 1"}).status_code == 403
    assert client_for("NURSE").mutate("POST", "/api/query/sql", json={"sql": "SELECT 1"}).status_code == 403
    r = client_for("ANALYST").mutate("POST", "/api/query/sql", json={"sql": "SELECT COUNT(*) AS n FROM patients"})
    assert r.json()["rows"] == [[1200]]


def test_query_history_is_private(client_for):
    d = client_for("DOCTOR")
    d.mutate("POST", "/api/query/ask", json={"question": "count patients"})
    mine = d.get("/api/history").json()["items"]
    assert mine and all(i["user_id"] == d.user["id"] for i in mine)
    assert all(i["user_id"] != d.user["id"] for i in client_for("NURSE").get("/api/history").json()["items"])
    assert client_for("NURSE").mutate("POST", f"/api/history/{mine[0]['id']}/rerun").status_code == 404
    assert any(i["user_id"] == d.user["id"] for i in client_for("ADMIN").get("/api/history?scope=all").json()["items"])


def test_patient_chart_role_scoped(client_for):
    from tests.conftest import assign_patient
    # Charts open only for patients in the clinician's care.
    assert client_for("DOCTOR").get("/api/patients/PAT00002/chart").status_code == 403
    assert client_for("NURSE").get("/api/patients/PAT00002/chart").status_code == 403
    assign_patient(client_for("DOCTOR"), "PAT00001")
    assign_patient(client_for("NURSE"), "PAT00001")
    doc = client_for("DOCTOR").get("/api/patients/PAT00001/chart").json()
    titles = {s["title"]: s["status"] for s in doc["sections"]}
    assert titles["Imaging"] in {"ok", "empty"} and "first_name" in doc["patient"]
    nurse = client_for("NURSE").get("/api/patients/PAT00001/chart").json()
    ntitles = {s["title"]: s["status"] for s in nurse["sections"]}
    assert ntitles["Imaging"] == "restricted" and "city" not in nurse["patient"]
    for role in ["STAFF", "ANALYST", "ADMIN", "RECEPTIONIST", "PATIENT"]:
        assert client_for(role).get("/api/patients/PAT00001/chart").status_code == 403
    found = client_for("DOCTOR").get("/api/patients/search?q=PAT0000").json()["rows"]
    assert [r[0] for r in found] == ["PAT00001"]  # search lists only the doctor's own patients
    assert client_for("DOCTOR").get("/api/patients/PAT99999/chart").status_code == 404
    assert client_for("DOCTOR").get("/api/patients/../etc/chart").status_code in {400, 404}


def test_inpatient_census(client_for, hosp):
    from tests.conftest import assign_patient, direct
    current = [r[0] for r in direct(hosp, "SELECT patient_id FROM admissions WHERE admission_datetime <= datetime('now') "
                                          "AND discharge_datetime > datetime('now') ORDER BY patient_id")]
    nurse = client_for("NURSE")
    r = nurse.get("/api/patients/inpatients").json()
    assert "scope" in r
    visible = {row[1] for row in r["rows"]}
    assert visible <= set(current)  # never patients outside the census
    outside = [p for p in current if p not in visible]
    if outside:  # (the supplied data may have nobody admitted "now")
        assign_patient(nurse, outside[0])
        assert outside[0] in {row[1] for row in nurse.get("/api/patients/inpatients").json()["rows"]}
    assert client_for("STAFF").get("/api/patients/inpatients").status_code == 403


# ----------------------------------------------------------------------------- user management
def _register(anon, email):
    r = anon.post("/api/auth/register", json={"full_name": "Role Test", "email": email, "password": PASSWORD,
                                              "confirm_password": PASSWORD})
    assert r.status_code == 201
    return login_client(email)


@pytest.mark.parametrize("start,new", [("DOCTOR", "NURSE"), ("NURSE", "STAFF"), ("ANALYST", "DOCTOR")])
def test_no_one_can_change_roles(client_for, start, new):
    """Roles are fixed at account creation: the administrator cannot change them either."""
    from app.db.appdb import get_appdb
    from app.services import users
    email = f"rc-{start.lower()}-{new.lower()}@example.org"
    u = users.create_user("Role Change", email, PASSWORD, start, source="test")
    c = login_client(email)
    admin = client_for("ADMIN")
    r = admin.mutate("PATCH", f"/api/admin/users/{u['id']}", json={"role": new})
    assert r.status_code == 403 and "cannot be changed" in r.text
    me = c.get("/api/auth/me")  # unchanged role, session untouched
    assert me.status_code == 200 and me.json()["user"]["role"] == start and me.json()["pages"] == PAGES[start]
    with get_appdb().session() as conn:
        ev = conn.execute("SELECT outcome FROM audit_events WHERE action='ROLE_CHANGE' ORDER BY id DESC LIMIT 1").fetchone()
    assert ev[0] == "denied"
    # Other account changes still work.
    assert admin.mutate("PATCH", f"/api/admin/users/{u['id']}", json={"is_active": False}).json()["user"]["is_active"] == 0


def test_admin_cannot_promote_employee_to_admin(client_for, anon):
    from app.db.appdb import get_appdb
    c = _register(anon, "escalate-me@example.org")
    admin = client_for("ADMIN")
    r = admin.mutate("PATCH", f"/api/admin/users/{c.user['id']}", json={"role": "ADMIN"})
    assert r.status_code == 403
    assert client_for("ADMIN").get("/api/admin/users").json()["users"]
    assert c.get("/api/auth/me").json()["user"]["role"] == "ANALYST"
    with get_appdb().session() as conn:
        ev = conn.execute("SELECT action, outcome FROM audit_events WHERE action='ROLE_CHANGE' ORDER BY id DESC LIMIT 1").fetchone()
    assert tuple(ev) == ("ROLE_CHANGE", "denied")
    for bogus in ["admin", "Administrator", "ROOT", ""]:
        assert admin.mutate("PATCH", f"/api/admin/users/{c.user['id']}", json={"role": bogus}).status_code in {400, 403}


def test_user_list_offers_no_role_choices(client_for):
    body = client_for("ADMIN").get("/api/admin/users").json()
    assert "assignable_roles" not in body and body["users"]


def test_admin_accounts_are_protected(client_for):
    """Exactly one Super Admin exists (requirement #10): a second administrator cannot be provisioned,
    even through the CLI path, and the one Super Admin is protected from role/status/password changes."""
    from app.services import users
    from app.services.users import UserError
    admin = client_for("ADMIN")
    with pytest.raises(UserError) as e:
        users.create_user("Second Admin", "second.admin@example.org", PASSWORD, "ADMIN", source="cli")
    assert e.value.status == 409
    assert admin.mutate("PATCH", f"/api/admin/users/{admin.user['id']}", json={"role": "ANALYST"}).status_code == 403
    assert admin.mutate("PATCH", f"/api/admin/users/{admin.user['id']}", json={"is_active": False}).status_code in {403, 409}
    assert admin.mutate("POST", f"/api/admin/users/{admin.user['id']}/reset-password").status_code == 403
    listed = {u["id"]: u for u in admin.get("/api/admin/users").json()["users"]}
    assert listed[admin.user["id"]]["protected"] is True
    assert sum(1 for u in listed.values() if u["role"] == "ADMIN") == 1


def test_admin_api_cannot_create_accounts_directly(client_for):
    r = client_for("ADMIN").mutate("POST", "/api/admin/users", json={"full_name": "X Y", "email": "x@example.org",
                                                                      "role": "DOCTOR"})
    assert r.status_code in {404, 405}


def test_service_layer_refuses_admin_outside_cli():
    from app.services import users
    from app.services.users import UserError
    with pytest.raises(UserError):
        users.create_user("Sneaky", "sneaky.admin@example.org", PASSWORD, "ADMIN", source="invitation")


@pytest.mark.parametrize("role", NON_ADMIN)
def test_non_admin_cannot_modify_roles(client_for, role):
    target = client_for("ANALYST").user["id"]
    assert client_for(role).mutate("PATCH", f"/api/admin/users/{target}", json={"role": "DOCTOR"}).status_code == 403


def test_deactivation_blocks_sign_in(client_for, anon):
    c = _register(anon, "deactivate-me@example.org")
    client_for("ADMIN").mutate("PATCH", f"/api/admin/users/{c.user['id']}", json={"is_active": False})
    assert c.get("/api/auth/me").status_code == 401
    r = anon.post("/api/auth/login", json={"email": "deactivate-me@example.org", "password": PASSWORD})
    assert r.status_code == 403


def test_policies_are_least_privilege():
    assert POLICIES["ADMIN"].tables > POLICIES["DOCTOR"].tables
    for role in NON_ADMIN:
        p = DataPolicy(role)
        assert not p.can_read_table("staff_payroll") and not p.can_read_table("user_access_roles"), role
    assert DataPolicy("NURSE").row_filter("clinical_notes")
    assert not DataPolicy("ANALYST").can_read_column("clinical_notes", "note_text")
    assert not DataPolicy("STAFF").can_build_on("diagnoses") and DataPolicy("STAFF").can_build_on("appointments")
    assert DataPolicy("DOCTOR").can_build_on("encounters") and not DataPolicy("DOCTOR").can_build_on("invoices")


def test_staff_and_analyst_dashboards_differ(client_for):
    s = client_for("STAFF").get("/api/dashboard").json()
    a = client_for("ANALYST").get("/api/dashboard").json()
    assert s["title"] == "Operations Dashboard" and a["title"] == "Analyst Dashboard"
    assert {m["id"] for m in s["metrics"]} != {m["id"] for m in a["metrics"]}
    assert {c["id"] for c in s["charts"]} != {c["id"] for c in a["charts"]}
    assert "dataset" in a and "dataset" not in s and s["table"]["id"] == "low_stock"
