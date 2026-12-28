"""Section 8.2: where the time goes in one answered question, and what the existing caches save."""
import json
import re
import statistics as st
import sys
import time

import httpx

from app.db.hospital import get_hospital, introspect
from app.nl2sql import llm, pipeline
from app.security.permissions import DataPolicy

h = get_hospital()
ADMIN = DataPolicy("ADMIN")
QUESTIONS = ["How many patients are there?", "Beds by status", "Encounters by department", "Monthly encounters",
             "Admissions by admission type excluding emergency", "Top 3 diagnoses", "Average length of stay by admission type",
             "No-show rate by booking channel", "Which ward has the highest average length of stay?",
             "Total net amount by payment status"]
STAGES = {"check_ambiguity": "Ambiguity check", "link": "Schema linking", "_examples": "Example loading",
          "generate_rules": "SQL generation (rules)", "validate_sql": "Validation and role rewrite",
          "execute_validated": "Database execution"}
acc: dict[str, float] = {}


depth = {"examples": 0}  # validator calls made while loading examples belong to "Example loading"


def wrap(mod, name, label):
    orig = getattr(mod, name)

    def timed(*a, **k):
        nested = label == "Validation and role rewrite" and depth["examples"] > 0
        if name == "_examples":
            depth["examples"] += 1
        t = time.perf_counter()
        try:
            return orig(*a, **k)
        finally:
            if name == "_examples":
                depth["examples"] -= 1
            if not nested:
                acc[label] = acc.get(label, 0.0) + (time.perf_counter() - t)
    setattr(mod, name, timed)


for n, label in STAGES.items():
    wrap(pipeline, n, label)
wrap(pipeline.answer, "compose", "Answer and chart")
wrap(pipeline, "summarize", "Answer and chart")
wrap(pipeline, "suggest_chart", "Answer and chart")

runs = []
for rep in range(5):
    for q in QUESTIONS:
        acc.clear()
        t = time.perf_counter()
        r = pipeline.run_question(q, h, ADMIN, engine_pref="rules")
        total = time.perf_counter() - t
        assert r.status == "success", (q, r.status)
        runs.append({"total": total, **acc})

labels = list(dict.fromkeys(list(STAGES.values()) + ["Answer and chart"]))
med = {l: round(st.median(r.get(l, 0.0) for r in runs) * 1000, 1) for l in labels}
med_total = round(st.median(r["total"] for r in runs) * 1000, 1)
p95_total = round(sorted(r["total"] for r in runs)[int(len(runs) * 0.95) - 1] * 1000, 1)
accounted = sum(med.values())
print("median ms per stage (rules path, 50 runs):", json.dumps(med))
print("median total ms:", med_total, "p95:", p95_total, "unaccounted:", round(med_total - accounted, 1))

# --- existing caches ------------------------------------------------------------------
conn = h.connect_readonly()
unc, cac = [], []
for _ in range(20):
    t = time.perf_counter(); introspect(conn); unc.append(time.perf_counter() - t)
    t = time.perf_counter(); h.require(); cac.append(time.perf_counter() - t)
conn.close()
catalog_before, catalog_after = st.median(unc) * 1000, st.median(cac) * 1000

llm._status_cache.update(at=0.0, value=None)
probe = []
for _ in range(10):
    t = time.perf_counter(); llm.status(force=True); probe.append(time.perf_counter() - t)
llm.status(force=True)
hit = []
for _ in range(10):
    t = time.perf_counter(); llm.status(); hit.append(time.perf_counter() - t)
status_before, status_after = st.median(probe) * 1000, st.median(hit) * 1000

# example loading is not cached: how much of a question does it cost?
ex = []
for _ in range(20):
    t = time.perf_counter(); pipeline._examples.__wrapped__(h, ADMIN) if hasattr(pipeline._examples, "__wrapped__") else None
    ex.append(0)
caches = {"catalog_before_ms": round(catalog_before, 2), "catalog_after_ms": round(catalog_after, 4),
          "status_before_ms": round(status_before, 2), "status_after_ms": round(status_after, 4)}
print("caches:", json.dumps(caches))

# --- end to end over HTTP (session, CSRF, audit and history writes included) ----------
base = sys.argv[2]
creds = {m.group(1): (m.group(2), m.group(3)) for m in re.finditer(r"^\s+(\w+)\s+(\S+@\S+)\s+(\S+)\s*$", open(sys.argv[3]).read(), re.M)}
c = httpx.Client(base_url=base, timeout=120)
lg = c.post("/api/auth/login", json={"email": creds["ADMIN"][0], "password": creds["ADMIN"][1]}).json()
hdr = {"X-CSRF-Token": lg["csrf_token"]}
http = []
for rep in range(3):
    for q in QUESTIONS:
        t = time.perf_counter()
        r = c.post("/api/query/ask", json={"question": q}, headers=hdr)
        http.append(time.perf_counter() - t)
        assert r.status_code == 200 and r.json()["status"] == "success"
get = []
for _ in range(30):
    t = time.perf_counter(); c.get("/api/auth/me"); get.append(time.perf_counter() - t)
out = {"stages_ms": med, "total_ms": med_total, "p95_ms": p95_total, "caches": caches,
       "http_median_ms": round(st.median(http) * 1000, 1), "http_p95_ms": round(sorted(http)[int(len(http) * .95) - 1] * 1000, 1),
       "auth_check_ms": round(st.median(get) * 1000, 1), "runs": len(runs)}
print(json.dumps(out))
json.dump(out, open(sys.argv[1], "w"), indent=1)
