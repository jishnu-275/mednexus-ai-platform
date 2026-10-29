"""Centralised role and data-access policy.

Everything that decides "may this role do / see X" lives here and is enforced on the
backend: route dependencies use ``CAPABILITIES``; the SQL validator, the SQLite
authorizer, the explorer, analytics and exports all use ``DataPolicy``.

Table groups were derived from the verified schema of the supplied database.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Role(str, Enum):
    ADMIN = "ADMIN"
    DOCTOR = "DOCTOR"
    NURSE = "NURSE"
    STAFF = "STAFF"
    ANALYST = "ANALYST"


ALL_ROLES = [r.value for r in Role]
# Role assigned to public self-registration. Never taken from the request.
SELF_REGISTRATION_ROLE = Role.ANALYST

# ---------------------------------------------------------------------------
# Capabilities (feature-level permissions)
# ---------------------------------------------------------------------------
CAPABILITIES: dict[str, set[str]] = {
    "dashboard.view": set(ALL_ROLES),
    "query.run": set(ALL_ROLES),
    "query.edit_sql": {"ADMIN", "DOCTOR", "ANALYST"},
    "explorer.view": set(ALL_ROLES),
    "analytics.view": set(ALL_ROLES),
    "analytics.builder": {"ADMIN", "DOCTOR", "ANALYST"},
    "export.results": {"ADMIN", "DOCTOR", "STAFF", "ANALYST"},
    "history.view_own": set(ALL_ROLES),
    "history.view_all": {"ADMIN"},
    "audit.view_own": set(ALL_ROLES),
    "audit.view_all": {"ADMIN"},
    "users.manage": {"ADMIN"},
    "uploads.manage": {"ADMIN"},
    "system.status": {"ADMIN"},
}


def has_capability(role: str, capability: str) -> bool:
    return role in CAPABILITIES.get(capability, set())


def capabilities_for(role: str) -> list[str]:
    return sorted(c for c, roles in CAPABILITIES.items() if role in roles)


# ---------------------------------------------------------------------------
# Data policy (table- and column-level)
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

# Direct identifiers and free text that de-identified roles must not see.
DIRECT_IDENTIFIERS = {
    "patients": {"first_name", "last_name", "date_of_birth"},
    "staff": {"first_name", "last_name"},
}
FREE_TEXT = {
    "patient_feedback": {"feedback_text"},
    "radiology_studies": {"report_text"},
    "discharge_summaries": {"final_diagnosis_summary"},
    "medical_imaging_metadata": {"storage_uri"},
}


@dataclass(frozen=True)
class RolePolicy:
    role: str
    tables: frozenset[str]
    denied_columns: dict[str, frozenset[str]]
    description: str
    row_export: bool
    # Aggregate-only roles get small-cell suppression hints in analytics.
    deidentified: bool = False


def _policy(role, tables, denied, description, export, deid=False) -> RolePolicy:
    return RolePolicy(role=role, tables=frozenset(tables),
                      denied_columns={t: frozenset(c) for t, c in denied.items()},
                      description=description, row_export=export, deidentified=deid)


_ALL_TABLES = set().union(*TABLE_GROUPS.values())

POLICIES: dict[str, RolePolicy] = {
    "ADMIN": _policy("ADMIN", _ALL_TABLES, {},
                     "Full access to all hospital tables, user administration, uploads and audit.",
                     export=True),
    "DOCTOR": _policy(
        "DOCTOR",
        REFERENCE | PATIENT_DEMOGRAPHICS | CLINICAL | INPATIENT | {"appointments", "staff", "doctors"} | EXPERIENCE,
        {},
        "Clinical access: patients, encounters, diagnoses, labs, imaging, prescriptions, inpatient care. "
        "No finance, payroll or security tables.",
        export=True),
    "NURSE": _policy(
        "NURSE",
        REFERENCE | PATIENT_DEMOGRAPHICS | INPATIENT
        | {"encounters", "diagnoses", "symptoms", "observations", "allergies", "immunizations",
           "prescriptions", "prescription_items", "lab_orders", "lab_results", "clinical_notes",
           "postoperative_care", "physiotherapy_sessions", "appointments", "staff", "doctors"},
        {"doctors": {"consultation_fee_inr"}},
        "Patient-care access: inpatient care, vitals, medications, allergies, labs and nursing notes. "
        "No finance, surgery/imaging detail, payroll or security tables. No exports.",
        export=False),
    "STAFF": _policy(
        "STAFF",
        REFERENCE | PATIENT_DEMOGRAPHICS | OPERATIONS | WORKFORCE | FINANCE | EXPERIENCE
        | {"admissions", "encounters"},
        {"patients": {"date_of_birth", "sex_at_birth", "blood_group"},
         "admissions": {"discharge_disposition"},
         "encounters": {"chief_complaint", "triage_level"},
         "patient_feedback": {"feedback_text"}},
        "Operational access: appointments, beds, equipment, pharmacy stock, procurement, workforce, "
        "billing and insurance. Clinical detail is excluded.",
        export=True),
    "ANALYST": _policy(
        "ANALYST",
        _ALL_TABLES - SECURITY - PAYROLL - {"clinical_notes"},
        {**DIRECT_IDENTIFIERS, **FREE_TEXT},
        "De-identified analytical access: all clinical, operational and financial tables, with names, "
        "dates of birth and free-text fields removed. No payroll, notes or security tables.",
        export=True, deid=True),
}


class DataPolicy:
    """Answers table/column access questions for one role against the actual schema."""

    def __init__(self, role: str):
        if role not in POLICIES:
            raise ValueError(f"Unknown role {role}")
        self.policy = POLICIES[role]
        self.role = role

    def can_read_table(self, table: str) -> bool:
        return table.lower() in self.policy.tables

    def can_read_column(self, table: str, column: str) -> bool:
        t = table.lower()
        if not self.can_read_table(t):
            return False
        return column.lower() not in self.policy.denied_columns.get(t, frozenset())

    def denied_columns(self, table: str) -> frozenset[str]:
        return self.policy.denied_columns.get(table.lower(), frozenset())

    def allowed_tables(self, existing: list[str]) -> list[str]:
        return [t for t in existing if self.can_read_table(t)]

    @property
    def can_export(self) -> bool:
        return self.policy.row_export and has_capability(self.role, "export.results")


def policy_matrix() -> list[dict]:
    """Human-readable summary for the settings/admin pages."""
    out = []
    for role, p in POLICIES.items():
        out.append({
            "role": role,
            "description": p.description,
            "capabilities": capabilities_for(role),
            "table_groups": [g for g, tables in TABLE_GROUPS.items() if tables & p.tables],
            "restricted_columns": {t: sorted(c) for t, c in p.denied_columns.items()},
            "can_export": p.row_export and has_capability(role, "export.results"),
        })
    return out
