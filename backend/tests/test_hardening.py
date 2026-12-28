"""Defects found by the adversarial evaluation (report section 8.5), each with a regression test."""

import io

import pytest

from app.nl2sql import llm
from app.nl2sql.pipeline import _float_division, _examples, run_question
from app.nl2sql.schema_index import phrase_in
from app.security.permissions import DataPolicy
from app.sql.validator import SQLValidationError, validate_sql
from tests.conftest import direct

ADMIN = DataPolicy("ADMIN")


# --- unauthenticated memory amplification -------------------------------------------------------
def test_oversized_body_is_refused_before_parsing(anon):
    r = anon.post("/api/auth/login", content=b'{"email":"a@b.org","password":"' + b"A" * (2 * 1024 * 1024) + b'"}',
                  headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and "too large" in r.json()["detail"]


def test_oversized_chunked_body_is_refused_while_streaming(anon):
    def body():  # no Content-Length: sent chunked
        yield b'{"email":"a@b.org","password":"'
        for _ in range(3):
            yield b"A" * (1024 * 1024)
        yield b'"}'
    r = anon.post("/api/auth/login", content=body(), headers={"Content-Type": "application/json"})
    assert r.status_code == 413


def test_normal_requests_and_uploads_are_not_affected(anon, client_for):
    assert anon.post("/api/auth/login", json={"email": "nobody@example.org", "password": "x"}).status_code == 401
    big_csv = b"a,b\n" + b"1,2\n" * (700 * 1024)  # ~2.7 MB: far above the JSON limit, below the upload limit
    r = client_for("ADMIN").mutate("POST", "/api/admin/uploads", files={"file": ("big.csv", io.BytesIO(big_csv), "text/csv")})
    assert r.status_code != 413


# --- credential stuffing across accounts from one address ---------------------------------------
def test_failed_logins_from_one_address_are_limited(anon):
    codes = [anon.post("/api/auth/login", json={"email": f"user{i}@example.org", "password": "Wrong-pass-123!"}).status_code
             for i in range(32)]
    assert codes[:30] == [401] * 30 and codes[30:] == [429, 429]


# --- browser hardening headers -----------------------------------------------------------------
def test_security_headers(anon):
    for path in ("/api/health", "/"):
        h = anon.get(path).headers
        assert "default-src 'self'" in h["content-security-policy"] and "frame-ancestors 'none'" in h["content-security-policy"]
        assert h["x-content-type-options"] == "nosniff" and "microphone=(self)" in h["permissions-policy"]
    assert "content-security-policy" not in anon.get("/docs").headers  # interactive docs load assets from a CDN


# --- model integer division ---------------------------------------------------------------------
def test_model_ratio_is_not_truncated(hosp, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "nl_engine", "hybrid")  # the test environment otherwise disables the model
    sql = _float_division("SELECT SUM(CASE WHEN payment_status = 'Paid' THEN 1 ELSE 0 END) * 100 / COUNT(*) AS pct FROM invoices")
    assert "AS REAL" in sql.upper() and "/ COUNT" in sql.replace("\n", " ").replace("  ", " ")
    monkeypatch.setattr(llm, "status", lambda force=False: {"available": True, "provider": "x", "model": "x", "detail": ""})
    monkeypatch.setattr(llm, "generate", lambda prompt, max_tokens=400: (
        "SELECT SUM(CASE WHEN payment_status = 'Paid' THEN 1 ELSE 0 END) * 100 / COUNT(*) AS paid_percentage FROM invoices"))
    r = run_question("what percentage of invoices have been fully paid", hosp, ADMIN, engine_pref="llm")
    want = direct(hosp, "SELECT ROUND(100.0 * SUM(payment_status = 'Paid') / COUNT(*), 2) FROM invoices")[0][0]
    assert r.status == "success" and abs(r.rows[0][0] - want) < 0.01 and r.rows[0][0] != int(r.rows[0][0])


def test_float_division_leaves_other_sql_alone():
    assert _float_division("SELECT COUNT(*) FROM beds") == "SELECT COUNT(*) FROM beds"
    assert _float_division("not sql at all") == "not sql at all"
    assert _float_division("SELECT 1; DROP TABLE x") == "SELECT 1; DROP TABLE x"  # unparseable -> validator rejects


# --- misleading error for a misspelt statement --------------------------------------------------
def test_misspelt_keywords_get_a_useful_message(hosp):
    cat = hosp.require()
    with pytest.raises(SQLValidationError) as e:
        validate_sql("SELEC * FRM beds", cat, ADMIN, 1000)
    assert "spelling" in str(e.value) and e.value.code == "not_select"
    with pytest.raises(SQLValidationError) as e:
        validate_sql("DROP TABLE patients", cat, ADMIN, 1000)
    assert "read-only" in str(e.value)


# --- performance fixes keep behaviour -----------------------------------------------------------
def _reference_phrase_in(phrase, text):  # the previous implementation, kept here to prove equivalence
    import re
    from app.nl2sql.schema_index import _variants
    return any(re.search(rf"(?<![a-z0-9]){re.escape(v)}(?![a-z0-9])", text) for v in _variants(phrase))


def test_phrase_matching_is_equivalent_to_the_previous_implementation(hosp):
    phrases = {"bed", "beds", "category", "length of stay", "status", "ward type", "emergency", "x-ray", "icu", "box", "city"}
    for t in hosp.require().tables.values():
        phrases.add(t.name.replace("_", " "))
        phrases.update(c.name.replace("_", " ") for c in t.columns)
    texts = ["show beds by status", "how many bed are there", "by categories", "bedsx", "unbedded", "average length of stay by ward",
             "emergency admissions by ward type", "boxes in the icu", "patients by city and cities", "x-ray studies", "top 5 diagnoses"]
    for ph in phrases:
        for tx in texts:
            assert phrase_in(ph, tx) == _reference_phrase_in(ph, tx), (ph, tx)
    assert phrase_in("bed", "show beds by status") and not phrase_in("bed", "bedsx") and not phrase_in("bed", "unbedded")


def test_examples_are_cached_per_role_and_schema(hosp):
    a = _examples(hosp, ADMIN)
    assert _examples(hosp, ADMIN) is a  # no re-validation on every question
    assert _examples(hosp, DataPolicy("STAFF")) is not a
    hosp.refresh_catalog()  # a committed import replaces the catalog -> cache is dropped
    assert _examples(hosp, ADMIN) is not a
