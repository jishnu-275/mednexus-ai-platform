"""Demonstration care assignments: give every doctor account a few existing synthetic patients.

* Uses existing patients from the hospital database (never creates patients) and the normal
  ``patient_assignments`` table, so access, Patient Records and Query Studio scoping work exactly as
  for any other assignment — doctors still see only their own patients.
* Patients are chosen from encounters in the doctor's department, preferring rich records (diagnoses,
  laboratory and radiology results, observations, allergies, prescriptions) with different diagnoses.
* Idempotent: a doctor who has ever received demonstration patients is skipped, so restarts never add
  duplicates, and an assignment a doctor ends is not re-created.
"""

from __future__ import annotations

import logging

from app.clinic.common import departments, hq, write

log = logging.getLogger("mednexus.demo")

DEMO_REASON = "Demonstration assignment (seeded)"
PER_DOCTOR = 4

_RICHNESS = """
SELECT p.patient_id,
  (SELECT count(DISTINCT d.diagnosis_code) FROM diagnoses d JOIN encounters e2 ON e2.encounter_id = d.encounter_id
     WHERE e2.patient_id = p.patient_id) AS dx,
  (SELECT count(*) FROM lab_orders o WHERE o.patient_id = p.patient_id) AS labs,
  (SELECT count(*) FROM radiology_studies r WHERE r.patient_id = p.patient_id) AS rad,
  (SELECT count(*) FROM observations o WHERE o.patient_id = p.patient_id) AS obs,
  (SELECT count(*) FROM allergies a WHERE a.patient_id = p.patient_id) AS alg,
  (SELECT count(*) FROM prescriptions x WHERE x.patient_id = p.patient_id) AS rx,
  (SELECT d.diagnosis_code FROM diagnoses d JOIN encounters e3 ON e3.encounter_id = d.encounter_id
     WHERE e3.patient_id = p.patient_id AND e3.department_id = ? ORDER BY e3.arrival_datetime DESC LIMIT 1) AS main_dx
FROM patients p WHERE p.patient_id IN (SELECT patient_id FROM encounters WHERE department_id = ?)
"""


def _fallback_department() -> str | None:
    depts = departments()
    return next((k for k, v in depts.items() if v.lower() == "general medicine"), next(iter(depts), None))


def candidates(department_id: str | None, exclude: set[str]) -> list[str]:
    """Patients with varied, well-documented records from this department, best first."""
    dept = department_id if department_id in departments() else _fallback_department()
    if not dept:
        return []
    found = [r for r in hq(_RICHNESS, (dept, dept))
             if r["dx"] and r["labs"] and r["obs"] and (r["rad"] or r["rx"]) and r["patient_id"] not in exclude]
    # Richest first; allergies and radiology make the clinical workflow (and safety alerts) visible.
    found.sort(key=lambda r: (-(bool(r["alg"]) + bool(r["rad"]) + bool(r["rx"])),
                              -(r["dx"] + r["labs"] + r["rad"] + r["alg"] + r["rx"]), r["patient_id"]))
    chosen, seen_dx = [], set()
    for r in found:  # different diagnoses first …
        if r["main_dx"] and r["main_dx"] not in seen_dx:
            chosen.append(r["patient_id"]); seen_dx.add(r["main_dx"])
        if len(chosen) == PER_DOCTOR:
            return chosen
    for r in found:  # … then fill up if the department has few distinct diagnoses
        if r["patient_id"] not in chosen:
            chosen.append(r["patient_id"])
        if len(chosen) == PER_DOCTOR:
            break
    return chosen


def ensure_demo_assignments() -> dict[int, list[str]]:
    """Assign demonstration patients to every active doctor who has never had them. Returns what was added."""
    added: dict[int, list[str]] = {}
    with write() as conn:
        doctors = conn.execute(
            "SELECT u.id, p.department_id FROM users u LEFT JOIN staff_profiles p ON p.user_id = u.id "
            "WHERE u.role = 'DOCTOR' AND u.is_active = 1 AND u.suspended = 0 ORDER BY u.id").fetchall()
        taken = {r[0] for r in conn.execute("SELECT patient_id FROM patient_assignments WHERE reason = ?", (DEMO_REASON,))}
        for d in doctors:
            if conn.execute("SELECT 1 FROM patient_assignments WHERE user_id = ? AND reason = ?",
                            (d["id"], DEMO_REASON)).fetchone():
                continue
            pids = candidates(d["department_id"], taken)
            for pid in pids:
                if not conn.execute("SELECT 1 FROM patient_assignments WHERE patient_id = ? AND user_id = ? AND active = 1",
                                    (pid, d["id"])).fetchone():
                    conn.execute("INSERT INTO patient_assignments (patient_id, user_id, role, reason) VALUES (?,?,?,?)",
                                 (pid, d["id"], "DOCTOR", DEMO_REASON))
            taken.update(pids)
            if pids:
                added[d["id"]] = pids
    if added:
        log.info("Demonstration assignments added: %s", added)
    return added
