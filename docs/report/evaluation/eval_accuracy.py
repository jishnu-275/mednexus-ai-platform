"""Section 8.1 / 8.1.1: answer correctness by question-complexity class.

Every answer is compared with an independently written SQL query run directly on the supplied
(read-only) database. Modes: rule engine only, and the default hybrid mode (rules first, model when
the rules are not confident).
"""
import json
import sqlite3
import sys
import time
from pathlib import Path

from app.db.hospital import get_hospital
from app.nl2sql.pipeline import run_question
from app.security.permissions import DataPolicy

h = get_hospital()
gold_db = sqlite3.connect(f"file:{h.original_path.as_posix()}?mode=ro", uri=True)
ADMIN = DataPolicy("ADMIN")

SEV = "Single value"; GRP = "Grouped counts"; JN = "Joined labels"; FLT = "Filters and ranges"; SRT = "Sorting and top-N"; DRV = "Rates and averages"
# (class, question, gold SQL, ordered?)
Q = [
 (SEV, "How many patients are there?", "SELECT COUNT(*) FROM patients", False),
 (SEV, "How many appointments are there?", "SELECT COUNT(*) FROM appointments", False),
 (SEV, "What is the average length of stay?", "SELECT AVG(length_of_stay_days) FROM admissions", False),
 (SEV, "How many beds are available?", "SELECT COUNT(*) FROM beds WHERE status='Available'", False),
 (SEV, "How many doctors are there?", "SELECT COUNT(*) FROM doctors", False),
 (SEV, "How many emergency admissions are there?", "SELECT COUNT(*) FROM admissions WHERE admission_type='Emergency'", False),
 (GRP, "Beds by status", "SELECT status, COUNT(*) FROM beds GROUP BY 1", False),
 (GRP, "Appointments by status", "SELECT status, COUNT(*) FROM appointments GROUP BY 1", False),
 (GRP, "Admissions by admission type", "SELECT admission_type, COUNT(*) FROM admissions GROUP BY 1", False),
 (GRP, "Equipment by status", "SELECT status, COUNT(*) FROM medical_equipment GROUP BY 1", False),
 (GRP, "Allergies by severity", "SELECT severity, COUNT(*) FROM allergies GROUP BY 1", False),
 (GRP, "Encounters by encounter type", "SELECT encounter_type, COUNT(*) FROM encounters GROUP BY 1", False),
 (GRP, "Wards by ward type", "SELECT ward_type, COUNT(*) FROM wards GROUP BY 1", False),
 (GRP, "Invoices by payment status", "SELECT payment_status, COUNT(*) FROM invoices GROUP BY 1", False),
 (JN, "Encounters by department", "SELECT d.department_name, COUNT(*) FROM encounters e JOIN departments d ON d.department_id=e.department_id GROUP BY 1", False),
 (JN, "Diagnoses by diagnosis name", "SELECT c.diagnosis_name, COUNT(*) FROM diagnoses d JOIN diagnosis_catalog c ON c.diagnosis_code=d.diagnosis_code GROUP BY 1", False),
 (JN, "Equipment by department", "SELECT d.department_name, COUNT(*) FROM medical_equipment m JOIN departments d ON d.department_id=m.department_id GROUP BY 1", False),
 (JN, "Beds by ward type", "SELECT w.ward_type, COUNT(*) FROM beds b JOIN wards w ON w.ward_id=b.ward_id GROUP BY 1", False),
 (JN, "Admissions by ward name", "SELECT w.ward_name, COUNT(*) FROM admissions a JOIN wards w ON w.ward_id=a.ward_id GROUP BY 1", False),
 (JN, "Appointments by doctor specialization", "SELECT d.specialization, COUNT(*) FROM appointments a JOIN doctors d ON d.doctor_id=a.doctor_id GROUP BY 1", False),
 (FLT, "How many severe allergies are there?", "SELECT COUNT(*) FROM allergies WHERE severity='Severe'", False),
 (FLT, "Admissions by admission type excluding emergency", "SELECT admission_type, COUNT(*) FROM admissions WHERE admission_type<>'Emergency' GROUP BY 1", False),
 (FLT, "How many appointments were no-shows?", "SELECT COUNT(*) FROM appointments WHERE status='No-show'", False),
 (FLT, "How many equipment items are out of service?", "SELECT COUNT(*) FROM medical_equipment WHERE status='Out of service'", False),
 (FLT, "How many encounters in 2025?", "SELECT COUNT(*) FROM encounters WHERE substr(arrival_datetime,1,4)='2025'", False),
 (FLT, "How many cancelled appointments came through the mobile app?", "SELECT COUNT(*) FROM appointments WHERE status='Cancelled' AND booking_channel='Mobile app'", False),
 (FLT, "Admissions between 2024 and 2025 by admission type", "SELECT admission_type, COUNT(*) FROM admissions WHERE substr(admission_datetime,1,4) BETWEEN '2024' AND '2025' GROUP BY 1", False),
 (FLT, "How many emergency encounters are there?", "SELECT COUNT(*) FROM encounters WHERE encounter_type='Emergency'", False),
 (SRT, "Beds by status in ascending order", "SELECT status, COUNT(*) n FROM beds GROUP BY 1 ORDER BY n ASC", True),
 (SRT, "Appointments by status in descending order", "SELECT status, COUNT(*) n FROM appointments GROUP BY 1 ORDER BY n DESC", True),
 (SRT, "Top 3 diagnoses", "SELECT c.diagnosis_name, COUNT(*) n FROM diagnoses d JOIN diagnosis_catalog c ON c.diagnosis_code=d.diagnosis_code GROUP BY 1 ORDER BY n DESC LIMIT 3", True),
 (SRT, "Top 4 departments by number of encounters", "SELECT d.department_name, COUNT(*) n FROM encounters e JOIN departments d ON d.department_id=e.department_id GROUP BY 1 ORDER BY n DESC LIMIT 4", True),
 (SRT, "Encounters by department alphabetical", "SELECT d.department_name, COUNT(*) FROM encounters e JOIN departments d ON d.department_id=e.department_id GROUP BY 1 ORDER BY 1 ASC", True),
 (SRT, "Which ward has the highest average length of stay?", "SELECT w.ward_name, ROUND(AVG(a.length_of_stay_days),2) v FROM admissions a JOIN wards w ON w.ward_id=a.ward_id GROUP BY 1 ORDER BY v DESC LIMIT 1", True),
 (SRT, "Which department has the most encounters?", "SELECT d.department_name, COUNT(*) n FROM encounters e JOIN departments d ON d.department_id=e.department_id GROUP BY 1 ORDER BY n DESC LIMIT 1", True),
 (SRT, "Monthly encounters newest first", "SELECT substr(arrival_datetime,1,7) m, COUNT(*) FROM encounters GROUP BY 1 ORDER BY m DESC", True),
 (DRV, "No-show rate by booking channel", "SELECT booking_channel, 100.0*SUM(status='No-show')/COUNT(*) FROM appointments GROUP BY 1", False),
 (DRV, "Percentage of emergency admissions", "SELECT 100.0*SUM(admission_type='Emergency')/COUNT(*) FROM admissions", False),
 (DRV, "Average appointment wait by status", "SELECT status, AVG(wait_minutes) FROM appointments GROUP BY 1", False),
 (DRV, "Average net amount by payment status", "SELECT payment_status, AVG(net_amount_inr) FROM invoices GROUP BY 1", False),
 (DRV, "Total net amount by payment status", "SELECT payment_status, SUM(net_amount_inr) FROM invoices GROUP BY 1", False),
 (DRV, "Average length of stay by admission type", "SELECT admission_type, AVG(length_of_stay_days) FROM admissions GROUP BY 1", False),
]
CLASSES = [SEV, GRP, JN, FLT, SRT, DRV]


def norm(rows):
    out = []
    for r in rows:
        labels = tuple(str(v) for v in r if not isinstance(v, (int, float)) or isinstance(v, bool))
        nums = tuple(float(v) for v in r if isinstance(v, (int, float)) and not isinstance(v, bool))
        out.append((labels, nums))
    return out


def contains(res_nums, gold_nums):
    """The gold values appear, in order, among the result's numeric columns (extra context columns
    such as a row total are allowed)."""
    it = iter(res_nums)
    return all(any(abs(x - y) <= 0.011 for x in it) for y in gold_nums)


def same(res_rows, gold_rows, ordered, first_only=False):
    a, b = norm(res_rows), norm(gold_rows)
    if first_only:  # "which X has the highest ..." -> the leading row must be the right one
        a = a[:1]
    if len(a) != len(b):
        return False
    if not ordered:
        a, b = sorted(a), sorted(b)
    return all(la == lb and contains(na, nb) for (la, na), (lb, nb) in zip(a, b))


# gold sanity: no ties at the cut-off of the top-N questions
for cls, q, sql, ordered in Q:
    if "LIMIT" in sql:
        full = gold_db.execute(sql.replace("LIMIT 3", "").replace("LIMIT 5", "").replace("LIMIT 1", "")).fetchall()
        n = int(sql.split("LIMIT")[1])
        if len(full) > n and full[n - 1][1] == full[n][1]:
            print("WARNING tie at cut-off for:", q)

results = {}
for mode in sys.argv[2:]:
    per, rows_out = {c: {"n": 0, "correct": 0, "asked": 0, "wrong": 0} for c in CLASSES}, []
    for cls, q, sql, ordered in Q:
        gold = gold_db.execute(sql).fetchall()
        t = time.perf_counter()
        try:
            r = run_question(q, h, ADMIN, engine_pref=mode)
            status, rows, eng = r.status, r.rows, r.engine
        except Exception as e:  # any exception here is a defect in itself
            status, rows, eng = f"EXC {type(e).__name__}", [], None
        dt = time.perf_counter() - t
        per[cls]["n"] += 1
        if status == "success" and same(rows, gold, ordered, q.lower().startswith("which ")):
            per[cls]["correct"] += 1; verdict = "correct"
        elif status in ("needs_clarification", "cannot_answer"):
            per[cls]["asked"] += 1; verdict = "asked/declined"
        else:
            per[cls]["wrong"] += 1; verdict = "WRONG"
        rows_out.append({"class": cls, "q": q, "verdict": verdict, "status": status, "engine": eng, "seconds": round(dt, 2)})
        print(f"[{mode:6}] {verdict:15} {eng or '-':20} {dt:5.1f}s  {q}", flush=True)
    results[mode] = {"per_class": per, "rows": rows_out,
                     "total": {k: sum(p[k] for p in per.values()) for k in ("n", "correct", "asked", "wrong")}}
    print(mode, results[mode]["total"], flush=True)
json.dump(results, open(sys.argv[1], "w"), indent=1)
