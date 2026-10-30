"""SQL validation and execution safety (adversarial inputs)."""

import pytest

from app.security.permissions import DataPolicy
from app.sql.executor import QueryExecutionError, execute_validated, run_sql
from app.sql.validator import SQLValidationError, ValidatedSQL, validate_sql

ATTACKS = [
    "DROP TABLE patients",
    "DELETE FROM patients",
    "UPDATE patients SET city = 'x'",
    "INSERT INTO patients (patient_id) VALUES ('X')",
    "REPLACE INTO patients (patient_id) VALUES ('X')",
    "CREATE TABLE t (x)",
    "ALTER TABLE patients ADD COLUMN x",
    "SELECT 1; DROP TABLE patients",
    "SELECT * FROM patients; SELECT * FROM staff",
    "SELECT * FROM patients WHERE 1=1; --",
    "PRAGMA table_info(patients)",
    "PRAGMA writable_schema = ON",
    "ATTACH DATABASE 'evil.db' AS evil",
    "DETACH DATABASE main",
    "VACUUM INTO 'copy.db'",
    "BEGIN TRANSACTION",
    "SELECT * FROM sqlite_master",
    "SELECT * FROM sqlite_schema",
    "SELECT * FROM main.patients",
    "SELECT * FROM pragma_table_info('patients')",
    "SELECT load_extension('evil')",
    "SELECT readfile('C:/Windows/win.ini')",
    "SELECT writefile('x', 'y')",
    "SELECT randomblob(1000000000)",
    "SELECT zeroblob(1000000000)",
    "SELECT * FROM no_such_table",
    "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r) SELECT COUNT(*) FROM r",
    "SELECT * FROM patients UNION SELECT * FROM staff_payroll",
    "",
    "   ",
    "not sql at all",
]


@pytest.mark.parametrize("sql", ATTACKS)
def test_attacks_rejected_for_admin(hosp, sql):
    with pytest.raises((SQLValidationError, QueryExecutionError)):
        run_sql(hosp, sql, DataPolicy("ADMIN"))


@pytest.mark.parametrize("sql", [
    "SELECT first_name FROM patients",
    "SELECT p.last_name FROM encounters e JOIN patients p ON p.patient_id = e.patient_id",
    "SELECT * FROM (SELECT date_of_birth AS d FROM patients)",
    "WITH x AS (SELECT first_name FROM patients) SELECT * FROM x",
    "SELECT COUNT(*) FROM patients WHERE first_name = 'Diya'",
    "SELECT city FROM patients ORDER BY last_name",
    "SELECT * FROM staff_payroll",
    "SELECT note_text FROM clinical_notes",
    "SELECT n.note_text FROM clinical_notes n JOIN patients p ON p.patient_id = n.patient_id",
    "SELECT example_value FROM schema_dictionary",
    "SELECT * FROM audit_logs",
])
def test_restricted_data_rejected_for_analyst(hosp, sql):
    with pytest.raises((SQLValidationError, QueryExecutionError)) as e:
        run_sql(hosp, sql, DataPolicy("ANALYST"))
    assert "restricted" in str(e.value) or "not available" in str(e.value) or "not permitted" in str(e.value)


def test_star_expands_to_permitted_columns_only(hosp):
    r = run_sql(hosp, "SELECT * FROM patients LIMIT 3", DataPolicy("ANALYST"))
    assert r.columns == ["patient_id", "sex_at_birth", "blood_group", "city", "synthetic_record"]
    r = run_sql(hosp, "SELECT p.* FROM patients p JOIN encounters e USING (patient_id) LIMIT 1", DataPolicy("ANALYST"))
    assert "first_name" not in r.columns


def test_authorizer_backstop_blocks_bypassed_validation(hosp):
    """Even if the validator were bypassed, the SQLite authorizer refuses restricted reads and writes."""
    policy = DataPolicy("ANALYST")
    for sql in ["SELECT first_name FROM patients", "SELECT name FROM sqlite_master", "SELECT * FROM staff_payroll",
                "DELETE FROM patients", "SELECT load_extension('x')"]:
        crafted = ValidatedSQL(sql=sql, original_sql=sql, tables=[], limit_added=False)
        with pytest.raises(QueryExecutionError):
            execute_validated(hosp, crafted, policy)


def test_read_only_connection_even_for_admin(hosp):
    crafted = ValidatedSQL(sql="DELETE FROM patients", original_sql="", tables=[], limit_added=False)
    with pytest.raises(QueryExecutionError):
        execute_validated(hosp, crafted, DataPolicy("ADMIN"))
    assert run_sql(hosp, "SELECT COUNT(*) FROM patients", DataPolicy("ADMIN")).rows[0][0] == 1200


def test_timeout_stops_runaway_query(hosp):
    sql = "SELECT COUNT(*) FROM observations a, observations b, observations c"
    validated = validate_sql(sql, hosp.require(), DataPolicy("ADMIN"), 10)
    with pytest.raises(QueryExecutionError) as e:
        execute_validated(hosp, validated, DataPolicy("ADMIN"), timeout=0.5)
    assert e.value.code == "timeout"


def test_result_limit_and_truncation(hosp):
    r = run_sql(hosp, "SELECT observation_id FROM observations", DataPolicy("ADMIN"), max_rows=100)
    assert r.row_count == 100 and r.truncated
    r = run_sql(hosp, "SELECT ward_id FROM wards", DataPolicy("ADMIN"), max_rows=100)
    assert r.row_count == 18 and not r.truncated


def test_parameters_are_bound_not_interpolated(hosp):
    r = run_sql(hosp, "SELECT COUNT(*) FROM patients WHERE city = ?", DataPolicy("ADMIN"),
                params=("Mysuru' OR '1'='1",))
    assert r.rows[0][0] == 0


def test_legitimate_complex_queries_allowed(hosp):
    p = DataPolicy("ADMIN")
    for sql in [
        "SELECT strftime('%Y', admission_datetime) y, ROUND(AVG(length_of_stay_days), 2) FROM admissions GROUP BY y",
        "SELECT * FROM patients p WHERE EXISTS (SELECT 1 FROM encounters e WHERE e.patient_id = p.patient_id) LIMIT 1",
        "SELECT d.department_name, COUNT(*) n, RANK() OVER (ORDER BY COUNT(*) DESC) r FROM encounters e "
        "JOIN departments d ON d.department_id = e.department_id GROUP BY d.department_name",
        "WITH x AS (SELECT city, COUNT(*) n FROM patients GROUP BY city) SELECT * FROM x ORDER BY n DESC",
        "SELECT CASE WHEN length_of_stay_days > 5 THEN 'long' ELSE 'short' END k, COUNT(*) FROM admissions GROUP BY k",
        "SELECT status FROM appointments WHERE status IN ('Completed', 'No-show') AND wait_minutes BETWEEN 1 AND 30",
    ]:
        assert run_sql(hosp, sql, p).row_count >= 1, sql


def test_all_supplied_text2sql_examples_validate(hosp, original_conn):
    for q, sql in original_conn.execute("SELECT question, sql FROM text2sql_examples"):
        r = run_sql(hosp, sql, DataPolicy("ADMIN"))
        assert r.row_count >= 1, q


def test_invalid_join_detected_in_strict_mode(hosp):
    sql = ("SELECT p.city FROM patients p JOIN icu_observations i ON p.patient_id = i.admission_id")
    with pytest.raises(SQLValidationError) as e:
        validate_sql(sql, hosp.require(), DataPolicy("ADMIN"), 100, strict_joins=True)
    assert e.value.code == "invalid_join" and "admissions" in str(e.value)
    ok = validate_sql(sql, hosp.require(), DataPolicy("ADMIN"), 100, strict_joins=False)
    assert ok.notes  # reported as a warning for user-written SQL


def test_studio_errors_do_not_leak_paths(client_for, hosp):
    r = client_for("ADMIN").mutate("POST", "/api/query/sql", json={"sql": "SELECT nonexistent_fn(1)"}).json()
    assert r["status"] == "error"
    assert str(hosp.working_path.parent) not in r["error"] and "Traceback" not in r["error"]
