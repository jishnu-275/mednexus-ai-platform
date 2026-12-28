"""Workspace page catalogue.

Each page a role may open (``permissions.PAGES``) is defined here: title, purpose, the tables
whose records it shows, the metrics and the analyses it displays. The backend serves a page
only to roles allowed to open it, and every table/metric/analysis is still executed under the
role's DataPolicy — a page definition never grants data access by itself.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.security.permissions import PAGES
from app.services.analytics import ANALYSES, DASHBOARDS


@dataclass(frozen=True)
class Page:
    id: str
    title: str
    description: str
    kind: str = "records"  # records | analytics | builder | special
    tables: tuple[str, ...] = ()
    metrics: tuple[str, ...] = ()
    analyses: tuple[str, ...] = ()
    notes: tuple[str, ...] = field(default_factory=tuple)


CLINICAL_ANALYSES = ("encounters_monthly", "encounters_by_department", "encounters_by_type", "top_diagnoses",
                     "ed_triage", "lab_flags", "lab_priority", "imaging_by_modality", "prescriptions_by_class",
                     "surgeries_by_outcome", "admissions_by_type", "infections_by_type")
CARE_ANALYSES = ("beds_by_ward_type", "beds_by_status", "med_admin_status", "allergies_by_severity",
                 "allergies_by_substance", "vitals_abnormal", "notes_by_type", "lab_flags", "infections_by_type",
                 "admissions_by_type")
OPERATIONS_ANALYSES = ("appointments_monthly", "no_show_by_channel", "beds_by_status", "beds_by_ward_type",
                       "equipment_by_status", "maintenance_cost_by_type", "low_stock", "purchase_orders_by_status",
                       "attendance_by_shift", "staff_by_role", "feedback_by_category", "feedback_distribution")
FINANCIAL_ANALYSES = ("invoices_by_status", "billing_monthly", "payments_by_method", "claims_by_insurer")

_PAGES = [
    # ----- shared ------------------------------------------------------------------------
    Page("dashboard", "Dashboard", "Role overview.", "special"),
    Page("query", "Query Studio", "Ask questions in plain English.", "special"),
    Page("history", "Query History", "Your previous questions.", "special"),
    Page("settings", "Profile & Settings", "Account, password and preferences.", "special"),
    # ----- administrator -----------------------------------------------------------------
    Page("admin.users", "Users & Roles", "Employee accounts, roles and access.", "special"),
    Page("admin.invitations", "Employee Invitations", "Invite employees with a pre-assigned role.", "special"),
    Page("admin.imports", "Data Import Management", "Validated, previewed, transactional imports.", "special"),
    Page("admin.system", "System Settings", "Application settings and system status.", "special"),
    Page("audit", "Audit Trail", "Security and activity events.", "special"),
    Page("explorer", "Data Explorer", "Browse every table your role may read.", "special"),
    Page("analytics.all", "Complete Analytics", "All analyses across clinical, operational and financial data.",
         "analytics", analyses=tuple(dict.fromkeys(CLINICAL_ANALYSES + CARE_ANALYSES + OPERATIONS_ANALYSES
                                                    + FINANCIAL_ANALYSES))),
    # ----- doctor ------------------------------------------------------------------------------
    Page("clinical.patients", "Patient Records", "Search patients and open a consolidated clinical chart.",
         "special", tables=("patients",), metrics=("total_patients", "current_inpatients")),
    Page("clinical.encounters", "Patient Encounters", "Visits, admissions, emergency attendances and referrals.",
         tables=("encounters", "admissions", "emergency_visits", "referrals"),
         metrics=("encounters_total", "admissions_total", "avg_los", "ed_time_to_clinician"),
         analyses=("encounters_monthly", "encounters_by_department", "ed_triage")),
    Page("clinical.diagnoses", "Diagnoses & Medical History",
         "Diagnoses, symptoms, allergies, immunisations, procedures and discharge summaries.",
         tables=("diagnoses", "diagnosis_catalog", "symptoms", "allergies", "immunizations", "clinical_procedures",
                 "discharge_summaries"),
         analyses=("top_diagnoses",)),
    Page("clinical.labs", "Laboratory Results", "Orders, results and flags.",
         tables=("lab_results", "lab_orders", "lab_test_catalog"), metrics=("critical_labs",),
         analyses=("lab_flags", "lab_priority")),
    Page("clinical.imaging_rx", "Imaging & Prescriptions", "Radiology, imaging files, prescriptions and surgery.",
         tables=("radiology_studies", "medical_imaging_metadata", "prescriptions", "prescription_items",
                 "medicine_catalog", "surgeries"),
         analyses=("imaging_by_modality", "prescriptions_by_class", "surgeries_by_outcome")),
    Page("analytics.clinical", "Clinical Analytics", "Clinical and inpatient analyses.", "analytics",
         analyses=CLINICAL_ANALYSES + ("beds_by_ward_type", "med_admin_status", "vitals_abnormal")),
    # ----- nurse ---------------------------------------------------------------------------
    Page("care.inpatients", "Current Inpatients",
         "Patients admitted and not yet discharged, with ward and bed.", "special",
         tables=("admissions",), metrics=("current_inpatients", "bed_occupancy_pct", "beds_available"),
         notes=("The hospital database does not record nurse-to-patient assignments, so this page lists all "
                "current inpatients rather than an assigned-patient list.",)),
    Page("care.vitals", "Patient Vitals", "Vital-sign observations and ICU monitoring.",
         tables=("observations", "icu_observations"), metrics=("icu_ventilated_pct",),
         analyses=("vitals_abnormal",)),
    Page("care.medications", "Medication Records", "Administrations, prescriptions and stock availability.",
         tables=("medication_administration", "prescriptions", "prescription_items", "medicine_catalog",
                 "pharmacy_inventory"), metrics=("med_admin_given_pct",), analyses=("med_admin_status",)),
    Page("care.allergies", "Allergies", "Recorded allergies and reactions.", tables=("allergies",),
         metrics=("active_severe_allergies",), analyses=("allergies_by_severity", "allergies_by_substance")),
    Page("care.labs", "Laboratory Results", "Laboratory orders and results.",
         tables=("lab_results", "lab_orders", "lab_test_catalog"), metrics=("critical_labs",),
         analyses=("lab_flags",)),
    Page("care.notes", "Nursing Notes", "Initial assessments, progress notes and discharge summaries.",
         tables=("clinical_notes",), analyses=("notes_by_type",),
         notes=("The database has no dedicated nursing-note type; nurses see initial assessments, progress notes "
                "and discharge summaries. Consultation and procedure notes are restricted to doctors.",)),
    Page("analytics.care", "Patient-care Analytics", "Inpatient and nursing-care analyses.", "analytics",
         analyses=CARE_ANALYSES),
    # ----- operations ------------------------------------------------------------------------
    Page("ops.appointments", "Appointments", "Bookings, attendance and waiting times.", tables=("appointments",),
         metrics=("appointments_total", "no_show_pct", "avg_wait"),
         analyses=("appointments_monthly", "no_show_by_channel")),
    Page("ops.beds", "Bed Management", "Bed status and occupancy by ward.", tables=("beds", "wards"),
         metrics=("bed_occupancy_pct", "beds_available"), analyses=("beds_by_status", "beds_by_ward_type")),
    Page("ops.equipment", "Equipment Management", "Medical equipment and maintenance.",
         tables=("medical_equipment", "equipment_maintenance"),
         metrics=("equipment_out_of_service", "maintenance_due_90d"),
         analyses=("equipment_by_status", "maintenance_cost_by_type")),
    Page("ops.pharmacy", "Pharmacy Inventory", "Stock levels, batches and expiry.",
         tables=("pharmacy_inventory", "medicine_catalog"), metrics=("low_stock_items",), analyses=("low_stock",)),
    Page("ops.procurement", "Procurement", "Purchase orders and suppliers.", tables=("purchase_orders", "suppliers"),
         metrics=("open_purchase_orders",), analyses=("purchase_orders_by_status",)),
    Page("ops.billing", "Billing & Insurance", "Invoices, payments, claims and policies.",
         tables=("invoices", "payments", "insurance_claims", "insurance_policies"),
         metrics=("invoices_outstanding", "claims_rejection_pct"), analyses=FINANCIAL_ANALYSES),
    Page("ops.workforce", "Workforce Overview", "Staff, attendance and physician directory.",
         tables=("staff", "staff_attendance", "doctors", "departments"), metrics=("staff_active",),
         analyses=("staff_by_role", "attendance_by_shift")),
    Page("analytics.operations", "Operations Analytics", "Operational and service-quality analyses.", "analytics",
         analyses=OPERATIONS_ANALYSES),
    # ----- analyst --------------------------------------------------------------------------
    Page("analytics.financial", "Financial Analytics", "Billing, payments and insurance analyses.", "analytics",
         analyses=FINANCIAL_ANALYSES),
    Page("analytics.builder", "Custom Chart Builder", "Build your own aggregate charts.", "builder"),
    # Clinical workflow pages (data comes from /api/* clinical endpoints, always patient-scoped).
    Page("admin.accounts", "Account Management", "Create and manage every account (Super Admin only).", "special"),
    Page("notifications", "Notifications", "Your in-application notifications and clinical messages.", "special"),
    Page("doctor.home", "Doctor Dashboard", "Appointments, patients, emergencies, referrals and reviews.", "special"),
    Page("nurse.home", "Nurse Dashboard", "Assigned patients, triage, orders, medications and handovers.", "special"),
    Page("clinical.mypatients", "My Patients", "Patients in your care and their central record.", "special"),
    Page("clinical.emergency", "Emergency", "Emergency registration, triage and the live emergency queue.", "special"),
    Page("clinical.referrals", "Referrals", "Incoming and outgoing specialist referrals.", "special"),
    Page("doctor.schedule", "My Schedule", "Availability, leave and appointments.", "special"),
    Page("reception.home", "Reception Desk", "Operator sign-in, patient search and registration, check-in.", "special"),
    Page("reception.appointments", "Appointments", "Book, reschedule, cancel and check in appointments.", "special"),
    Page("reception.directory", "Doctor Directory", "Doctors by department and specialization.", "special"),
    Page("portal.home", "My Health Record", "Your appointments, results, prescriptions and referrals.", "special"),
]

PAGE_DEFS: dict[str, Page] = {p.id: p for p in _PAGES}

# Every page listed for a role must be defined (checked at import time).
_missing = {p for pages in PAGES.values() for p in pages} - set(PAGE_DEFS)
assert not _missing, f"Undefined workspace pages: {_missing}"


def analyses_for_role(role: str) -> set[str]:
    """Analyses a role may request: those on its pages plus its dashboard."""
    ids = set(DASHBOARDS[role]["charts"])
    if DASHBOARDS[role].get("table"):
        ids.add(DASHBOARDS[role]["table"])
    for page in PAGES[role]:
        ids.update(PAGE_DEFS[page].analyses)
    return {i for i in ids if i in ANALYSES}


def nav_for_role(role: str) -> list[dict]:
    return [{"id": p, "title": PAGE_DEFS[p].title, "kind": PAGE_DEFS[p].kind} for p in PAGES[role]]
