"""Centralised role and data-access policy (default deny).

Everything that decides "may this role do / see X" lives here and is enforced on the backend:

* ``CAPABILITIES``  – feature/action permissions checked by route dependencies;
* ``PAGES``         – the workspace pages (and navigation order) each role may open; the
                      backend gates every workspace/analytics API by page, the frontend only
                      renders what ``/api/auth/me`` returns;
* ``POLICIES``      – table, column and row rules used by the SQL validator, the SQLite
                      authorizer, the explorer, analytics, the chart builder and exports.

Anything not listed is denied. Table groups were derived from the verified schema.

"Limited" access in the requested permission matrix is implemented with explicit rules:

* DOCTOR  – appointments without booking channel / wait time; pharmacy inventory without unit
            cost; physician directory without consultation fees; no finance, payroll, workforce,
            equipment, procurement, security or patient-feedback tables.
* NURSE   – patients without home city; clinical notes limited to nursing-relevant note types
            (row filter); appointments/pharmacy/doctor limits as for DOCTOR; no surgery, imaging,
            radiology, finance, workforce, payroll or security tables; view-only (no export,
            no SQL editing).
* STAFF   – no patient, encounter, admission or other clinical tables; billing & insurance
            without pre-authorisations (clinical decisions); workforce without qualifications
            and years of experience; no payroll or security tables.
* ANALYST – all clinical, operational and financial tables *de-identified*: names, dates of
            birth, free-text fields and example values removed; no payroll or security tables.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Role(str, Enum):
    ADMIN = "ADMIN"          # the single Super Admin (provisioned once by the CLI)
    DOCTOR = "DOCTOR"
    NURSE = "NURSE"
    STAFF = "STAFF"
    ANALYST = "ANALYST"
    RECEPTIONIST = "RECEPTIONIST"  # exactly one shared hospital account; operators identify with a PIN
    PATIENT = "PATIENT"


ALL_ROLES = [r.value for r in Role]
# Roles that work with hospital data and analytics (the original five).
INTERNAL_ROLES = ["ADMIN", "DOCTOR", "NURSE", "STAFF", "ANALYST"]
# Roles an administrator may assign through user management or invitations. ADMIN is
# provisioned only through the CLI (``python -m app.cli create-admin``), and only once.
EMPLOYEE_ROLES = ["DOCTOR", "NURSE", "STAFF", "ANALYST"]
# Roles the Super Admin can create directly from Account Management.
CREATABLE_ROLES = ["DOCTOR", "NURSE", "ANALYST", "STAFF", "PATIENT", "RECEPTIONIST"]
SINGLETON_ROLES = {"ADMIN", "RECEPTIONIST"}

ANALYST_SUBROLES = {
    "CLINICAL": "Clinical Data Analyst",
    "FINANCIAL": "Financial Analyst",
    "OPERATIONAL": "Operational Analyst",
    "RESEARCH": "Research Analyst",
}
# Role assigned to public self-registration. Never taken from the request.
SELF_REGISTRATION_ROLE = Role.ANALYST

ROLE_LABELS = {"ADMIN": "Super Administrator", "DOCTOR": "Doctor", "NURSE": "Nurse", "STAFF": "Operations Staff",
               "ANALYST": "Analyst", "RECEPTIONIST": "Reception (shared account)", "PATIENT": "Patient"}

# ---------------------------------------------------------------------------
# Capabilities (feature-level permissions)
# ---------------------------------------------------------------------------
_INTERNAL = set(INTERNAL_ROLES)
CLINICIANS = {"DOCTOR", "NURSE"}
CAPABILITIES: dict[str, set[str]] = {
    "dashboard.view": _INTERNAL,
    "query.run": _INTERNAL,
    "query.edit_sql": {"ADMIN", "DOCTOR", "ANALYST"},
    "explorer.browse": {"ADMIN", "ANALYST"},          # generic all-tables browser
    "records.view": _INTERNAL,                         # table records, limited by DataPolicy
    "analytics.view": _INTERNAL,
    "analytics.builder": _INTERNAL,                    # table scope limited per role (builder_tables)
    "export.results": {"ADMIN", "DOCTOR", "STAFF", "ANALYST"},
    # Patient charts: clinicians only, and only for patients in their care (see clinic/access.py).
    # The Super Admin manages accounts and administration, not clinical records.
    "patients.chart": {"DOCTOR", "NURSE"},
    "history.view_own": _INTERNAL,
    "history.view_all": {"ADMIN"},
    "audit.view_all": {"ADMIN"},
    "users.manage": {"ADMIN"},
    "accounts.create": {"ADMIN"},
    "operators.manage": {"ADMIN"},
    "invitations.manage": {"ADMIN"},
    "uploads.manage": {"ADMIN"},
    "system.status": {"ADMIN"},
    "system.settings": {"ADMIN"},
    # --- clinical workflows (always further limited to patients the user cares for) ---
    "clinical.view": CLINICIANS,
    "clinical.document": CLINICIANS,          # document types are restricted per role in services/care.py
    "orders.create": {"DOCTOR"},
    "orders.nurse_actions": {"NURSE"},
    "medication.administer": {"NURSE"},
    "patients.assign": CLINICIANS,
    "break_glass": {"DOCTOR"},
    "referrals.manage": {"DOCTOR"},
    "messages.clinical": CLINICIANS,
    "emergency.register": {"RECEPTIONIST", "DOCTOR", "NURSE"},
    "emergency.view": {"RECEPTIONIST", "DOCTOR", "NURSE"},
    "emergency.triage": {"NURSE"},
    "patients.search": {"RECEPTIONIST", "DOCTOR", "NURSE", "ADMIN"},
    "patients.register": {"RECEPTIONIST", "ADMIN"},
    "patients.admin_update": {"RECEPTIONIST", "ADMIN"},
    "appointments.manage": {"RECEPTIONIST", "DOCTOR", "ADMIN"},
    "availability.manage": {"DOCTOR", "ADMIN"},
    "directory.view": set(ALL_ROLES),
    "settings.own": set(ALL_ROLES),            # own preferences and account summary
    "workspace.pages": set(ALL_ROLES),         # metadata of the pages in one's own workspace
    "notifications.view": set(ALL_ROLES),
    "portal.view": {"PATIENT"},
}


def has_capability(role: str, capability: str) -> bool:
    return role in CAPABILITIES.get(capability, set())


def capabilities_for(role: str) -> list[str]:
    return sorted(c for c, roles in CAPABILITIES.items() if role in roles)


# ---------------------------------------------------------------------------
# Workspace pages per role (navigation order). Page ids are mapped to routes by the
# frontend; their content (tables, metrics, analyses) is defined in services/workspaces.py.
# ---------------------------------------------------------------------------
PAGES: dict[str, list[str]] = {
    "ADMIN": ["dashboard", "admin.accounts", "admin.users", "admin.invitations", "explorer", "analytics.all",
              "admin.imports", "audit", "query", "history", "admin.system", "notifications", "settings"],
    "DOCTOR": ["dashboard", "doctor.home", "clinical.mypatients", "clinical.emergency", "clinical.referrals",
               "doctor.schedule", "clinical.patients", "clinical.encounters", "clinical.diagnoses", "clinical.labs",
               "clinical.imaging_rx", "analytics.clinical", "query", "history", "notifications", "settings"],
    "NURSE": ["dashboard", "nurse.home", "clinical.mypatients", "clinical.emergency", "care.inpatients",
              "care.vitals", "care.medications", "care.allergies", "care.labs", "care.notes", "analytics.care",
              "query", "history", "notifications", "settings"],
    "STAFF": ["dashboard", "ops.appointments", "ops.beds", "ops.equipment", "ops.pharmacy", "ops.procurement",
              "ops.billing", "ops.workforce", "analytics.operations", "query", "history", "settings"],
    "ANALYST": ["dashboard", "query", "explorer", "analytics.clinical", "analytics.operations",
                "analytics.financial", "analytics.builder", "history", "settings"],
    "RECEPTIONIST": ["reception.home", "reception.appointments", "clinical.emergency", "reception.directory",
                     "notifications", "settings"],
    "PATIENT": ["portal.home", "notifications", "settings"],
}

# Landing page after sign-in.
HOME_PAGE = {"DOCTOR": "doctor.home", "NURSE": "nurse.home", "RECEPTIONIST": "reception.home",
             "PATIENT": "portal.home"}


def can_open_page(role: str, page: str) -> bool:
    return page in PAGES.get(role, [])


# ---------------------------------------------------------------------------
# Data policy (table-, column- and row-level)
# ---------------------------------------------------------------------------
REFERENCE = {"departments", "wards", "beds", "diagnosis_catalog", "lab_test_catalog",
             "medicine_catalog", "schema_dictionary", "dataset_manifest", "text2sql_examples"}
PATIENT_DEMOGRAPHICS = {"patients"}
CLINICAL = {"encounters", "diagnoses", "symptoms", "observations", "clinical_notes",
            "clinical_procedures", "lab_orders", "lab_results", "radiology_studies",
            "medical_imaging_metadata", "allergies", "immunizations", "prescriptions",
            "prescription_items", "referrals", "surgeries", "anaesthesia_records",
            "postoperative_care", "discharge_summaries", "emergency_visits", "physiotherapy_sessions"}
INPATIENT = {"admissions", "icu_observations", "medication_administration", "dietary_assessments",
             "transfusions", "infection_control_events", "blood_bank_units"}
OPERATIONS = {"appointments", "medical_equipment", "equipment_maintenance", "pharmacy_inventory",
              "purchase_orders", "suppliers", "ambulance_dispatches"}
WORKFORCE = {"staff", "doctors", "staff_attendance"}
PAYROLL = {"staff_payroll"}
FINANCE = {"invoices", "payments", "insurance_claims", "insurance_policies",
           "insurance_preauthorizations"}
EXPERIENCE = {"patient_feedback"}
SECURITY = {"audit_logs", "user_access_roles"}

TABLE_GROUPS = {
    "Reference": REFERENCE, "Patient demographics": PATIENT_DEMOGRAPHICS, "Clinical": CLINICAL,
    "Inpatient care": INPATIENT, "Operations": OPERATIONS, "Workforce": WORKFORCE,
    "Payroll": PAYROLL, "Finance": FINANCE, "Patient experience": EXPERIENCE,
    "Security": SECURITY,
}
_ALL_TABLES = set().union(*TABLE_GROUPS.values())

NURSE_CARE = {"encounters", "diagnoses", "symptoms", "observations", "allergies", "immunizations",
              "prescriptions", "prescription_items", "lab_orders", "lab_results", "clinical_notes",
              "postoperative_care", "physiotherapy_sessions"}
NURSING_NOTE_TYPES = ("Initial assessment", "Progress note", "Discharge summary")

DIRECT_IDENTIFIERS = {
    "patients": {"first_name", "last_name", "date_of_birth"},
    "staff": {"first_name", "last_name"},
}
FREE_TEXT = {
    "patient_feedback": {"feedback_text"},
    "radiology_studies": {"report_text"},
    "discharge_summaries": {"final_diagnosis_summary"},
    "clinical_notes": {"note_text"},
    "medical_imaging_metadata": {"storage_uri"},
    # Example values in the data dictionary are real record values (e.g. a patient's first name).
    "schema_dictionary": {"example_value"},
}
LIMITED_APPOINTMENTS = {"appointments": {"booking_channel", "wait_minutes"}}
LIMITED_PHARMACY = {"pharmacy_inventory": {"unit_cost_inr"}}
NO_FEES = {"doctors": {"consultation_fee_inr"}}


@dataclass(frozen=True)
class RolePolicy:  # noqa: D101
    role: str
    tables: frozenset[str]
    denied_columns: dict[str, frozenset[str]]
    description: str
    row_export: bool
    deidentified: bool = False
    # table -> SQL condition (on that table's own permitted columns) every query is restricted to
    row_filters: dict[str, str] = field(default_factory=dict)
    # tables the custom chart builder may use (intersected with ``tables``)
    builder_tables: frozenset[str] = frozenset()
    # Only aggregated results (counts, averages ...) may be returned — no row-level listings.
    aggregate_only: bool = False


def _merge(*maps: dict[str, set[str]]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for m in maps:
        for t, cols in m.items():
            out.setdefault(t, set()).update(cols)
    return out


def _policy(role, tables, denied, description, export, deid=False, rows=None, builder=None,
            aggregate_only=False) -> RolePolicy:
    tables = frozenset(tables)
    return RolePolicy(role=role, tables=tables,
                      denied_columns={t: frozenset(c) for t, c in denied.items()},
                      description=description, row_export=export, deidentified=deid,
                      row_filters=dict(rows or {}),
                      builder_tables=frozenset((builder if builder is not None else tables)) & tables,
                      aggregate_only=aggregate_only)


_DOCTOR_TABLES = REFERENCE | PATIENT_DEMOGRAPHICS | CLINICAL | INPATIENT | {"appointments", "doctors",
                                                                           "pharmacy_inventory"}
_NURSE_TABLES = REFERENCE | PATIENT_DEMOGRAPHICS | INPATIENT | NURSE_CARE | {"appointments", "doctors",
                                                                           "pharmacy_inventory"}
_STAFF_TABLES = REFERENCE | OPERATIONS | {"staff", "staff_attendance", "doctors"} | \
    (FINANCE - {"insurance_preauthorizations"}) | EXPERIENCE

POLICIES: dict[str, RolePolicy] = {
    "ADMIN": _policy("ADMIN", _ALL_TABLES, {},
                     "Full access to all hospital tables, user administration, invitations, imports, audit "
                     "and system settings.", export=True),
    "DOCTOR": _policy(
        "DOCTOR", _DOCTOR_TABLES, _merge(LIMITED_APPOINTMENTS, LIMITED_PHARMACY, NO_FEES),
        "Clinical access: patient records, encounters, diagnoses, laboratory, imaging, prescriptions and "
        "inpatient care. Limited appointment and pharmacy views. No finance, payroll, workforce, "
        "equipment, procurement or security data.",
        export=True, builder=CLINICAL | INPATIENT | PATIENT_DEMOGRAPHICS | REFERENCE),
    "NURSE": _policy(
        "NURSE", _NURSE_TABLES,
        _merge({"patients": {"city"}}, LIMITED_APPOINTMENTS, LIMITED_PHARMACY, NO_FEES),
        "Patient-care access: inpatients, vitals, medications, allergies, laboratory results and nursing "
        "notes (initial assessments, progress notes, discharge summaries). No surgery or imaging detail, "
        "finance, workforce, payroll or security data. View only — no exports.",
        export=False,
        rows={"clinical_notes": "note_type IN (" + ", ".join(f"'{t}'" for t in NURSING_NOTE_TYPES) + ")"},
        builder=INPATIENT | NURSE_CARE | {"beds", "wards"}),
    "STAFF": _policy(
        "STAFF", _STAFF_TABLES,
        _merge({"staff": {"qualification", "years_experience"}, "patient_feedback": {"feedback_text"},
                "schema_dictionary": {"example_value"}}),
        "Operational access: appointments, beds, equipment, pharmacy stock, procurement, billing and "
        "insurance (no pre-authorisations), workforce overview and service feedback. No patient medical "
        "records, clinical notes, payroll or security data.",
        export=True, builder=OPERATIONS | FINANCE | EXPERIENCE | {"beds", "wards", "staff_attendance"}),
    "ANALYST": _policy(
        "ANALYST", _ALL_TABLES - SECURITY - PAYROLL,
        _merge(DIRECT_IDENTIFIERS, FREE_TEXT),
        "De-identified analytical access: clinical, operational and financial tables with names, dates of "
        "birth, free-text fields and example values removed. No payroll or security tables.",
        export=True, deid=True),
    # The two non-analytics roles get only the reference tables (department/doctor directory) through
    # the generic data layer; they never get Query Studio, the explorer or analytics (no capability).
    "RECEPTIONIST": _policy(
        "RECEPTIONIST", {"departments", "doctors", "wards", "beds"}, NO_FEES,
        "Shared reception account: registration, appointments, check-in, emergency registration and the "
        "doctor directory. No clinical information.", export=False),
    "PATIENT": _policy(
        "PATIENT", {"departments"}, {},
        "Patient portal: only your own released information.", export=False),
}

_DEID = _merge(DIRECT_IDENTIFIERS, FREE_TEXT)
# Analyst subroles (``users.analyst_subrole``). An analyst without a subrole keeps the general
# de-identified ANALYST policy above.
ANALYST_POLICIES: dict[str, RolePolicy] = {
    "CLINICAL": _policy(
        "ANALYST", REFERENCE | PATIENT_DEMOGRAPHICS | CLINICAL | INPATIENT, _DEID,
        "Clinical Data Analyst: de-identified clinical and inpatient data. No finance, payroll, workforce "
        "or security tables.", export=True, deid=True),
    "FINANCIAL": _policy(
        "ANALYST", REFERENCE | FINANCE | {"appointments"}, _DEID,
        "Financial Analyst: billing, payments, insurance and appointment volumes. No clinical records.",
        export=True, deid=True),
    "OPERATIONAL": _policy(
        "ANALYST", REFERENCE | OPERATIONS | WORKFORCE | EXPERIENCE, _merge(_DEID, NO_FEES),
        "Operational Analyst: appointments, beds, equipment, pharmacy stock, procurement and workforce "
        "(de-identified). No clinical or financial records.", export=True, deid=True),
    "RESEARCH": _policy(
        "ANALYST", REFERENCE | PATIENT_DEMOGRAPHICS | CLINICAL | INPATIENT,
        _merge(_DEID, {"patients": {"city"}}),
        "Research Analyst: aggregated, de-identified clinical data only — counts, rates and averages, never "
        "row-level patient listings or exports.", export=False, deid=True, aggregate_only=True),
}


class DataPolicy:
    """Answers table/column/row access questions for one role against the actual schema."""

    def __init__(self, role: str, subrole: str | None = None):
        if role not in POLICIES:
            raise ValueError(f"Unknown role {role}")
        if role == "ANALYST" and subrole:
            if subrole not in ANALYST_POLICIES:
                raise ValueError(f"Unknown analyst subrole {subrole}")
            self.policy = ANALYST_POLICIES[subrole]
        else:
            self.policy = POLICIES[role]
        self.role = role
        self.subrole = subrole if role == "ANALYST" else None
        # Per-request row restrictions added on top of the role's own (e.g. "only my patients"),
        # applied by the SQL validator exactly like the static row filters.
        self.extra_row_filters: dict[str, str] = {}
        # Applied only to queries that return individual records (Query Studio listings): aggregate
        # answers stay hospital-wide, row-level answers are limited (e.g. to the clinician's patients).
        self.listing_row_filters: dict[str, str] = {}
        # Cache key for anything computed per policy (e.g. validated example queries).
        self.key = f"{role}:{self.subrole}" if self.subrole else role

    @property
    def aggregate_only(self) -> bool:
        return self.policy.aggregate_only

    def can_read_table(self, table: str) -> bool:
        return table.lower() in self.policy.tables

    def can_read_column(self, table: str, column: str) -> bool:
        t = table.lower()
        if not self.can_read_table(t):
            return False
        return column.lower() not in self.policy.denied_columns.get(t, frozenset())

    def denied_columns(self, table: str) -> frozenset[str]:
        return self.policy.denied_columns.get(table.lower(), frozenset())

    def row_filter(self, table: str, listing: bool = False) -> str | None:
        t = table.lower()
        parts = [c for c in (self.policy.row_filters.get(t), self.extra_row_filters.get(t),
                             self.listing_row_filters.get(t) if listing else None) if c]
        if not parts:
            return None
        return parts[0] if len(parts) == 1 else " AND ".join(f"({c})" for c in parts)

    def allowed_tables(self, existing: list[str]) -> list[str]:
        return [t for t in existing if self.can_read_table(t)]

    def can_build_on(self, table: str) -> bool:
        return table.lower() in self.policy.builder_tables

    @property
    def can_export(self) -> bool:
        return self.policy.row_export and has_capability(self.role, "export.results")


def policy_for(role: str, subrole: str | None = None) -> RolePolicy:
    return ANALYST_POLICIES[subrole] if role == "ANALYST" and subrole in ANALYST_POLICIES else POLICIES[role]


def policy_matrix() -> list[dict]:
    """Human-readable summary for the settings/admin pages."""
    out = []
    for role, p in POLICIES.items():
        out.append({
            "role": role,
            "label": ROLE_LABELS[role],
            "description": p.description,
            "capabilities": capabilities_for(role),
            "pages": PAGES[role],
            "table_groups": [g for g, tables in TABLE_GROUPS.items() if tables & p.tables],
            "restricted_columns": {t: sorted(c) for t, c in p.denied_columns.items()},
            "row_filters": dict(p.row_filters),
            "can_export": p.row_export and has_capability(role, "export.results"),
        })
    for sub, p in ANALYST_POLICIES.items():
        out.append({
            "role": f"ANALYST:{sub}", "label": ANALYST_SUBROLES[sub], "description": p.description,
            "capabilities": capabilities_for("ANALYST"), "pages": PAGES["ANALYST"],
            "table_groups": [g for g, tables in TABLE_GROUPS.items() if tables & p.tables],
            "restricted_columns": {t: sorted(c) for t, c in p.denied_columns.items()},
            "row_filters": dict(p.row_filters),
            "can_export": p.row_export,
        })
    return out
