"""Sorting interpretation, confidence handling and natural-language answers (rule engine — no model needed)."""

import pytest

from app.nl2sql import llm
from app.nl2sql.pipeline import check_sort, run_question
from app.nl2sql.rules import parse_sort
from app.security.permissions import DataPolicy
from tests.conftest import direct

ADMIN = DataPolicy("ADMIN")


def ask(h, q, role="ADMIN", **kw):
    return run_question(q, h, DataPolicy(role), engine_pref="rules", **kw)


def values(r, idx=-1):
    return [row[idx] for row in r.rows]


# ----------------------------------------------------------------------------- sorting (spec 19.8)
def test_1_beds_grouped_by_status_ascending(hosp):
    r = ask(hosp, "Show the number of beds grouped by status in ascending order.")
    assert r.status == "success", r.clarification
    assert 'ORDER BY\n  "count" ASC' in r.sql
    assert values(r) == sorted(values(r))
    want = sorted(direct(hosp, "SELECT status, COUNT(*) FROM beds GROUP BY status"), key=lambda x: x[1])
    assert [tuple(x) for x in r.rows] == want


def test_2_beds_grouped_by_status_descending(hosp):
    r = ask(hosp, "beds grouped by status in descending order")
    assert '"count" DESC' in r.sql and values(r) == sorted(values(r), reverse=True)


def test_3_patient_counts_lowest_to_highest(hosp):
    r = ask(hosp, "patient counts by city lowest to highest")
    assert r.status == "success" and values(r) == sorted(values(r))
    assert "MIN(" not in r.sql and "MAX(" not in r.sql  # "lowest/highest" are sort words, not aggregates


def test_4_diagnosis_counts_highest_to_lowest(hosp):
    r = ask(hosp, "diagnoses by diagnosis name highest to lowest")
    assert r.status == "success" and values(r) == sorted(values(r), reverse=True)
    assert r.columns[0] == "diagnosis_name"


def test_5_monthly_encounters_chronological(hosp):
    r = ask(hosp, "monthly encounters")
    months = values(r, 0)
    assert months == sorted(months)
    r2 = ask(hosp, "monthly encounters newest first")
    assert values(r2, 0) == sorted(months, reverse=True)


def test_6_earliest_and_latest_dates(hosp):
    early = ask(hosp, "list admissions earliest first")
    dates = [row[early.columns.index("admission_datetime")] for row in early.rows]
    assert dates == sorted(dates) and dates[0] == direct(hosp, "SELECT MIN(admission_datetime) FROM admissions")[0][0]
    late = ask(hosp, "list admissions latest first")
    ldates = [row[late.columns.index("admission_datetime")] for row in late.rows]
    assert ldates == sorted(ldates, reverse=True)


def test_7_alphabetical_categories(hosp):
    r = ask(hosp, "encounters by department alphabetical")
    names = values(r, 0)
    assert names == sorted(names)


def test_8_reverse_alphabetical(hosp):
    r = ask(hosp, "beds by status z to a")
    assert values(r, 0) == sorted(values(r, 0), reverse=True)


def test_9_no_explicit_sorting_keeps_default(hosp):
    r = ask(hosp, "beds by status")
    assert r.status == "success" and values(r) == sorted(values(r), reverse=True)


def test_10_ambiguous_sort_column_asks(hosp):
    r = ask(hosp, "list admissions in ascending order")
    assert r.status == "needs_clarification" and r.clarification["kind"] == "partial"
    assert "which column" in r.clarification["message"]


def test_11_conflicting_sort_asks_with_options(hosp):
    r = ask(hosp, "appointments by booking channel ascending descending")
    assert r.status == "needs_clarification" and r.clarification["kind"] == "conflict"
    labels = [o["label"] for o in r.clarification["options"]]
    assert any("Ascending" in x for x in labels) and any("Descending" in x for x in labels)
    asc_q = next(o["question"] for o in r.clarification["options"] if o["label"].startswith("Ascending"))
    resolved = ask(hosp, asc_q)
    assert resolved.status == "success" and values(resolved) == sorted(values(resolved))
    # Even an explicit "accept" never executes contradictory instructions silently via the API flag path.
    assert ask(hosp, "beds by status ascending descending").status == "needs_clarification"


def test_12_unsupported_instruction_not_executed(hosp):
    r = ask(hosp, "admissions by ward type earliest first")
    assert r.status == "needs_clarification" and r.rows == []
    assert "needs a date" in r.clarification["message"]
    r = ask(hosp, "lab orders by priority for zebras")
    assert r.status == "needs_clarification" and "zebras" in r.clarification["message"]


def test_partial_interpretation_runs_only_when_accepted(hosp):
    r = ask(hosp, "lab orders by priority for zebras", accept_interpretation=True)
    assert r.status == "success" and any("partial interpretation" in w for w in r.warnings)


def test_bottom_and_top_n(hosp):
    b = ask(hosp, "bottom 3 diagnoses")
    assert b.row_count == 3 and values(b) == sorted(values(b))
    t = ask(hosp, "top 3 diagnoses")
    assert t.row_count == 3 and values(t) == sorted(values(t), reverse=True)
    assert ask(hosp, "top 5 diagnoses in ascending order").status == "needs_clarification"


@pytest.mark.parametrize("phrase,target,direction", [
    ("ascending", "value", "ASC"), ("desc", "value", "DESC"), ("lowest to highest", "value", "ASC"),
    ("most to least", "value", "DESC"), ("alphabetical", "label", "ASC"), ("reverse alphabetical", "label", "DESC"),
    ("a to z", "label", "ASC"), ("z to a", "label", "DESC"), ("earliest first", "time", "ASC"),
    ("newest first", "time", "DESC"), ("smallest to largest", "value", "ASC"), ("oldest first", "time", "ASC")])
def test_sort_phrases(phrase, target, direction):
    intents, rest = parse_sort(f"beds by status {phrase}")
    assert [(i.target, i.direction) for i in intents] == [(target, direction)]
    assert phrase not in rest


def test_model_sql_with_wrong_sort_is_rejected(hosp, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "nl_engine", "hybrid")
    calls = []

    def fake(prompt, max_tokens=400):
        calls.append(prompt)
        return ("SELECT status, COUNT(*) AS n FROM beds GROUP BY status ORDER BY n DESC" if len(calls) == 1 else
                "SELECT status, COUNT(*) AS n FROM beds GROUP BY status ORDER BY n ASC")

    monkeypatch.setattr(llm, "status", lambda force=False: {"available": True, "provider": "ollama (local)",
                                                            "model": "fake", "detail": ""})
    monkeypatch.setattr(llm, "generate", fake)
    r = run_question("how are beds distributed over status, ascending please, zebra", hosp, ADMIN, engine_pref="llm")
    assert r.engine == "local-model" and "ascending" in calls[1] and values(r) == sorted(values(r))
    assert check_sort('SELECT a, COUNT(*) AS n FROM t GROUP BY a ORDER BY n DESC',
                      parse_sort("x ascending")[0]) is not None


# ----------------------------------------------------------------------------- negation & ranges
def test_negation_filter(hosp):
    r = ask(hosp, "admissions by admission type excluding emergency")
    assert r.status == "success" and "Emergency" not in values(r, 0)
    assert sum(values(r)) == direct(hosp, "SELECT COUNT(*) FROM admissions WHERE admission_type <> 'Emergency'")[0][0]


def test_year_range(hosp):
    r = ask(hosp, "admissions between 2024 and 2025 by admission type")
    assert sum(values(r)) == direct(hosp, "SELECT COUNT(*) FROM admissions WHERE substr(admission_datetime,1,4) "
                                          "BETWEEN '2024' AND '2025'")[0][0]


def test_or_across_fields_is_not_silently_anded(hosp):
    r = ask(hosp, "emergency admissions or home discharges by ward type")
    assert r.status == "needs_clarification"


# ----------------------------------------------------------------------------- answers (spec 8)
def test_kpi_for_single_value(hosp):
    r = ask(hosp, "How many patients are there?")
    assert r.kpi["value"] == 1200 and r.kpi["display"] == "1,200"
    assert r.answer == "There are 1,200 patients."


def test_which_highest_answer_matches_rows(hosp):
    r = ask(hosp, "Which ward has the highest average length of stay?")
    assert r.status == "success" and r.kpi is None
    top = r.rows[0]
    assert top[1] == max(values(r))
    assert r.answer.startswith(f"{top[0]} has the highest") and f"{top[1]:,.2f}" in r.answer
    want = direct(hosp, "SELECT w.ward_name, ROUND(AVG(a.length_of_stay_days),2) v FROM admissions a JOIN wards w "
                        "ON w.ward_id=a.ward_id GROUP BY w.ward_name ORDER BY v DESC LIMIT 1")[0]
    assert tuple(top) == tuple(want)


def test_ascending_answer_leads_with_lowest(hosp):
    r = ask(hosp, "Show the number of beds grouped by status in ascending order")
    low = r.rows[0]
    assert f"{low[0]} has the lowest" in r.answer and str(low[1]) in r.answer and "Total across all groups: 240" in r.answer


def test_time_series_answer(hosp):
    r = ask(hosp, "monthly encounters")
    assert r.answer.startswith(f"Across {r.row_count} periods from {r.rows[0][0]} to {r.rows[-1][0]}")


def test_rate_kpi(hosp):
    r = ask(hosp, "percentage of emergency admissions")
    pct = direct(hosp, "SELECT ROUND(100.0*SUM(admission_type='Emergency')/COUNT(*),2) FROM admissions")[0][0]
    assert r.kpi["value"] == pct and f"{pct}%" in r.answer


def test_empty_result_answer(hosp):
    r = ask(hosp, "how many admissions with length of stay over 1000 days")
    assert r.status == "success" and r.kpi["value"] == 0


def test_listing_answer(hosp):
    r = ask(hosp, "list equipment out of service")
    assert r.answer.startswith("Found") and "Out of service" in r.answer


def test_answer_for_listing_with_repeated_labels():
    from app.nl2sql.answer import compose
    sql = ("SELECT mc.medicine_name, pi.quantity_on_hand FROM medicine_catalog mc JOIN pharmacy_inventory pi "
           "ON mc.medicine_id = pi.medicine_id WHERE pi.quantity_on_hand < pi.reorder_level")
    out = compose("low stock medicines", sql, ["medicine_name", "quantity_on_hand"], [["A", 1], ["A", 2], ["B", 3]], False)
    assert out["answer"] == "Found 3 records from medicine catalog where quantity on hand is below reorder level."
    assert '"' not in out["answer"]


def test_answer_respects_role_restrictions(hosp):
    r = ask(hosp, "top diagnoses", role="STAFF")
    assert r.status == "cannot_answer" and r.answer is None and r.rows == []
