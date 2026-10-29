"""Upload → validate → preview → commit, including rollback, duplicates and foreign keys."""

import io
import sqlite3
from pathlib import Path

import pytest
from openpyxl import Workbook

from app.db.hospital import sha256_file
from app.services import imports
from tests.conftest import count_rows, direct

ORIGINAL_CSV_DIR = None


def upload(c, name, content: bytes):
    return c.mutate("POST", "/api/admin/uploads", files={"file": (name, content)})


def csv_bytes(rows):
    return ("\n".join(",".join(map(str, r)) for r in rows) + "\n").encode()


DEPT_HEADER = ["department_id", "department_name"]


def preview(c, job, target, mapping=None, strategy="insert_only", source="csv"):
    if mapping is None:
        mapping = c.get(f"/api/admin/uploads/{job}/inspect", params={"source": source, "target": target}) \
            .json()["suggested_mapping"]["mapping"]
    return c.mutate("POST", f"/api/admin/uploads/{job}/preview",
                    json={"source": source, "target_table": target, "mapping": mapping, "strategy": strategy})


def commit(c, job, token):
    return c.mutate("POST", f"/api/admin/uploads/{job}/commit", json={"preview_token": token, "confirm": True})


def test_non_admin_cannot_upload(client_for):
    for role in ["DOCTOR", "NURSE", "STAFF", "ANALYST"]:
        r = upload(client_for(role), "x.csv", csv_bytes([DEPT_HEADER, ["DEP900", "X"]]))
        assert r.status_code == 403


def test_csv_import_end_to_end(client_for, hosp):
    c = client_for("ADMIN")
    before = count_rows(hosp, "departments")
    r = upload(c, "new_departments.csv", csv_bytes([DEPT_HEADER, ["DEP101", "Dermatology"], ["DEP102", "Psychiatry"]]))
    assert r.status_code == 201, r.text
    job = r.json()["id"]
    info = c.get(f"/api/admin/uploads/{job}/inspect", params={"source": "csv"}).json()
    assert info["suggested_targets"][0]["table"] == "departments"
    assert info["suggested_mapping"]["reasons"]["department_id"] == "exact name match"
    p = preview(c, job, "departments").json()
    assert p["summary"]["insert"] == 2 and p["summary"]["rejected"] == 0
    assert count_rows(hosp, "departments") == before  # preview changes nothing
    res = commit(c, job, p["preview_token"])
    assert res.status_code == 200, res.text
    assert res.json()["result"]["inserted"] == 2
    assert count_rows(hosp, "departments") == before + 2
    assert direct(hosp, "SELECT department_name FROM departments WHERE department_id = 'DEP101'") == [("Dermatology",)]
    assert Path(imports.get_job(job)["backup_path"]).is_file()
    # Duplicate submission is refused.
    assert commit(c, job, p["preview_token"]).status_code == 409


def test_supplied_csv_detects_all_duplicates(client_for, hosp):
    src = hosp.original_path.parent / "patients.csv"
    if not src.is_file():
        pytest.skip("supplied CSV not extracted")
    c = client_for("ADMIN")
    job = upload(c, "patients.csv", src.read_bytes()).json()["id"]
    p = preview(c, job, "patients").json()["summary"]
    assert p["total_rows"] == 1200 and p["insert"] == 0 and p["skipped"] == 1200 and p["rejected"] == 0
    assert all(s["reason"] == "identical record already exists" for s in p["skipped_rows"])


def test_validation_errors_reported_per_row(client_for, hosp):
    c = client_for("ADMIN")
    rows = [["admission_id", "patient_id", "encounter_id", "admission_datetime", "discharge_datetime", "admission_type",
             "ward_id", "bed_id", "admitting_doctor_id", "discharge_disposition", "length_of_stay_days"],
            ["ADM90001", "PAT00001", "ENC00001", "2026-10-29 10:00:00", "2026-10-30 10:00:00", "Emergency", "WRD00001",
             "BED00001", "DOC0001", "Home", "1"],
            ["ADM90002", "PAT99999", "ENC00001", "2026-10-29", "2026-10-30", "Emergency", "WRD00001", "BED00001",
             "DOC0001", "Home", "1"],                       # unknown patient (FK)
            ["ADM90003", "PAT00001", "ENC00001", "not a date", "2026-10-30", "Elective", "WRD00001", "BED00001",
             "DOC0001", "Home", "two"],                     # bad date + bad integer
            ["ADM90004", "PAT00001", "ENC00001", "2026-10-29", "2026-10-30", "=HYPERLINK(\"x\")", "WRD00001",
             "BED00001", "DOC0001", "Home", "1"],           # formula
            ["ADM90005", "PAT00001", "ENC00001", "2026-10-29", "2026-10-30", "Walk-in", "WRD00001", "BED00001",
             "DOC0001", "Home", "3"],                       # new category -> warning only
            ["ADM00001", "PAT00001", "ENC00001", "2026-10-29", "2026-10-30", "Emergency", "WRD00001", "BED00001",
             "DOC0001", "Home", "3"],                       # existing PK, different values
            ["ADM90001", "PAT00002", "ENC00001", "2026-10-29", "2026-10-30", "Emergency", "WRD00001", "BED00001",
             "DOC0001", "Home", "1"]]                       # in-file conflict
    job = upload(c, "admissions_batch.csv", csv_bytes(rows)).json()["id"]
    s = preview(c, job, "admissions").json()["summary"]
    by_row = {r["row"]: " ".join(r["reasons"]) for r in s["rejections"]}
    assert "does not exist in patients.patient_id" in by_row[3]
    assert "must be a date" in by_row[4] and "whole number" in by_row[4]
    assert "formula" in by_row[5]
    assert "conflicts with file row 2" in by_row[8]
    assert 2 in by_row  # ADM90001 conflicts -> every occurrence rejected
    assert any("new value 'Walk-in'" in w for rw in s["row_warnings"] for w in rw["warnings"])
    assert any("already exists with different values" in x["reason"] for x in s["skipped_rows"])
    assert s["insert"] == 1  # only ADM90005
    # Upsert strategy turns the existing-key row into an update.
    s2 = preview(c, job, "admissions", strategy="upsert").json()["summary"]
    assert s2["update"] == 1 and s2["update_preview"][0]["key"] == "ADM00001"


def test_transaction_rolls_back_on_failure(client_for, hosp, monkeypatch):
    c = client_for("ADMIN")
    before = count_rows(hosp, "departments")
    job = upload(c, "rollback.csv", csv_bytes([DEPT_HEADER, ["DEP201", "A"], ["DEP202", "B"], ["DEP203", "C"]])).json()["id"]
    token = preview(c, job, "departments").json()["preview_token"]
    real_connect = hosp.connect_writable

    class Exploding:
        def __init__(self):
            self.conn = real_connect()
            self.n = 0

        def execute(self, sql, *a):
            if sql.startswith("INSERT"):
                self.n += 1
                if self.n == 3:
                    raise sqlite3.IntegrityError("simulated failure on third row")
            return self.conn.execute(sql, *a)

        def close(self):
            self.conn.close()

    monkeypatch.setattr(hosp, "connect_writable", lambda: Exploding())
    r = commit(c, job, token)
    assert r.status_code == 500 and "rolled back" in r.json()["detail"]
    assert count_rows(hosp, "departments") == before
    assert direct(hosp, "SELECT COUNT(*) FROM departments WHERE department_id IN ('DEP201','DEP202')")[0][0] == 0
    assert imports.get_job(job)["status"] == "failed"


def test_stale_preview_token_rejected(client_for):
    c = client_for("ADMIN")
    job = upload(c, "stale.csv", csv_bytes([DEPT_HEADER, ["DEP301", "X"]])).json()["id"]
    preview(c, job, "departments")
    assert commit(c, job, "0" * 64).status_code == 409
    r = c.mutate("POST", f"/api/admin/uploads/{job}/commit", json={"preview_token": "x", "confirm": False})
    assert r.status_code == 400


def test_mapping_rules(client_for):
    c = client_for("ADMIN")
    job = upload(c, "map.csv", csv_bytes([["Dept Code", "Name"], ["DEP401", "X"]])).json()["id"]
    # PK must be mapped; unknown target columns and missing source columns are rejected.
    assert preview(c, job, "departments", mapping={"department_name": "Name"}).status_code == 400
    assert preview(c, job, "departments", mapping={"department_id": "Dept Code", "bogus": "Name"}).status_code == 400
    assert preview(c, job, "departments", mapping={"department_id": "Missing"}).status_code == 400
    assert preview(c, job, "departments", mapping={"department_id": "Dept Code",
                                                   "department_name": "Dept Code"}).status_code == 400
    ok = preview(c, job, "departments", mapping={"department_id": "Dept Code", "department_name": "Name"})
    assert ok.status_code == 200 and ok.json()["summary"]["insert"] == 1
    assert preview(c, job, "schema_dictionary", mapping={"table_name": "Name"}).status_code == 400


@pytest.mark.parametrize("name,content,msg", [
    ("evil.exe", b"MZ....", "Unsupported file type"),
    ("fake.xlsx", b"just text", "not a valid Excel"),
    ("fake.sqlite", b"hello", "not a valid SQLite"),
    ("binary.csv", b"PK\x03\x04\x00\x00binary", "binary"),
    ("empty.csv", b"", "empty"),
])
def test_unsafe_or_invalid_files_rejected(client_for, name, content, msg):
    r = upload(client_for("ADMIN"), name, content)
    assert r.status_code in {400, 413} and msg in r.json()["detail"]


def test_xlsx_import_with_formula_rejection(client_for, hosp):
    wb = Workbook()
    ws = wb.active
    ws.title = "Suppliers"
    ws.append(["supplier_id", "supplier_name", "category", "city"])
    ws.append(["SUP9001", "Acme Medical", "Medical devices", "Mysuru"])
    ws.append(["SUP9002", "=1+1", "Lab supplies", "Chennai"])
    buf = io.BytesIO()
    wb.save(buf)
    c = client_for("ADMIN")
    r = upload(c, "suppliers.xlsx", buf.getvalue())
    assert r.status_code == 201 and r.json()["sources"][0]["name"] == "Suppliers"
    s = preview(c, r.json()["id"], "suppliers", source="Suppliers").json()["summary"]
    assert s["insert"] == 1 and s["rejected"] == 1 and "formula" in s["rejections"][0]["reasons"][0]


def test_sqlite_upload_is_inspected_in_isolation(client_for, hosp, tmp_dir):
    path = tmp_dir / "external.sqlite"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE suppliers (supplier_id TEXT, supplier_name TEXT, category TEXT, city TEXT)")
    conn.execute("INSERT INTO suppliers VALUES ('SUP9101', 'Beta Pharma', 'Pharmaceuticals', 'Hyderabad')")
    conn.commit()
    conn.close()
    before_hash = sha256_file(hosp.working_path)
    c = client_for("ADMIN")
    r = upload(c, "external.sqlite", path.read_bytes())
    assert r.status_code == 201 and r.json()["sources"] == [{"name": "suppliers", "label": "suppliers", "rows": 1}]
    assert sha256_file(hosp.working_path) == before_hash  # nothing replaced or merged automatically
    s = preview(c, r.json()["id"], "suppliers", source="suppliers").json()["summary"]
    assert s["insert"] == 1


def test_original_database_untouched_by_imports(hosp):
    assert hosp.verify_original_unchanged()
