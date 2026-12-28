"""Deterministic natural-language answers.

The answer, KPI card, chart and table are all built from the *same* result rows. Wording is
derived from the validated SQL (entity, aggregate, filters, sort direction) and the question;
no number is ever produced by a language model.
"""

from __future__ import annotations

import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

DATE_LIKE = re.compile(r"^\d{4}(-\d{2})?(-\d{2})?$")
LOW_FIRST_RE = re.compile(r"\b(lowest|least|fewest|smallest|bottom|minimum|ascending|asc)\b")
WHICH_RE = re.compile(r"\b(which|what|who)\b")


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _human(col: str) -> str:
    c = re.sub(r"^(avg|sum|min|max|pct|distinct)_", "", col.lower())
    c = re.sub(r"[()*\"']", " ", c)
    c = c.replace("_inr", "").replace("_", " ")
    return re.sub(r"\s+", " ", c).strip() or col


def fmt(v, col: str = "") -> str:
    if v is None:
        return "no value"
    if _num(v):
        if col.lower().endswith("_inr") or "amount" in col.lower():
            return f"₹{v:,.0f}" if abs(v) >= 100 else f"₹{v:,.2f}"
        if col.lower().startswith("pct") or col.lower().endswith(("_pct", "percent")):
            return f"{v:,.2f}%".replace(".00%", "%")
        return f"{v:,}" if isinstance(v, int) or float(v).is_integer() else f"{v:,.2f}"
    return str(v)


def _agg_word(col: str, tree: exp.Expression | None) -> str | None:
    c = col.lower()
    for prefix, word in (("avg", "average"), ("sum", "total"), ("min", "minimum"), ("max", "maximum"),
                         ("count", "number of"), ("pct", "percentage")):
        if c.startswith(prefix):
            return word
    if tree is not None:
        aggs = {type(a).__name__.lower() for a in tree.find_all(exp.AggFunc)}
        for name, word in (("avg", "average"), ("sum", "total"), ("min", "minimum"), ("max", "maximum"),
                           ("count", "number of")):
            if name in aggs:
                return word
    return None


def _entity(tree: exp.Expression | None) -> str:
    if tree is None:
        return "records"
    select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    from_ = select.args.get("from") if select is not None else None
    t = from_.find(exp.Table) if from_ is not None else None
    if t is None:
        return "records"
    return t.name.replace("_", " ")


def _filters(tree: exp.Expression | None) -> str:
    if tree is None:
        return ""
    select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    where = select.args.get("where") if select is not None else None
    if where is None:
        return ""
    parts = []
    for cond in where.this.flatten() if isinstance(where.this, exp.And) else [where.this]:
        parts.append(_describe_condition(cond))
    parts = [p for p in parts if p]
    return (" where " + " and ".join(parts)) if parts else ""


def _col_name(node) -> str | None:
    if isinstance(node, exp.Column):
        return _human(node.name)
    if isinstance(node, (exp.Substring, exp.Anonymous)) and node.find(exp.Column) is not None:
        return _human(node.find(exp.Column).name)
    return None


def _lit(node) -> str:
    if isinstance(node, exp.Literal):
        return node.this
    if isinstance(node, exp.Column):  # column-to-column comparison: "below reorder level"
        return _human(node.name)
    return node.sql(dialect="sqlite").replace('"', "")


def _describe_condition(c) -> str:
    try:
        if isinstance(c, exp.Paren):
            c = c.this
        if isinstance(c, exp.Or) and isinstance(c.this, exp.Is):
            # "(col IS NULL OR col NOT IN (...))" produced for exclusions
            c = c.expression
        if isinstance(c, exp.Not) and isinstance(c.this, exp.In):
            col = _col_name(c.this.this)
            vals = ", ".join(_lit(e) for e in c.this.expressions)
            return f"{col} is not {vals}"
        if isinstance(c, exp.In):
            return f"{_col_name(c.this)} is one of {', '.join(_lit(e) for e in c.expressions)}"
        if isinstance(c, exp.Between):
            col = _col_name(c.this)
            return f"{col} is between {_lit(c.args['low'])} and {_lit(c.args['high'])}"
        ops = {exp.EQ: "is", exp.NEQ: "is not", exp.GT: "is above", exp.GTE: "is at least", exp.LT: "is below",
               exp.LTE: "is at most"}
        for cls, word in ops.items():
            if isinstance(c, cls):
                col = _col_name(c.left)
                if isinstance(c.left, exp.Substring):
                    val = _lit(c.right)
                    if cls is exp.EQ:
                        return f"{col} is in {val}"
                    return f"{col} {'before' if cls in (exp.LT, exp.LTE) else 'after'} {val}"
                if col:
                    return f"{col} {word} {_lit(c.right)}"
    except (AttributeError, KeyError, TypeError):
        pass
    return ""


def _limit(tree) -> int | None:
    lim = tree.args.get("limit") if tree is not None else None
    try:
        return int(lim.expression.this) if lim is not None and lim.expression is not None else None
    except (AttributeError, TypeError, ValueError):
        return None


def compose(question: str, sql: str | None, columns: list[str], rows: list[list], truncated: bool,
            sort: tuple[str, str] | None = None) -> dict:
    """Return {"answer": str, "kpi": dict | None}."""
    try:
        tree = sqlglot.parse_one(sql, read="sqlite") if sql else None
    except SqlglotError:
        tree = None
    q = (question or "").lower()
    entity = _entity(tree)
    filt = _filters(tree)
    n = len(rows)
    if n == 0:
        return {"answer": f"No {entity} match{'' if entity.endswith('s') else 'es'} this question{filt}. "
                          "The query ran successfully but returned no rows.", "kpi": None}

    # ---- single value → KPI card --------------------------------------------------------
    numeric_idx = [i for i, c in enumerate(columns) if all(_num(r[i]) or r[i] is None for r in rows)
                   and any(_num(r[i]) for r in rows)]
    if n == 1 and (len(columns) == 1 or (len(columns) == 2 and columns[1] == "total" and columns[0].startswith("pct"))):
        col, v = columns[0], rows[0][0]
        word = _agg_word(col, tree)
        if col.startswith("pct"):
            total = rows[0][1] if len(columns) > 1 else None
            what = _human(col)
            ans = f"{fmt(v, col)} of {fmt(total) + ' ' if total is not None else ''}{entity}{filt} are {what}."
            return {"answer": ans, "kpi": {"label": f"{what.capitalize()} rate", "value": v, "display": fmt(v, col),
                                           "caption": f"of {fmt(total)} {entity}" if total is not None else entity}}
        if word == "number of" or col in {"count", "patients"} or col.lower().startswith("count"):
            thing = "distinct patients" if col == "patients" else entity
            ans = f"There {'is' if v == 1 else 'are'} {fmt(v)} {thing}{filt}."
            return {"answer": ans, "kpi": {"label": f"Number of {thing}", "value": v, "display": fmt(v),
                                           "caption": filt.replace(" where ", "Where ", 1) or None}}
        measure = _human(col)
        if word and word not in measure:
            label = f"{word.capitalize()} {measure}"
        else:
            label = measure.capitalize()
        ans = f"The {label.lower()} for {entity}{filt} is {fmt(v, col)}."
        return {"answer": ans, "kpi": {"label": label, "value": v, "display": fmt(v, col),
                                       "caption": f"{entity}{filt}".strip()}}

    # ---- label + measure (grouped) ----------------------------------------------------------
    label_idx = next((i for i in range(len(columns)) if i not in numeric_idx), None)
    value_idx = next((i for i in numeric_idx if i != label_idx), None)
    labels_unique = label_idx is not None and len({str(r[label_idx]) for r in rows}) == n
    if label_idx is not None and value_idx is not None and len(columns) <= 4 and n <= 500 and labels_unique:
        lcol, vcol = columns[label_idx], columns[value_idx]
        valued = [r for r in rows if r[value_idx] is not None]
        if not valued:
            return {"answer": f"Returned {n} groups but none has a {_human(vcol)} value.", "kpi": None}
        is_time = all(isinstance(r[label_idx], str) and DATE_LIKE.match(r[label_idx]) for r in rows)
        vname = _human(vcol)
        word = _agg_word(vcol, tree)
        if word and word not in vname and word != "number of":
            vname = f"{word} {vname}"
        elif vcol.lower() in {"count", "count(*)"} or vcol.lower().startswith("count("):
            vname = f"number of {entity}"
        elif word == "number of":
            # COUNT(DISTINCT x) AS "patients": the alias names what was counted, not the FROM table.
            vname = f"number of {_human(vcol)}"
        hi = max(valued, key=lambda r: r[value_idx])
        lo = min(valued, key=lambda r: r[value_idx])
        more = " (more groups exist beyond the row limit)" if truncated else ""
        if is_time:
            first, last = rows[0], rows[-1]
            trend = ""
            if len(valued) >= 2 and _num(valued[-2][value_idx]) and valued[-2][value_idx]:
                prev = valued[-2][value_idx]
                change = (valued[-1][value_idx] - prev) / prev * 100
                trend = f" ({'up' if change >= 0 else 'down'} {abs(change):.1f}% on the previous period)"
            ans = (f"Across {n} periods from {first[label_idx]} to {last[label_idx]}{filt}, the {vname} ranged from "
                   f"{fmt(lo[value_idx], vcol)} ({lo[label_idx]}) to {fmt(hi[value_idx], vcol)} ({hi[label_idx]}). "
                   f"The latest period, {valued[-1][label_idx]}, had {fmt(valued[-1][value_idx], vcol)}{trend}.")
            return {"answer": ans + more, "kpi": None}
        low_first = (sort == ("value", "ASC")) or (sort is None and bool(LOW_FIRST_RE.search(q)))
        lead, other = (lo, hi) if low_first else (hi, lo)
        lead_word, other_word = ("lowest", "highest") if low_first else ("highest", "lowest")
        group_word = _human(lcol)
        if WHICH_RE.search(q) and not low_first and n > 1:
            ans = (f"{lead[label_idx]} has the {lead_word} {vname} ({fmt(lead[value_idx], vcol)}) among {n} "
                   f"{group_word} groups{filt}.")
        else:
            ans = (f"Across {n} {group_word} groups{filt}, {lead[label_idx]} has the {lead_word} {vname} "
                   f"({fmt(lead[value_idx], vcol)})")
            if n > 2:
                second = sorted(valued, key=lambda r: r[value_idx], reverse=not low_first)[1]
                ans += f", followed by {second[label_idx]} ({fmt(second[value_idx], vcol)})"
            ans += f"; {other[label_idx]} has the {other_word} ({fmt(other[value_idx], vcol)})."
        if sort and sort[0] in {"value", "label"}:
            ans += (" Results are sorted " + ("alphabetically " if sort[0] == "label" else f"by {vname} ")
                    + ("ascending." if sort[1] == "ASC" else "descending."))
        limit = _limit(tree)
        complete = not truncated and (limit is None or n < limit)
        if (vcol.lower().startswith("count") or vcol in {"count", "patients"}) and complete:
            ans += f" Total across all groups: {fmt(sum(r[value_idx] for r in valued))}."
        elif not complete and not truncated:
            ans += f" Only the first {n} groups were requested."
        return {"answer": ans + more, "kpi": None}

    # ---- listings ----------------------------------------------------------------------------
    if truncated:
        return {"answer": f"Showing the first {n:,} matching records from {entity}{filt}; more records match "
                          "than can be shown at once.", "kpi": None}
    return {"answer": f"Found {n:,} record{'s' if n != 1 else ''} from {entity}{filt}.", "kpi": None}
