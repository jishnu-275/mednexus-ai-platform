"""Care documentation, vital signs, doctor orders, medication administration and doctor–nurse
coordination.

Enforced here (not just hidden in the UI):
* each role may only create its own document types — nurses never write diagnoses, treatment plans,
  examination notes, radiology reports or discharge decisions;
* only doctors write orders; a prescription cannot be changed (database trigger) — nurses record what
  was administered and can request clarification, never edit the dose;
* nothing is overwritten: a correction is a new entry that points at the original, which is kept, and
  only the original author may correct their own entry (another clinician's signed documentation
  cannot be modified).
"""

from __future__ import annotations

from app.clinic import access
from app.clinic.common import (ClinicError, dumps, next_id, notify, now_iso, rows, session, staff_profile, user_brief,
                               write)
from app.clinic.patients import require_patient

DOCTOR_DOC_TYPES = {"consultation", "examination", "diagnosis", "provisional_diagnosis", "treatment_plan",
                    "radiology_report", "discharge_summary", "doctor_note", "referral_response", "progress_note"}
NURSE_DOC_TYPES = {"nursing_assessment", "progress_note", "handover", "condition_update", "response_to_treatment",
                   "doctor_notification", "patient_education", "transfer_note", "nursing_procedure", "fluid_balance",
                   "fall_risk", "skin_wound", "nutrition"}
RELEASABLE = {"consultation", "diagnosis", "treatment_plan", "radiology_report", "discharge_summary"}
NURSE_PROCEDURES = {"IV administration", "Injection administration", "Wound care", "Dressing change", "Catheter care",
                    "Patient monitoring", "Other"}
MED_STATUSES = {"Given", "Missed", "Refused", "Delayed", "Withheld"}
CONSCIOUSNESS = {"Alert", "Voice", "Pain", "Unresponsive", "Confused"}


def doc_types_for(role: str) -> set[str]:
    return DOCTOR_DOC_TYPES if role == "DOCTOR" else NURSE_DOC_TYPES if role == "NURSE" else set()


# --------------------------------------------------------------------------- assignments
def assign(user: dict, patient_id: str, assignee_id: int, reason: str | None) -> dict:
    require_patient(patient_id)
    with write() as conn:
        access.require_care(user, patient_id, conn)
        target = conn.execute("SELECT id, role, full_name, is_active, suspended FROM users WHERE id = ?",
                              (assignee_id,)).fetchone()
        if not target or target["role"] not in {"DOCTOR", "NURSE"} or not target["is_active"] or target["suspended"]:
            raise ClinicError("Assign an active doctor or nurse.", field="user_id")
        if user["role"] == "NURSE" and target["role"] != "NURSE":
            raise ClinicError("Nurses can hand a patient over to another nurse only.", status=403)
        if conn.execute("SELECT 1 FROM patient_assignments WHERE patient_id = ? AND user_id = ? AND active = 1",
                        (patient_id, assignee_id)).fetchone():
            raise ClinicError("Already assigned.", status=409)
        conn.execute("INSERT INTO patient_assignments (patient_id, user_id, role, reason, assigned_by) VALUES (?,?,?,?,?)",
                     (patient_id, assignee_id, target["role"], (reason or "").strip()[:200] or None, user["id"]))
        notify(conn, [assignee_id], "assignment", f"Patient {patient_id} assigned to you",
               f"Assigned by {user['full_name']}" + (f": {reason}" if reason else ""), patient_id=patient_id,
               link=f"/patient-record?id={patient_id}")
    return {"assigned": True}


def end_assignment(user: dict, patient_id: str, assignee_id: int) -> dict:
    with write() as conn:
        access.require_care(user, patient_id, conn)
        cur = conn.execute("UPDATE patient_assignments SET active = 0, ended_at = ? WHERE patient_id = ? AND user_id = ? "
                           "AND active = 1", (now_iso(), patient_id, assignee_id))
        if not cur.rowcount:
            raise ClinicError("No active assignment.", status=404)
    return {"ended": True}


def assigned_patient_ids(conn, user_id: int) -> list[str]:
    return [r[0] for r in conn.execute("SELECT DISTINCT patient_id FROM patient_assignments WHERE user_id = ? AND active = 1",
                                       (user_id,))]


# --------------------------------------------------------------------------- documents
def add_document(user: dict, patient_id: str, body: dict) -> dict:
    require_patient(patient_id)
    doc_type = (body.get("doc_type") or "").strip()
    if doc_type not in doc_types_for(user["role"]):
        raise ClinicError(f"A {user['role'].lower()} cannot create '{doc_type or '?'}' entries. "
                          + ("Diagnoses, treatment plans, examination notes, radiology reports and discharge decisions "
                             "are written by doctors." if user["role"] == "NURSE" else ""), status=403)
    text = (body.get("body") or "").strip()
    if len(text) < 2:
        raise ClinicError("The entry needs content.", field="body")
    if doc_type == "nursing_procedure" and (body.get("data") or {}).get("procedure") not in NURSE_PROCEDURES:
        raise ClinicError("Choose the nursing procedure performed.", field="procedure")
    status = "draft" if body.get("draft") and user["role"] == "DOCTOR" else "signed"
    release = bool(body.get("release_to_patient")) and user["role"] == "DOCTOR" and doc_type in RELEASABLE \
        and status == "signed"
    with write() as conn:
        access.require_care(user, patient_id, conn)
        cur = conn.execute(
            "INSERT INTO clinical_documents (patient_id, case_id, referral_id, doc_type, author_id, author_role, title,"
            " body, data, status, signed_at, released_to_patient, released_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (patient_id, body.get("case_id"), body.get("referral_id"), doc_type, user["id"], user["role"],
             (body.get("title") or "").strip()[:200] or None, text[:20000], dumps(body.get("data")) if body.get("data")
             else None, status, now_iso() if status == "signed" else None, int(release), now_iso() if release else None))
        doc_id = cur.lastrowid
        if doc_type == "doctor_notification" and body.get("notify_user_id"):
            notify(conn, [body["notify_user_id"]], "nurse_update", f"Nursing update for {patient_id}", text[:300],
                   patient_id=patient_id, link=f"/patient-record?id={patient_id}")
    return {"id": doc_id, "status": status, "released_to_patient": release}


def sign_document(user: dict, doc_id: int) -> dict:
    with write() as conn:
        d = conn.execute("SELECT * FROM clinical_documents WHERE id = ?", (doc_id,)).fetchone()
        if not d or d["author_id"] != user["id"]:
            raise ClinicError("Only the author can sign this entry.", status=403)
        if d["status"] == "signed":
            raise ClinicError("Already signed.", status=409)
        conn.execute("UPDATE clinical_documents SET status = 'signed', signed_at = ? WHERE id = ?", (now_iso(), doc_id))
    return {"signed": True}


def release_document(user: dict, doc_id: int) -> dict:
    with write() as conn:
        d = conn.execute("SELECT * FROM clinical_documents WHERE id = ?", (doc_id,)).fetchone()
        if not d:
            raise ClinicError("Entry not found.", status=404)
        if user["role"] != "DOCTOR" or d["author_id"] != user["id"] or d["doc_type"] not in RELEASABLE \
                or d["status"] != "signed":
            raise ClinicError("Only the signing doctor can release a signed consultation, diagnosis, treatment plan, "
                              "report or discharge summary to the patient.", status=403)
        conn.execute("UPDATE clinical_documents SET released_to_patient = 1, released_at = ? WHERE id = ?",
                     (now_iso(), doc_id))
    return {"released": True}


def _correct(conn, user: dict, table: str, entry_id: int, reason: str, insert):
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise ClinicError("Give a reason for the correction (at least 5 characters, e.g. \"typing error\").",
                          field="reason")
    orig = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (entry_id,)).fetchone()
    if not orig:
        raise ClinicError("Entry not found.", status=404)
    author_col = {"clinical_documents": "author_id", "vital_signs": "recorded_by",
                  "medication_administrations": "nurse_id"}[table]
    if orig[author_col] != user["id"]:
        raise ClinicError("You can only correct your own entries. Another clinician's documentation cannot be "
                          "modified — add your own note instead.", status=403)
    if orig["superseded_by"]:
        raise ClinicError("This entry was already corrected; correct the latest version.", status=409)
    new_id = insert(orig, reason)
    conn.execute(f"UPDATE {table} SET superseded_by = ? WHERE id = ?", (new_id, entry_id))
    return orig, new_id


def correct_document(user: dict, doc_id: int, new_body: str, reason: str) -> dict:
    with write() as conn:
        def ins(orig, why):
            if (new_body or "").strip() == orig["body"]:
                raise ClinicError("The correction does not change anything.", field="body")
            return conn.execute(
                "INSERT INTO clinical_documents (patient_id, case_id, referral_id, doc_type, author_id, author_role, title,"
                " body, data, status, signed_at, corrects_id, correction_reason) VALUES (?,?,?,?,?,?,?,?,?,'signed',?,?,?)",
                (orig["patient_id"], orig["case_id"], orig["referral_id"], orig["doc_type"], user["id"], user["role"],
                 orig["title"], new_body.strip()[:20000], orig["data"], now_iso(), orig["id"], why[:500])).lastrowid
        orig, new_id = _correct(conn, user, "clinical_documents", doc_id, reason, ins)
    return {"id": new_id, "corrects": doc_id}


# --------------------------------------------------------------------------- vital signs
VITAL_RANGES = {"systolic": (40, 300), "diastolic": (20, 200), "heart_rate": (20, 250), "resp_rate": (4, 70),
                "spo2": (40, 100), "temperature": (30.0, 44.0), "pain_score": (0, 10)}


def _vitals(body: dict) -> dict:
    out = {}
    for k, (lo, hi) in VITAL_RANGES.items():
        v = body.get(k)
        if v in (None, ""):
            out[k] = None
            continue
        try:
            v = float(v) if k == "temperature" else int(v)
        except (TypeError, ValueError) as e:
            raise ClinicError(f"{k.replace('_', ' ')} must be a number.", field=k) from e
        if not lo <= v <= hi:
            raise ClinicError(f"{k.replace('_', ' ')} {v} is outside the plausible range {lo}–{hi}.", field=k)
        out[k] = v
    c = body.get("consciousness")
    if c and c not in CONSCIOUSNESS:
        raise ClinicError("Consciousness must be one of: " + ", ".join(sorted(CONSCIOUSNESS)), field="consciousness")
    out["consciousness"] = c or None
    if all(out[k] is None for k in out):
        raise ClinicError("Record at least one observation.")
    return out


def red_flags(v: dict) -> list[str]:
    """Decision support only: highlights abnormal observations; it never decides urgency."""
    f = []
    if v.get("spo2") is not None and v["spo2"] < 90: f.append(f"SpO2 {v['spo2']}%")
    if v.get("systolic") is not None and (v["systolic"] < 90 or v["systolic"] >= 200): f.append(f"systolic BP {v['systolic']}")
    if v.get("heart_rate") is not None and (v["heart_rate"] < 40 or v["heart_rate"] > 130): f.append(f"heart rate {v['heart_rate']}")
    if v.get("resp_rate") is not None and (v["resp_rate"] < 8 or v["resp_rate"] > 30): f.append(f"respiratory rate {v['resp_rate']}")
    if v.get("temperature") is not None and (v["temperature"] < 35 or v["temperature"] >= 40): f.append(f"temperature {v['temperature']}")
    if v.get("consciousness") in {"Pain", "Unresponsive"}: f.append(f"responds to {v['consciousness'].lower()}" if v["consciousness"] == "Pain" else "unresponsive")
    return f


def record_vitals(user: dict, patient_id: str, body: dict) -> dict:
    require_patient(patient_id)
    if user["role"] not in {"NURSE", "DOCTOR"}:
        raise ClinicError("Only clinicians record vital signs.", status=403)
    v = _vitals(body)
    with write() as conn:
        access.require_care(user, patient_id, conn)
        cur = conn.execute(
            "INSERT INTO vital_signs (patient_id, case_id, recorded_by, systolic, diastolic, heart_rate, resp_rate, spo2,"
            " temperature, pain_score, consciousness, other) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (patient_id, body.get("case_id"), user["id"], v["systolic"], v["diastolic"], v["heart_rate"], v["resp_rate"],
             v["spo2"], v["temperature"], v["pain_score"], v["consciousness"],
             dumps(body["other"]) if body.get("other") else None))
        flags = red_flags(v)
        if flags:
            _escalate(conn, user, patient_id, "Abnormal observations: " + ", ".join(flags), body.get("case_id"),
                      automatic=True)
    return {"id": cur.lastrowid, "red_flags": flags}


def correct_vitals(user: dict, vital_id: int, body: dict, reason: str) -> dict:
    v = _vitals(body)
    with write() as conn:
        def ins(orig, why):
            return conn.execute(
                "INSERT INTO vital_signs (patient_id, case_id, recorded_by, systolic, diastolic, heart_rate, resp_rate, spo2,"
                " temperature, pain_score, consciousness, other, recorded_at, corrects_id, correction_reason)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (orig["patient_id"], orig["case_id"], user["id"], v["systolic"], v["diastolic"], v["heart_rate"],
                 v["resp_rate"], v["spo2"], v["temperature"], v["pain_score"], v["consciousness"], orig["other"],
                 orig["recorded_at"], orig["id"], why[:500])).lastrowid
        _, new_id = _correct(conn, user, "vital_signs", vital_id, reason, ins)
    return {"id": new_id, "corrects": vital_id}


# --------------------------------------------------------------------------- orders
ORDER_TYPES = {"medication", "investigation", "procedure", "nursing", "observation"}


def create_order(user: dict, patient_id: str, body: dict) -> dict:
    if user["role"] != "DOCTOR":
        raise ClinicError("Only doctors can write clinical orders and prescriptions.", status=403)
    require_patient(patient_id)
    otype = body.get("order_type")
    if otype not in ORDER_TYPES:
        raise ClinicError("Choose an order type.", field="order_type")
    desc = (body.get("description") or "").strip()
    if len(desc) < 2:
        raise ClinicError("Describe the order.", field="description")
    if otype == "medication" and not ((body.get("medication") or "").strip() and (body.get("dose") or "").strip()
                                      and (body.get("route") or "").strip()):
        raise ClinicError("A medication order needs the medication, dose and route.", field="medication")
    priority = body.get("priority") or "routine"
    if priority not in {"routine", "urgent", "stat"}:
        raise ClinicError("Priority must be routine, urgent or stat.", field="priority")
    with write() as conn:
        access.require_care(user, patient_id, conn)
        oid = next_id(conn, "order", "ORD-", 6)
        conn.execute(
            "INSERT INTO clinical_orders (order_id, patient_id, case_id, doctor_id, order_type, description, medication,"
            " dose, route, frequency, priority, instructions) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (oid, patient_id, body.get("case_id"), user["id"], otype, desc[:500],
             (body.get("medication") or "").strip()[:200] or None, (body.get("dose") or "").strip()[:100] or None,
             (body.get("route") or "").strip()[:50] or None, (body.get("frequency") or "").strip()[:100] or None,
             priority, (body.get("instructions") or "").strip()[:1000] or None))
        nurses = _care_nurses(conn, patient_id, body.get("case_id"))
        notify(conn, nurses, "order", f"New {priority} {otype} order for {patient_id}", desc[:300],
               patient_id=patient_id, ref=oid, priority="high" if priority != "routine" else "normal",
               link=f"/patient-record?id={patient_id}")
    return {"order_id": oid, "notified_nurses": len(nurses)}


def _care_nurses(conn, patient_id: str, case_id: str | None) -> list[int]:
    ids = [r[0] for r in conn.execute("SELECT user_id FROM patient_assignments WHERE patient_id = ? AND active = 1 "
                                      "AND role = 'NURSE'", (patient_id,))]
    case = conn.execute("SELECT assigned_nurse_id, receiving_department_id FROM emergency_cases WHERE patient_id = ? "
                        "AND status <> 'Closed' ORDER BY arrival_at DESC LIMIT 1", (patient_id,)).fetchone()
    if case and case["assigned_nurse_id"]:
        ids.append(case["assigned_nurse_id"])
    elif case:
        from app.clinic.common import role_recipients
        ids += role_recipients(conn, "NURSE", case["receiving_department_id"])
    return sorted(set(ids))


def _order(conn, order_id: str) -> dict:
    o = conn.execute("SELECT * FROM clinical_orders WHERE order_id = ?", (order_id,)).fetchone()
    if not o:
        raise ClinicError("Order not found.", status=404)
    return dict(o)


def nurse_order_action(user: dict, order_id: str, action: str, note: str | None) -> dict:
    """acknowledge | complete | clarify | delay — nurses act on orders, never change them."""
    if user["role"] != "NURSE":
        raise ClinicError("Only nurses perform this action.", status=403)
    with write() as conn:
        o = _order(conn, order_id)
        access.require_care(user, o["patient_id"], conn)
        if o["status"] in {"Completed", "Cancelled"}:
            raise ClinicError(f"This order is {o['status'].lower()}.", status=409)
        note = (note or "").strip()
        if action == "acknowledge":
            conn.execute("UPDATE clinical_orders SET status = 'Acknowledged', acknowledged_by = ?, acknowledged_at = ? "
                         "WHERE order_id = ?", (user["id"], now_iso(), order_id))
        elif action == "complete":
            conn.execute("UPDATE clinical_orders SET status = 'Completed', completed_by = ?, completed_at = ?, "
                         "completion_note = ? WHERE order_id = ?", (user["id"], now_iso(), note[:500] or None, order_id))
            notify(conn, [o["doctor_id"]], "order_done", f"Order {order_id} completed", note[:300] or o["description"],
                   patient_id=o["patient_id"], ref=order_id)
        elif action in {"clarify", "delay"}:
            if len(note) < 5:
                raise ClinicError("Explain what needs clarification or why the action is delayed/withheld.", field="note")
            if action == "clarify":
                conn.execute("UPDATE clinical_orders SET status = 'Clarification requested' WHERE order_id = ?",
                             (order_id,))
            _message(conn, user, o["doctor_id"], o["patient_id"], "clarification",
                     f"{'Clarification requested' if action == 'clarify' else 'Order delayed/withheld'}: {order_id}",
                     note, order_id=order_id)
        else:
            raise ClinicError("Unknown action.")
    return {"order_id": order_id, "action": action}


def doctor_order_action(user: dict, order_id: str, action: str, note: str | None) -> dict:
    """cancel | review | resolve (answer a clarification and re-activate)."""
    with write() as conn:
        o = _order(conn, order_id)
        if user["role"] != "DOCTOR" or o["doctor_id"] != user["id"]:
            raise ClinicError("Only the ordering doctor can change an order's status.", status=403)
        if action == "cancel":
            if not (note or "").strip():
                raise ClinicError("Give a reason for cancelling.", field="note")
            conn.execute("UPDATE clinical_orders SET status = 'Cancelled', cancelled_reason = ? WHERE order_id = ?",
                         (note.strip()[:300], order_id))
        elif action == "review":
            conn.execute("UPDATE clinical_orders SET reviewed_at = ? WHERE order_id = ?", (now_iso(), order_id))
        elif action == "resolve":
            if o["status"] != "Clarification requested":
                raise ClinicError("No clarification is pending.", status=409)
            conn.execute("UPDATE clinical_orders SET status = 'Active' WHERE order_id = ?", (order_id,))
            for n in _care_nurses(conn, o["patient_id"], o["case_id"]):
                _message(conn, user, n, o["patient_id"], "response", f"Clarification for {order_id}",
                         (note or "Order confirmed as written.").strip(), order_id=order_id)
        else:
            raise ClinicError("Unknown action.")
    return {"order_id": order_id, "action": action}


def administer(user: dict, order_id: str, body: dict) -> dict:
    if user["role"] != "NURSE":
        raise ClinicError("Only nurses record medication administration.", status=403)
    status = body.get("status")
    if status not in MED_STATUSES:
        raise ClinicError("Status must be Given, Missed, Refused, Delayed or Withheld.", field="status")
    reason = (body.get("reason") or "").strip()
    with write() as conn:
        o = _order(conn, order_id)
        access.require_care(user, o["patient_id"], conn)
        if o["order_type"] != "medication":
            raise ClinicError("This is not a medication order.", status=409)
        if o["status"] in {"Cancelled", "Clarification requested"}:
            raise ClinicError("This order is on hold or cancelled — do not administer; wait for the prescriber.", status=409)
        dose = (body.get("administered_dose") or "").strip() or (o["dose"] if status == "Given" else None)
        variance = bool(status == "Given" and dose and dose != o["dose"])
        if status != "Given" and len(reason) < 3:
            raise ClinicError("Record the reason the medication was not given.", field="reason")
        if variance and len(reason) < 3:
            raise ClinicError("The administered dose differs from the prescribed dose: record the reason (the "
                              "prescription itself cannot be changed by nursing).", field="reason")
        prof = staff_profile(conn, user["id"]) or {}
        cur = conn.execute(
            "INSERT INTO medication_administrations (order_id, patient_id, nurse_id, nurse_professional_id, medication,"
            " prescribed_dose, administered_dose, route, administered_at, status, reason, patient_response,"
            " dose_variance) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (order_id, o["patient_id"], user["id"], prof.get("professional_id"), o["medication"], o["dose"],
             dose, o["route"], body.get("administered_at") or now_iso(), status, reason[:500] or None,
             (body.get("patient_response") or "").strip()[:500] or None, int(variance)))
        if status != "Given" or variance:
            notify(conn, [o["doctor_id"]], "medication", f"{o['medication']} {status.lower()} for {o['patient_id']}",
                   ("Dose variance. " if variance else "") + (reason or ""), patient_id=o["patient_id"], ref=order_id,
                   priority="high")
    return {"id": cur.lastrowid, "dose_variance": variance}


def correct_administration(user: dict, admin_id: int, body: dict, reason: str) -> dict:
    status = body.get("status")
    if status not in MED_STATUSES:
        raise ClinicError("Choose a status.", field="status")
    with write() as conn:
        def ins(orig, why):
            return conn.execute(
                "INSERT INTO medication_administrations (order_id, patient_id, nurse_id, nurse_professional_id,"
                " medication, prescribed_dose, administered_dose, route, administered_at, status, reason,"
                " patient_response, corrects_id, correction_reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (orig["order_id"], orig["patient_id"], user["id"], orig["nurse_professional_id"], orig["medication"],
                 orig["prescribed_dose"], body.get("administered_dose") or orig["administered_dose"], orig["route"],
                 orig["administered_at"], status, body.get("reason") or orig["reason"],
                 body.get("patient_response") or orig["patient_response"], orig["id"], why[:500])).lastrowid
        _, new_id = _correct(conn, user, "medication_administrations", admin_id, reason, ins)
    return {"id": new_id, "corrects": admin_id}


# --------------------------------------------------------------------------- messages & escalation
def _message(conn, sender: dict, to_user_id: int, patient_id: str, kind: str, subject: str, body: str, **refs) -> int:
    cur = conn.execute(
        "INSERT INTO clinical_messages (patient_id, from_user_id, to_user_id, kind, order_id, referral_id, case_id,"
        " subject, body) VALUES (?,?,?,?,?,?,?,?,?)",
        (patient_id, sender["id"], to_user_id, kind, refs.get("order_id"), refs.get("referral_id"), refs.get("case_id"),
         subject[:200], body[:4000]))
    notify(conn, [to_user_id], f"message_{kind}", subject, f"From {sender['full_name']}: {body[:300]}",
           patient_id=patient_id, ref=f"msg:{cur.lastrowid}",
           priority="high" if kind in {"escalation", "clarification"} else "normal", link="/notifications")
    return cur.lastrowid


def send_message(user: dict, patient_id: str, to_user_id: int, kind: str, subject: str, body: str, **refs) -> dict:
    """Patient-linked clinical communication between clinicians (no general chat)."""
    if kind not in {"clarification", "escalation", "handover", "referral", "info_request", "response", "update"}:
        raise ClinicError("Unknown message type.", field="kind")
    if len((body or "").strip()) < 2:
        raise ClinicError("Write a message.", field="body")
    with write() as conn:
        access.require(user, patient_id, "demographics", conn)
        if not access.allowed_categories(user, patient_id, conn)[0] - access.NON_CLINICAL:
            raise ClinicError("You need access to this patient's record to message about them.", status=403)
        to = conn.execute("SELECT id, role, full_name FROM users WHERE id = ? AND is_active = 1", (to_user_id,)).fetchone()
        if not to or to["role"] not in {"DOCTOR", "NURSE"}:
            raise ClinicError("Messages go to a doctor or nurse.", field="to_user_id")
        recipient = {"id": to["id"], "role": to["role"]}
        party = bool(refs.get("referral_id") and conn.execute(
            "SELECT 1 FROM clinical_referrals WHERE referral_id = ? AND ? IN (from_user_id, IFNULL(to_user_id, 0), "
            "IFNULL(accepted_by, 0))", (refs["referral_id"], to_user_id)).fetchone())
        if not party and not access.care_basis(conn, recipient, patient_id) \
                and not access.active_grants(conn, recipient, patient_id):
            raise ClinicError("The recipient is not part of this patient's care team.", status=403)
        mid = _message(conn, user, to_user_id, patient_id, kind, (subject or kind.capitalize()).strip(), body.strip(), **refs)
    return {"id": mid}


def _escalate(conn, user: dict, patient_id: str, text: str, case_id: str | None, automatic: bool = False) -> int:
    case = conn.execute("SELECT case_id, assigned_doctor_id, receiving_department_id FROM emergency_cases WHERE "
                        "patient_id = ? AND status <> 'Closed' ORDER BY arrival_at DESC LIMIT 1", (patient_id,)).fetchone()
    doctors = [r[0] for r in conn.execute("SELECT user_id FROM patient_assignments WHERE patient_id = ? AND active = 1 "
                                          "AND role = 'DOCTOR'", (patient_id,))]
    if case and case["assigned_doctor_id"]:
        doctors.append(case["assigned_doctor_id"])
    if not doctors:
        from app.clinic.common import role_recipients
        doctors = role_recipients(conn, "DOCTOR", case["receiving_department_id"] if case else None)
    for d in sorted(set(doctors)):
        if d != user["id"]:
            _message(conn, user, d, patient_id, "escalation",
                     ("Deterioration alert" if automatic else "Escalation") + f": {patient_id}", text,
                     case_id=case_id or (case["case_id"] if case else None))
    return len(set(doctors))


def escalate(user: dict, patient_id: str, text: str, case_id: str | None) -> dict:
    if len((text or "").strip()) < 5:
        raise ClinicError("Describe the deterioration.", field="body")
    with write() as conn:
        access.require_care(user, patient_id, conn)
        n = _escalate(conn, user, patient_id, text.strip(), case_id)
    return {"notified_doctors": n}


def messages_for(user: dict, limit: int = 100) -> list[dict]:
    with session() as conn:
        return rows(conn, "SELECT m.*, f.full_name AS from_name, t.full_name AS to_name FROM clinical_messages m "
                          "JOIN users f ON f.id = m.from_user_id JOIN users t ON t.id = m.to_user_id "
                          "WHERE m.to_user_id = ? OR m.from_user_id = ? ORDER BY m.id DESC LIMIT ?",
                    (user["id"], user["id"], limit))


def care_team(patient_id: str) -> list[dict]:
    with session() as conn:
        ids = {r[0] for r in conn.execute("SELECT user_id FROM patient_assignments WHERE patient_id = ? AND active = 1",
                                          (patient_id,))}
        for r in conn.execute("SELECT assigned_doctor_id, assigned_nurse_id FROM emergency_cases WHERE patient_id = ? "
                              "AND status <> 'Closed'", (patient_id,)):
            ids.update(x for x in r if x)
        return [b for b in (user_brief(conn, i) for i in sorted(ids)) if b]
