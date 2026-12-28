"""LLM-mode evaluation with per-question engine details (for Table 8.3).

Runs the project's NL2SQL evaluation dataset through the real pipeline with the engine forced to the
local model ("llm"), scored exactly as ``python -m app.cli evaluate`` scores it, and additionally records
for every question the engine detail (which shows whether the model's query was self-corrected after a
validation error). Each question is run once. Writes one JSON file.

    set the MEDNEXUS_* paths to an isolated copy first (see README.md), then from backend/:
    python ../docs/report/evaluation/eval_llm_detail.py out_llm_detail.json
"""
import json
import statistics
import sys
from datetime import datetime

from app.config import get_settings
from app.db.hospital import get_hospital
from app.nl2sql import evaluation

ENGINE = sys.argv[2] if len(sys.argv) > 2 else "llm"
get_settings().nl_engine = ENGINE
captured: dict = {}
_real = evaluation.run_question


def _capturing(*a, **k):
    captured["r"] = r = _real(*a, **k)
    return r


evaluation.run_question = _capturing
hospital, cache, results = get_hospital(), {}, []
for case in evaluation.load_cases():
    captured.clear()
    try:
        res = evaluation.run_case(case, hospital, ENGINE, cache)
    except Exception as e:  # noqa: BLE001 - a scoring error counts as a failed case, never stops the run
        res = {"id": case["id"], "category": case["category"], "question": case["question"], "duration_ms": 0,
               "status": "crashed", "passed": False, "problems": [f"scoring error: {type(e).__name__}: {e}"]}
    r = captured.get("r")
    res["engine"] = getattr(r, "engine", None)
    res["engine_detail"] = getattr(r, "engine_detail", None)
    results.append(res)
    print(f"{len(results):3} {res['id']:6} {'PASS' if res['passed'] else 'FAIL'} {res['duration_ms']:6} ms "
          f"{res.get('mode')} {res['engine_detail'] or ''}", flush=True)

times = sorted(x["duration_ms"] for x in results)
by_cat: dict = {}
for x in results:
    c = by_cat.setdefault(x["category"], {"total": 0, "passed": 0})
    c["total"] += 1
    c["passed"] += int(x["passed"])
rep = {"generated_at": datetime.now().isoformat(timespec="seconds"), "engine": ENGINE,
       "model": get_settings().ollama_model, "total": len(results), "passed": sum(x["passed"] for x in results),
       "failed": [x["id"] for x in results if not x["passed"]], "by_category": dict(sorted(by_cat.items())),
       "timing_ms": {"mean": round(statistics.mean(times), 1), "median": statistics.median(times),
                     "p95": times[max(0, int(len(times) * 0.95) - 1)], "max": times[-1]},
       "results": results}
out = sys.argv[1] if len(sys.argv) > 1 else "out_llm_detail.json"
with open(out, "w", encoding="utf-8") as f:
    json.dump(rep, f, indent=1, default=str)
print(f"{rep['passed']}/{rep['total']} passed; timing {rep['timing_ms']}; written to {out}")
