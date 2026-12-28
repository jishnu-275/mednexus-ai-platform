"""Demonstration doctor–patient assignments and AI Clinical Assistance (doctor dashboard updates)."""

from __future__ import annotations

import json

import pytest

from app.clinic import assist
from app.clinic.demo import DEMO_REASON, PER_DOCTOR, ensure_demo_assignments
from app.db.appdb import get_appdb
from app.nl2sql import llm
from tests.conftest import assign_patient, direct
from tests.test_clinical_workflows import CARDIOLOGY, ONCOLOGY, make_staff


def _active_demo(uid: int) -> list[str]:
    with get_appdb().session() as conn:
        return [r[0] for r in conn.execute("SELECT patient_id FROM patient_assignments WHERE user_id = ? AND active = 1 "
                                           "AND reason = ?", (uid, DEMO_REASON))]


def _audit(action: str, uid: int) -> list[dict]:
    with get_appdb().session() as conn:
        return [{"outcome": r[0], "target": r[1], "details": json.loads(r[2] or "{}")} for r in conn.execute(
            "SELECT outcome, target, details FROM audit_events WHERE action = ? AND actor_user_id = ? ORDER BY id",
            (action, uid))]


# ============================================================================ demonstration assignments
def test_demo_assignments_are_departmental_idempotent_and_scoped(client_for, hosp):
    doc = make_staff(client_for, "DOCTOR", CARDIOLOGY, specialization="Cardiology")
    uid = doc.user["id"]
    added = ensure_demo_assignments()
    pids = _active_demo(uid)
    assert sorted(added[uid]) == sorted(pids) and 3 <= len(pids) <= 5 and len(pids) == PER_DOCTOR
    for pid in pids:  # existing hospital patients seen in the doctor's department — nothing new is created
        assert direct(hosp, "SELECT 1 FROM patients WHERE patient_id = ?", (pid,))
        assert direct(hosp, "SELECT 1 FROM encounters WHERE patient_id = ? AND department_id = ?", (pid, CARDIOLOGY))
    # different documented histories
    histories = {tuple(sorted(r[0] for r in direct(hosp, "SELECT DISTINCT d.diagnosis_code FROM diagnoses d JOIN encounters e "
                                                        "ON e.encounter_id = d.encounter_id WHERE e.patient_id = ?", (p,))))
                 for p in pids}
    assert len(histories) == len(pids)  # each patient has a different documented history

    # idempotent: restarts add nothing, and an ended assignment is not re-created
    assert uid not in ensure_demo_assignments()
    assert sorted(_active_demo(uid)) == sorted(pids)
    assert doc.mutate("DELETE", f"/api/patients/{pids[0]}/assignments/{uid}").status_code == 200
    assert uid not in ensure_demo_assignments()
    assert pids[0] not in _active_demo(uid)
    with get_appdb().session() as conn:
        dupes = conn.execute("SELECT patient_id, user_id, COUNT(*) FROM patient_assignments WHERE active = 1 "
                             "GROUP BY 1, 2 HAVING COUNT(*) > 1").fetchall()
    assert not dupes

    # visible on the dashboard, My Patients and the record; nothing beyond the assigned patients
    dash = doc.get("/api/doctor/dashboard").json()
    shown = {c["patient_id"] for c in dash["assigned_patients"]}
    assert set(pids[1:]) <= shown
    assert set(pids[1:]) <= {c["patient_id"] for c in doc.get("/api/clinical/my-patients").json()["patients"]}
    rec = doc.get(f"/api/patients/{pids[1]}").json()
    assert rec["access_basis"] == "assigned"
    for key in ("diagnoses", "prescriptions", "lab_results", "radiology", "observations", "allergies"):
        assert key in rec
    other = direct(hosp, "SELECT patient_id FROM patients WHERE patient_id NOT IN (SELECT patient_id FROM encounters "
                         "WHERE department_id = ?) LIMIT 1", (CARDIOLOGY,))[0][0]
    assert doc.get(f"/api/patients/{other}").status_code == 403

    # Query Studio scoping uses the same relationship: listings only show this doctor's patients
    from app.clinic.access import accessible_patient_ids
    assert accessible_patient_ids(doc.user) >= set(pids[1:])
    assert other not in accessible_patient_ids(doc.user)


# ============================================================================ deterministic rules
@pytest.mark.parametrize("key,value,level", [
    ("spo2", 88, "critical"), ("spo2", 92, "warning"), ("spo2", 97, None),
    ("systolic", 185, "critical"), ("systolic", 150, "warning"), ("systolic", 120, None), ("systolic", 85, "critical"),
    ("heart_rate", 135, "critical"), ("heart_rate", 105, "warning"), ("temperature", 38.5, "warning"),
    ("temperature", 40.1, "critical"), ("glucose", 260, "critical"), ("glucose", 181.6, "warning"), ("resp_rate", None, None),
])
def test_vital_rules(key, value, level):
    assert assist.vital_level(key, value) == level


def test_allergy_alert_levels():
    ctx = {"allergies": [{"substance": "Penicillin", "reaction": "Anaphylaxis", "severity": "Severe", "status": "Active"},
                         {"substance": "Iodinated contrast", "reaction": "Hives", "severity": "Severe", "status": "Resolved"},
                         {"substance": "Egg", "reaction": "Nausea", "severity": "Moderate", "status": "Unverified"}]}
    levels = {a["title"]: (a["level"], a["detail"]) for a in assist.safety_alerts(ctx)}
    assert levels["Allergy: Penicillin"][0] == "critical"
    assert levels["Previously recorded allergy: Iodinated contrast"][0] == "info"
    assert levels["Allergy: Egg"][0] == "warning" and "verify with the patient" in levels["Allergy: Egg"][1]
    assert not [a for a in assist.safety_alerts({"allergies": [], "no_known_allergy_recorded": True}) if a["kind"] == "missing"]
    assert [a for a in assist.safety_alerts({"allergies": []}) if a["title"] == "Allergy status not documented"]


def test_duplicate_investigation_detection():
    prior = [{"name": "Complete blood count", "kind": "laboratory", "at": "2026-10-01 10:00", "result": None, "flag": "Low"},
             {"name": "X-ray Chest", "kind": "imaging", "at": "2025-01-01", "result": "clear", "flag": None},
             {"name": "Creatinine", "kind": "laboratory", "at": "2026-06-01", "result": "1.4 mg/dL", "flag": "High"}]
    assert assist.find_similar("CBC", prior)["name"] == "Complete blood count"
    assert assist.find_similar("Chest X-ray", prior)["name"] == "X-ray Chest"
    assert assist.find_similar("Renal function tests", prior)["name"] == "Creatinine"
    assert assist.find_similar("12-lead ECG", prior) is None
    assert assist.find_similar("Thyroid function test", prior) is None


# ============================================================================ AI Clinical Assistance
def _rich_patient(hosp) -> str:
    """A patient with a documented allergy, a complete blood count and radiology."""
    return direct(hosp, "SELECT a.patient_id FROM allergies a JOIN lab_orders o ON o.patient_id = a.patient_id "
                        "JOIN lab_test_catalog c ON c.test_code = o.test_code AND c.test_name = 'Complete blood count' "
                        "JOIN radiology_studies r ON r.patient_id = a.patient_id WHERE a.substance <> 'No known allergy' "
                        "ORDER BY a.patient_id LIMIT 1")[0][0]


MODEL_REPLY = {
    "interpretation": ["Documented history suggests a chronic condition needing review."],
    "next_steps": [{"step": "Repeat clinical examination", "rationale": "Symptoms reported today", "uncertainty": "No recent vitals"},
                   {"rationale": "missing step text is dropped"}],
    "investigations": [{"name": "CBC", "category": "blood", "reason": "Check anaemia", "supporting_findings": ["low Hb"],
                        "limitations": "None", "confidence": "95%"},
                       {"name": "12-lead ECG", "category": "ecg", "reason": "Chest tightness", "supporting_findings": "observed today"},
                       {"name": "CBC", "reason": "duplicate in the same reply"}],
    "referrals": [{"department": "Cardiology", "specialization": "Cardiologist", "reason": "Chest tightness",
                   "supporting_information": ["exertional symptoms"]},
                  {"department": "Dermatology", "specialization": "Skin", "reason": "not a department here"}],
    "information_gaps": ["Duration of symptoms"], "concerns": ["Possible cardiac cause"],
}


@pytest.fixture
def fake_model(monkeypatch):
    calls: list[dict] = []

    def gen(prompt, max_tokens=400, force_json=False):
        calls.append({"prompt": prompt, "force_json": force_json})
        return json.dumps(MODEL_REPLY)
    monkeypatch.setattr(llm, "generate", gen)
    return calls


def test_ai_assist_suggestions_are_validated_and_audited(client_for, hosp, fake_model):
    doc = make_staff(client_for, "DOCTOR", ONCOLOGY, specialization="Medical Oncology")
    cardio = make_staff(client_for, "DOCTOR", CARDIOLOGY, specialization="Interventional Cardiology")
    pid = _rich_patient(hosp)
    assign_patient(doc, pid)
    with get_appdb().session() as conn:
        orders_before = conn.execute("SELECT COUNT(*) FROM clinical_orders").fetchone()[0]
        refs_before = conn.execute("SELECT COUNT(*) FROM clinical_referrals").fetchone()[0]

    r = doc.mutate("POST", f"/api/patients/{pid}/ai-assist", json={"observations": "Chest tightness on exertion for 3 days."})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["patient_id"] == pid and out["ai_status"] == "ok" and out["disclaimer"] == assist.DISCLAIMER
    # the prompt carries this patient's facts and the doctor's observations, in JSON mode
    assert fake_model[0]["force_json"] and "Chest tightness on exertion" in fake_model[0]["prompt"]
    # documented facts come from the record, not the model
    labels = {s["label"] for s in out["summary"]["documented"]}
    assert {"Patient", "Allergies", "Investigations"} <= labels
    assert out["summary"]["interpretation"] == MODEL_REPLY["interpretation"]
    # rule-based allergy alert
    assert any(a["kind"] == "allergy" for a in out["safety_alerts"])
    # validation: dropped incomplete step, duplicate test and unknown department; no confidence field
    assert [s["step"] for s in out["next_steps"]] == ["Repeat clinical examination"]
    names = [i["name"] for i in out["investigations"]]
    assert sorted(names) == ["12-lead ECG", "CBC"]
    cbc = next(i for i in out["investigations"] if i["name"] == "CBC")
    assert cbc["already_performed"]["name"] == "Complete blood count" and "confidence" not in cbc
    ecg = next(i for i in out["investigations"] if i["name"] == "12-lead ECG")
    assert ecg["already_performed"] is None and ecg["supporting_findings"] == ["observed today"]
    assert [x["department"] for x in out["referrals"]] == ["Cardiology"]
    assert cardio.user["id"] in [d["id"] for d in out["referrals"][0]["available_doctors"]]
    assert any("Dermatology" in d for d in out["dropped"])
    assert out["concerns"] == ["Possible cardiac cause"]

    # nothing clinical was created
    with get_appdb().session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM clinical_orders").fetchone()[0] == orders_before
        assert conn.execute("SELECT COUNT(*) FROM clinical_referrals").fetchone()[0] == refs_before

    ev = _audit("AI_CLINICAL_ASSIST", doc.user["id"])[-1]
    assert ev["outcome"] == "success" and ev["target"] == f"patient:{pid}"
    assert ev["details"]["observations_provided"] is True and "Chest" not in json.dumps(ev["details"])

    # doctor actions on suggestions are audited; nothing else happens
    r = doc.mutate("POST", f"/api/patients/{pid}/ai-assist/actions",
                   json={"action": "accepted", "section": "investigations", "suggestion_id": cbc["id"], "label": "CBC",
                         "generation_id": out["generation_id"]})
    assert r.status_code == 200
    act = _audit("AI_SUGGESTION_ACTION", doc.user["id"])[-1]["details"]
    assert act["action"] == "accepted" and act["generation_id"] == out["generation_id"]
    assert doc.mutate("POST", f"/api/patients/{pid}/ai-assist/actions",
                      json={"action": "place_order", "section": "investigations"}).status_code == 400


def test_ai_assist_access_is_restricted(client_for, hosp, fake_model):
    doc = make_staff(client_for, "DOCTOR", ONCOLOGY)
    nurse = make_staff(client_for, "NURSE", ONCOLOGY)
    pid = _rich_patient(hosp)
    assign_patient(nurse, pid)
    # a doctor without a care relationship, a nurse (even with one), and other roles are refused
    assert doc.mutate("POST", f"/api/patients/{pid}/ai-assist", json={}).status_code == 403
    assert nurse.mutate("POST", f"/api/patients/{pid}/ai-assist", json={}).status_code == 403
    assert client_for("ADMIN").mutate("POST", f"/api/patients/{pid}/ai-assist", json={}).status_code == 403
    assert doc.mutate("POST", f"/api/patients/{pid}/ai-assist/actions",
                      json={"action": "dismissed", "section": "panel"}).status_code == 403
    assert not fake_model  # the model never saw the record
    assert doc.mutate("POST", "/api/patients/NOPE-404/ai-assist", json={}).status_code == 404
    assign_patient(doc, pid)
    assert doc.mutate("POST", f"/api/patients/{pid}/ai-assist", json={"observations": "x" * 2001}).status_code == 400


def test_ai_assist_degrades_gracefully(client_for, hosp, monkeypatch):
    doc = make_staff(client_for, "DOCTOR", ONCOLOGY)
    pid = _rich_patient(hosp)
    assign_patient(doc, pid)

    def down(*a, **k):
        raise llm.ModelUnavailable("The central AI server did not answer in time.")
    monkeypatch.setattr(llm, "generate", down)
    out = doc.mutate("POST", f"/api/patients/{pid}/ai-assist", json={}).json()
    assert out["ai_status"] == "unavailable" and "did not answer in time" in out["ai_message"]
    assert out["safety_alerts"] and out["summary"]["documented"]  # rule-based parts still shown
    assert not out["investigations"] and not out["referrals"]
    assert _audit("AI_CLINICAL_ASSIST", doc.user["id"])[-1]["outcome"] == "failed"

    for reply in ("I think the patient has a cold.", "[1, 2, 3]", "{not json"):
        monkeypatch.setattr(llm, "generate", lambda *a, _r=reply, **k: _r)
        out = doc.mutate("POST", f"/api/patients/{pid}/ai-assist", json={}).json()
        assert out["ai_status"] == "invalid" and not out["next_steps"]

    monkeypatch.setattr(llm, "generate", lambda *a, **k: json.dumps({"next_steps": "oops", "investigations": [1, 2]}))
    out = doc.mutate("POST", f"/api/patients/{pid}/ai-assist", json={}).json()
    assert out["ai_status"] == "empty" and out["investigations"] == []
