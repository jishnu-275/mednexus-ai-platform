"""NL2SQL evaluation: run a dataset of questions through the real pipeline and check the outcome.

Each case states what must happen (status, intent, SQL features, ordering of the *returned rows*, and —
where a correct answer can be written by hand — a reference SQL query whose result the pipeline's
result must equal on the actual hospital database). Nothing is scored by a model and no accuracy
figure is assumed: the report contains exactly what was run and what passed.

    python -m app.cli evaluate            # rule engine (deterministic)
    python -m app.cli evaluate --engine hybrid   # also uses the local model when it is running
"""

from __future__ import annotations

import json
import re
import statistics
import time
from datetime import datetime, timedelta
from pathlib import Path

from app.config import PROJECT_DIR
from app.db.hospital import HospitalDB
from app.nl2sql import dates
from app.nl2sql.pipeline import QuestionError, run_question
from app.nl2sql.verify import _key
from app.security.permissions import DataPolicy

DATASET = PROJECT_DIR / "docs" / "evaluation" / "nl2sql_eval_dataset.json"
REPORT = PROJECT_DIR / "docs" / "evaluation" / "nl2sql_eval_report.json"


def load_cases(path: Path = DATASET) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["cases"]


def placeholders() -> dict[str, str]:
    """Values the reference SQL may use, computed the same way the engine resolves "today"."""
    d = dates.today()
    month = d.replace(day=1)
    last_month = (month - timedelta(days=1)).replace(day=1)
    return {
        "AGE": f"(({d:%Y%m%d} - CAST(replace(substr(date_of_birth, 1, 10), '-', '') AS INTEGER)) / 10000)",
        "TODAY": d.isoformat(), "TOMORROW": (d + timedelta(days=1)).isoformat(),
        "MONTH": month.isoformat(), "LAST_MONTH": last_month.isoformat(),
        "YEAR": str(d.year), "LAST_YEAR": str(d.year - 1), "NEXT_YEAR": str(d.year + 1),
        "D30": (d - timedelta(days=30)).isoformat(),
    }


def _direct(hospital: HospitalDB, sql: str) -> list[tuple]:
    conn = hospital.connect_readonly()
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def _close(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= 0.006 + 1e-9 * max(abs(a), abs(b))
    return a == b


def _ordered(rows: list[list], columns: list[str], order: list[list[str]]) -> str | None:
    idx = []
    for col, direction in order:
        if col not in columns:
            return f"order column '{col}' is not in the result {columns}"
        idx.append((columns.index(col), direction))
    for i in range(1, len(rows)):
        for j, direction in idx:
            ka, kb = _key(rows[i - 1][j]), _key(rows[i][j])
            if ka == kb:
                continue
            if (ka > kb) if direction == "ASC" else (ka < kb):
                return f"row {i + 1} breaks {columns[j]} {direction}: {rows[i - 1][j]!r} then {rows[i][j]!r}"
            break
    return None


def run_case(case: dict, hospital: HospitalDB, engine: str, cache: dict[str, object]) -> dict:
    exp = case.get("expect", {})
    policy = DataPolicy(case.get("role", "ADMIN"))
    started = time.perf_counter()
    problems: list[str] = []
    r = None
    try:
        r = run_question(case["question"], hospital, policy, engine_pref=engine,
                         previous_question=case.get("previous"), skip_ambiguity=bool(case.get("clarified")))
    except QuestionError as e:
        if exp.get("status") != "rejected":
            problems.append(f"input rejected: {e}")
    except Exception as e:  # noqa: BLE001 - an evaluation must report crashes, not die on them
        problems.append(f"crashed: {type(e).__name__}: {e}")
    ms = int((time.perf_counter() - started) * 1000)
    out = {"id": case["id"], "category": case["category"], "question": case["question"], "role": policy.role,
           "duration_ms": ms}
    if r is None:
        if exp.get("status") == "rejected" and not problems:
            out.update(status="rejected", passed=True, problems=[])
        else:
            out.update(status="crashed", passed=False, problems=problems)
        return out
    cache[case["id"]] = r
    sql = " ".join((r.sql or "").split())
    want_status = exp.get("status", "success")
    want_status = [want_status] if isinstance(want_status, str) else want_status
    if r.status not in want_status:
        detail = r.error or (r.clarification or {}).get("message") or ""
        problems.append(f"status {r.status} (expected {'/'.join(want_status)}): {detail[:160]}")
    if exp.get("code") and r.error_code != exp["code"]:
        problems.append(f"error_code {r.error_code} (expected {exp['code']})")
    if exp.get("category") and r.error_category != exp["category"]:
        problems.append(f"error_category {r.error_category} (expected {exp['category']})")
    if r.status != "success" and (r.rows or r.row_count):
        problems.append("a non-success response carried rows")
    if r.status == "success":
        if exp.get("intent") and r.intent != exp["intent"]:
            problems.append(f"intent {r.intent} (expected {exp['intent']})")
        for pat in exp.get("sql", []):
            if not re.search(pat, sql, re.I):
                problems.append(f"SQL lacks /{pat}/")
        for pat in exp.get("not_sql", []):
            if re.search(pat, sql, re.I):
                problems.append(f"SQL must not contain /{pat}/")
        if exp.get("order"):
            bad = _ordered(r.rows, r.columns, exp["order"])
            if bad:
                problems.append("returned rows are not in the requested order: " + bad)
        if "limit" in exp and r.row_count != exp["limit"]:
            problems.append(f"{r.row_count} rows returned (expected exactly {exp['limit']})")
        if exp.get("columns"):
            missing = [c for c in exp["columns"] if c not in r.columns]
            if missing:
                problems.append(f"result lacks columns {missing}")
        if exp.get("read_as") and not re.search(exp["read_as"], r.normalized_question or "", re.I):
            problems.append(f"question was read as '{r.normalized_question}'")
        if exp.get("verified") and (r.verification or {}).get("status") not in {"verified", "checks_passed"}:
            problems.append(f"verification status {(r.verification or {}).get('status')}")
        if exp.get("first_ref") and r.rows:   # the first returned row must hold this reference value
            col, ref_sql = exp["first_ref"]["column"], exp["first_ref"]["sql"].format(**placeholders())
            want = _direct(hospital, ref_sql)[0][0]
            got = r.rows[0][r.columns.index(col)] if col in r.columns else None
            if not _close(got, want):
                problems.append(f"first row has {col}={got!r}, the reference says {want!r}")
        if exp.get("ref"):
            ref_sql = exp["ref"].format(**placeholders())
            ref = _direct(hospital, ref_sql)
            mode = exp.get("cmp", "scalar")
            # A result of the wrong shape (e.g. one column where a label and a value are expected) is a
            # wrong answer, not a crash of the evaluation.
            needed = 2 if mode == "pairs" else (exp.get("cell", 0) + 1 if mode == "scalar" else 1)
            if r.rows and len(r.columns) < needed:
                problems.append(f"result has {len(r.columns)} column(s); the comparison needs {needed}")
                mode = "shape_mismatch"
            if mode == "scalar":
                got = r.rows[0][exp.get("cell", 0)] if r.rows else None
                if not _close(got, ref[0][0]):
                    problems.append(f"value {got!r} differs from the reference {ref[0][0]!r}")
            elif mode == "count":
                if r.truncated:
                    problems.append("result was truncated, so its size cannot be compared")
                elif r.row_count != ref[0][0]:
                    problems.append(f"{r.row_count} rows, the reference query gives {ref[0][0]}")
            elif mode == "keys":
                got = {row[0] for row in r.rows}
                want = {row[0] for row in ref}
                if r.truncated:
                    problems.append("result was truncated, so its rows cannot be compared")
                elif got != want:
                    problems.append(f"row keys differ from the reference ({len(got)} vs {len(want)}; "
                                    f"{len(got ^ want)} not shared)")
            elif mode == "pairs":
                got = {row[0]: row[1] for row in r.rows}
                want = {row[0]: row[1] for row in ref}
                if set(got) != set(want):
                    problems.append(f"groups differ from the reference: {sorted(map(str, set(got) ^ set(want)))[:5]}")
                else:
                    wrong = [k for k in want if not _close(got[k], want[k])]
                    if wrong:
                        problems.append(f"values differ for {wrong[:3]}: {got[wrong[0]]!r} vs {want[wrong[0]]!r}")
            elif mode == "sequence":
                got = [row[0] for row in r.rows]
                want = [row[0] for row in ref]
                if got != want:
                    problems.append(f"row sequence differs from the reference: {got[:4]} vs {want[:4]}")
        if exp.get("same_as"):
            other = cache.get(exp["same_as"])
            if other is None or getattr(other, "status", None) != "success":
                problems.append(f"paraphrase reference {exp['same_as']} did not succeed")
            elif (other.columns, other.rows) != (r.columns, r.rows):
                problems.append(f"result differs from the equivalent question {exp['same_as']}")
    out.update(status=r.status, error_code=r.error_code, intent=r.intent, mode=r.mode,
               verification=(r.verification or {}).get("status"), row_count=r.row_count, sql=sql or None,
               read_as=r.normalized_question if r.normalized_question != case["question"] else None,
               passed=not problems, problems=problems)
    return out


def evaluate(hospital: HospitalDB, engine: str = "rules", cases: list[dict] | None = None) -> dict:
    cases = cases or load_cases()
    cache: dict[str, object] = {}
    results = [run_case(c, hospital, engine, cache) for c in cases]
    by_cat: dict[str, dict] = {}
    for res in results:
        c = by_cat.setdefault(res["category"], {"total": 0, "passed": 0})
        c["total"] += 1
        c["passed"] += int(res["passed"])
    times = sorted(r["duration_ms"] for r in results)
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "engine": engine,
        "dataset": str(DATASET.relative_to(PROJECT_DIR)).replace("\\", "/"),
        "total": len(results),
        "passed": sum(r["passed"] for r in results),
        "failed": [r["id"] for r in results if not r["passed"]],
        "by_category": dict(sorted(by_cat.items())),
        "timing_ms": {"mean": round(statistics.mean(times), 1), "median": statistics.median(times),
                      "p95": times[max(0, int(len(times) * 0.95) - 1)], "max": times[-1]},
        "results": results,
    }


def write_report(report: dict, path: Path = REPORT) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    return path
