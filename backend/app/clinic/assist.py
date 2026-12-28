"""AI Clinical Assistance: decision support for a doctor reviewing one authorised patient.

What is trusted, and what is not:

* **Documented facts** (the patient summary, prior investigations, safety alerts) are built here,
  deterministically, from the record the doctor is already allowed to see (``access`` +
  ``patients.record``). The model never writes them.
* **Safety alerts** come from fixed, reviewed rules (allergies, vital-sign thresholds, laboratory
  flags, documented conditions, missing or outdated information). Model output never becomes an
  alert; anything the model flags is shown separately as an unverified AI concern.
* **Suggestions** (interpretation, next steps, investigations, referrals, information gaps) come from
  the existing central Ollama model, as JSON, and are validated: wrong types are dropped, lists are
  capped, referral departments must exist in the hospital, and "already performed" is decided here
  against the real record — not by the model.
* Nothing is ordered, prescribed, diagnosed or referred automatically. Every generation and every
  doctor action on a suggestion is audited (without copying record content into the audit log).
"""

from __future__ import annotations

import re
import time
import uuid
from datetime import date, datetime

from app.clinic import access, patients, scheduling
from app.clinic.common import ClinicError, departments, hq
from app.config import get_settings
from app.nl2sql import llm
from app.services import audit

DISCLAIMER = ("AI-generated clinical suggestions are for professional review only and do not replace clinical "
              "judgment.")
OUTDATED_DAYS = 30
MAX_OBSERVATIONS = 2000

# --------------------------------------------------------------------------- deterministic rules
# (label, critical_low, warn_low, warn_high, critical_high) — None means "no limit on that side".
VITAL_RULES = {
    "spo2": ("SpO2", 90, 94, None, None),
    "systolic": ("Systolic BP", 90, 100, 140, 180),
    "diastolic": ("Diastolic BP", None, None, 90, 110),
    "heart_rate": ("Heart rate", 40, 50, 100, 130),
    "resp_rate": ("Respiratory rate", 8, 10, 20, 30),
    "temperature": ("Temperature", 35, 36, 38, 40),
    "glucose": ("Blood glucose", 54, 70, 180, 250),
}
UNITS = {"spo2": "%", "systolic": "mmHg", "diastolic": "mmHg", "heart_rate": "bpm", "resp_rate": "breaths/min",
         "temperature": "°C", "glucose": "mg/dL"}
OBS_TO_KEY = {"SpO2": "spo2", "Systolic BP": "systolic", "Diastolic BP": "diastolic", "Heart rate": "heart_rate",
              "Respiratory rate": "resp_rate", "Temperature": "temperature", "Blood glucose": "glucose"}
HIGH_RISK_CATEGORIES = {"Cardiovascular", "Endocrine", "Renal", "Oncology", "Respiratory", "Hematology", "Obstetrics"}


def vital_level(key: str, value) -> str | None:
    """'critical', 'warning' or None for one vital-sign value (fixed thresholds)."""
    if value is None or key not in VITAL_RULES:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    _, clo, wlo, whi, chi = VITAL_RULES[key]
    if (clo is not None and v < clo) or (chi is not None and v >= chi):
        return "critical"
    if (wlo is not None and v < wlo) or (whi is not None and v > whi):
        return "warning"
    return None


def _day(s) -> date | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")[:26].replace(" ", "T")).date()
    except ValueError:
        try:
            return date.fromisoformat(str(s)[:10])
        except ValueError:
            return None


def _today() -> date:
    from app.nl2sql.dates import today
    return today()


def _age(dob) -> int | None:
    d = _day(dob)
    if not d:
        return None
    t = _today()
    return t.year - d.year - ((t.month, t.day) < (d.month, d.day))


def _short(s, n: int = 160) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


# --------------------------------------------------------------------------- the record, summarised
def _encounters(pid: str) -> list[dict]:
    return hq("SELECT e.arrival_datetime AS at, e.encounter_type, e.chief_complaint, e.department_id, e.status "
              "FROM encounters e WHERE e.patient_id = ? ORDER BY e.arrival_datetime DESC LIMIT 8", (pid,))


def _hospital_referrals(pid: str) -> list[dict]:
    return hq("SELECT referral_date AS at, target_department_id, reason, status FROM referrals WHERE patient_id = ? "
              "ORDER BY referral_date DESC LIMIT 5", (pid,))


def build_context(pid: str, cats: set[str]) -> dict:
    """Structured, documented facts — only from the categories this doctor may see."""
    rec = patients.record(pid, cats)
    p = rec["patient"]
    ctx: dict = {"patient": {"patient_id": p["patient_id"], "name": p.get("full_name"), "age": _age(p.get("date_of_birth")),
                             "sex": p.get("sex"), "blood_group": p.get("blood_group")},
                 "categories": rec["categories"]}

    def latest_per(items, key, at):
        seen, out = set(), []
        for it in sorted(items, key=lambda x: str(x.get(at) or ""), reverse=True):
            k = it.get(key)
            if k and k not in seen:
                seen.add(k); out.append(it)
        return out

    if "history" in cats:
        ctx["encounters"] = [{"at": e["at"], "type": e["encounter_type"], "complaint": e["chief_complaint"],
                              "department": departments().get(e["department_id"] or "", e["department_id"])}
                             for e in _encounters(pid)]
        ctx["diagnoses"] = [{"name": d["diagnosis_name"], "category": d["category"], "status": d["status"], "at": d["at"]}
                            for d in latest_per(rec.get("diagnoses", []), "diagnosis_name", "at")][:12]
        ctx["admissions"] = [{"at": a["admission_datetime"], "type": a["admission_type"],
                              "days": a["length_of_stay_days"], "outcome": a["discharge_disposition"]}
                             for a in rec.get("admissions", [])[:4]]
        ctx["procedures"] = [{"name": x["procedure_name"], "at": x["performed_at"], "status": x["status"]}
                             for x in rec.get("procedures", [])[:6]]
        ctx["discharge_summaries"] = [{"at": x["discharge_date"], "summary": _short(x["final_diagnosis_summary"], 200)}
                                      for x in rec.get("discharge_summaries", [])[:2]]
        ctx["referrals"] = [{"at": r["at"], "to": departments().get(r["target_department_id"] or "", r["target_department_id"]),
                             "reason": r["reason"], "status": r["status"]} for r in _hospital_referrals(pid)]
        ctx["referrals"] += [{"at": r["created_at"], "to": r.get("to_department_name"), "reason": _short(r["reason"], 120),
                              "status": r["status"]} for r in rec.get("referrals", [])[:5]]
    if "allergies" in cats:
        ctx["allergies"] = [{"substance": a["substance"], "reaction": a["reaction"], "severity": a["severity"],
                             "status": a["status"]} for a in rec.get("allergies", [])
                            if (a.get("substance") or "").lower() not in {"no known allergy", "none", "nka", "nkda"}]
        ctx["no_known_allergy_recorded"] = any((a.get("substance") or "").lower() == "no known allergy"
                                               for a in rec.get("allergies", []))
    if "medications" in cats:
        ctx["medications"] = [{"name": m["medicine_name"], "dose": m["dose"], "route": m["route"],
                               "frequency": m["frequency"], "at": m["prescribed_at"], "status": m["status"]}
                              for m in latest_per(rec.get("prescriptions", []), "medicine_name", "prescribed_at")][:10]
        ctx["medications"] = [{"name": o["medication"], "dose": o["dose"], "route": o["route"], "frequency": o["frequency"],
                               "at": o["created_at"], "status": o["status"], "source": "MEDNEXUS order"}
                              for o in rec.get("orders", []) if o["order_type"] == "medication" and
                              o["status"] not in {"Cancelled"}][:6] + ctx["medications"]
    if "orders" in cats:
        ctx["current_orders"] = [{"type": o["order_type"], "description": _short(o["description"], 120), "status": o["status"],
                                  "at": o["created_at"]} for o in rec.get("orders", [])
                                 if o["status"] not in {"Cancelled", "Completed"}][:8]
    if "labs" in cats:
        ctx["labs"] = [{"test": x["test_name"], "value": x["result_value"] if x["result_value"] is not None else x["result_text"],
                        "unit": x["unit"], "flag": x["flag"], "at": x["resulted_at"] or x["ordered_at"], "status": x["status"]}
                       for x in latest_per(rec.get("lab_results", []), "test_name", "ordered_at")][:15]
    if "radiology" in cats:
        ctx["radiology"] = [{"study": f"{x['modality']} {x['body_region']}", "at": x["performed_at"], "status": x["status"],
                             "report": _short(x["report_text"], 160)} for x in rec.get("radiology", [])[:6]]
    if "vitals" in cats:
        vitals: dict[str, dict] = {}
        for v in rec.get("vitals", []):  # MEDNEXUS vital signs (newest first), corrections excluded
            if v.get("superseded_by"):
                continue
            for k in ("spo2", "systolic", "diastolic", "heart_rate", "resp_rate", "temperature"):
                if v.get(k) is not None and k not in vitals:
                    vitals[k] = {"value": v[k], "at": v["recorded_at"], "source": "MEDNEXUS"}
        for o in rec.get("observations", []):  # hospital observations (newest first)
            k = OBS_TO_KEY.get(o["observation_type"])
            if k and o["value"] is not None:
                cur = vitals.get(k)
                if not cur or str(o["observed_at"]) > str(cur["at"]):
                    vitals[k] = {"value": o["value"], "at": o["observed_at"], "source": "hospital record"}
        ctx["vitals"] = vitals
        others = latest_per([o for o in rec.get("observations", []) if o["observation_type"] in {"BMI", "Weight"}],
                            "observation_type", "observed_at")
        ctx["body"] = {o["observation_type"]: f"{o['value']} {o['unit']}" for o in others}
    if "notes" in cats or "history" in cats:
        docs = [d for d in rec.get("documents", []) if not d.get("superseded_by")]
        ctx["nursing_notes"] = [{"at": d["created_at"], "type": d["doc_type"], "text": _short(d["body"], 220)}
                                for d in docs if d["author_role"] == "NURSE"][:4]
        ctx["consultations"] = [{"at": d["created_at"], "type": d["doc_type"], "text": _short(d["body"], 220)}
                                for d in docs if d["author_role"] == "DOCTOR"][:4]
        ctx["consultations"] += [{"at": n["note_datetime"], "type": n["note_type"], "text": _short(n["note_text"], 160)}
                                 for n in rec.get("hospital_notes", [])[:3]]
        ctx["treatment_plans"] = [{"at": d["created_at"], "text": _short(d["body"], 220)}
                                  for d in docs if d["doc_type"] == "treatment_plan"][:2]
    if "emergency" in cats:
        ctx["emergency"] = [{"at": e["arrival_datetime"], "problem": e["presenting_problem"], "triage": e["triage_category"]}
                            for e in rec.get("emergency_visits", [])[:3]]
        ctx["emergency"] += [{"at": e["arrival_at"], "problem": e["reason"], "triage": e.get("priority"),
                              "status": e["status"]} for e in rec.get("emergency_cases", [])[:3]]
    return ctx


def prior_investigations(ctx: dict) -> list[dict]:
    out = [{"name": x["test"], "kind": "laboratory", "at": x["at"], "result": f"{x['value'] if x['value'] is not None else ''} "
            f"{x['unit'] or ''}".strip() or None, "flag": x["flag"]} for x in ctx.get("labs", [])]
    out += [{"name": x["study"], "kind": "imaging", "at": x["at"], "result": x["report"] or None, "flag": None}
            for x in ctx.get("radiology", [])]
    return out


def safety_alerts(ctx: dict) -> list[dict]:
    """Deterministic, rule-based alerts. Each names its source in the record."""
    alerts: list[dict] = []
    today = _today()

    def add(level, kind, title, detail, source):
        alerts.append({"level": level, "kind": kind, "title": title, "detail": detail, "source": source})

    if "allergies" in ctx:
        for a in ctx["allergies"]:
            resolved = (a["status"] or "").lower() in {"resolved", "inactive", "refuted", "entered in error"}
            severe = (a["severity"] or "").lower() in {"severe", "life-threatening"}
            add("info" if resolved else "critical" if severe else "warning", "allergy",
                f"{'Previously recorded allergy' if resolved else 'Allergy'}: {a['substance']}",
                f"{a['reaction'] or 'reaction not recorded'}; severity {a['severity'] or 'not recorded'}; "
                f"status {a['status'] or 'not recorded'}" + (" — verify with the patient" if
                                                            (a["status"] or "").lower() == "unverified" else ""),
                "Allergy record")
        if not ctx["allergies"] and not ctx.get("no_known_allergy_recorded"):
            add("warning", "missing", "Allergy status not documented",
                "No allergies and no 'no known allergy' entry are recorded. Confirm before prescribing.", "Allergy record")
    for key, v in (ctx.get("vitals") or {}).items():
        level = vital_level(key, v["value"])
        if level:
            label = VITAL_RULES[key][0]
            add(level, "vital", f"Abnormal {label}: {v['value']} {UNITS[key]}",
                f"Recorded {str(v['at'])[:16].replace('T', ' ')} ({v['source']}). Outside the reference range used by "
                f"the rule set.", "Vital signs")
    if "vitals" in ctx:
        if not ctx["vitals"]:
            add("warning", "missing", "No vital signs recorded", "Record a current set of observations.", "Vital signs")
        else:
            newest = max((_day(v["at"]) for v in ctx["vitals"].values() if _day(v["at"])), default=None)
            if newest and (today - newest).days > OUTDATED_DAYS:
                add("info", "outdated", "Vital signs may be outdated",
                    f"The most recent vital signs are from {newest.isoformat()} ({(today - newest).days} days ago).",
                    "Vital signs")
    for x in ctx.get("labs", []):
        flag = (x["flag"] or "").lower()
        if flag in {"critical", "high", "low", "abnormal"}:
            add("critical" if flag == "critical" else "warning", "lab",
                f"{x['flag']} result: {x['test']}",
                f"{x['value'] if x['value'] is not None else 'result'} {x['unit'] or ''} on "
                f"{str(x['at'])[:10]} (latest result for this test).".replace("  ", " "), "Laboratory record")
    if "labs" in ctx:
        if not ctx["labs"]:
            add("info", "missing", "No laboratory results on record", "No previous laboratory results are available.",
                "Laboratory record")
        else:
            newest = max((_day(x["at"]) for x in ctx["labs"] if _day(x["at"])), default=None)
            if newest and (today - newest).days > 90:
                add("info", "outdated", "Laboratory results may be outdated",
                    f"The most recent result is from {newest.isoformat()} ({(today - newest).days} days ago).",
                    "Laboratory record")
    for d in ctx.get("diagnoses", []):
        if d["status"] in {"Active", "Chronic"} and d["category"] in HIGH_RISK_CATEGORIES:
            add("info", "condition", f"{d['status']} condition: {d['name']}",
                f"{d['category']} diagnosis documented {str(d['at'])[:10]}. Consider when choosing tests and treatment.",
                "Diagnoses")
    order = {"critical": 0, "warning": 1, "info": 2}
    alerts.sort(key=lambda a: order[a["level"]])
    return alerts


def documented_summary(ctx: dict) -> list[dict]:
    """The facts shown under 'Documented in the record' — copied from the record, never generated."""
    out = []

    def sec(label, items):
        items = [i for i in items if i]
        if items:
            out.append({"label": label, "items": items})

    p = ctx["patient"]
    sec("Patient", [", ".join(x for x in (f"{p['age']} years" if p["age"] is not None else None, p.get("sex"),
                                          f"blood group {p['blood_group']}" if p.get("blood_group") else None) if x)])
    sec("Presenting complaints", [f"{c['complaint']} — {c['type']} encounter, {c['department']} ({str(c['at'])[:10]})"
                                  for c in ctx.get("encounters", [])[:4] if c.get("complaint")]
        + [f"{e['problem']} — emergency ({str(e['at'])[:10]})" for e in ctx.get("emergency", []) if e.get("problem")])
    sec("Diagnoses", [f"{d['name']} ({d['status']}, {str(d['at'])[:10]})" for d in ctx.get("diagnoses", [])[:8]])
    sec("Allergies", [f"{a['substance']} — {a['reaction']} ({a['severity']}, {a['status']})" for a in ctx.get("allergies", [])])
    sec("Medications", [f"{m['name']} {m['dose'] or ''} {m['route'] or ''} {m['frequency'] or ''} — {m['status']} "
                        f"({str(m['at'])[:10]})".replace("  ", " ") for m in ctx.get("medications", [])[:6]])
    sec("Recent vital signs", [f"{VITAL_RULES[k][0]} {v['value']} {UNITS[k]} ({str(v['at'])[:10]})"
                               for k, v in (ctx.get("vitals") or {}).items()])
    sec("Investigations", [f"{x['name']}: {x['result'] or x.get('flag') or 'no result'}"
                           f"{' [' + x['flag'] + ']' if x.get('flag') and x['flag'] not in {'Normal', 'Not applicable'} else ''}"
                           f" ({str(x['at'])[:10]})" for x in prior_investigations(ctx)[:10]])
    sec("Admissions & procedures", [f"{a['type']} admission {str(a['at'])[:10]}, {a['days']} days, {a['outcome']}"
                                    for a in ctx.get("admissions", [])[:3]]
        + [f"{x['name']} ({x['status']}, {str(x['at'])[:10]})" for x in ctx.get("procedures", [])[:3]])
    sec("Referrals", [f"To {r['to']}: {r['reason']} ({r['status']}, {str(r['at'])[:10]})" for r in ctx.get("referrals", [])[:4]])
    sec("Nursing observations", [f"{n['type'].replace('_', ' ')}: {n['text']} ({str(n['at'])[:10]})"
                                 for n in ctx.get("nursing_notes", [])])
    sec("Treatment plans & consultations", [f"Treatment plan: {t['text']} ({str(t['at'])[:10]})" for t in ctx.get("treatment_plans", [])]
        + [f"{c['type'].replace('_', ' ')}: {c['text']} ({str(c['at'])[:10]})" for c in ctx.get("consultations", [])[:3]])
    return out


# --------------------------------------------------------------------------- duplicate detection
SYNONYMS = [
    ({"cbc", "full blood count", "fbc", "complete blood count", "blood count", "haemogram", "hemogram"}, "complete blood count"),
    ({"lft", "liver function", "lfts", "liver panel", "liver function test", "liver function tests"}, "liver function panel"),
    ({"rft", "kft", "renal function", "kidney function", "renal panel", "u&e", "urea and electrolytes", "serum creatinine"},
     "creatinine"),
    ({"hba1c", "hemoglobin a1c", "haemoglobin a1c", "glycated haemoglobin", "glycated hemoglobin", "a1c"}, "hba1c"),
    ({"fbs", "fasting blood sugar", "fasting plasma glucose", "blood glucose", "blood sugar"}, "fasting glucose"),
    ({"urine routine", "urine analysis", "urine test", "urine examination", "urine r/m", "urine dipstick"}, "urinalysis"),
    ({"lipid panel", "cholesterol", "lipids"}, "lipid profile"),
    ({"thyroid function", "tft", "thyroid stimulating hormone", "thyroid panel"}, "tsh"),
    ({"troponin", "cardiac troponin", "cardiac enzymes"}, "troponin i"),
    ({"c-reactive protein", "c reactive protein"}, "crp"),
    ({"blood culture", "urine culture", "cultures"}, "culture"),
    ({"electrolytes", "serum electrolytes"}, "sodium"),
    ({"usg", "sonography", "ultrasonography"}, "ultrasound"),
    ({"radiograph", "xray", "x ray", "cxr"}, "x-ray"),
    ({"ct scan", "computed tomography", "cect", "ncct"}, "ct"),
    ({"mri scan", "magnetic resonance"}, "mri"),
]
_STOP = {"test", "tests", "scan", "level", "levels", "serum", "panel", "study", "the", "of", "and", "repeat", "a", "an",
         "with", "for", "imaging", "examination"}


def _norm(name: str) -> str:
    s = " " + re.sub(r"[^a-z0-9&/+\- ]", " ", (name or "").lower()) + " "
    s = s.replace("cxr", "x-ray chest")
    for words, canon in SYNONYMS:
        for w in sorted(words, key=len, reverse=True):
            s = re.sub(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", canon, s)
    return re.sub(r"\s+", " ", s).strip()


def _tokens(name: str) -> set[str]:
    return {t for t in re.split(r"[\s/]+", _norm(name)) if t and t not in _STOP}


def find_similar(name: str, prior: list[dict]) -> dict | None:
    """The most recent prior investigation that is the same kind of test as ``name``, if any."""
    want = _tokens(name)
    if not want:
        return None
    best = None
    for x in prior:
        have = _tokens(x["name"])
        # Same test when every word of one name appears in the other ("Chest X-ray" ~ "X-ray Chest",
        # "Renal function tests" ~ "Creatinine" after synonym mapping).
        if have and (have <= want or want <= have):
            if best is None or str(x["at"] or "") > str(best["at"] or ""):
                best = x
    if not best:
        return None
    d = _day(best["at"])
    return {"name": best["name"], "at": str(best["at"])[:10] if best["at"] else None,
            "days_ago": (_today() - d).days if d else None, "result": best.get("result"), "flag": best.get("flag")}


# --------------------------------------------------------------------------- the model
def _facts_text(ctx: dict) -> str:
    lines = []
    for s in documented_summary(ctx):
        lines.append(f"{s['label']}:")
        lines += [f"- {i}" for i in s["items"][:10]]
    text = "\n".join(lines)
    return text[:6000]


PROMPT = """You are a clinical decision-support assistant helping a hospital doctor. You do NOT diagnose or
order anything; the doctor decides. Use ONLY the documented facts and the doctor's observations below.
Never invent symptoms, results, diagnoses or history. If information is missing, say so. Do not give
confidence percentages or probabilities.

DOCUMENTED PATIENT RECORD (facts):
{facts}

RULE-BASED SAFETY ALERTS (computed from the record; do not contradict them):
{alerts}

DOCTOR'S ADDITIONAL OBSERVATIONS (entered now, not yet in the record):
{observations}

HOSPITAL DEPARTMENTS (refer only to these, spelled exactly): {departments}
The doctor works in: {own_department}.

Reply with ONE JSON object and nothing else, with these keys:
{{
 "interpretation": ["short clinical interpretation of the documented facts (max 4 items)"],
 "next_steps": [{{"step": "...", "rationale": "...", "uncertainty": "what is unknown or uncertain"}}],
 "investigations": [{{"name": "specific test", "category": "blood|urine|imaging|ecg|ultrasound|other",
    "reason": "...", "supporting_findings": ["documented finding that supports it"], "limitations": "missing info or caveats"}}],
 "referrals": [{{"department": "one of the hospital departments", "specialization": "...", "reason": "...",
    "supporting_information": ["documented finding"]}}],
 "information_gaps": ["question or information the doctor should obtain"],
 "concerns": ["possible safety concern for professional review"]
}}
Give at most 4 next_steps, 5 investigations, 2 referrals, 5 information_gaps and 3 concerns. Do not suggest
repeating a recent investigation unless the facts justify it, and say why. Keep each text under 200 characters."""


def _str(v, n: int = 300) -> str | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        v = str(v)
    if not isinstance(v, str):
        return None
    v = re.sub(r"\s+", " ", v).strip()
    return v[:n] or None


def _str_list(v, cap: int, n: int = 240) -> list[str]:
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list):
        return []
    return [s for s in (_str(x, n) for x in v) if s][:cap]


def _dicts(v, cap: int) -> list[dict]:
    if isinstance(v, dict):
        v = [v]
    return [x for x in v if isinstance(x, dict)][:cap] if isinstance(v, list) else []


INVESTIGATION_CATEGORIES = {"blood", "urine", "imaging", "ecg", "ultrasound", "other"}


def _category(name: str, given) -> str:
    g = (_str(given, 20) or "").lower()
    if g in INVESTIGATION_CATEGORIES:
        return g
    n = name.lower()
    if "ecg" in n or "electrocardio" in n:
        return "ecg"
    if "ultrasound" in n or "usg" in n or "echo" in n:
        return "ultrasound"
    if "urine" in n or "urinalysis" in n:
        return "urine"
    if any(k in n for k in ("x-ray", "xray", "ct", "mri", "pet", "mammo", "scan")):
        return "imaging"
    return "blood"


def _match_department(name) -> str | None:
    n = (_str(name, 80) or "").lower().strip()
    if not n:
        return None
    for did, dname in departments().items():
        if n == dname.lower() or n == did.lower():
            return did
    for did, dname in departments().items():  # "Cardiology department", "Dept. of Cardiology"
        if dname.lower() in n:
            return did
    return None


def validate(raw: dict, ctx: dict, own_department: str | None, self_id: int) -> tuple[dict, list[str]]:
    """Model JSON → safe, typed suggestions. Returns (suggestions, dropped-item notes)."""
    dropped: list[str] = []
    prior = prior_investigations(ctx)
    out: dict = {"interpretation": _str_list(raw.get("interpretation"), 4, 300)}
    steps = []
    for i, s in enumerate(_dicts(raw.get("next_steps"), 4)):
        step = _str(s.get("step"), 240)
        if step:
            steps.append({"id": f"step-{i + 1}", "step": step, "rationale": _str(s.get("rationale"), 300),
                          "uncertainty": _str(s.get("uncertainty"), 300)})
    out["next_steps"] = steps
    invs, seen = [], set()
    for x in _dicts(raw.get("investigations"), 6):
        name = _str(x.get("name"), 120)
        if not name or _norm(name) in seen:
            continue
        seen.add(_norm(name))
        invs.append({"id": f"inv-{len(invs) + 1}", "name": name, "category": _category(name, x.get("category")),
                     "reason": _str(x.get("reason"), 300), "supporting_findings": _str_list(x.get("supporting_findings"), 4),
                     "limitations": _str(x.get("limitations"), 300), "already_performed": find_similar(name, prior)})
    # Recent duplicates go last: the doctor sees new information first.
    invs.sort(key=lambda v: bool(v["already_performed"] and (v["already_performed"]["days_ago"] or 0) <= 30))
    out["investigations"] = invs[:5]
    refs = []
    for x in _dicts(raw.get("referrals"), 3):
        did = _match_department(x.get("department"))
        if not did:
            dropped.append(f"referral to '{_str(x.get('department'), 60) or '?'}' (not a department of this hospital)")
            continue
        if any(r["department_id"] == did for r in refs):
            continue
        doctors = [{"id": d["id"], "full_name": d["full_name"], "specialization": d["specialization"],
                    "has_hours": d["has_hours"]} for d in scheduling.directory(did) if d["id"] != self_id]
        refs.append({"id": f"ref-{len(refs) + 1}", "department_id": did, "department": departments()[did],
                     "specialization": _str(x.get("specialization"), 80), "reason": _str(x.get("reason"), 300),
                     "supporting_information": _str_list(x.get("supporting_information"), 4),
                     "same_department": did == own_department, "available_doctors": doctors})
    out["referrals"] = refs[:2]
    out["information_gaps"] = _str_list(raw.get("information_gaps"), 5, 240)
    out["concerns"] = _str_list(raw.get("concerns"), 3, 240)
    return out, dropped


# --------------------------------------------------------------------------- entry points
def _require_access(user: dict, pid: str) -> tuple[set[str], str]:
    if user["role"] != "DOCTOR":
        raise ClinicError("AI Clinical Assistance is available to doctors only.", status=403)
    patients.require_patient(pid)
    cats, basis = access.allowed_categories(user, pid)
    if not cats - access.NON_CLINICAL:
        raise ClinicError("You do not have access to this patient's clinical record.", status=403)
    return cats, basis or ""


def generate(user: dict, pid: str, observations: str | None, ip: str | None) -> dict:
    cats, basis = _require_access(user, pid)
    obs = (observations or "").strip()
    if len(obs) > MAX_OBSERVATIONS:
        raise ClinicError(f"Keep additional observations under {MAX_OBSERVATIONS} characters.", field="observations")
    started = time.monotonic()
    ctx = build_context(pid, cats)
    access.log_view(user, pid, cats, basis, ip, what="ai_clinical_assist")
    from app.clinic.common import session, staff_profile
    with session() as conn:
        own = (staff_profile(conn, user["id"]) or {}).get("department_id")
    settings = get_settings()
    result: dict = {"generation_id": uuid.uuid4().hex[:16], "patient_id": pid,
                    "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "model": settings.ollama_model, "disclaimer": DISCLAIMER, "access_basis": basis,
                    "categories_used": ctx["categories"], "observations_used": bool(obs),
                    "summary": {"patient": ctx["patient"], "documented": documented_summary(ctx), "interpretation": []},
                    "safety_alerts": safety_alerts(ctx), "prior_investigations": prior_investigations(ctx),
                    "next_steps": [], "investigations": [], "referrals": [], "information_gaps": [], "concerns": [],
                    "dropped": []}
    alerts_text = "\n".join(f"- [{a['level']}] {a['title']}: {a['detail']}" for a in result["safety_alerts"][:12]) or "(none)"
    prompt = PROMPT.format(facts=_facts_text(ctx), alerts=alerts_text, observations=obs or "(none)",
                           departments=", ".join(departments().values()),
                           own_department=departments().get(own or "", "not set"))
    try:
        text = llm.generate(prompt, max_tokens=settings.clinical_assist_max_tokens, force_json=True)
        raw = _parse(text)
        if raw is None:
            result.update(ai_status="invalid", ai_message="The AI model returned a response that could not be read, "
                                                           "so no AI suggestions are shown. The documented summary and "
                                                           "rule-based safety alerts below are unaffected. Try Regenerate.")
        else:
            sugg, dropped = validate(raw, ctx, own, user["id"])
            result.update(sugg)
            result["summary"]["interpretation"] = sugg["interpretation"]
            result["dropped"] = dropped
            empty = not any(sugg[k] for k in ("interpretation", "next_steps", "investigations", "referrals"))
            result.update(ai_status="empty" if empty else "ok",
                          ai_message="The AI model returned no usable suggestions. Try Regenerate or add observations."
                          if empty else None)
    except llm.ModelUnavailable as e:
        result.update(ai_status="unavailable", ai_message=f"AI suggestions are unavailable right now ({e}). The "
                                                          "documented summary and rule-based safety alerts are still shown.")
    result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    audit.record("AI_CLINICAL_ASSIST", "success" if result["ai_status"] == "ok" else "failed", user=user, ip=ip,
                 target=f"patient:{pid}",
                 details={"generation_id": result["generation_id"], "ai_status": result["ai_status"],
                          "model": settings.ollama_model, "categories": ctx["categories"],
                          "observations_provided": bool(obs), "alerts": len(result["safety_alerts"]),
                          "suggestions": {k: len(result[k]) for k in ("next_steps", "investigations", "referrals")},
                          "elapsed_ms": result["elapsed_ms"]})
    return result


def _parse(text: str) -> dict | None:
    import json
    body = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", body, re.S)
    if fence:
        body = fence.group(1)
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(body[start:end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


ACTIONS = {"accepted", "dismissed", "order_form_opened", "referral_form_opened", "regenerated"}
SECTIONS = {"next_steps", "investigations", "referrals", "information_gaps", "concerns", "interpretation", "panel"}


def record_action(user: dict, pid: str, body: dict, ip: str | None) -> dict:
    """Audit what the doctor did with a suggestion. Nothing clinical is created here."""
    _require_access(user, pid)
    action, section = body.get("action"), body.get("section")
    if action not in ACTIONS or section not in SECTIONS:
        raise ClinicError("Unknown suggestion action.")
    audit.record("AI_SUGGESTION_ACTION", "success", user=user, ip=ip, target=f"patient:{pid}",
                 details={"action": action, "section": section, "generation_id": _str(body.get("generation_id"), 32),
                          "suggestion_id": _str(body.get("suggestion_id"), 20), "label": _str(body.get("label"), 200)})
    return {"recorded": True}
