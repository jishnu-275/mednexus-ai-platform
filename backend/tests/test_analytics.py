"""Dashboard and analytics calculations against independent SQL."""

import pytest

from app.security.permissions import ALL_ROLES, DataPolicy
from app.services.analytics import ANALYSES, DASHBOARDS, METRICS, run_analysis, run_metric
from tests.conftest import direct


@pytest.mark.parametrize("metric_id", list(METRICS))
def test_every_metric_runs_for_admin(hosp, metric_id):
    r = run_metric(hosp, DataPolicy("ADMIN"), METRICS[metric_id])
    assert r["status"] in {"ok", "empty"}, r


@pytest.mark.parametrize("analysis_id", list(ANALYSES))
def test_every_analysis_runs_for_admin(hosp, analysis_id):
    r = run_analysis(hosp, DataPolicy("ADMIN"), ANALYSES[analysis_id])
    assert r["status"] == "ok", r
    assert r["x"] in r["columns"] and all(y in r["columns"] for y in r["y"])


@pytest.mark.parametrize("metric_id,check", [
    ("total_patients", "SELECT COUNT(*) FROM patients"),
    ("bed_occupancy_pct", "SELECT ROUND(100.0 * SUM(status='Occupied') / COUNT(*), 1) FROM beds"),
    ("no_show_pct", "SELECT ROUND(100.0 * SUM(status='No-show') / COUNT(*), 1) FROM appointments"),
    ("low_stock_items", "SELECT COUNT(*) FROM pharmacy_inventory WHERE quantity_on_hand < reorder_level"),
    ("hai_count", "SELECT COUNT(*) FROM infection_control_events WHERE classification = 'Hospital acquired'"),
    ("avg_los", "SELECT ROUND(AVG(length_of_stay_days), 1) FROM admissions"),
])
def test_metric_values_match_independent_sql(hosp, metric_id, check):
    assert run_metric(hosp, DataPolicy("ADMIN"), METRICS[metric_id])["value"] == direct(hosp, check)[0][0]


def test_joined_analyses_do_not_double_count(hosp):
    r = run_analysis(hosp, DataPolicy("ADMIN"), ANALYSES["encounters_by_department"])
    assert sum(row[1] for row in r["rows"]) == direct(hosp, "SELECT COUNT(*) FROM encounters")[0][0]
    r = run_analysis(hosp, DataPolicy("ADMIN"), ANALYSES["claims_by_insurer"])
    assert sum(row[1] for row in r["rows"]) == direct(hosp, "SELECT COUNT(*) FROM insurance_claims")[0][0]
    r = run_analysis(hosp, DataPolicy("ADMIN"), ANALYSES["beds_by_ward_type"])
    assert sum(row[1] for row in r["rows"]) == direct(hosp, "SELECT COUNT(*) FROM beds")[0][0]


def test_restricted_analyses_reported_not_hidden_as_zero(hosp):
    r = run_analysis(hosp, DataPolicy("STAFF"), ANALYSES["top_diagnoses"])
    assert r["status"] == "restricted" and r["rows"] == []
    r = run_metric(hosp, DataPolicy("NURSE"), METRICS["invoices_outstanding"])
    assert r["status"] == "restricted" and r["value"] is None


@pytest.mark.parametrize("role", ALL_ROLES)
def test_role_dashboards_only_use_permitted_data(hosp, role):
    spec = DASHBOARDS[role]
    for m in spec["metrics"]:
        assert run_metric(hosp, DataPolicy(role), METRICS[m])["status"] == "ok", (role, m)
    for a in spec["charts"]:
        assert run_analysis(hosp, DataPolicy(role), ANALYSES[a])["status"] == "ok", (role, a)


def test_dashboard_api(client_for):
    d = client_for("ADMIN").get("/api/dashboard").json()
    assert d["system"]["database"]["available"] and d["system"]["database"]["original_unchanged"]
    assert d["data_period"]["from"].startswith("2024")
    assert d["title"] == "Administration Dashboard" and "invitations" in d and "recent_admin_activity" in d
    n = client_for("NURSE").get("/api/dashboard").json()
    assert "system" not in n and n["title"] == "Nursing Dashboard"
    titles = {r: client_for(r).get("/api/dashboard").json()["title"] for r in ["DOCTOR", "STAFF", "ANALYST"]}
    assert titles == {"DOCTOR": "Doctor Dashboard", "STAFF": "Operations Dashboard", "ANALYST": "Analyst Dashboard"}


def test_custom_builder(client_for, hosp):
    c = client_for("ANALYST")
    r = c.mutate("POST", "/api/analytics/custom/run",
                 json={"table": "encounters", "metric": "count", "group_by": "department_id"}).json()
    assert r["columns"] == ["department_name", "count"]
    assert sum(row[1] for row in r["rows"]) == 4200
    r = c.mutate("POST", "/api/analytics/custom/run", json={"table": "admissions", "metric": "avg",
                                                             "measure": "length_of_stay_days", "time_bucket": "year",
                                                             "filter_column": "admission_type",
                                                             "filter_value": "Emergency"}).json()
    want = direct(hosp, "SELECT substr(admission_datetime,1,4), ROUND(AVG(length_of_stay_days),2) FROM admissions "
                        "WHERE admission_type='Emergency' GROUP BY 1 ORDER BY 1")
    assert [tuple(x) for x in r["rows"]] == want
    # Identifier injection and restricted columns are rejected.
    bad = c.mutate("POST", "/api/analytics/custom/run",
                   json={"table": "patients", "metric": "count", "group_by": "city\" FROM patients; --"})
    assert bad.status_code == 400
    bad = c.mutate("POST", "/api/analytics/custom/run", json={"table": "patients", "group_by": "last_name"})
    assert bad.status_code == 400
    # Each role builds only on its own domain tables.
    assert client_for("STAFF").mutate("POST", "/api/analytics/custom/run",
                                      json={"table": "beds", "group_by": "status"}).status_code == 200
    assert client_for("STAFF").mutate("POST", "/api/analytics/custom/run",
                                      json={"table": "diagnoses", "group_by": "status"}).status_code == 403
    assert client_for("DOCTOR").mutate("POST", "/api/analytics/custom/run",
                                       json={"table": "invoices", "group_by": "payment_status"}).status_code == 403
    staff_tables = {t["name"] for t in client_for("STAFF").get("/api/analytics/builder/tables").json()["tables"]}
    assert "appointments" in staff_tables and "patients" not in staff_tables


def test_custom_builder_measures_and_split(client_for, hosp):
    c = client_for("ANALYST")
    for metric in ["sum", "avg", "min", "max"]:
        r = c.mutate("POST", "/api/analytics/custom/run", json={"table": "admissions", "metric": metric,
                                                                 "measure": "admission_type"})
        assert r.status_code == 400  # non-numeric measure rejected
    r = c.mutate("POST", "/api/analytics/custom/run", json={"table": "beds", "group_by": "bed_type",
                                                             "split_by": "status"}).json()
    assert r["columns"] == ["bed_type", "status", "count"]
    assert sum(row[2] for row in r["rows"]) == direct(hosp, "SELECT COUNT(*) FROM beds")[0][0]
    tables = c.get("/api/analytics/builder/tables").json()["tables"]
    names = [t["name"] for t in tables]
    assert names == sorted(names, key=str.casefold)
    sev = next(col for t in tables if t["name"] == "allergies" for col in t["columns"] if col["name"] == "severity")
    assert sev["values"] == ["Mild", "Moderate", "Severe", "Unknown"] or sev["values"][:3] == ["Mild", "Moderate",
                                                                                                "Severe"]


def test_analytics_export_applies_permissions(client_for):
    r = client_for("ANALYST").mutate("POST", "/api/analytics/claims_by_insurer/export")
    assert r.status_code == 200 and r.text.splitlines()[0] == "insurer,claims,approved_pct,rejected_pct"
    assert client_for("STAFF").mutate("POST", "/api/analytics/top_diagnoses/export").status_code == 403
