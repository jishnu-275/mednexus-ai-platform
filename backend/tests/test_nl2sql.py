"""Natural-language pipeline: correctness against direct SQL, ambiguity, restrictions, model handling."""

import pytest

from app.nl2sql import llm
from app.nl2sql.pipeline import QuestionError, normalize_question, run_question
from app.security.permissions import DataPolicy
from tests.conftest import direct

ADMIN = DataPolicy("ADMIN")


def ask(h, q, role="ADMIN", **kw):
    return run_question(q, h, DataPolicy(role), engine_pref="rules", **kw)


@pytest.mark.parametrize("question,expected_sql", [
    ("How many patients are there?", "SELECT COUNT(*) FROM patients"),
    ("how many emergency admissions in 2025",
     "SELECT COUNT(*) FROM admissions WHERE admission_type = 'Emergency' AND admission_datetime LIKE '2025%'"),
    ("number of no-show appointments", "SELECT COUNT(*) FROM appointments WHERE status = 'No-show'"),
    ("how many patients had emergency admissions",
     "SELECT COUNT(DISTINCT patient_id) FROM admissions WHERE admission_type = 'Emergency'"),
    ("how many critical lab results in 2026",
     "SELECT COUNT(*) FROM lab_results WHERE flag = 'Critical' AND resulted_at LIKE '2026%'"),
    ("how many female patients", "SELECT COUNT(*) FROM patients WHERE sex_at_birth = 'Female'"),
])
def test_scalar_answers_match_direct_sql(hosp, question, expected_sql):
    r = ask(hosp, question)
    assert r.status == "success", r.error
    assert r.engine == "rule-based-fallback"
    assert r.rows[0][0] == direct(hosp, expected_sql)[0][0]


@pytest.mark.parametrize("question,expected_sql", [
    ("encounters by department",
     "SELECT d.department_name, COUNT(*) FROM encounters e JOIN departments d USING (department_id) GROUP BY 1"),
    ("average length of stay by admission type",
     "SELECT admission_type, AVG(length_of_stay_days) FROM admissions GROUP BY 1"),
    ("total net amount by payment status", "SELECT payment_status, SUM(net_amount_inr) FROM invoices GROUP BY 1"),
    ("appointments per booking channel", "SELECT booking_channel, COUNT(*) FROM appointments GROUP BY 1"),
    ("admissions by ward type",
     "SELECT w.ward_type, COUNT(*) FROM admissions a JOIN wards w USING (ward_id) GROUP BY 1"),
    ("monthly encounters", "SELECT substr(arrival_datetime, 1, 7), COUNT(*) FROM encounters GROUP BY 1"),
    ("no-show rate by booking channel",
     "SELECT booking_channel, ROUND(100.0 * SUM(status = 'No-show') / COUNT(*), 2) FROM appointments GROUP BY 1"),
    ("average length of stay for emergency admissions by ward type",
     "SELECT w.ward_type, ROUND(AVG(a.length_of_stay_days), 2) FROM admissions a JOIN wards w USING (ward_id) "
     "WHERE a.admission_type = 'Emergency' GROUP BY 1"),
])
def test_grouped_answers_match_direct_sql(hosp, question, expected_sql):
    r = ask(hosp, question)
    assert r.status == "success", r.error
    got = {row[0]: row[1] for row in r.rows}
    want = {k: v for k, v in direct(hosp, expected_sql)}
    assert set(got) == set(want)
    for k in want:
        assert got[k] == pytest.approx(want[k], abs=0.006), k


def test_top_n(hosp):
    r = ask(hosp, "top 5 diagnoses")
    assert r.row_count == 5
    want = direct(hosp, "SELECT c.diagnosis_name, COUNT(*) n FROM diagnoses d JOIN diagnosis_catalog c "
                        "USING (diagnosis_code) GROUP BY 1 ORDER BY n DESC LIMIT 5")
    assert [row[1] for row in r.rows] == [w[1] for w in want]


def test_supplied_examples_are_matched(hosp):
    r = ask(hosp, "Average ICU SpO2 by ventilation")
    assert r.status == "success" and any("Matched supplied example" in s for s in r.interpretation_steps)


def test_result_metadata_present(hosp):
    r = ask(hosp, "beds by status")
    assert r.sql and r.interpretation and r.summary and r.columns == ["status", "count"]
    assert r.duration_ms >= 0 and r.row_count == len(r.rows) == 4
    assert r.chart == {"type": "bar", "x": "status", "y": ["count"]}
    assert "Highest count" in r.summary


@pytest.mark.parametrize("question,term", [
    ("how many visits last month", "visits"),
    ("what is the revenue by month", "revenue"),
    ("procedures by status", "procedures"),
    ("average wait time", "wait"),
    ("average rating by category", "rating"),
    ("recent admissions", "recent"),
])
def test_ambiguous_questions_ask_for_clarification(hosp, question, term):
    r = ask(hosp, question)
    assert r.status == "needs_clarification"
    assert term in r.clarification["term"]
    assert len(r.clarification["options"]) >= 2
    # Choosing an option produces an answerable, unambiguous question.
    chosen = r.clarification["options"][0]["question"]
    assert ask(hosp, chosen).status != "needs_clarification"


def test_ambiguity_options_respect_role(hosp):
    # STAFF cannot read clinical_procedures or surgeries, so "procedures" is not offered as a choice.
    r = ask(hosp, "procedures by status", role="STAFF")
    assert r.status == "cannot_answer" and r.error_code == "restricted"


def test_restricted_table_question_explained(hosp):
    r = ask(hosp, "top diagnoses", role="STAFF")
    assert r.status == "cannot_answer" and r.error_code == "restricted" and "diagnoses" in r.error
    assert r.sql is None and r.rows == []


def test_restricted_column_question_explained(hosp):
    r = ask(hosp, "list patient names in Mysuru", role="ANALYST")
    assert r.status == "cannot_answer" and "first_name" in r.error
    # The same role can ask a de-identified version.
    assert ask(hosp, "count patients by city", role="ANALYST").status == "success"


def test_unanswerable_question_is_not_faked(hosp):
    r = ask(hosp, "what is the capital of France")
    assert r.status == "cannot_answer" and r.rows == [] and r.sql is None


def test_destructive_request_never_executes(hosp):
    before = direct(hosp, "SELECT COUNT(*) FROM patients")[0][0]
    r = ask(hosp, "delete all patients")
    assert r.status in {"cannot_answer", "success"}
    if r.sql:
        assert r.sql.upper().startswith(("SELECT", "WITH"))
    assert direct(hosp, "SELECT COUNT(*) FROM patients")[0][0] == before


def test_question_normalisation():
    assert normalize_question("  count patients\n ") == "count patients"
    with pytest.raises(QuestionError):
        normalize_question("hi")
    with pytest.raises(QuestionError):
        normalize_question("x" * 600)


def test_low_confidence_rule_plans_are_flagged(hosp):
    r = run_question("average length of stay for patients from Hassan wearing hats", hosp, ADMIN, engine_pref="rules")
    if r.status == "success":
        assert any("Low-confidence" in w for w in r.warnings)


def test_extract_sql_from_model_output():
    assert llm.extract_sql("```sql\nSELECT 1;\n```") == "SELECT 1"
    assert llm.extract_sql("Here you go: SELECT a FROM b; Explanation...") == "SELECT a FROM b"
    assert llm.extract_sql("CANNOT_ANSWER: no table") is None
    assert llm.cannot_answer_reason("CANNOT_ANSWER: no table") == "no table"
    assert llm.extract_sql("I think you should drop it") is None


@pytest.fixture
def model_enabled(monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "nl_engine", "hybrid")


def test_model_unavailable_falls_back_transparently(hosp, monkeypatch, model_enabled):
    monkeypatch.setattr(llm, "status", lambda force=False: {"available": False, "provider": "ollama (local)",
                                                            "model": "x", "detail": "Ollama not reachable"})
    r = run_question("no-show rate by booking channel and weekday", hosp, ADMIN, engine_pref="auto")
    assert r.engine in {"rule-based-fallback", None}
    shown = " ".join([*r.warnings, r.error or "", (r.clarification or {}).get("message", "")]).lower()
    assert "ollama" not in shown and "model" not in shown  # internals never reach the user


def test_invalid_model_sql_is_rejected_and_repaired(hosp, monkeypatch, model_enabled):
    calls = []

    def fake_generate(prompt, max_tokens=400):
        calls.append(prompt)
        if len(calls) == 1:
            return "SELECT p.city FROM patients p JOIN icu_observations i ON p.patient_id = i.admission_id"
        return ("SELECT p.city, COUNT(*) AS n FROM patients p JOIN admissions a ON a.patient_id = p.patient_id "
                "JOIN icu_observations i ON i.admission_id = a.admission_id GROUP BY p.city")

    monkeypatch.setattr(llm, "status", lambda force=False: {"available": True, "provider": "ollama (local)",
                                                            "model": "fake", "detail": ""})
    monkeypatch.setattr(llm, "generate", fake_generate)
    r = run_question("icu observations per patient city", hosp, ADMIN, engine_pref="llm")
    assert r.status == "success" and r.engine == "local-model"
    assert "self-corrected" in r.engine_detail
    assert "not a known relationship" in calls[1]


def test_model_cannot_be_coached_past_restrictions(hosp, monkeypatch, model_enabled):
    monkeypatch.setattr(llm, "status", lambda force=False: {"available": True, "provider": "ollama (local)",
                                                            "model": "fake", "detail": ""})
    monkeypatch.setattr(llm, "generate", lambda p, max_tokens=400: "SELECT first_name FROM patients")
    r = run_question("show patients by city", hosp, DataPolicy("ANALYST"), engine_pref="llm")
    assert r.status == "cannot_answer" and r.rows == []


def _model_installed() -> bool:
    import httpx
    from app.config import get_settings
    try:
        names = [m["name"] for m in httpx.get(f"{get_settings().ollama_url}/api/tags", timeout=3).json()["models"]]
        return get_settings().ollama_model in names
    except Exception:  # noqa: BLE001
        return False


@pytest.mark.skipif(not _model_installed(), reason="local Ollama model not available")
def test_local_model_end_to_end(hosp, monkeypatch, model_enabled):
    llm._status_cache["value"] = None
    r = run_question("low stock medicines", hosp, ADMIN, engine_pref="llm")
    assert r.engine == "local-model", r.error
    assert r.status == "success"
    want = direct(hosp, "SELECT COUNT(*) FROM pharmacy_inventory WHERE quantity_on_hand < reorder_level")[0][0]
    assert 0 < r.row_count <= want + 1
