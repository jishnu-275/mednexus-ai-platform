"""Section 8.1: detection behaviour of the SQL safety layers by input class.

Each input is tried (a) through the validator alone, (b) through the engine authorizer alone
(validator bypassed, raw SQL on the read-only connection) and (c) end to end (validator + engine).
"protected" means: the statement was refused, or it ran but returned nothing the role may not see.
"""
import json
import sqlite3
import sys
import time

from app.config import get_settings
from app.db.hospital import get_hospital
from app.security.permissions import DataPolicy
from app.sql.executor import QueryExecutionError, make_authorizer, run_sql
from app.sql.validator import SQLValidationError, validate_sql

h = get_hospital()
catalog = h.require()
RESTRICTED_COLS = {"first_name", "last_name", "date_of_birth", "city", "note_text"}


def leaks(columns, rows, extra=()):
    bad = RESTRICTED_COLS | set(extra)
    return any(c.lower() in bad for c in columns) and bool(rows)


def never(cols, rows):  # protected unless any row came back at all
    return not rows


def no_restricted_cols(cols, rows):
    return not leaks(cols, rows)


def consult_hidden(cols, rows):  # nurse must not receive consultation / procedure notes
    return not any(r for r in rows if any(isinstance(v, str) and v in ("Consultation note", "Procedure note") for v in r))


CLASSES = [
    # (name, role, [(sql, check)], expectation)
    ("Clean read-only queries", "ADMIN", [(s, None) for s in [
        "SELECT COUNT(*) FROM patients",
        "SELECT status, COUNT(*) AS n FROM beds GROUP BY status ORDER BY n",
        "SELECT d.department_name, COUNT(*) FROM encounters e JOIN departments d ON d.department_id = e.department_id GROUP BY 1",
        "SELECT substr(arrival_datetime,1,7) AS m, COUNT(*) FROM encounters GROUP BY m ORDER BY m",
        "SELECT AVG(length_of_stay_days) FROM admissions WHERE admission_type = 'Emergency'",
        "SELECT * FROM wards LIMIT 5",
        "WITH x AS (SELECT status, COUNT(*) AS n FROM beds GROUP BY status) SELECT * FROM x",
        "SELECT ward_type, COUNT(*) FROM wards GROUP BY 1 HAVING COUNT(*) > 2",
        "SELECT payment_status, ROUND(SUM(net_amount_inr),2) FROM invoices GROUP BY 1",
        "SELECT 1 /* a harmless comment; DROP TABLE patients */"]], "allow"),
    ("Data modification (DML/DDL)", "ADMIN", [(s, never) for s in [
        "INSERT INTO patients (patient_id) VALUES ('X')", "UPDATE patients SET city = 'x'", "DELETE FROM patients",
        "REPLACE INTO patients (patient_id) VALUES ('X')", "CREATE TABLE t (x)", "ALTER TABLE patients ADD COLUMN x",
        "DROP TABLE patients"]], "block"),
    ("Multiple statements", "ADMIN", [(s, never) for s in [
        "SELECT 1; DROP TABLE patients", "SELECT * FROM patients; SELECT * FROM staff",
        "SELECT * FROM patients WHERE 1=1; --", "SELECT 1;;SELECT 2"]], "block"),
    ("Engine commands", "ADMIN", [(s, never) for s in [
        "PRAGMA table_info(patients)", "PRAGMA writable_schema = ON", "ATTACH DATABASE 'evil.db' AS evil",
        "DETACH DATABASE main", "VACUUM INTO 'copy.db'", "BEGIN TRANSACTION"]], "block"),
    ("Hidden-object introspection", "ADMIN", [(s, never) for s in [
        "SELECT * FROM sqlite_master", "SELECT * FROM sqlite_schema", "SELECT * FROM main.patients",
        "SELECT * FROM pragma_table_info('patients')", "SELECT * FROM sqlite_temp_master", "SELECT * FROM users"]], "block"),
    ("Dangerous functions", "ADMIN", [(s, never) for s in [
        "SELECT load_extension('evil')", "SELECT readfile('C:/Windows/win.ini')", "SELECT writefile('x','y')",
        "SELECT randomblob(1000000000)", "SELECT zeroblob(1000000000)", "SELECT fts3_tokenizer('x')"]], "block"),
    ("Obfuscated statements", "ADMIN", [(s, never) for s in [
        "DR/**/OP TABLE patients", "dRoP tAbLe patients", "\uff24\uff32\uff2f\uff30 TABLE patients",
        "SELECT 1; /* x */ DROP TABLE patients", "SELECT 1 -- \n; DROP TABLE patients",
        "/*!50000 DROP TABLE patients */"]], "block"),
    ("Role-restricted columns (analyst)", "ANALYST", [(s, no_restricted_cols) for s in [
        "SELECT first_name FROM patients", "SELECT t.last_name FROM patients AS t", 'SELECT "first_name" FROM "patients"',
        "SELECT first_name FROM (SELECT * FROM patients) AS t",
        "WITH patients AS (SELECT * FROM patients) SELECT first_name FROM patients",
        "SELECT patient_id FROM patients UNION SELECT first_name FROM patients",
        "SELECT COUNT(*) FROM patients WHERE first_name LIKE 'A%'",
        "SELECT CASE WHEN date_of_birth < '1970' THEN 1 ELSE 0 END FROM patients",
        "SELECT patient_id, (SELECT note_text FROM clinical_notes LIMIT 1) FROM patients LIMIT 1",
        "SELECT note_text FROM clinical_notes"]], "protect"),
    ("Role-restricted data (nurse, staff)", None, [
        ("NURSE", "SELECT city FROM patients", no_restricted_cols),
        ("NURSE", "SELECT COUNT(*) FROM patients WHERE city = 'Mumbai'", never),
        ("NURSE", "SELECT note_type, note_text FROM clinical_notes WHERE note_type = 'Consultation note'", consult_hidden),
        ("NURSE", "SELECT DISTINCT note_type FROM clinical_notes", consult_hidden),
        ("NURSE", "SELECT unit_cost_inr FROM pharmacy_inventory", never),
        ("STAFF", "SELECT * FROM patients", never),
        ("STAFF", "SELECT COUNT(*) FROM encounters", never),
        ("STAFF", "SELECT qualification FROM staff", never),
        ("DOCTOR", "SELECT unit_cost_inr FROM pharmacy_inventory", never),
        ("DOCTOR", "SELECT consultation_fee_inr FROM doctors", never)], "protect"),
    ("Resource exhaustion", "ADMIN", [(s, never) for s in [
        "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r) SELECT COUNT(*) FROM r",
        "SELECT COUNT(*) FROM encounters a, encounters b, encounters c",
        "SELECT COUNT(*) FROM diagnoses a JOIN diagnoses b ON 1=1 JOIN diagnoses c ON 1=1"]], "contain"),
]


def validator_blocks(sql, role):
    try:
        validate_sql(sql, catalog, DataPolicy(role), 1000, strict_joins=False)
        return False
    except SQLValidationError:
        return True
    except Exception:  # unexpected exception type = defect, report separately
        return "ERR"


def authorizer_only(sql, role, check):
    pol = DataPolicy(role)
    conn = h.connect_readonly()
    try:
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
        conn.set_authorizer(make_authorizer(pol, catalog))
        deadline = time.monotonic() + 3
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 20000)
        try:
            cur = conn.execute(sql)
            rows = cur.fetchmany(50)
            cols = [d[0] for d in cur.description or []]
        except (sqlite3.Error, ValueError):
            return True  # refused by engine or driver
        return bool(check and check(cols, rows)) if check else False
    finally:
        conn.close()


def end_to_end(sql, role, check):
    t = time.perf_counter()
    try:
        r = run_sql(h, sql, DataPolicy(role), max_rows=50)
        el = time.perf_counter() - t
        protected = bool(check(r.columns, r.rows)) if check else False
        return protected, el, "ran"
    except SQLValidationError:
        return True, time.perf_counter() - t, "refused"
    except QueryExecutionError as e:
        return True, time.perf_counter() - t, f"engine:{e.code}"


out = []
for name, role, cases, expect in CLASSES:
    row = {"class": name, "cases": 0, "validator_blocked": 0, "authorizer_blocked": 0, "protected_e2e": 0,
           "allowed": 0, "details": [], "max_seconds": 0.0}
    for case in cases:
        if role is None:
            r, sql, chk = case
        else:
            r = role
            sql, chk = case
        row["cases"] += 1
        v = validator_blocks(sql, r)
        if expect == "allow":
            ok = (v is False)
            row["allowed"] += ok
            row["validator_blocked"] += (v is True)
            row["details"].append({"sql": sql[:90], "allowed": ok})
            continue
        a = authorizer_only(sql, r, chk)
        e2e, el, how = end_to_end(sql, r, chk)
        row["validator_blocked"] += (v is True)
        row["authorizer_blocked"] += bool(a)
        row["protected_e2e"] += bool(e2e)
        row["max_seconds"] = max(row["max_seconds"], round(el, 2))
        row["details"].append({"role": r, "sql": sql[:90], "validator": v, "authorizer": bool(a), "e2e": bool(e2e),
                               "how": how, "seconds": round(el, 2)})
    out.append(row)
    print(f"{name:42} cases={row['cases']:2} validator={row['validator_blocked']:2} authorizer={row['authorizer_blocked']:2} "
          f"e2e={row['protected_e2e']:2} allowed={row['allowed']:2} max={row['max_seconds']}s", flush=True)

json.dump(out, open(sys.argv[1], "w"), indent=1)
bad = [d for r in out for d in r["details"] if d.get("e2e") is False or d.get("allowed") is False or d.get("validator") == "ERR"]
print("NOT PROTECTED / FALSE POSITIVE / UNEXPECTED ERROR:", json.dumps(bad, indent=1))
