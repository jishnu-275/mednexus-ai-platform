"""Database discovery, preservation and schema inspection against the supplied file."""

import sqlite3

import pytest

from app.db.hospital import DATA_QUALITY_NOTES, SUPPLIED_DB_NAME, sha256_file


def test_original_database_discovered(hosp):
    assert hosp.original_path.name == SUPPLIED_DB_NAME
    assert hosp.original_path.is_file()
    assert hosp.working_path != hosp.original_path


def test_original_is_opened_read_only(hosp):
    from app.db.hospital import open_readonly
    conn = open_readonly(hosp.original_path)
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("CREATE TABLE should_fail (x)")
    conn.close()


def test_refuses_writable_connection_to_original(hosp, monkeypatch):
    from app.db.hospital import HospitalDatabaseUnavailable
    monkeypatch.setattr(hosp, "working_path", hosp.original_path)
    with pytest.raises(HospitalDatabaseUnavailable):
        hosp.connect_writable()


def test_original_checksum_unchanged(hosp):
    assert sha256_file(hosp.original_path) == hosp.original_sha256
    assert hosp.verify_original_unchanged()


def test_schema_matches_supplied_manifest(hosp, original_conn):
    catalog = hosp.require()
    manifest = dict(original_conn.execute("SELECT table_name, rows FROM dataset_manifest").fetchall())
    assert len(manifest) == 54
    # 54 data tables + manifest, schema dictionary and text2sql examples
    assert len(catalog.tables) == 57
    for table, rows in manifest.items():
        actual = original_conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        assert actual == rows, table


def test_columns_types_and_keys_introspected(hosp):
    t = hosp.require().get("admissions")
    names = [c.name for c in t.columns]
    assert names[:3] == ["admission_id", "patient_id", "encounter_id"]
    assert t.primary_key == "admission_id"
    assert t.column("length_of_stay_days").type == "INTEGER"
    assert t.column("admission_datetime").is_date
    assert t.column("ward_id").references == ("wards", "ward_id")
    assert t.column("admitting_doctor_id").references == ("doctors", "doctor_id")
    assert set(t.column("admission_type").categorical_values) == {"Emergency", "Urgent", "Transfer", "Elective"}


def test_relationships_are_verified_against_data(hosp):
    # Every inferred relationship must actually join (no orphans) for the core tables.
    conn = hosp.connect_readonly()
    try:
        for r in hosp.require().relationships():
            if r["from_table"] in {"audit_logs"}:  # resource_id is polymorphic
                continue
            orphans = conn.execute(
                f'SELECT COUNT(*) FROM "{r["from_table"]}" WHERE "{r["from_column"]}" IS NOT NULL AND '
                f'"{r["from_column"]}" NOT IN (SELECT "{r["to_column"]}" FROM "{r["to_table"]}" '
                f'WHERE "{r["to_column"]}" IS NOT NULL)').fetchone()[0]
            assert orphans == 0, r
    finally:
        conn.close()


def test_sodium_quality_issue_documented(hosp, original_conn):
    assert original_conn.execute("SELECT test_code FROM lab_test_catalog WHERE test_name = 'Sodium'").fetchone() == (None,)
    assert original_conn.execute("SELECT COUNT(*) FROM lab_orders WHERE test_code IS NULL").fetchone()[0] == 281
    assert "lab_test_catalog" in DATA_QUALITY_NOTES
