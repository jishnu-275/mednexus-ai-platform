"""Controlled dataset import: upload → inspect → map → preview → confirm → transactional commit.

Design rules
* Nothing touches the hospital working copy until an administrator confirms a preview.
* The original supplied database is never a target (``HospitalDB.connect_writable`` refuses it).
* The destination schema is never altered: only existing tables/columns can be targets.
* Values are parsed from raw text (Python ``csv``), so strings such as ``NA`` stay strings —
  the pandas default that turned Sodium's code ``NA`` into NULL in the supplied file is avoided.
* Spreadsheet formulas are rejected, not evaluated.
* Uploaded SQLite files are opened read-only/immutable in an isolated directory with
  ``trusted_schema=OFF``; only plain tables are read.
* Commit re-runs validation, requires the preview token, takes a backup, and runs in a single
  ``BEGIN IMMEDIATE`` transaction that is rolled back on any error.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import shutil
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path

from app.config import get_settings
from app.db.appdb import get_appdb
from app.db.hospital import HospitalDB, TableInfo

ALLOWED_EXTENSIONS = {".csv": "csv", ".xlsx": "xlsx", ".sqlite": "sqlite", ".sqlite3": "sqlite", ".db": "sqlite"}
NON_IMPORTABLE_TABLES = {"schema_dictionary", "dataset_manifest", "text2sql_examples"}
FORMULA_RE = re.compile(r"^[=+\-@]")
DATE_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f")
TRUE_WORDS, FALSE_WORDS = {"1", "true", "yes", "y", "t"}, {"0", "false", "no", "n", "f"}
MAX_TEXT = 2000
MAX_REPORTED_REJECTIONS = 200


class ImportError_(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------ file intake
def safe_filename(name: str) -> str:
    base = Path(name or "upload").name
    base = re.sub(r"[^A-Za-z0-9._\-]+", "_", base)[:120]
    return base or "upload"


def detect_kind(filename: str, head: bytes) -> str:
    ext = Path(filename).suffix.lower()
    kind = ALLOWED_EXTENSIONS.get(ext)
    if not kind:
        raise ImportError_(f"Unsupported file type '{ext or 'none'}'. Accepted: CSV, XLSX, SQLite.")
    # Verify the content matches the extension (do not trust the filename alone).
    if kind == "xlsx" and not head.startswith(b"PK\x03\x04"):
        raise ImportError_("The file has an .xlsx extension but is not a valid Excel workbook.")
    if kind == "sqlite" and not head.startswith(b"SQLite format 3\x00"):
        raise ImportError_("The file is not a valid SQLite database.")
    if kind == "csv":
        if head.startswith((b"PK\x03\x04", b"SQLite format 3", b"\xd0\xcf\x11\xe0")) or b"\x00" in head[:4096]:
            raise ImportError_("The file has a .csv extension but contains binary data.")
    return kind


def store_upload(user: dict, filename: str, data: bytes) -> dict:
    s = get_settings()
    if not data:
        raise ImportError_("The uploaded file is empty.")
    if len(data) > s.max_upload_mb * 1024 * 1024:
        raise ImportError_(f"File exceeds the {s.max_upload_mb} MB limit.", 413)
    name = safe_filename(filename)
    kind = detect_kind(name, data[:8192])
    job_id = uuid.uuid4().hex
    folder = Path(s.upload_dir) / job_id
    folder.mkdir(parents=True, exist_ok=False)
    path = folder / name
    path.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    try:
        sources = list_sources(kind, path)
    except ImportError_:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    with get_appdb().session() as conn:
        prior = conn.execute("SELECT id, created_at FROM import_jobs WHERE file_sha256 = ? AND status = 'committed'",
                             (digest,)).fetchone()
        conn.execute("INSERT INTO import_jobs (id, user_id, filename, file_sha256, size_bytes, kind, stored_path, status)"
                     " VALUES (?,?,?,?,?,?,?, 'uploaded')", (job_id, user["id"], name, digest, len(data), kind, str(path)))
    return {"id": job_id, "filename": name, "kind": kind, "size_bytes": len(data), "sha256": digest,
            "sources": sources, "status": "uploaded",
            "warnings": [f"An identical file was already imported (job {prior['id'][:8]}, {prior['created_at']})."]
            if prior else []}


def _decode_csv(raw: bytes) -> tuple[str, str]:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc), ("UTF-8" if enc == "utf-8-sig" else "Windows-1252")
        except UnicodeDecodeError:
            continue
    raise ImportError_("Could not decode the CSV file. Please save it as UTF-8.")


def _open_uploaded_sqlite(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
    conn.execute("PRAGMA trusted_schema = OFF")
    conn.execute("PRAGMA query_only = ON")
    return conn


def list_sources(kind: str, path: Path) -> list[dict]:
    if kind == "csv":
        text, enc = _decode_csv(path.read_bytes())
        rows = sum(1 for _ in csv.reader(io.StringIO(text))) - 1
        return [{"name": "csv", "label": path.name, "rows": max(rows, 0), "encoding": enc}]
    if kind == "xlsx":
        from openpyxl import load_workbook
        try:
            wb = load_workbook(path, read_only=True, data_only=False)
        except Exception as e:  # noqa: BLE001 - corrupt workbook
            raise ImportError_(f"Could not read the workbook: {type(e).__name__}") from e
        out = [{"name": ws.title, "label": ws.title, "rows": max((ws.max_row or 1) - 1, 0)} for ws in wb.worksheets]
        wb.close()
        return out
    try:
        conn = _open_uploaded_sqlite(path)
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        out = [{"name": t, "label": t, "rows": conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]}
               for t in tables]
        conn.close()
        return out
    except sqlite3.DatabaseError as e:
        raise ImportError_(f"Could not read the SQLite file: {e}") from e


def _cell_to_text(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, date):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, time):
        return v.strftime("%H:%M:%S")
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, bool):
        return "1" if v else "0"
    return str(v)


def read_source(job: dict, source: str, max_rows: int | None = None) -> tuple[list[str], list[list[str | None]]]:
    path = Path(job["stored_path"])
    limit = max_rows or get_settings().max_import_rows
    if job["kind"] == "csv":
        text, _ = _decode_csv(path.read_bytes())
        reader = csv.reader(io.StringIO(text))
        try:
            headers = next(reader)
        except StopIteration as e:
            raise ImportError_("The CSV file has no header row.") from e
        rows = []
        for i, r in enumerate(reader):
            if i >= limit + 1:
                break
            rows.append([c if c != "" else None for c in r])
    elif job["kind"] == "xlsx":
        from openpyxl import load_workbook
        wb = load_workbook(path, read_only=True, data_only=False)
        if source not in wb.sheetnames:
            raise ImportError_("Sheet not found in workbook.")
        it = wb[source].iter_rows(values_only=True)
        try:
            headers = [_cell_to_text(h) or "" for h in next(it)]
        except StopIteration as e:
            raise ImportError_("The sheet is empty.") from e
        rows = []
        for i, r in enumerate(it):
            if i >= limit + 1:
                break
            vals = [_cell_to_text(c) for c in r]
            if any(v not in (None, "") for v in vals):
                rows.append([v if v != "" else None for v in vals])
        wb.close()
    else:
        conn = _open_uploaded_sqlite(path)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if source not in tables:
            conn.close()
            raise ImportError_("Table not found in uploaded database.")
        cur = conn.execute(f'SELECT * FROM "{source}" LIMIT ?', (limit + 1,))
        headers = [d[0] for d in cur.description]
        rows = [[_cell_to_text(v) for v in r] for r in cur.fetchall()]
        conn.close()
    headers = [(h or "").strip() for h in headers]
    if not any(headers):
        raise ImportError_("The header row is empty.")
    if len(set(h.lower() for h in headers if h)) != len([h for h in headers if h]):
        raise ImportError_("The header row contains duplicate column names.")
    if len(rows) > limit:
        raise ImportError_(f"The source has more than {limit:,} rows; split it into smaller files.")
    width = len(headers)
    rows = [(r + [None] * width)[:width] for r in rows]
    return headers, rows


# ------------------------------------------------------------------ mapping suggestions
def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def suggest_mapping(headers: list[str], table: TableInfo) -> dict:
    """Transparent suggestion: exact name, then case/punctuation-insensitive name. Never fuzzy."""
    mapping, reasons = {}, {}
    by_norm = {}
    for h in headers:
        by_norm.setdefault(_norm(h), []).append(h)
    for c in table.columns:
        if c.name in headers:
            mapping[c.name], reasons[c.name] = c.name, "exact name match"
        elif len(by_norm.get(_norm(c.name), [])) == 1:
            mapping[c.name], reasons[c.name] = by_norm[_norm(c.name)][0], "name match ignoring case/punctuation"
        else:
            mapping[c.name], reasons[c.name] = None, "no matching source column"
    return {"mapping": mapping, "reasons": reasons}


def suggest_target(headers: list[str], hospital: HospitalDB, source_name: str) -> list[dict]:
    hs = {_norm(h) for h in headers if h}
    scores = []
    for t in hospital.require().tables.values():
        if t.name in NON_IMPORTABLE_TABLES:
            continue
        cols = {_norm(c.name) for c in t.columns}
        overlap = len(hs & cols)
        if overlap:
            score = overlap / len(hs | cols)
            if _norm(source_name).startswith(_norm(t.name)):
                score += 0.25
            scores.append({"table": t.name, "score": round(score, 3), "matched_columns": overlap,
                           "table_columns": len(cols)})
    return sorted(scores, key=lambda x: -x["score"])[:5]


def inspect(job: dict, source: str, hospital: HospitalDB) -> dict:
    headers, rows = read_source(job, source)
    inferred = {}
    for i, h in enumerate(headers):
        vals = [r[i] for r in rows if r[i] is not None][:500]
        kind = "empty"
        if vals:
            if all(re.fullmatch(r"-?\d+", v) for v in vals):
                kind = "integer"
            elif all(_is_float(v) for v in vals):
                kind = "number"
            elif all(_parse_date(v) for v in vals):
                kind = "date/time"
            else:
                kind = "text"
        inferred[h] = {"type": kind, "non_empty": sum(1 for r in rows if r[i] is not None)}
    targets = suggest_target(headers, hospital, source if job["kind"] != "csv" else job["filename"])
    return {"headers": headers, "row_count": len(rows), "sample": rows[:10], "inferred": inferred,
            "suggested_targets": targets,
            "suggested_mapping": suggest_mapping(headers, hospital.require().get(targets[0]["table"]))
            if targets else None}


# ------------------------------------------------------------------ validation
def _is_float(v: str) -> bool:
    try:
        f = float(v)
        return math.isfinite(f)
    except (TypeError, ValueError):
        return False


def _parse_date(v: str) -> str | None:
    s = v.strip().rstrip("Z")
    for fmt in DATE_FORMATS:
        try:
            d = datetime.strptime(s, fmt)
        except ValueError:
            continue
        return d.strftime("%Y-%m-%d" if fmt == "%Y-%m-%d" else "%Y-%m-%d %H:%M:%S")
    return None


@dataclass
class ColumnRule:
    name: str
    type: str
    is_date: bool
    required: bool
    required_reason: str
    boolean: bool
    categories: set[str] | None
    parent: tuple[str, str] | None
    is_pk: bool
    id_pattern: re.Pattern | None = None


@dataclass
class Validation:
    total: int = 0
    to_insert: list[dict] = field(default_factory=list)
    to_update: list[dict] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    row_warnings: list[dict] = field(default_factory=list)

    def summary(self) -> dict:
        return {"total_rows": self.total, "insert": len(self.to_insert), "update": len(self.to_update),
                "skipped": len(self.skipped), "rejected": len(self.rejected), "warnings": self.warnings,
                "rejections": self.rejected[:MAX_REPORTED_REJECTIONS],
                "skipped_rows": self.skipped[:MAX_REPORTED_REJECTIONS],
                "row_warnings": self.row_warnings[:MAX_REPORTED_REJECTIONS],
                "insert_preview": [r["values"] for r in self.to_insert[:10]],
                "update_preview": [{"key": r["key"], "changes": r["changes"]} for r in self.to_update[:10]]}


def _id_pattern(conn: sqlite3.Connection, table: str, col: str) -> re.Pattern | None:
    vals = [r[0] for r in conn.execute(f'SELECT "{col}" FROM "{table}" WHERE "{col}" IS NOT NULL LIMIT 200')]
    shapes = {re.sub(r"\d", "9", str(v)) for v in vals}
    if len(shapes) == 1:
        shape = shapes.pop()
        return re.compile("^" + re.escape(shape).replace("9", r"\d") + "$")
    return None


def build_rules(hospital: HospitalDB, table: TableInfo, conn: sqlite3.Connection) -> dict[str, ColumnRule]:
    rules = {}
    for c in table.columns:
        boolean = False
        if c.type == "INTEGER" and not c.name.endswith("_id"):
            distinct = {r[0] for r in conn.execute(f'SELECT DISTINCT "{c.name}" FROM "{table.name}" LIMIT 4')}
            boolean = bool(distinct) and distinct <= {0, 1}
        is_pk = c.name == table.primary_key
        required = is_pk or (table.row_count > 0 and c.null_count == 0)
        reason = "primary key" if is_pk else "no NULLs in existing data" if required else ""
        rules[c.name] = ColumnRule(
            name=c.name, type=c.type or "TEXT", is_date=c.is_date, required=required, required_reason=reason,
            boolean=boolean, categories=set(map(str, c.categorical_values)) if c.categorical_values else None,
            parent=c.references, is_pk=is_pk,
            id_pattern=_id_pattern(conn, table.name, c.name) if (is_pk or c.references) else None)
    return rules


def convert(rule: ColumnRule, raw: str | None) -> tuple[object, str | None, str | None]:
    """Return (value, error, warning)."""
    if raw is None or str(raw).strip() == "":
        if rule.required:
            return None, f"{rule.name} is required ({rule.required_reason})", None
        return None, None, None
    v = str(raw).strip()
    if len(v) > MAX_TEXT:
        return None, f"{rule.name} exceeds {MAX_TEXT} characters", None
    if FORMULA_RE.match(v) and not _is_float(v):
        return None, f"{rule.name} looks like a spreadsheet formula ('{v[:20]}') and was rejected", None
    if rule.boolean:
        lv = v.lower()
        if lv in TRUE_WORDS:
            return 1, None, None
        if lv in FALSE_WORDS:
            return 0, None, None
        return None, f"{rule.name} must be 0/1 or true/false (got '{v[:30]}')", None
    if rule.type == "INTEGER":
        if re.fullmatch(r"-?\d+(\.0+)?", v):
            return int(float(v)), None, None
        return None, f"{rule.name} must be a whole number (got '{v[:30]}')", None
    if rule.type == "REAL":
        if _is_float(v):
            return float(v), None, None
        return None, f"{rule.name} must be a number (got '{v[:30]}')", None
    if rule.is_date:
        d = _parse_date(v)
        if not d:
            return None, f"{rule.name} must be a date 'YYYY-MM-DD' or 'YYYY-MM-DD HH:MM:SS' (got '{v[:30]}')", None
        return d, None, None
    warning = None
    if rule.categories is not None and v not in rule.categories:
        warning = f"{rule.name}: new value '{v[:40]}' (not among existing values)"
    if rule.id_pattern is not None and not rule.id_pattern.match(v):
        warning = f"{rule.name}: '{v[:30]}' does not follow the existing ID format"
    return v, None, warning


def validate_import(job: dict, source: str, target: str, mapping: dict[str, str | None], strategy: str,
                    hospital: HospitalDB) -> Validation:
    catalog = hospital.require()
    table = catalog.get(target)
    if not table:
        raise ImportError_("Unknown destination table.")
    if table.name in NON_IMPORTABLE_TABLES:
        raise ImportError_(f"{table.name} is reference metadata and cannot be imported into.")
    if strategy not in {"insert_only", "upsert"}:
        raise ImportError_("Unsupported import strategy.")
    if not table.primary_key:
        raise ImportError_("The destination table has no primary key; imports are not supported for it.")
    headers, rows = read_source(job, source)
    unknown_targets = [t for t in mapping if not table.column(t)]
    if unknown_targets:
        raise ImportError_(f"Mapping refers to columns that do not exist in {table.name}: {', '.join(unknown_targets)}")
    used_sources = [s for s in mapping.values() if s]
    missing_src = [s for s in used_sources if s not in headers]
    if missing_src:
        raise ImportError_(f"Mapped source columns not found in file: {', '.join(missing_src)}")
    if len(used_sources) != len(set(used_sources)):
        raise ImportError_("Each source column can be mapped to at most one destination column.")
    pk = table.primary_key
    if not mapping.get(pk):
        raise ImportError_(f"The primary key column '{pk}' must be mapped.")

    v = Validation(total=len(rows))
    idx = {h: i for i, h in enumerate(headers)}
    mapped = {t: s for t, s in mapping.items() if s}
    unmapped_targets = [c.name for c in table.columns if c.name not in mapped]
    ignored_sources = [h for h in headers if h and h not in used_sources]
    if unmapped_targets:
        v.warnings.append(("Not mapped (inserted as NULL): " if strategy == "insert_only" else
                           "Not mapped (left unchanged on update, NULL on insert): ") + ", ".join(unmapped_targets))
    if ignored_sources:
        v.warnings.append("Source columns ignored: " + ", ".join(ignored_sources))

    conn = hospital.connect_readonly()
    try:
        rules = build_rules(hospital, table, conn)
        for t in unmapped_targets:
            if rules[t].required:
                v.warnings.append(f"{t} is normally always populated ({rules[t].required_reason}) but is not mapped.")
                rules[t].required = False  # absence is reported once above, not per row
        parents: dict[tuple[str, str], set] = {}
        for t in mapped:
            p = rules[t].parent
            if p and p not in parents:
                parents[p] = {r[0] for r in conn.execute(f'SELECT "{p[1]}" FROM "{p[0]}" WHERE "{p[1]}" IS NOT NULL')}
        mapped_cols = list(mapped)
        existing = {}
        keys = [r[idx[mapped[pk]]] for r in rows if r[idx[mapped[pk]]]]
        for i in range(0, len(keys), 500):
            chunk = keys[i:i + 500]
            q = f'SELECT {", ".join(chr(34) + c + chr(34) for c in mapped_cols)} FROM "{table.name}" ' \
                f'WHERE "{pk}" IN ({",".join("?" * len(chunk))})'
            for r in conn.execute(q, chunk):
                existing[str(r[mapped_cols.index(pk)])] = dict(zip(mapped_cols, r))
    finally:
        conn.close()

    seen: dict[str, dict] = {}
    conflicting: set[str] = set()
    staged: list[dict] = []
    for n, raw in enumerate(rows, start=2):  # row 1 is the header
        values, errors, warns = {}, [], []
        for t, s in mapped.items():
            val, err, warn = convert(rules[t], raw[idx[s]])
            if err:
                errors.append(err)
            if warn:
                warns.append(warn)
            if rules[t].parent and val is not None and val not in parents[rules[t].parent]:
                p = rules[t].parent
                errors.append(f"{t} '{val}' does not exist in {p[0]}.{p[1]}")
            values[t] = val
        if errors:
            v.rejected.append({"row": n, "key": values.get(pk), "reasons": errors})
            continue
        key = str(values[pk])
        if key in seen:
            if seen[key]["values"] == values:
                v.skipped.append({"row": n, "key": key, "reason": f"exact duplicate of file row {seen[key]['row']}"})
            else:
                conflicting.add(key)
                v.rejected.append({"row": n, "key": key,
                                   "reasons": [f"conflicts with file row {seen[key]['row']} (same {pk}, different values)"]})
            continue
        seen[key] = {"row": n, "values": values}
        if warns:
            v.row_warnings.append({"row": n, "key": key, "warnings": warns})
        staged.append({"row": n, "key": key, "values": values})

    for item in staged:
        key = item["key"]
        if key in conflicting:
            v.rejected.append({"row": item["row"], "key": key,
                               "reasons": [f"{pk} appears more than once in the file with different values"]})
            continue
        if key in existing:
            current = existing[key]
            changes = {c: {"from": current[c], "to": item["values"][c]} for c in mapped_cols
                       if c != pk and _differs(current[c], item["values"][c])}
            if not changes:
                v.skipped.append({"row": item["row"], "key": key, "reason": "identical record already exists"})
            elif strategy == "insert_only":
                v.skipped.append({"row": item["row"], "key": key,
                                  "reason": f"{pk} already exists with different values ({len(changes)} field(s)); "
                                            "not updated under 'insert only'"})
            else:
                v.to_update.append({"row": item["row"], "key": key, "values": item["values"], "changes": changes})
        else:
            v.to_insert.append(item)
    return v


def _differs(a, b) -> bool:
    if a is None or b is None:
        return a is not b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) > 1e-9
    return str(a) != str(b)


def preview_token(job: dict, source: str, target: str, mapping: dict, strategy: str) -> str:
    body = json.dumps({"job": job["id"], "sha": job["file_sha256"], "source": source, "target": target,
                       "mapping": mapping, "strategy": strategy}, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()


# ------------------------------------------------------------------ commit
def backup_working_copy(hospital: HospitalDB) -> Path:
    s = get_settings()
    Path(s.backup_dir).mkdir(parents=True, exist_ok=True)
    dest = Path(s.backup_dir) / f"working_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.sqlite"
    src = hospital.connect_readonly()
    try:
        dst = sqlite3.connect(dest)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return dest


def commit_import(v: Validation, table: TableInfo, mapping: dict, hospital: HospitalDB) -> dict:
    mapped = [t for t, s in mapping.items() if s]
    pk = table.primary_key
    conn = hospital.connect_writable()
    try:
        conn.execute("BEGIN IMMEDIATE")
        before = conn.execute(f'SELECT COUNT(*) FROM "{table.name}"').fetchone()[0]
        cols_sql = ", ".join(f'"{c}"' for c in mapped)
        ins = f'INSERT INTO "{table.name}" ({cols_sql}) VALUES ({", ".join("?" * len(mapped))})'
        for item in v.to_insert:
            if conn.execute(f'SELECT 1 FROM "{table.name}" WHERE "{pk}" = ?', (item["values"][pk],)).fetchone():
                raise ImportError_(f"Row {item['row']}: {pk} {item['values'][pk]} was inserted by someone else after "
                                   "the preview. Nothing was imported; preview again.", 409)
            conn.execute(ins, [item["values"][c] for c in mapped])
        upd_cols = [c for c in mapped if c != pk]
        if upd_cols:
            upd = f'UPDATE "{table.name}" SET {", ".join(f"{chr(34)}{c}{chr(34)} = ?" for c in upd_cols)} ' \
                  f'WHERE "{pk}" = ?'
            for item in v.to_update:
                cur = conn.execute(upd, [item["values"][c] for c in upd_cols] + [item["values"][pk]])
                if cur.rowcount != 1:
                    raise ImportError_(f"Row {item['row']}: expected to update exactly one record.", 409)
        after = conn.execute(f'SELECT COUNT(*) FROM "{table.name}"').fetchone()[0]
        if after - before != len(v.to_insert):
            raise ImportError_("Row-count check failed; the import was rolled back.", 500)
        if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ImportError_("Integrity check failed; the import was rolled back.", 500)
        conn.execute("COMMIT")
        return {"inserted": len(v.to_insert), "updated": len(v.to_update), "rows_before": before, "rows_after": after}
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


# ------------------------------------------------------------------ job storage
def get_job(job_id: str) -> dict | None:
    with get_appdb().session() as conn:
        row = conn.execute("SELECT j.*, u.email AS user_email FROM import_jobs j JOIN users u ON u.id = j.user_id "
                           "WHERE j.id = ?", (job_id,)).fetchone()
    return dict(row) if row else None


def list_jobs(limit: int = 50) -> list[dict]:
    with get_appdb().session() as conn:
        rows = conn.execute("SELECT j.id, j.filename, j.kind, j.size_bytes, j.status, j.source_name, j.target_table,"
                            " j.strategy, j.summary, j.created_at, j.updated_at, u.email AS user_email "
                            "FROM import_jobs j JOIN users u ON u.id = j.user_id ORDER BY j.created_at DESC LIMIT ?",
                            (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        s = json.loads(d.pop("summary") or "{}")
        d["result"] = {k: s.get(k) for k in ("total_rows", "insert", "update", "skipped", "rejected", "inserted",
                                             "updated", "error") if k in s}
        out.append(d)
    return out


def update_job(job_id: str, **fields) -> None:
    sets = ", ".join(f"{k} = ?" for k in fields)
    with get_appdb().session() as conn:
        conn.execute(f"UPDATE import_jobs SET {sets}, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?",
                     (*fields.values(), job_id))


def claim_for_commit(job_id: str) -> bool:
    """Atomically move previewed → committing. Prevents double submission."""
    with get_appdb().session() as conn:
        cur = conn.execute("UPDATE import_jobs SET status = 'committing' WHERE id = ? AND status = 'previewed'",
                           (job_id,))
        return cur.rowcount == 1
