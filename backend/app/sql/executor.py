"""Secure execution of validated SQL against the hospital working copy.

Defence in depth:
* the connection is opened with ``mode=ro`` and ``PRAGMA query_only = ON``;
* a SQLite authorizer allows only SELECT, column READs the role may see, and allow-listed
  functions (everything else, including ATTACH, PRAGMA and writes, is denied);
* a progress handler aborts queries that exceed the timeout;
* at most ``max_rows`` rows are fetched; a truncation flag is returned.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass

from app.config import get_settings
from app.db.hospital import HospitalDB, SchemaCatalog
from app.security.permissions import DataPolicy
from app.sql.validator import ALLOWED_FUNCTIONS, SQLValidationError, ValidatedSQL, validate_sql


class QueryExecutionError(RuntimeError):
    def __init__(self, message: str, code: str = "execution_error"):
        super().__init__(message)
        self.code = code


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list]
    row_count: int
    truncated: bool
    duration_ms: int
    sql: str


def make_authorizer(policy: DataPolicy, catalog: SchemaCatalog):
    known = set(catalog.tables)

    def authorizer(action, arg1, arg2, _db, _trigger):
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ:
            table = (arg1 or "").lower()
            column = (arg2 or "").lower()
            if table not in known or not policy.can_read_table(table):
                return sqlite3.SQLITE_DENY
            if column and not policy.can_read_column(table, column):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION:
            return sqlite3.SQLITE_OK if (arg2 or "").lower() in ALLOWED_FUNCTIONS else sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_RECURSIVE:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    return authorizer


def execute_validated(hospital: HospitalDB, validated: ValidatedSQL, policy: DataPolicy,
                      params: tuple | dict = (), max_rows: int | None = None,
                      timeout: float | None = None) -> QueryResult:
    settings = get_settings()
    max_rows = max_rows or settings.max_result_rows
    timeout = timeout or settings.query_timeout_seconds
    catalog = hospital.require()
    conn = hospital.connect_readonly()
    try:
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()  # load schema before authorizer
        conn.set_authorizer(make_authorizer(policy, catalog))
        deadline = time.monotonic() + timeout
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 20000)
        started = time.perf_counter()
        try:
            cur = conn.execute(validated.sql, params)
            rows = cur.fetchmany(max_rows + 1)
        except sqlite3.DatabaseError as e:
            msg = str(e)
            if "interrupted" in msg:
                raise QueryExecutionError(f"Query exceeded the {timeout:g}s time limit and was stopped.",
                                          "timeout") from e
            if "prohibited" in msg or "not authorized" in msg:
                raise QueryExecutionError("The query tried to read data your role is not permitted to access.",
                                          "restricted") from e
            raise QueryExecutionError(f"The database rejected the query: {msg}", "sql_error") from e
        duration_ms = int((time.perf_counter() - started) * 1000)
        columns = [d[0] for d in cur.description] if cur.description else []
        truncated = len(rows) > max_rows
        rows = [list(r) for r in rows[:max_rows]]
        return QueryResult(columns=columns, rows=rows, row_count=len(rows), truncated=truncated,
                           duration_ms=duration_ms, sql=validated.sql)
    finally:
        conn.close()


def run_sql(hospital: HospitalDB, sql: str, policy: DataPolicy, params: tuple | dict = (),
            max_rows: int | None = None, strict_joins: bool = False) -> QueryResult:
    """Validate then execute. Used for every SQL path, including internal dashboards."""
    settings = get_settings()
    validated = validate_sql(sql, hospital.require(), policy, max_rows or settings.max_result_rows,
                             strict_joins=strict_joins)
    return execute_validated(hospital, validated, policy, params=params, max_rows=max_rows)


__all__ = ["QueryResult", "QueryExecutionError", "SQLValidationError", "execute_validated", "run_sql"]
