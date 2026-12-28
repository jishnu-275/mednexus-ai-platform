"""Schema-aware data explorer.

* Listing every readable table is a browsing capability (Administrator, Analyst).
* Table detail and records are available for any table the caller's DataPolicy allows — the
  workspace pages of every role use these endpoints.
* Forbidden tables return 403 (audited). Restricted columns are never returned: not in schema
  responses, not in records, and they cannot be sorted, filtered or searched on. Only a count of
  hidden columns is disclosed.
* Row-level filters (e.g. nurse-visible note types) apply to counts, values and records because
  every query goes through the validator and secure executor.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.db.hospital import get_hospital
from app.lib.ordering import sort_values
from app.security.deps import data_policy, deny, require
from app.security.permissions import TABLE_GROUPS
from app.sql.executor import QueryExecutionError, run_sql
from app.sql.validator import SQLValidationError

router = APIRouter(prefix="/api/explorer", tags=["explorer"])

FILTER_OPS = {"eq": "= ?", "neq": "!= ?", "contains": "LIKE ?", "gt": "> ?", "lt": "< ?", "gte": ">= ?",
              "lte": "<= ?", "is_null": "IS NULL", "not_null": "IS NOT NULL"}


def _hospital():
    h = get_hospital()
    if not h.available:
        raise HTTPException(503, "The hospital database is unavailable.")
    return h


def _group_of(table: str) -> str:
    for g, tables in TABLE_GROUPS.items():
        if table in tables:
            return g
    return "Other"


def _readable_table(h, request: Request, user: dict, name: str):
    if data_policy(user).aggregate_only:
        deny(request, user, f"table:{name}", "Research access is aggregated only: row-level records are not "
                                              "available. Use Query Studio for counts and breakdowns.")
    t = h.require().get(name)
    if t is None:
        raise HTTPException(404, "Table not found.")
    if not data_policy(user).can_read_table(t.name):
        deny(request, user, f"table:{t.name}", "This table is not available to your role.")
    return t


def _row_count(h, policy, t) -> int:
    if policy.row_filter(t.name):
        return run_sql(h, f'SELECT COUNT(*) FROM "{t.name}"', policy, max_rows=1).rows[0][0]
    return t.row_count


@router.get("/tables")
def tables(user: dict = Depends(require("explorer.browse"))):
    h = _hospital()
    policy = data_policy(user)
    catalog = h.require()
    out, hidden = [], 0
    for t in catalog.tables.values():
        if not policy.can_read_table(t.name):
            hidden += 1
            continue
        out.append({"name": t.name, "group": _group_of(t.name), "row_count": _row_count(h, policy, t),
                    "column_count": len([c for c in t.columns if policy.can_read_column(t.name, c.name)]),
                    "hidden_column_count": len(policy.denied_columns(t.name))})
    return {"tables": sorted(out, key=lambda x: (x["group"].lower(), x["name"].lower())), "hidden_table_count": hidden}


def _records_policy(h, user: dict):
    """Row-level records: doctors and nurses only see rows of patients in their care."""
    from app.clinic.access import care_scoped
    return care_scoped(data_policy(user), user, h.require())


@router.get("/tables/{name}")
def table_detail(name: str, request: Request, user: dict = Depends(require("records.view"))):
    h = _hospital()
    policy = _records_policy(h, user)
    t = _readable_table(h, request, user, name)
    filtered = bool(policy.row_filter(t.name))
    cols = []
    for c in t.columns:
        if not policy.can_read_column(t.name, c.name):
            continue
        values = c.categorical_values
        if values and filtered:  # only values present in the rows this role may see
            values = [r[0] for r in run_sql(h, f'SELECT DISTINCT "{c.name}" FROM "{t.name}" WHERE "{c.name}" IS NOT '
                                               "NULL", policy, max_rows=100).rows]
        cols.append({
            "name": c.name, "type": c.type or "TEXT", "nullable": c.nullable, "key_hint": c.key_hint,
            "references": ({"table": c.references[0], "column": c.references[1]}
                           if c.references and policy.can_read_table(c.references[0]) else None),
            "is_date": c.is_date, "null_count": None if filtered else c.null_count,
            "values": sort_values(t.name, c.name, values) if values else None,
        })
    incoming = [r for r in h.require().relationships()
                if r["to_table"] == t.name and policy.can_read_table(r["from_table"])
                and policy.can_read_column(r["from_table"], r["from_column"])]
    return {"name": t.name, "group": _group_of(t.name), "row_count": _row_count(h, policy, t),
            "primary_key": t.primary_key if policy.can_read_column(t.name, t.primary_key or "") else None,
            "columns": cols, "hidden_column_count": len(policy.denied_columns(t.name)),
            "row_filtered": filtered, "referenced_by": incoming,
            "patient_scoped": t.name in policy.extra_row_filters}


@router.get("/tables/{name}/rows")
def table_rows(name: str, request: Request, user: dict = Depends(require("records.view")),
               page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
               sort: str | None = None, direction: str = Query("asc", pattern="^(asc|desc)$"),
               search: str | None = Query(None, max_length=100),
               filter_column: str | None = None, filter_op: str = "eq", filter_value: str | None = None):
    h = _hospital()
    policy = _records_policy(h, user)
    t = _readable_table(h, request, user, name)
    visible = [c for c in t.columns if policy.can_read_column(t.name, c.name)]
    names = {c.name for c in visible}
    ident = lambda c: '"' + c + '"'  # noqa: E731 - identifiers come from the catalog, not the request
    where, params = [], []
    if search:
        text_cols = [c.name for c in visible if c.type == "TEXT"]
        if text_cols:
            where.append("(" + " OR ".join(f"{ident(c)} LIKE ?" for c in text_cols) + ")")
            params.extend([f"%{search}%"] * len(text_cols))
    if filter_column:
        if filter_column not in names:
            raise HTTPException(400, "Unknown or restricted filter column.")
        if filter_op not in FILTER_OPS:
            raise HTTPException(400, "Unsupported filter operator.")
        clause = FILTER_OPS[filter_op]
        where.append(f"{ident(filter_column)} {clause}")
        if "?" in clause:
            if filter_value is None:
                raise HTTPException(400, "A filter value is required.")
            params.append(f"%{filter_value}%" if filter_op == "contains" else filter_value)
    order = ""
    if sort:
        if sort not in names:
            raise HTTPException(400, "Unknown or restricted sort column.")
        order = f" ORDER BY {ident(sort)} {direction.upper()}"
    elif t.primary_key and t.primary_key in names:
        order = f" ORDER BY {ident(t.primary_key)}"
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    cols_sql = ", ".join(ident(c.name) for c in visible)
    offset = (page - 1) * page_size
    try:
        total = run_sql(h, f'SELECT COUNT(*) AS n FROM "{t.name}"{where_sql}', policy, tuple(params)).rows[0][0]
        res = run_sql(h, f'SELECT {cols_sql} FROM "{t.name}"{where_sql}{order} LIMIT {page_size} OFFSET {offset}',
                      policy, tuple(params), max_rows=page_size)
    except (SQLValidationError, QueryExecutionError) as e:
        raise HTTPException(400, str(e)) from e
    return {"columns": res.columns, "rows": res.rows, "total": total, "page": page, "page_size": page_size,
            "hidden_column_count": len(policy.denied_columns(t.name)),
            "patient_scoped": t.name in policy.extra_row_filters}


@router.get("/relationships")
def relationships(user: dict = Depends(require("explorer.browse"))):
    h = _hospital()
    policy = data_policy(user)
    rels = [r for r in h.require().relationships()
            if policy.can_read_table(r["from_table"]) and policy.can_read_table(r["to_table"])
            and policy.can_read_column(r["from_table"], r["from_column"])]
    return {"relationships": rels,
            "note": "The supplied database declares no foreign-key constraints. Relationships are derived from "
                    "the schema_dictionary key hints and verified column names."}
