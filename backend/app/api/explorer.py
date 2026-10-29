"""Schema-aware data explorer.

Tables, columns and records are filtered by the caller's data policy. Restricted columns are
listed as restricted (so the schema is understandable) but their values are never returned.
All record queries are built from validated identifiers and parameterised values, then run
through the same validator and secure executor as Query Studio.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from app.db.hospital import DATA_QUALITY_NOTES, get_hospital
from app.security.deps import data_policy, require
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


@router.get("/tables")
def tables(user: dict = Depends(require("explorer.view"))):
    h = _hospital()
    policy = data_policy(user)
    catalog = h.require()
    out, hidden = [], 0
    for t in catalog.tables.values():
        if not policy.can_read_table(t.name):
            hidden += 1
            continue
        out.append({"name": t.name, "group": _group_of(t.name), "row_count": t.row_count,
                    "column_count": len(t.columns),
                    "restricted_columns": sorted(policy.denied_columns(t.name)),
                    "has_quality_notes": t.name in DATA_QUALITY_NOTES})
    return {"tables": sorted(out, key=lambda x: (x["group"], x["name"])), "hidden_table_count": hidden,
            "source": "working copy of the supplied database (read-only for queries)"}


@router.get("/tables/{name}")
def table_detail(name: str, user: dict = Depends(require("explorer.view"))):
    h = _hospital()
    policy = data_policy(user)
    t = h.require().get(name)
    if not t or not policy.can_read_table(t.name):
        raise HTTPException(404, "Table not found or not available to your role.")
    cols = []
    for c in t.columns:
        restricted = not policy.can_read_column(t.name, c.name)
        cols.append({
            "name": c.name, "type": c.type or "TEXT", "nullable": c.nullable, "key_hint": c.key_hint,
            "references": ({"table": c.references[0], "column": c.references[1]}
                           if c.references and policy.can_read_table(c.references[0]) else None),
            "is_date": c.is_date, "restricted": restricted,
            "null_count": None if restricted else c.null_count,
            "values": None if restricted else c.categorical_values,
        })
    incoming = [r for r in h.require().relationships()
                if r["to_table"] == t.name and policy.can_read_table(r["from_table"])]
    return {"name": t.name, "group": _group_of(t.name), "row_count": t.row_count, "primary_key": t.primary_key,
            "columns": cols, "referenced_by": incoming, "quality_notes": DATA_QUALITY_NOTES.get(t.name, [])}


@router.get("/tables/{name}/rows")
def table_rows(name: str, user: dict = Depends(require("explorer.view")),
               page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
               sort: str | None = None, direction: str = Query("asc", pattern="^(asc|desc)$"),
               search: str | None = Query(None, max_length=100),
               filter_column: str | None = None, filter_op: str = "eq", filter_value: str | None = None):
    h = _hospital()
    policy = data_policy(user)
    t = h.require().get(name)
    if not t or not policy.can_read_table(t.name):
        raise HTTPException(404, "Table not found or not available to your role.")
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
            "restricted_columns": sorted(policy.denied_columns(t.name))}


@router.get("/relationships")
def relationships(user: dict = Depends(require("explorer.view"))):
    h = _hospital()
    policy = data_policy(user)
    rels = [r for r in h.require().relationships()
            if policy.can_read_table(r["from_table"]) and policy.can_read_table(r["to_table"])
            and policy.can_read_column(r["from_table"], r["from_column"])]
    return {"relationships": rels,
            "note": "The supplied database declares no foreign-key constraints. Relationships are derived from "
                    "the schema_dictionary key hints and verified column names."}
