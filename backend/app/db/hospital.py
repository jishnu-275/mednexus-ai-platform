"""Access to the supplied hospital database.

Two files are involved:

* the **original** supplied SQLite file. It is only ever opened with ``mode=ro`` and its
  SHA-256 checksum is recorded so any modification can be detected.
* the **working copy**, created once from the original with the SQLite backup API. All
  query execution opens it read-only; only the import workflow writes to it, inside a
  transaction and after taking a backup.

The schema is never assumed: it is introspected from the database at runtime.
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path

from app.config import PROJECT_DIR, Settings, get_settings
from app.lib.ordering import sort_values

SUPPLIED_DB_NAME = "Hospital_Compact_Varied.sqlite"

# Columns whose TEXT values follow these shapes are treated as timestamps/dates.
DATE_HINT_SUFFIXES = ("_date", "_datetime", "_at", "_start", "_end")


class HospitalDatabaseUnavailable(RuntimeError):
    pass


def discover_original_db(settings: Settings) -> Path:
    """Return the configured original database, or search the expected locations."""
    if settings.original_db:
        path = Path(settings.original_db).expanduser().resolve()
        if not path.is_file():
            raise HospitalDatabaseUnavailable(f"Configured MEDNEXUS_ORIGINAL_DB not found: {path}")
        return path
    candidates = [
        PROJECT_DIR.parent / "data" / "original" / SUPPLIED_DB_NAME,
        PROJECT_DIR / "data" / SUPPLIED_DB_NAME,
        PROJECT_DIR.parent / SUPPLIED_DB_NAME,
    ]
    for c in candidates:
        if c.is_file():
            return c.resolve()
    raise HospitalDatabaseUnavailable(
        f"Supplied database {SUPPLIED_DB_NAME} not found. Set MEDNEXUS_ORIGINAL_DB. Searched: "
        + ", ".join(str(c) for c in candidates)
    )


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def open_readonly(path: Path) -> sqlite3.Connection:
    uri = f"{path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, check_same_thread=False, timeout=5)
    conn.execute("PRAGMA query_only = ON")
    return conn


def ensure_working_copy(original: Path, working: Path) -> bool:
    """Create the working copy from the original if missing. Returns True if created."""
    if working.exists():
        return False
    working.parent.mkdir(parents=True, exist_ok=True)
    tmp = working.with_suffix(".tmp")
    src = open_readonly(original)
    try:
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    shutil.move(str(tmp), str(working))
    return True


@dataclass
class ColumnInfo:
    name: str
    type: str
    nullable: bool
    key_hint: str | None = None  # "Primary key" / "Foreign key candidate" from schema_dictionary
    references: tuple[str, str] | None = None  # inferred (table, column) for FK candidates
    is_date: bool = False
    # True when every stored value starts with ISO 'YYYY-MM-DD' (verified against the data, not
    # assumed), so text comparison is a correct date comparison.
    date_iso: bool = True
    categorical_values: list[str] | None = None  # distinct values for low-cardinality text
    null_count: int = 0


@dataclass
class TableInfo:
    name: str
    row_count: int
    columns: list[ColumnInfo] = field(default_factory=list)
    primary_key: str | None = None

    def column(self, name: str) -> ColumnInfo | None:
        for c in self.columns:
            if c.name.lower() == name.lower():
                return c
        return None

    @property
    def date_columns(self) -> list[str]:
        return [c.name for c in self.columns if c.is_date]


# Foreign-key candidate columns whose name differs from the referenced primary key.
FK_NAME_OVERRIDES = {
    "admitting_doctor_id": ("doctors", "doctor_id"),
    "prescribed_by_doctor_id": ("doctors", "doctor_id"),
    "referring_doctor_id": ("doctors", "doctor_id"),
    "primary_surgeon_doctor_id": ("doctors", "doctor_id"),
    "administered_by_staff_id": ("staff", "staff_id"),
    "source_encounter_id": ("encounters", "encounter_id"),
    "target_department_id": ("departments", "department_id"),
}

# Known data-quality findings verified during inspection of the supplied files.
DATA_QUALITY_NOTES = {
    "lab_test_catalog": [
        "Sodium has test_code NULL in the SQLite file; the source CSV uses the code 'NA', "
        "which was read as a missing value when the database was built. Joins on test_code "
        "therefore exclude Sodium (281 lab_orders and 332 lab_results rows have NULL test_code)."
    ],
    "lab_orders": ["test_code is NULL for 281 rows (Sodium tests, see lab_test_catalog)."],
    "lab_results": [
        "test_code is NULL for 332 rows (Sodium tests, see lab_test_catalog).",
        "result_value is NULL for 1,741 rows (text-only results such as 'Positive').",
    ],
}


class SchemaCatalog:
    """Introspected schema of the hospital database (cached, refreshable)."""

    def __init__(self, tables: dict[str, TableInfo]):
        self.tables = tables

    @property
    def table_names(self) -> list[str]:
        return sorted(self.tables)

    def get(self, name: str) -> TableInfo | None:
        return self.tables.get(name.lower())

    def relationships(self) -> list[dict]:
        rels = []
        for t in self.tables.values():
            for c in t.columns:
                if c.references:
                    rels.append({"from_table": t.name, "from_column": c.name,
                                 "to_table": c.references[0], "to_column": c.references[1]})
        return rels


def introspect(conn: sqlite3.Connection) -> SchemaCatalog:
    names = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    hints: dict[tuple[str, str], str] = {}
    if "schema_dictionary" in names:
        for t, c, h in conn.execute("SELECT table_name, column_name, key_hint FROM schema_dictionary"):
            if h:
                hints[(t, c)] = h

    tables: dict[str, TableInfo] = {}
    for name in names:
        count = conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
        info = TableInfo(name=name, row_count=count)
        for _cid, cname, ctype, notnull, _default, pk in conn.execute(f'PRAGMA table_info("{name}")'):
            col = ColumnInfo(name=cname, type=(ctype or "").upper(), nullable=not notnull,
                             key_hint=hints.get((name, cname)))
            if pk or col.key_hint == "Primary key":
                info.primary_key = info.primary_key or cname
            col.is_date = col.type == "TEXT" and (cname.endswith(DATE_HINT_SUFFIXES) or cname == "date_of_birth")
            info.columns.append(col)
        tables[name] = info

    # Infer FK targets: explicit overrides, else a table whose primary key has this name.
    pk_owner = {t.primary_key: t.name for t in tables.values() if t.primary_key}
    for t in tables.values():
        for c in t.columns:
            if c.key_hint != "Foreign key candidate":
                continue
            target = FK_NAME_OVERRIDES.get(c.name)
            if not target and c.name in pk_owner and pk_owner[c.name] != t.name:
                target = (pk_owner[c.name], c.name)
            if target and target[0] in tables:
                c.references = target
    # Catalog-style lookups not flagged in schema_dictionary but verified to join cleanly.
    for tname, cname, target in [("diagnoses", "diagnosis_code", ("diagnosis_catalog", "diagnosis_code")),
                                 ("lab_orders", "test_code", ("lab_test_catalog", "test_code")),
                                 ("lab_results", "test_code", ("lab_test_catalog", "test_code"))]:
        if tname in tables and target[0] in tables:
            col = tables[tname].column(cname)
            if col and not col.references:
                col.references = target

    # Low-cardinality value profiles (used for schema linking and the explorer).
    for t in tables.values():
        for c in t.columns:
            c.null_count = conn.execute(f'SELECT COUNT(*) FROM "{t.name}" WHERE "{c.name}" IS NULL').fetchone()[0]
            if c.is_date:
                c.date_iso = conn.execute(
                    f'SELECT COUNT(*) FROM "{t.name}" WHERE "{c.name}" IS NOT NULL AND "{c.name}" NOT GLOB '
                    "'[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*'").fetchone()[0] == 0
            if c.type != "TEXT" or c.is_date or c.key_hint or c.name.endswith("_id"):
                continue
            distinct = conn.execute(f'SELECT COUNT(DISTINCT "{c.name}") FROM "{t.name}"').fetchone()[0]
            if 0 < distinct <= 25:
                c.categorical_values = sort_values(t.name, c.name, [r[0] for r in conn.execute(
                    f'SELECT DISTINCT "{c.name}" FROM "{t.name}" WHERE "{c.name}" IS NOT NULL')])
    return SchemaCatalog(tables)


class HospitalDB:
    """Holds paths, integrity information and the schema catalog."""

    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()
        self.original_path: Path | None = None
        self.original_sha256: str | None = None
        self.working_path: Path = Path(self.settings.working_db).resolve()
        self.error: str | None = None
        self.catalog: SchemaCatalog | None = None
        self.working_created = False
        self._lock = threading.Lock()

    def initialize(self) -> None:
        try:
            self.original_path = discover_original_db(self.settings)
            self.original_sha256 = sha256_file(self.original_path)
            conn = open_readonly(self.original_path)
            try:
                if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise HospitalDatabaseUnavailable("Original database failed integrity check")
            finally:
                conn.close()
            self.working_created = ensure_working_copy(self.original_path, self.working_path)
            self.refresh_catalog()
            self.error = None
        except (HospitalDatabaseUnavailable, sqlite3.Error, OSError) as e:
            self.error = str(e)

    @property
    def available(self) -> bool:
        return self.error is None and self.catalog is not None

    def require(self) -> SchemaCatalog:
        if not self.available:
            raise HospitalDatabaseUnavailable(self.error or "Hospital database not initialised")
        return self.catalog  # type: ignore[return-value]

    def refresh_catalog(self) -> None:
        conn = open_readonly(self.working_path)
        try:
            catalog = introspect(conn)
        finally:
            conn.close()
        with self._lock:
            self.catalog = catalog

    def connect_readonly(self) -> sqlite3.Connection:
        return open_readonly(self.working_path)

    def connect_writable(self) -> sqlite3.Connection:
        """Writable connection to the WORKING COPY only (used by the import workflow)."""
        if self.original_path and self.working_path.resolve() == self.original_path.resolve():
            raise HospitalDatabaseUnavailable("Refusing to open the original database for writing")
        conn = sqlite3.connect(self.working_path, timeout=10, isolation_level=None)
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def verify_original_unchanged(self) -> bool:
        if not self.original_path or not self.original_sha256:
            return False
        return sha256_file(self.original_path) == self.original_sha256


_hospital: HospitalDB | None = None


def get_hospital() -> HospitalDB:
    global _hospital
    if _hospital is None:
        _hospital = HospitalDB()
        _hospital.initialize()
    return _hospital


def set_hospital(h: HospitalDB | None) -> None:
    """Testing hook."""
    global _hospital
    _hospital = h
