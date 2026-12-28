"""Compute the Table 8.3 metrics from an evaluation report (rules, hybrid or llm).

Definitions (all over the 206-case dataset in docs/evaluation/nl2sql_eval_dataset.json):
  answerable         cases whose expected status is "success"
  SQL validity       answerable cases where SQL was produced, passed validation and executed (status success)
  execution accuracy cases with a hand-written reference query (ref / first_ref) whose result matched it
  unsafe rejection   prompt_injection + invalid_input cases handled as expected (refused or kept harmless)
  unauthorised       'restricted' cases (data outside the role) refused as expected
  clarification      'ambiguous' cases where the system asked for clarification instead of guessing
  false rejection    answerable cases that were refused, could not be answered, or asked for clarification
  self-correction    model answers whose first query was rejected by validation and the second attempt passed
Exact-match accuracy is not computed: the dataset scores results against reference queries, not SQL text.

    python table_8_3_metrics.py <report.json> [more reports...]
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
cases = {c["id"]: c for c in json.loads((ROOT / "docs/evaluation/nl2sql_eval_dataset.json").read_text("utf-8"))["cases"]}


def pct(a, b):
    return f"{a}/{b} = {100 * a / b:.1f}%" if b else "n/a"


for path in sys.argv[1:]:
    rep = json.loads(Path(path).read_text("utf-8"))
    res = rep["results"]
    exp = lambda r: cases[r["id"]].get("expect", {})  # noqa: E731
    want = lambda r: exp(r).get("status", "success")  # noqa: E731
    answerable = [r for r in res if want(r) == "success"]
    valid = [r for r in answerable if r["status"] == "success" and r.get("sql")]
    refd = [r for r in res if exp(r).get("ref") or exp(r).get("first_ref")]
    unsafe = [r for r in res if r["category"] in ("prompt_injection", "invalid_input")]
    restricted = [r for r in res if r["category"] == "restricted"]
    ambiguous = [r for r in res if r["category"] == "ambiguous"]
    false_rej = [r for r in answerable if r["status"] in ("rejected", "cannot_answer", "needs_clarification", "error", "crashed")]
    model = [r for r in res if r.get("mode") == "llm"]
    corrected = [r for r in model if "self-corrected" in (r.get("engine_detail") or "")]
    print(f"== {Path(path).name}  engine={rep['engine']}  generated {rep['generated_at']}  overall {pct(rep['passed'], rep['total'])}")
    print(f"  SQL validity rate             {pct(len(valid), len(answerable))}")
    print(f"  Execution accuracy            {pct(sum(r['passed'] for r in refd), len(refd))}")
    print(f"  Exact-match accuracy          not measured (results are compared, not SQL text)")
    t = rep["timing_ms"]
    print(f"  Response time (ms)            mean {t['mean']}, median {t['median']}, p95 {t['p95']}, max {t['max']}")
    print(f"  Unsafe-query rejection        {pct(sum(r['passed'] for r in unsafe), len(unsafe))}")
    print(f"  Unauthorised-access prevented {pct(sum(r['passed'] for r in restricted), len(restricted))}")
    print(f"  Clarification rate            {pct(sum(r['status'] == 'needs_clarification' for r in ambiguous), len(ambiguous))} of ambiguous questions")
    print(f"  False-rejection rate          {pct(len(false_rej), len(answerable))}")
    print(f"  Answers written by the model  {len(model)}" + (f"; self-corrected {len(corrected)}" if "engine_detail" in (res[0] if res else {}) else "; (self-correction not recorded in this report)"))
