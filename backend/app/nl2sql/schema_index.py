"""Schema linking: find the tables/columns/values a question refers to.

Built entirely from the introspected catalog (table and column names, categorical values)
plus a small synonym list for everyday hospital vocabulary. Only tables the user's role may
read are ever considered.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from app.db.hospital import SchemaCatalog, TableInfo
from app.security.permissions import DataPolicy

# Everyday words → table. Keys are matched as whole words (plural forms handled by _variants).
TABLE_SYNONYMS: dict[str, list[str]] = {
    "patients": ["patient", "people", "person", "individual", "demographic", "age", "aged", "older", "younger",
                 "years old", "gender", "date of birth", "dob"],
    "encounters": ["encounter", "consultation", "opd", "ipd", "chief complaint", "triage level"],
    "admissions": ["admission", "admitted", "inpatient", "hospitalization", "hospitalisation",
                   "length of stay", "los", "discharge disposition"],
    "appointments": ["appointment", "booking", "consultation booking", "no-show", "no show", "booking channel"],
    "emergency_visits": ["emergency visit", "ed visit", "er visit", "emergency department", "triage category",
                         "time to clinician", "presenting problem", "arrival mode"],
    "diagnoses": ["diagnosis", "diagnoses", "diagnosed", "condition"],
    "diagnosis_catalog": ["diagnosis name", "diagnosis category", "icd"],
    "lab_orders": ["lab order", "lab test", "laboratory order", "test ordered", "specimen"],
    "lab_results": ["lab result", "laboratory result", "test result", "result value", "abnormal result"],
    "lab_test_catalog": ["test name"],
    "observations": ["observation", "vital", "vitals", "blood pressure", "bp", "bmi", "weight", "height",
                     "blood glucose", "heart rate", "temperature", "respiratory rate"],
    "icu_observations": ["icu", "intensive care", "ventilator", "ventilation", "ventilated", "spo2", "map"],
    "prescriptions": ["prescription", "prescribed"],
    "prescription_items": ["prescription item", "dose", "route", "frequency"],
    "medicine_catalog": ["medicine", "medication", "drug", "therapeutic class", "generic"],
    "medication_administration": ["medication administration", "administered dose", "dose given",
                                  "medication given", "refused medication", "missed dose"],
    "pharmacy_inventory": ["pharmacy", "inventory", "stock", "reorder", "expiry", "batch"],
    "surgeries": ["surgery", "surgeries", "operation", "operating room", "surgical", "surgeon", "procedure"],
    "anaesthesia_records": ["anaesthesia", "anesthesia", "asa class"],
    "postoperative_care": ["postoperative", "post-op", "postop", "wound", "pain score"],
    "clinical_procedures": ["procedure", "clinical procedure", "procedure charge", "spirometry", "biopsy", "dialysis",
                            "endoscopy", "echocardiogram", "ecg"],
    "radiology_studies": ["radiology", "imaging study", "scan", "modality", "mri", "ct scan", "x-ray", "xray",
                          "ultrasound", "body region"],
    "medical_imaging_metadata": ["image file", "imaging metadata", "dicom"],
    "beds": ["bed", "occupancy", "occupied"],
    "wards": ["ward", "floor"],
    "departments": ["department", "dept", "specialty"],
    "doctors": ["doctor", "physician", "specialist", "medical professional", "specialization", "consultation fee"],
    "staff": ["staff", "employee", "workforce", "nurses", "qualification", "experience"],
    "staff_attendance": ["attendance", "shift", "absent", "hours worked"],
    "staff_payroll": ["payroll", "salary", "net pay", "base pay", "allowance", "deduction"],
    "invoices": ["invoice", "bill", "billing", "billed", "billing total", "net amount", "gross amount", "discount",
                 "tax", "payment status"],
    "payments": ["payment", "paid", "payment method", "upi", "cash"],
    "insurance_claims": ["claim", "claims", "rejection reason", "approved amount"],
    "insurance_policies": ["insurance policy", "insurer", "coverage", "policy type"],
    "insurance_preauthorizations": ["preauthorization", "pre-authorization", "preauth"],
    "patient_feedback": ["feedback", "rating", "satisfaction", "complaint"],
    "allergies": ["allergy", "allergies", "allergic", "reaction"],
    "immunizations": ["immunization", "immunisation", "vaccine", "vaccination", "vaccinated"],
    "symptoms": ["symptom"],
    "clinical_notes": ["clinical note", "progress note", "note"],
    "referrals": ["referral", "referred"],
    "discharge_summaries": ["discharge summary", "follow-up days", "medication reconciled"],
    "dietary_assessments": ["diet", "dietary", "nutrition"],
    "physiotherapy_sessions": ["physiotherapy", "physio", "therapy session", "pain before", "pain after"],
    "transfusions": ["transfusion", "transfused"],
    "blood_bank_units": ["blood bank", "blood unit", "donation", "blood component"],
    "infection_control_events": ["infection", "hai", "hospital acquired", "organism", "mrsa", "resistance"],
    "medical_equipment": ["equipment", "device", "machine", "maintenance due"],
    "equipment_maintenance": ["maintenance", "calibration", "repair"],
    "purchase_orders": ["purchase order", "procurement", "po"],
    "suppliers": ["supplier", "vendor"],
    "ambulance_dispatches": ["ambulance", "dispatch", "response time", "response minutes"],
    "audit_logs": ["audit log", "access denied", "security event"],
    "user_access_roles": ["access role", "access assignment", "resource scope"],
    "schema_dictionary": ["schema dictionary", "data dictionary"],
    "dataset_manifest": ["manifest"],
    "text2sql_examples": ["example question"],
}

# Words that name the *entity* a table holds (used to spot "patients with their appointments",
# "departments with the most patients"). Only tables present in the catalog are ever used.
ENTITY_SYNONYMS: dict[str, list[str]] = {
    "patients": ["patient", "people", "person", "individual"],
    "doctors": ["doctor", "physician", "specialist", "medical professional"],
    "encounters": ["encounter", "consultation"],
    "admissions": ["admission", "hospitalization", "hospitalisation", "inpatient stay"],
    "appointments": ["appointment", "booking", "consultation booking"],
    "emergency_visits": ["emergency visit", "ed visit", "er visit"],
    "diagnoses": ["diagnosis", "diagnoses"],
    "lab_orders": ["lab order", "laboratory order"],
    "lab_results": ["lab result", "laboratory result", "test result"],
    "prescriptions": ["prescription"],
    "surgeries": ["surgery", "surgeries", "operation"],
    "departments": ["department", "dept"],
    "wards": ["ward"],
    "beds": ["bed"],
    "staff": ["staff", "employee", "staff member"],
    "invoices": ["invoice", "bill"],
    "payments": ["payment"],
    "insurance_claims": ["insurance claim", "claim"],
    "medicine_catalog": ["medicine", "medication", "drug"],
    "allergies": ["allergy", "allergies"],
    "immunizations": ["immunization", "immunisation", "vaccination"],
    "referrals": ["referral"],
    "suppliers": ["supplier", "vendor"],
    "medical_equipment": ["equipment", "device"],
    "patient_feedback": ["feedback"],
    "observations": ["observation"],
    "clinical_notes": ["clinical note"],
    "radiology_studies": ["radiology study", "imaging study", "scan"],
    "transfusions": ["transfusion"],
    "purchase_orders": ["purchase order"],
    "symptoms": ["symptom"],
}

# Everyday words → a specific column. Applied only when that table and column exist in the catalog
# and the role may read them, so a synonym can never point at a column that is not there.
COLUMN_SYNONYMS: dict[tuple[str, str], list[str]] = {
    ("patients", "sex_at_birth"): ["sex", "gender"],
    ("patients", "city"): ["city", "town", "home city", "location"],
    ("patients", "date_of_birth"): ["dob", "birth date", "birthday", "date of birth"],
    ("patients", "blood_group"): ["blood type"],
    ("invoices", "net_amount_inr"): ["net amount", "billing total", "billed amount", "invoice amount", "bill amount",
                                     "invoice total"],
    ("invoices", "gross_amount_inr"): ["gross amount"],
    ("invoices", "invoice_date"): ["billing date", "invoice date"],
    ("admissions", "length_of_stay_days"): ["length of stay", "los", "stay length", "stay duration", "stay"],
    ("appointments", "wait_minutes"): ["wait", "waiting time", "wait time"],
    ("appointments", "appointment_datetime"): ["appointment date", "appointment time"],
    ("doctors", "consultation_fee_inr"): ["consultation fee", "fee", "fees"],
    ("staff", "years_experience"): ["experience", "years of experience"],
    ("payments", "amount_inr"): ["amount", "payment amount"],
    ("departments", "department_name"): ["department", "name"],
    ("wards", "ward_name"): ["ward", "name"],
    ("admissions", "admission_datetime"): ["admission date"],
    ("admissions", "discharge_datetime"): ["discharge date"],
    ("encounters", "arrival_datetime"): ["arrival date", "encounter date", "arrival time"],
}

STOPWORDS = {"the", "a", "an", "of", "in", "by", "for", "and", "or", "to", "with", "what", "which", "how",
             "many", "is", "are", "was", "were", "show", "me", "list", "give", "all", "per", "each", "on",
             "from", "number", "count", "total", "average", "avg", "mean", "top", "most", "least", "do",
             "does", "have", "has", "there", "that", "this", "than", "more", "less", "be", "their", "its"}


def normalize(text: str) -> str:
    text = text.lower()
    text = re.sub(r"[^a-z0-9%\-\+ ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _variants(term: str) -> set[str]:
    term = term.lower()
    out = {term}
    if term.endswith("y") and not term.endswith(("ay", "ey", "oy")):
        out.add(term[:-1] + "ies")
    elif term.endswith(("s", "x", "ch", "sh")):
        out.add(term + "es")
    else:
        out.add(term + "s")
    return out


@lru_cache(maxsize=None)
def _phrase_pattern(phrase: str) -> re.Pattern:
    """One compiled pattern per phrase (singular/plural variants as alternatives). Linking asks about
    thousands of distinct phrases per question; compiling a fresh pattern for each, as before, was the
    largest single cost of answering a question."""
    alternatives = "|".join(re.escape(v) for v in sorted(_variants(phrase), key=len, reverse=True))
    return re.compile(rf"(?<![a-z0-9])(?:{alternatives})(?![a-z0-9])")


def phrase_in(phrase: str, text: str) -> bool:
    return _phrase_pattern(phrase).search(text) is not None


def column_phrases(column: str) -> list[str]:
    """Human phrases for a column name: 'length_of_stay_days' -> 'length of stay days', 'length of stay'."""
    words = column.lower().split("_")
    phrases = {" ".join(words)}
    units = {"days", "minutes", "inr", "percent", "bpm", "mmhg", "c", "kb", "id", "datetime", "date", "at"}
    trimmed = [w for w in words if w not in units]
    if trimmed and trimmed != words:
        phrases.add(" ".join(trimmed))
    return sorted(phrases, key=len, reverse=True)


@dataclass
class ValueMatch:
    table: str
    column: str
    value: str


@dataclass
class LinkResult:
    table_scores: dict[str, float] = field(default_factory=dict)
    value_matches: list[ValueMatch] = field(default_factory=list)
    column_matches: dict[str, list[str]] = field(default_factory=dict)  # table -> columns

    def ranked_tables(self) -> list[str]:
        return [t for t, s in sorted(self.table_scores.items(), key=lambda kv: -kv[1]) if s > 0]


def link(question: str, catalog: SchemaCatalog, policy: DataPolicy) -> LinkResult:
    q = normalize(question)
    res = LinkResult()
    allowed = [t for t in catalog.tables.values() if policy.can_read_table(t.name)]
    for t in allowed:
        score = 0.0
        name_phrase = t.name.replace("_", " ")
        singular = name_phrase[:-1] if name_phrase.endswith("s") else name_phrase
        if phrase_in(singular, q) or phrase_in(name_phrase, q):
            score += 5 + len(name_phrase) / 10
        for syn in TABLE_SYNONYMS.get(t.name, []):
            if phrase_in(syn, q):
                score += 3 + len(syn) / 10
        cols = []
        for c in t.columns:
            if not policy.can_read_column(t.name, c.name):
                continue
            for ph in column_phrases(c.name):
                if len(ph) >= 3 and ph not in STOPWORDS and phrase_in(ph, q):
                    cols.append(c.name)
                    # Key columns ("patient_id") appear in many tables, so they barely discriminate.
                    if c.name.endswith("_id") or ph == "status":
                        score += 0.2
                    else:
                        score += 1.5
                    break
            for v in c.categorical_values or []:
                vn = normalize(str(v))
                if len(vn) >= 3 and vn not in STOPWORDS and phrase_in(vn, q):
                    res.value_matches.append(ValueMatch(t.name, c.name, v))
                    score += 1.0
        if cols:
            res.column_matches[t.name] = cols
        if score:
            res.table_scores[t.name] = score
    return res


def restricted_requests(question: str, catalog: SchemaCatalog, policy: DataPolicy,
                        candidate_tables: list[str]) -> list[str]:
    """Columns the question explicitly asks for that the role may not read."""
    q = normalize(question)
    hits = []
    for tname in candidate_tables:
        entity = tname[:-1] if tname.endswith("s") else tname
        for col in sorted(policy.denied_columns(tname)):
            phrases = column_phrases(col)
            if col in {"first_name", "last_name"}:
                phrases = phrases + ["full name", f"{entity} name", f"name of {entity}", f"names of {tname}",
                                     f"name of the {entity}", f"names of the {tname}", f"{entity} called"]
            if col == "date_of_birth":
                phrases = phrases + ["dob", "birth date", "birthday", "birthdate"]
            # "whose names start with A", "list their names": a bare "names" about people in this table.
            bare_name = col in {"first_name", "last_name"} and re.search(
                r"(?:^|\b(?:their|his|her|whose|with|full|first|last|surnames?|and)\s+)names?\b|\bnames?\s+of\b|^\w+\s+names?\b", q)
            if any(phrase_in(ph, q) for ph in phrases) or bare_name:
                hits.append(f"{tname}.{col}")
    return hits


def related_tables(table: TableInfo, catalog: SchemaCatalog, policy: DataPolicy) -> list[str]:
    """Lookup tables reachable through FK candidates (for joins to readable labels)."""
    out = []
    for c in table.columns:
        if c.references and policy.can_read_table(c.references[0]) and c.references[0] not in out:
            out.append(c.references[0])
    return out


def schema_snippet(tables: list[str], catalog: SchemaCatalog, policy: DataPolicy) -> str:
    """Compact schema text for the model prompt: only permitted tables and columns."""
    lines = []
    for name in tables:
        t = catalog.get(name)
        if not t:
            continue
        cols = []
        for c in t.columns:
            if not policy.can_read_column(t.name, c.name):
                continue
            desc = f"{c.name} {c.type or 'TEXT'}"
            if c.key_hint == "Primary key":
                desc += " PK"
            if c.references:
                desc += f" -> {c.references[0]}.{c.references[1]}"
            if c.categorical_values and len(c.categorical_values) <= 12:
                desc += " [" + "|".join(str(v) for v in c.categorical_values) + "]"
            if c.is_date:
                desc += " (text 'YYYY-MM-DD HH:MM:SS')"
            cols.append(desc)
        lines.append(f"{t.name}({', '.join(cols)})  -- {t.row_count} rows")
    return "\n".join(lines)
