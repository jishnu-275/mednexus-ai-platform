"""Final-review changes: no technical internals shown to staff, no data-quality notes, and the
lab-results view by test and flag."""

import json

import pytest

from tests.conftest import direct

INTERNAL_TERMS = ["qwen", "ollama", "local-model", "rule-based", "language model", "sha256", "sha-256",
                  ".sqlite", "smtp", "nl_engine"]


def _assert_no_internals(payload, where):
    text = json.dumps(payload).lower()
    leaked = [t for t in INTERNAL_TERMS if t in text]
    assert not leaked, f"{where} exposes {leaked}"


# ----------------------------------------------------------------------------- no model / technical details
def test_query_responses_hide_the_generator(client_for):
    c = client_for("ADMIN")
    r = c.mutate("POST", "/api/query/ask", json={"question": "How many patients are there?"}).json()
    assert r["status"] == "success" and "engine" not in r and "engine_detail" not in r
    _assert_no_internals(r, "/api/query/ask")
    hist = c.get("/api/history").json()
    assert all("engine" not in i for i in hist["items"]) and "by_engine" not in hist["stats"]
    rerun = c.mutate("POST", f"/api/history/{r['history_id']}/rerun").json()
    assert "engine" not in rerun
    edited = c.mutate("POST", "/api/query/sql", json={"sql": "SELECT COUNT(*) FROM beds"}).json()
    assert "engine" not in edited and "engine_detail" not in edited


def test_model_status_endpoint_removed(client_for):
    assert client_for("ADMIN").get("/api/query/model-status").status_code == 404


def test_unanswerable_question_gives_plain_guidance(client_for):
    r = client_for("ADMIN").mutate("POST", "/api/query/ask", json={"question": "zebra giraffe walrus purple"}).json()
    assert r["status"] in {"cannot_answer", "needs_clarification"}
    _assert_no_internals(r, "unanswerable question")
    # The NL2SQL overhaul requires every response to state which engine answered (mode / model /
    # fallback_used), so those *fields* now exist. The guidance text itself must still be plain.
    shown = " ".join(str(r.get(k) or "") for k in ("error", "hint", "interpretation")).lower()
    assert "model" not in shown and "ollama" not in shown and "traceback" not in shown
    assert {"mode", "model", "fallback_used", "error_category"} <= set(r)


@pytest.mark.parametrize("path", ["/api/admin/system", "/api/system/status", "/api/dashboard", "/api/settings",
                                  "/api/audit"])
def test_admin_pages_show_no_technical_details(client_for, path):
    c = client_for("ADMIN")
    c.mutate("POST", "/api/query/ask", json={"question": "beds by status"})  # puts a query event in the audit log
    _assert_no_internals(c.get(path).json(), path)


def test_system_settings_are_plain(client_for):
    s = client_for("ADMIN").get("/api/admin/system").json()
    assert set(s) == {"settings", "status", "invitation_delivery"}
    assert s["status"]["records_available"] is True and s["status"]["integrity_verified"] is True
    assert s["invitation_delivery"] == "on_screen"  # tests run in development email mode
    assert {x["key"] for x in s["settings"]} == {"registration_mode", "invitation_expiry_hours", "hospital_name"}


def test_engine_preference_no_longer_accepted(client_for):
    c = client_for("DOCTOR")
    assert "nl_engine" not in c.get("/api/settings").json()["settings"]
    c.mutate("PATCH", "/api/settings", json={"nl_engine": "llm"})  # ignored, not stored
    assert "nl_engine" not in c.get("/api/settings").json()["settings"]


# ----------------------------------------------------------------------------- no data-quality notes
def test_no_data_quality_notes_anywhere(client_for):
    c = client_for("ADMIN")
    tables = c.get("/api/explorer/tables").json()["tables"]
    assert all("has_quality_notes" not in t for t in tables)
    for name in ("lab_test_catalog", "lab_results", "lab_orders"):
        d = c.get(f"/api/explorer/tables/{name}").json()
        assert "quality_notes" not in d
    page = client_for("DOCTOR").get("/api/workspace/pages/clinical.labs").json()
    assert "notes" not in page and all("quality_notes" not in t for t in page["tables"])
    r = c.mutate("POST", "/api/query/ask", json={"question": "lab results by flag"}).json()
    assert not any("sodium" in w.lower() or "null" in w.lower() for w in r["warnings"])


def test_patient_chart_names_sodium_plainly(client_for, hosp):
    # A patient with a sodium result and few results overall, so it is within the chart's latest 25.
    pid = direct(hosp, "SELECT o.patient_id FROM lab_results r JOIN lab_orders o ON o.lab_order_id = r.lab_order_id "
                       "GROUP BY o.patient_id HAVING SUM(r.test_code IS NULL) > 0 ORDER BY COUNT(*) LIMIT 1")[0][0]
    from tests.conftest import assign_patient
    assign_patient(client_for("DOCTOR"), pid)
    chart = client_for("DOCTOR").get(f"/api/patients/{pid}/chart").json()
    labs = next(s for s in chart["sections"] if s["title"] == "Laboratory results")
    tests = {row[labs["columns"].index("test")] for row in labs["rows"]}
    assert "Sodium" in tests and not any("code NA" in t for t in tests)


# ----------------------------------------------------------------------------- lab results by test and flag
def _flag_counts(hosp):
    return {(t, f): n for t, f, n in direct(
        hosp, "SELECT COALESCE(c.test_name, 'Sodium'), r.flag, COUNT(*) FROM lab_results r "
              "LEFT JOIN lab_test_catalog c ON c.test_code = r.test_code GROUP BY 1, 2")}


def test_lab_summary_all_tests_by_flag(client_for, hosp):
    r = client_for("DOCTOR").get("/api/labs/flag-summary").json()
    want = _flag_counts(hosp)
    assert r["flags"][:4] == ["Normal", "Low", "High", "Critical"] and r["tests"] == sorted(r["tests"], key=str.lower)
    assert "Sodium" in r["tests"] and len(r["tests"]) == 18
    assert r["columns"] == ["test", *r["flags"]]
    for row in r["rows"]:
        for flag, n in zip(r["flags"], row[1:]):
            assert n == want.get((row[0], flag), 0)
    assert r["total"] == direct(hosp, "SELECT COUNT(*) FROM lab_results")[0][0]


def test_lab_summary_how_many_high_per_test(client_for, hosp):
    r = client_for("NURSE").get("/api/labs/flag-summary?flag=High").json()
    want = _flag_counts(hosp)
    assert r["columns"] == ["test", "results"] and r["title"] == "High results by test"
    assert {t: n for t, n in r["rows"]} == {t: n for (t, f), n in want.items() if f == "High"}
    assert [n for _, n in r["rows"]] == sorted((n for _, n in r["rows"]), reverse=True)
    assert r["total"] == direct(hosp, "SELECT COUNT(*) FROM lab_results WHERE flag = 'High'")[0][0]


def test_lab_summary_one_test_by_flag(client_for, hosp):
    r = client_for("ANALYST").get("/api/labs/flag-summary?test=Hemoglobin").json()
    assert r["columns"] == ["flag", "results"] and [f for f, _ in r["rows"]] == r["flags"]
    want = dict(direct(hosp, "SELECT flag, COUNT(*) FROM lab_results WHERE test_code = 'HB' GROUP BY flag"))
    assert {f: n for f, n in r["rows"]} == want


def test_lab_summary_single_count(client_for, hosp):
    r = client_for("ADMIN").get("/api/labs/flag-summary?test=Sodium&flag=Critical").json()
    n = direct(hosp, "SELECT COUNT(*) FROM lab_results WHERE test_code IS NULL AND flag = 'Critical'")[0][0]
    assert r["rows"] == [["Sodium", n]] and r["total"] == n


def test_lab_summary_validation_and_access(client_for):
    doc = client_for("DOCTOR")
    assert doc.get("/api/labs/flag-summary?test=Unicorn").status_code == 400
    assert doc.get("/api/labs/flag-summary?flag=Purple").status_code == 400
    assert doc.get("/api/labs/flag-summary?test=x%27%20OR%201%3D1--").status_code == 400
    assert client_for("STAFF").get("/api/labs/flag-summary").status_code == 403
