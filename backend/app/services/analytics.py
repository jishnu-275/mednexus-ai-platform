"""Metric and chart definitions computed from the supplied database.

Every definition is plain SQL written against the verified schema and executed through the
same validator + secure executor as user queries, under the *caller's* role, so a role only
ever sees metrics built from tables it may read. Joins used here are 1:1 or many:1 (child →
parent lookups), so they cannot double-count the counted rows.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.db.hospital import HospitalDB
from app.security.permissions import DataPolicy
from app.sql.executor import QueryExecutionError, run_sql
from app.sql.validator import SQLValidationError


@dataclass(frozen=True)
class Metric:
    id: str
    title: str
    sql: str
    unit: str = ""
    description: str = ""


@dataclass(frozen=True)
class Analysis:
    id: str
    title: str
    category: str
    sql: str
    chart: str  # bar | line | hbar | table | pie
    x: str
    y: tuple[str, ...]
    description: str
    y_label: str = "Count"
    notes: tuple[str, ...] = field(default_factory=tuple)


METRICS: dict[str, Metric] = {m.id: m for m in [
    Metric("total_patients", "Patients", "SELECT COUNT(*) FROM patients", description="Registered patients"),
    Metric("encounters_total", "Encounters", "SELECT COUNT(*) FROM encounters", description="All encounter types"),
    Metric("admissions_total", "Admissions", "SELECT COUNT(*) FROM admissions", description="Inpatient admissions"),
    Metric("current_inpatients", "Current inpatients",
           "SELECT COUNT(*) FROM admissions WHERE admission_datetime <= datetime('now') "
           "AND discharge_datetime > datetime('now')",
           description="Admitted and not yet discharged"),
    Metric("avg_los", "Avg length of stay", "SELECT ROUND(AVG(length_of_stay_days), 1) FROM admissions", "days",
           description="Average days per admission"),
    Metric("bed_occupancy_pct", "Bed occupancy",
           "SELECT ROUND(100.0 * SUM(CASE WHEN status = 'Occupied' THEN 1 ELSE 0 END) / COUNT(*), 1) FROM beds", "%",
           "Beds with status 'Occupied' (current snapshot)"),
    Metric("beds_available", "Beds available", "SELECT COUNT(*) FROM beds WHERE status = 'Available'",
           description="Beds free right now"),
    Metric("icu_ventilated_pct", "ICU obs. on ventilator",
           "SELECT ROUND(100.0 * SUM(CASE WHEN ventilator_status = 'Yes' THEN 1 ELSE 0 END) / COUNT(*), 1) "
           "FROM icu_observations", "%", "Share of ICU observations recorded on a ventilator"),
    Metric("critical_labs", "Critical lab results", "SELECT COUNT(*) FROM lab_results WHERE flag = 'Critical'",
           description="Results flagged Critical"),
    Metric("active_severe_allergies", "Active severe allergies",
           "SELECT COUNT(*) FROM allergies WHERE severity = 'Severe' AND status = 'Active'",
           description="Active allergies of severe severity"),
    Metric("med_admin_given_pct", "Doses given",
           "SELECT ROUND(100.0 * SUM(CASE WHEN status = 'Given' THEN 1 ELSE 0 END) / COUNT(*), 1) "
           "FROM medication_administration", "%", "medication_administration.status = 'Given'"),
    Metric("hai_count", "Hospital-acquired infections",
           "SELECT COUNT(*) FROM infection_control_events WHERE classification = 'Hospital acquired'",
           description="Hospital-acquired infections"),
    Metric("appointments_total", "Appointments", "SELECT COUNT(*) FROM appointments"),
    Metric("no_show_pct", "No-show rate",
           "SELECT ROUND(100.0 * SUM(CASE WHEN status = 'No-show' THEN 1 ELSE 0 END) / COUNT(*), 1) "
           "FROM appointments", "%", "appointments.status = 'No-show'"),
    Metric("avg_wait", "Avg appointment wait", "SELECT ROUND(AVG(wait_minutes), 1) FROM appointments", "min"),
    Metric("equipment_out_of_service", "Equipment not operational",
           "SELECT COUNT(*) FROM medical_equipment WHERE status <> 'Operational'",
           description="Out of service or under maintenance"),
    Metric("maintenance_due_90d", "Maintenance due ≤ 90 days",
           "SELECT COUNT(*) FROM medical_equipment WHERE date(maintenance_due_date) BETWEEN date('now') "
           "AND date('now', '+90 days')", description="Relative to today's date"),
    Metric("low_stock_items", "Low-stock batches",
           "SELECT COUNT(*) FROM pharmacy_inventory WHERE quantity_on_hand < reorder_level",
           description="Stock below the reorder level"),
    Metric("invoices_outstanding", "Outstanding invoices",
           "SELECT ROUND(SUM(net_amount_inr), 0) FROM invoices WHERE payment_status IN ('Pending', 'Partially paid')",
           "INR", "Net amount of Pending and Partially paid invoices (full net amount; partial payments not netted)"),
    Metric("claims_rejection_pct", "Claim rejection rate",
           "SELECT ROUND(100.0 * SUM(CASE WHEN status = 'Rejected' THEN 1 ELSE 0 END) / COUNT(*), 1) "
           "FROM insurance_claims", "%"),
    Metric("avg_feedback", "Avg overall rating", "SELECT ROUND(AVG(overall_rating), 2) FROM patient_feedback",
           "/ 5"),
    Metric("open_purchase_orders", "Open purchase orders",
           "SELECT COUNT(*) FROM purchase_orders WHERE status IN ('Raised', 'Approved', 'Partially received')"),
    Metric("ed_time_to_clinician", "ED time to clinician",
           "SELECT ROUND(AVG(time_to_clinician_minutes), 1) FROM emergency_visits", "min", "Mean minutes"),
    Metric("staff_active", "Active staff", "SELECT COUNT(*) FROM staff WHERE employment_status = 'Active'"),
]}

TRIAGE_ORDER = "CASE triage_category WHEN 'Red' THEN 1 WHEN 'Orange' THEN 2 WHEN 'Yellow' THEN 3 " \
               "WHEN 'Green' THEN 4 WHEN 'Blue' THEN 5 ELSE 6 END"

ANALYSES: dict[str, Analysis] = {a.id: a for a in [
    # --- Clinical ---------------------------------------------------------------
    Analysis("encounters_monthly", "Encounters per month", "Clinical",
             "SELECT substr(arrival_datetime, 1, 7) AS month, COUNT(*) AS encounters FROM encounters "
             "GROUP BY month ORDER BY month", "line", "month", ("encounters",), "Monthly encounter volume."),
    Analysis("encounters_by_department", "Encounters by department", "Clinical",
             "SELECT d.department_name AS department, COUNT(*) AS encounters FROM encounters e "
             "JOIN departments d ON d.department_id = e.department_id GROUP BY d.department_name "
             "ORDER BY encounters DESC", "hbar", "department", ("encounters",), "Encounter volume per department."),
    Analysis("encounters_by_type", "Encounters by type", "Clinical",
             "SELECT encounter_type, COUNT(*) AS encounters FROM encounters GROUP BY encounter_type "
             "ORDER BY encounters DESC", "bar", "encounter_type", ("encounters",), "OPD, IPD, emergency and more."),
    Analysis("top_diagnoses", "Most frequent diagnoses", "Clinical",
             "SELECT c.diagnosis_name AS diagnosis, COUNT(*) AS diagnosis_records FROM diagnoses d "
             "JOIN diagnosis_catalog c ON c.diagnosis_code = d.diagnosis_code GROUP BY c.diagnosis_name "
             "ORDER BY diagnosis_records DESC LIMIT 10", "hbar", "diagnosis", ("diagnosis_records",),
             "Diagnosis records (all roles: primary, secondary, comorbidity, rule-out)."),
    Analysis("ed_triage", "Emergency visits by triage category", "Clinical",
             f"SELECT triage_category, COUNT(*) AS visits, ROUND(AVG(time_to_clinician_minutes), 1) "
             f"AS avg_minutes_to_clinician FROM emergency_visits GROUP BY triage_category ORDER BY {TRIAGE_ORDER}",
             "bar", "triage_category", ("visits",), "Emergency arrivals by triage colour."),
    Analysis("lab_flags", "Lab results by flag", "Clinical",
             "SELECT flag, COUNT(*) AS results FROM lab_results GROUP BY flag ORDER BY results DESC", "bar", "flag",
             ("results",), "Distribution of lab result flags."),
    Analysis("surgeries_by_outcome", "Surgeries by outcome", "Clinical",
             "SELECT outcome, COUNT(*) AS surgeries FROM surgeries GROUP BY outcome ORDER BY surgeries DESC", "bar",
             "outcome", ("surgeries",), "Recorded surgical outcomes."),
    # --- Inpatient care -------------------------------------------------------------
    Analysis("admissions_by_type", "Admissions and length of stay by type", "Inpatient care",
             "SELECT admission_type, COUNT(*) AS admissions, ROUND(AVG(length_of_stay_days), 1) AS avg_los_days "
             "FROM admissions GROUP BY admission_type ORDER BY admissions DESC", "bar", "admission_type",
             ("admissions",), "Admission count with mean length of stay."),
    Analysis("beds_by_ward_type", "Bed occupancy by ward type", "Inpatient care",
             "SELECT w.ward_type, COUNT(*) AS beds, SUM(CASE WHEN b.status = 'Occupied' THEN 1 ELSE 0 END) AS occupied, "
             "ROUND(100.0 * SUM(CASE WHEN b.status = 'Occupied' THEN 1 ELSE 0 END) / COUNT(*), 1) AS occupancy_pct "
             "FROM beds b JOIN wards w ON w.ward_id = b.ward_id GROUP BY w.ward_type ORDER BY occupancy_pct DESC",
             "bar", "ward_type", ("occupancy_pct",), "Current bed status snapshot, grouped by ward type.",
             y_label="Occupancy %"),
    Analysis("beds_by_status", "Beds by status", "Inpatient care",
             "SELECT status, COUNT(*) AS beds FROM beds GROUP BY status ORDER BY beds DESC", "bar", "status",
             ("beds",), "Current bed status snapshot."),
    Analysis("med_admin_status", "Medication administration status", "Inpatient care",
             "SELECT status, COUNT(*) AS administrations FROM medication_administration GROUP BY status "
             "ORDER BY administrations DESC", "bar", "status", ("administrations",), "Given, held, omitted, refused."),
    Analysis("infections_by_type", "Hospital-acquired infections by type", "Inpatient care",
             "SELECT infection_type, COUNT(*) AS events FROM infection_control_events "
             "WHERE classification = 'Hospital acquired' GROUP BY infection_type ORDER BY events DESC", "hbar",
             "infection_type", ("events",), "Infection-control events classified as hospital acquired."),
    Analysis("allergies_by_severity", "Active allergies by severity", "Inpatient care",
             "SELECT severity, COUNT(*) AS allergies FROM allergies WHERE status = 'Active' GROUP BY severity "
             "ORDER BY CASE severity WHEN 'Severe' THEN 1 WHEN 'Moderate' THEN 2 WHEN 'Mild' THEN 3 ELSE 4 END",
             "bar", "severity", ("allergies",), "Allergy records with status 'Active'."),
    Analysis("allergies_by_substance", "Severe allergies by substance", "Inpatient care",
             "SELECT substance, COUNT(*) AS severe_allergies FROM allergies WHERE severity = 'Severe' "
             "AND substance <> 'No known allergy' GROUP BY substance ORDER BY severe_allergies DESC", "hbar",
             "substance", ("severe_allergies",), "Allergy records with severity 'Severe'."),
    Analysis("vitals_abnormal", "Abnormal vital-sign observations by type", "Inpatient care",
             "SELECT observation_type, SUM(CASE WHEN flag = 'High' THEN 1 ELSE 0 END) AS high, "
             "SUM(CASE WHEN flag = 'Low' THEN 1 ELSE 0 END) AS low FROM observations GROUP BY observation_type "
             "ORDER BY high + low DESC", "hbar", "observation_type", ("high", "low"),
             "Observations flagged High or Low."),
    Analysis("notes_by_type", "Clinical notes by type", "Inpatient care",
             "SELECT note_type, COUNT(*) AS notes FROM clinical_notes GROUP BY note_type ORDER BY notes DESC", "bar",
             "note_type", ("notes",), "Notes visible to your role."),
    Analysis("lab_priority", "Lab orders by priority and status", "Clinical",
             "SELECT priority, SUM(CASE WHEN status = 'Completed' THEN 1 ELSE 0 END) AS completed, "
             "SUM(CASE WHEN status = 'Pending' THEN 1 ELSE 0 END) AS pending FROM lab_orders GROUP BY priority "
             "ORDER BY CASE priority WHEN 'STAT' THEN 1 WHEN 'Urgent' THEN 2 ELSE 3 END", "bar", "priority",
             ("completed", "pending"), "Laboratory order workload."),
    Analysis("imaging_by_modality", "Imaging studies by modality", "Clinical",
             "SELECT modality, COUNT(*) AS studies FROM radiology_studies GROUP BY modality ORDER BY studies DESC",
             "bar", "modality", ("studies",), "Radiology studies performed or scheduled."),
    Analysis("prescriptions_by_class", "Prescribed items by therapeutic class", "Clinical",
             "SELECT m.therapeutic_class, COUNT(*) AS items FROM prescription_items i JOIN medicine_catalog m "
             "ON m.medicine_id = i.medicine_id GROUP BY m.therapeutic_class ORDER BY items DESC", "hbar",
             "therapeutic_class", ("items",), "Prescription line items."),
    # --- Operations -------------------------------------------------------------------
    Analysis("purchase_orders_by_status", "Purchase orders by status", "Operations",
             "SELECT status, COUNT(*) AS orders, ROUND(SUM(total_amount_inr), 0) AS total_inr FROM purchase_orders "
             "GROUP BY status ORDER BY CASE status WHEN 'Raised' THEN 1 WHEN 'Approved' THEN 2 "
             "WHEN 'Partially received' THEN 3 WHEN 'Received' THEN 4 ELSE 5 END", "bar", "status", ("orders",),
             "Procurement pipeline."),
    Analysis("staff_by_role", "Active staff by role", "Operations",
             "SELECT role, COUNT(*) AS staff FROM staff WHERE employment_status = 'Active' GROUP BY role "
             "ORDER BY staff DESC", "hbar", "role", ("staff",), "Hospital workforce (staff table)."),
    Analysis("appointments_monthly", "Appointments per month", "Operations",
             "SELECT substr(appointment_datetime, 1, 7) AS month, COUNT(*) AS appointments, "
             "SUM(CASE WHEN status = 'No-show' THEN 1 ELSE 0 END) AS no_shows FROM appointments "
             "GROUP BY month ORDER BY month", "line", "month", ("appointments", "no_shows"), "Volume and no-shows."),
    Analysis("no_show_by_channel", "No-show rate by booking channel", "Operations",
             "SELECT booking_channel, COUNT(*) AS appointments, ROUND(100.0 * SUM(CASE WHEN status = 'No-show' "
             "THEN 1 ELSE 0 END) / COUNT(*), 1) AS no_show_pct FROM appointments GROUP BY booking_channel "
             "ORDER BY no_show_pct DESC", "bar", "booking_channel", ("no_show_pct",), "Share of no-shows.",
             y_label="No-show %"),
    Analysis("equipment_by_status", "Equipment by status and criticality", "Operations",
             "SELECT status, SUM(CASE WHEN criticality IN ('Critical', 'High') THEN 1 ELSE 0 END) AS high_or_critical, "
             "SUM(CASE WHEN criticality NOT IN ('Critical', 'High') THEN 1 ELSE 0 END) AS medium_or_low "
             "FROM medical_equipment GROUP BY status ORDER BY status", "bar", "status",
             ("high_or_critical", "medium_or_low"), "Medical equipment status split by criticality."),
    Analysis("low_stock", "Low-stock pharmacy batches", "Operations",
             "SELECT m.medicine_name, i.batch_number, i.quantity_on_hand, i.reorder_level, substr(i.expiry_date, 1, 10) "
             "AS expiry_date FROM pharmacy_inventory i JOIN medicine_catalog m ON m.medicine_id = i.medicine_id "
             "WHERE i.quantity_on_hand < i.reorder_level ORDER BY i.quantity_on_hand LIMIT 25", "table",
             "medicine_name", ("quantity_on_hand",), "Batches below reorder level (lowest first)."),
    Analysis("maintenance_cost_by_type", "Maintenance cost by type", "Operations",
             "SELECT maintenance_type, COUNT(*) AS jobs, ROUND(SUM(cost_inr), 0) AS total_cost_inr "
             "FROM equipment_maintenance GROUP BY maintenance_type ORDER BY total_cost_inr DESC", "bar",
             "maintenance_type", ("total_cost_inr",), "Equipment maintenance spend.", y_label="INR"),
    Analysis("attendance_by_shift", "Staff attendance by shift", "Operations",
             "SELECT shift, SUM(CASE WHEN status = 'Present' THEN 1 ELSE 0 END) AS present, "
             "SUM(CASE WHEN status = 'Absent' THEN 1 ELSE 0 END) AS absent, "
             "SUM(CASE WHEN status = 'Leave' THEN 1 ELSE 0 END) AS on_leave FROM staff_attendance GROUP BY shift "
             "ORDER BY shift", "bar", "shift", ("present", "absent", "on_leave"), "Attendance records per shift."),
    # --- Finance ------------------------------------------------------------------
    Analysis("invoices_by_status", "Invoice value by payment status", "Finance",
             "SELECT payment_status, COUNT(*) AS invoices, ROUND(SUM(net_amount_inr), 0) AS net_amount_inr "
             "FROM invoices GROUP BY payment_status ORDER BY net_amount_inr DESC", "bar", "payment_status",
             ("net_amount_inr",), "Total net invoice amount.", y_label="INR"),
    Analysis("billing_monthly", "Net amount invoiced per month", "Finance",
             "SELECT substr(invoice_date, 1, 7) AS month, ROUND(SUM(net_amount_inr), 0) AS net_amount_inr "
             "FROM invoices GROUP BY month ORDER BY month", "line", "month", ("net_amount_inr",),
             "Billed (not necessarily collected) amounts.", y_label="INR"),
    Analysis("payments_by_method", "Successful payments by method", "Finance",
             "SELECT payment_method, COUNT(*) AS payments, ROUND(SUM(amount_inr), 0) AS amount_inr FROM payments "
             "WHERE status = 'Successful' GROUP BY payment_method ORDER BY amount_inr DESC", "bar", "payment_method",
             ("amount_inr",), "Only payments with status 'Successful'.", y_label="INR"),
    Analysis("claims_by_insurer", "Insurance claim outcomes by insurer", "Finance",
             "SELECT p.insurer_name AS insurer, COUNT(*) AS claims, "
             "ROUND(100.0 * SUM(CASE WHEN c.status IN ('Approved', 'Partially approved') THEN 1 ELSE 0 END) "
             "/ COUNT(*), 1) AS approved_pct, "
             "ROUND(100.0 * SUM(CASE WHEN c.status = 'Rejected' THEN 1 ELSE 0 END) / COUNT(*), 1) AS rejected_pct "
             "FROM insurance_claims c JOIN insurance_policies p ON p.insurance_policy_id = c.insurance_policy_id "
             "GROUP BY p.insurer_name ORDER BY claims DESC", "bar", "insurer", ("approved_pct", "rejected_pct"),
             "Approved includes partially approved. Each claim maps to one policy.", y_label="% of claims"),
    # --- Patient experience -----------------------------------------------------------
    Analysis("feedback_by_category", "Patient feedback ratings by category", "Patient experience",
             "SELECT category, COUNT(*) AS responses, ROUND(AVG(overall_rating), 2) AS overall, "
             "ROUND(AVG(wait_time_rating), 2) AS wait_time, ROUND(AVG(staff_rating), 2) AS staff "
             "FROM patient_feedback GROUP BY category ORDER BY overall DESC", "bar", "category",
             ("overall", "wait_time", "staff"), "Mean ratings on a 1–5 scale.", y_label="Rating (1–5)"),
    Analysis("feedback_distribution", "Overall rating distribution", "Patient experience",
             "SELECT overall_rating AS rating, COUNT(*) AS responses FROM patient_feedback GROUP BY overall_rating "
             "ORDER BY overall_rating", "bar", "rating", ("responses",), "Number of responses per rating."),
]}

DASHBOARDS: dict[str, dict] = {
    # The reception and patient roles have no analytics dashboard (no dashboard.view capability):
    # their landing pages are the reception desk and the patient portal.
    "RECEPTIONIST": {"title": "Reception Desk", "metrics": [], "charts": []},
    "PATIENT": {"title": "My Health Record", "metrics": [], "charts": []},
    "ADMIN": {"title": "Administration Dashboard",
              "metrics": ["total_patients", "encounters_total", "bed_occupancy_pct", "invoices_outstanding"],
              "charts": ["encounters_monthly", "beds_by_status"]},
    "DOCTOR": {"title": "Doctor Dashboard",
               "metrics": ["total_patients", "encounters_total", "current_inpatients", "admissions_total", "avg_los",
                           "critical_labs"],
               "charts": ["encounters_monthly", "top_diagnoses", "ed_triage", "lab_flags"]},
    "NURSE": {"title": "Nursing Dashboard",
              "metrics": ["current_inpatients", "bed_occupancy_pct", "beds_available", "icu_ventilated_pct",
                          "med_admin_given_pct", "active_severe_allergies", "critical_labs", "hai_count"],
              "charts": ["beds_by_ward_type", "med_admin_status", "allergies_by_severity", "vitals_abnormal"]},
    "STAFF": {"title": "Operations Dashboard",
              "metrics": ["appointments_total", "no_show_pct", "beds_available", "bed_occupancy_pct",
                          "equipment_out_of_service", "low_stock_items", "open_purchase_orders",
                          "invoices_outstanding", "claims_rejection_pct", "staff_active"],
              "charts": ["appointments_monthly", "beds_by_status", "equipment_by_status", "invoices_by_status"],
              "table": "low_stock"},
    "ANALYST": {"title": "Analyst Dashboard",
                "metrics": ["total_patients", "encounters_total", "avg_los", "no_show_pct", "avg_feedback",
                            "claims_rejection_pct"],
                "charts": ["encounters_monthly", "top_diagnoses", "no_show_by_channel", "claims_by_insurer"]},
}


def run_metric(h: HospitalDB, policy: DataPolicy, metric: Metric) -> dict:
    base = {"id": metric.id, "title": metric.title, "unit": metric.unit, "description": metric.description}
    try:
        res = run_sql(h, metric.sql, policy, max_rows=1)
        value = res.rows[0][0] if res.rows else None
        return {**base, "status": "ok" if value is not None else "empty", "value": value}
    except SQLValidationError as e:
        return {**base, "status": "restricted" if e.code == "restricted" else "unavailable", "value": None,
                "message": str(e)}
    except QueryExecutionError as e:
        return {**base, "status": "unavailable", "value": None, "message": str(e)}


def run_analysis(h: HospitalDB, policy: DataPolicy, a: Analysis) -> dict:
    base = {"id": a.id, "title": a.title, "category": a.category, "chart": a.chart, "x": a.x, "y": list(a.y),
            "y_label": a.y_label, "description": a.description, "notes": list(a.notes)}
    try:
        res = run_sql(h, a.sql, policy, max_rows=500)
    except SQLValidationError as e:
        return {**base, "status": "restricted" if e.code == "restricted" else "unavailable", "message": str(e),
                "columns": [], "rows": []}
    except QueryExecutionError as e:
        return {**base, "status": "unavailable", "message": str(e), "columns": [], "rows": []}
    return {**base, "status": "ok" if res.rows else "empty", "columns": res.columns, "rows": res.rows,
            "sql": res.sql}


def analysis_available(policy: DataPolicy, a: Analysis, h: HospitalDB) -> bool:
    try:
        from app.sql.validator import validate_sql
        validate_sql(a.sql, h.require(), policy, 10)
        return True
    except SQLValidationError:
        return False
