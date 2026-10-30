"""Detect questions whose meaning depends on a choice the user should make explicitly.

Each rule names an ambiguous term, words that already resolve it, and explicit alternatives
(rewritten questions). Alternatives that use tables the role cannot read are dropped; if
only one remains, the question is not treated as ambiguous for that role.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.nl2sql.schema_index import normalize
from app.security.permissions import DataPolicy


@dataclass
class Alternative:
    label: str
    description: str
    replacement: str  # text substituted for the ambiguous term
    tables: tuple[str, ...]


@dataclass
class AmbiguityRule:
    term: str  # regex matched on the normalised question
    resolved_by: tuple[str, ...]
    question: str
    alternatives: tuple[Alternative, ...]


RULES: list[AmbiguityRule] = [
    AmbiguityRule(
        term=r"\bvisits?\b",
        resolved_by=("emergency", "ed ", "er ", "appointment", "encounter", "opd", "teleconsult", "ambulance"),
        question="'Visits' can mean different records in this database. Which do you mean?",
        alternatives=(
            Alternative("All clinical encounters", "Every OPD, IPD, emergency, day-care, follow-up and "
                        "teleconsultation encounter (encounters table).", "encounters", ("encounters",)),
            Alternative("Scheduled appointments", "Booked outpatient appointments (appointments table).",
                        "appointments", ("appointments",)),
            Alternative("Emergency department visits", "Emergency arrivals with triage data "
                        "(emergency_visits table).", "emergency visits", ("emergency_visits",)),
        )),
    AmbiguityRule(
        term=r"\b(revenue|income|earnings|turnover)\b",
        resolved_by=("invoice", "billed", "payment", "paid", "claim", "net amount", "gross"),
        question="Which financial measure should be used for revenue?",
        alternatives=(
            Alternative("Net amount invoiced", "Sum of invoices.net_amount_inr (billed, regardless of payment).",
                        "total net amount of invoices", ("invoices",)),
            Alternative("Payments received", "Sum of successful payments.amount_inr.",
                        "total amount of successful payments", ("payments",)),
            Alternative("Approved insurance claims", "Sum of insurance_claims.approved_amount_inr.",
                        "total approved amount of insurance claims", ("insurance_claims",)),
        )),
    AmbiguityRule(
        term=r"\bprocedures?\b",
        resolved_by=("surgery", "surgeries", "surgical", "clinical procedure", "operation"),
        question="'Procedures' exists in two tables. Which do you mean?",
        alternatives=(
            Alternative("Clinical procedures", "Bedside/diagnostic procedures such as ECG, biopsy, dialysis "
                        "(clinical_procedures table).", "clinical procedures", ("clinical_procedures",)),
            Alternative("Surgeries", "Operating-room surgical procedures (surgeries table).", "surgeries",
                        ("surgeries",)),
        )),
    AmbiguityRule(
        term=r"\b(wait|waiting) ?(time|times)?\b",
        resolved_by=("appointment", "emergency", "clinician", "ambulance", "response", "feedback", "rating"),
        question="Which waiting time do you mean?",
        alternatives=(
            Alternative("Appointment wait", "appointments.wait_minutes.", "appointment wait minutes",
                        ("appointments",)),
            Alternative("Emergency time to clinician", "emergency_visits.time_to_clinician_minutes.",
                        "emergency time to clinician minutes", ("emergency_visits",)),
            Alternative("Ambulance response time", "ambulance_dispatches.response_minutes.",
                        "ambulance response minutes", ("ambulance_dispatches",)),
        )),
    AmbiguityRule(
        term=r"\boccupancy\b",
        resolved_by=("bed status", "beds", "admission", "census"),
        question="How should occupancy be measured?",
        alternatives=(
            Alternative("Current bed status", "Snapshot of beds.status (Occupied / Available / Cleaning / "
                        "Maintenance).", "bed status", ("beds",)),
            Alternative("Admissions per ward", "Count of admissions by ward over the whole data period.",
                        "admissions per ward", ("admissions", "wards")),
        )),
    AmbiguityRule(
        term=r"\bratings?\b",
        resolved_by=("overall", "wait time rating", "staff rating", "wait_time", "staff_rating"),
        question="Patient feedback has three ratings. Which one?",
        alternatives=(
            Alternative("Overall rating", "patient_feedback.overall_rating (1-5).", "overall rating",
                        ("patient_feedback",)),
            Alternative("Wait-time rating", "patient_feedback.wait_time_rating (1-5).", "wait time rating",
                        ("patient_feedback",)),
            Alternative("Staff rating", "patient_feedback.staff_rating (1-5).", "staff rating",
                        ("patient_feedback",)),
        )),
    AmbiguityRule(
        term=r"\b(recent|recently|lately)\b",
        resolved_by=("last 30 days", "last 90 days", "last 7 days", "this year", "since", "2024", "2025", "2026"),
        question="'Recent' needs a concrete period. Which one?",
        alternatives=(
            Alternative("Last 30 days", "Records dated within 30 days of today.", "in the last 30 days", ()),
            Alternative("Last 90 days", "Records dated within 90 days of today.", "in the last 90 days", ()),
            Alternative("This calendar year", "Records dated in the current year.", "this year", ()),
        )),
]


def check_ambiguity(question: str, policy: DataPolicy) -> dict | None:
    q = normalize(question)
    padded = f" {q} "
    for rule in RULES:
        m = re.search(rule.term, q)
        if not m:
            continue
        if any(r in padded for r in rule.resolved_by):
            continue
        options = []
        for alt in rule.alternatives:
            if alt.tables and not all(policy.can_read_table(t) for t in alt.tables):
                continue
            rewritten = re.sub(rule.term, alt.replacement, q, count=1).strip()
            options.append({"label": alt.label, "description": alt.description, "question": rewritten})
        if len(options) >= 2:
            return {"term": m.group(0), "message": rule.question, "options": options}
    return None
