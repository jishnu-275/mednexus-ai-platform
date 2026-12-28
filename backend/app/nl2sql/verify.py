"""Semantic verification: does the SQL (and the rows it returned) match what was asked?

SQL that executes is not necessarily SQL that answers the question. Two layers of checks:

* ``check_sql``  – before execution, the parsed SQL is compared with what the question asked for:
  ORDER BY columns/directions, LIMIT, aggregate functions, grouping and comparison operators.
  A mismatch rejects the SQL (the model is asked again; the rule engine never gets this far wrong
  by construction, but is checked all the same).
* ``check_rows`` – after execution, the *returned rows* are checked to really be in the requested
  order and within the requested limit.

Each check reports ``pass``, ``fail`` or ``skip`` (not applicable / cannot be established).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from app.nl2sql.rules import CMP_OPS, CMP_RE, GROUP_RE, TOP_RE
from app.nl2sql.sorting import SortIntent

PASS, FAIL, SKIP = "pass", "fail", "skip"


@dataclass
class Check:
    name: str
    status: str
    detail: str

    def to_dict(self) -> dict:
        return {"name": self.name, "status": self.status, "detail": self.detail}


def _parse(sql: str):
    try:
        return sqlglot.parse_one(sql, read="sqlite")
    except SqlglotError:
        return None


def order_terms(sql: str) -> list[tuple[str, str]]:
    """Outer ORDER BY as [(expression text, ASC|DESC)]."""
    tree = _parse(sql)
    order = tree.args.get("order") if tree is not None else None
    if not order:
        return []
    out = []
    for term in order.expressions:
        name = term.this.name if isinstance(term.this, exp.Column) else term.this.sql(dialect="sqlite")
        out.append((name.strip('"').lower(), "DESC" if term.args.get("desc") else "ASC"))
    return out


def outer_limit(sql: str) -> int | None:
    tree = _parse(sql)
    lim = tree.args.get("limit") if tree is not None else None
    try:
        return int(lim.expression.this) if lim is not None and lim.expression is not None else None
    except (AttributeError, TypeError, ValueError):
        return None


def _expected_direction(intent: SortIntent, sql_expr: str) -> str:
    """'oldest first' is ascending on a date (or date of birth) but descending on an age."""
    if intent.age_word:
        on_age = bool(re.search(r"\bage\b", sql_expr)) and "birth" not in sql_expr
        if on_age:
            return "DESC" if intent.age_word == "oldest" else "ASC"
        return "ASC" if intent.age_word == "oldest" else "DESC"
    return intent.direction


def check_sort(sql: str, intents: list[SortIntent], expected: list[tuple[str, str]] | None = None) -> Check:
    """``expected`` is the rule plan's own ORDER BY (exact). Without it, the sort instructions parsed
    from the question are compared, in order, with the SQL's ORDER BY directions."""
    got = order_terms(sql)
    if expected is not None:
        if not expected:
            return Check("sorting", SKIP, "No ordering was requested or planned.")
        want = [d for _, d in expected]
        have = [d for _, d in got[: len(want)]]
        if have != want:
            return Check("sorting", FAIL, f"Planned order {expected} but the SQL orders {got or 'nothing'}.")
        return Check("sorting", PASS, "ORDER BY matches the interpreted sort instructions: "
                     + ", ".join(f"{c} {d}" for c, d in expected) + ".")
    explicit = [i for i in intents if i.explicit]
    if not explicit:
        return Check("sorting", SKIP, "The question does not ask for a particular order.")
    if len({i.direction for i in explicit}) > 1 and all(i.column_phrase is None for i in explicit) \
            and len({i.target for i in explicit}) == 1:
        return Check("sorting", SKIP, "The question contains conflicting sort directions.")
    if not got:
        want = "ascending" if explicit[0].direction == "ASC" else "descending"
        return Check("sorting", FAIL, f"The question asks for {want} order but the SQL has no ORDER BY.")
    for idx, intent in enumerate(explicit):
        if idx >= len(got):
            if intent.column_phrase:
                return Check("sorting", FAIL, f"The question sorts by {len(explicit)} columns but the SQL orders by "
                                              f"{len(got)}.")
            break
        want = _expected_direction(intent, got[idx][0])
        if got[idx][1] != want:
            return Check("sorting", FAIL,
                         f"The question asks for {'ascending' if want == 'ASC' else 'descending'} order "
                         f"('{intent.phrase}') but the SQL sorts {got[idx][0]} "
                         f"{'ascending' if got[idx][1] == 'ASC' else 'descending'}.")
    return Check("sorting", PASS, "ORDER BY direction matches the question: "
                 + ", ".join(f"{c} {d}" for c, d in got[: len(explicit)]) + ".")


def check_limit(sql: str, q: str, expected: int | None = None, max_rows: int | None = None) -> Check:
    want = expected
    if want is None:
        m = TOP_RE.search(q)
        want = int(m.group(1)) if m else None
    if want is None:
        return Check("limit", SKIP, "No row limit was requested.")
    got = outer_limit(sql)
    if got is None or (max_rows is not None and got == max_rows + 1 and want != got):
        return Check("limit", FAIL, f"The question asks for {want} rows but the SQL has no LIMIT {want}.")
    if got != want:
        return Check("limit", FAIL, f"The question asks for {want} rows but the SQL uses LIMIT {got}.")
    return Check("limit", PASS, f"LIMIT {want} matches the question.")


_AGG_QUESTION = [(r"\b(average|avg|mean)\b", {"avg"}, "an average"),
                 (r"\b(total|sum)\b", {"sum", "count", "total"}, "a total"),
                 (r"\b(how many|count|number of)\b", {"count", "sum"}, "a count")]


def check_aggregate(sql: str, q: str) -> Check:
    tree = _parse(sql)
    if tree is None:
        return Check("aggregation", SKIP, "SQL could not be inspected.")
    funcs = {type(a).__name__.lower() for a in tree.find_all(exp.AggFunc)}
    for pat, accepted, label in _AGG_QUESTION:
        if re.search(pat, q):
            if not (funcs & accepted):
                return Check("aggregation", FAIL, f"The question asks for {label} but the SQL computes "
                                                  f"{', '.join(sorted(funcs)).upper() or 'no aggregate'}.")
            return Check("aggregation", PASS, f"The SQL computes {label} ({', '.join(sorted(funcs & accepted)).upper()}).")
    return Check("aggregation", SKIP, "No aggregate was requested explicitly.")


def check_grouping(sql: str, q: str) -> Check:
    tree = _parse(sql)
    if tree is None or not GROUP_RE.search(q):
        return Check("grouping", SKIP, "No grouping was requested explicitly.")
    select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    if any(s.args.get("group") for s in tree.find_all(exp.Select)) or tree.find(exp.Window) is not None \
            or (select is not None and select.args.get("distinct")):
        return Check("grouping", PASS, "The SQL groups the rows as the question asks.")
    if tree.find(exp.AggFunc) is None:
        return Check("grouping", SKIP, "The question may list rows by a column rather than group them.")
    return Check("grouping", FAIL, "The question asks for a breakdown ('by …') but the SQL has no GROUP BY.")


def check_comparisons(sql: str, q: str) -> Check:
    """Each "more than N" / "under N" in the question should appear as a comparison in that direction."""
    tree = _parse(sql)
    wanted = [(CMP_OPS[m.group("op")], m.group("n"), m.group(0)) for m in CMP_RE.finditer(q) if not m.group("not")]
    if tree is None or not wanted:
        return Check("filters", SKIP, "No numeric comparison was requested.")
    found = 0
    for op, n, phrase in wanted:
        value = float(n)
        matched = None
        for node in tree.find_all(exp.GT, exp.GTE, exp.LT, exp.LTE, exp.EQ, exp.NEQ):
            lit_right = isinstance(node.right, exp.Literal) and node.right.is_number and float(node.right.this) == value
            lit_left = isinstance(node.left, exp.Literal) and node.left.is_number and float(node.left.this) == value
            if not (lit_right or lit_left):
                continue
            cls = type(node)
            if lit_left:   # "50 < age" is the same as "age > 50"
                cls = {exp.GT: exp.LT, exp.GTE: exp.LTE, exp.LT: exp.GT, exp.LTE: exp.GTE}.get(cls, cls)
            matched = cls
            break
        if matched is None:
            continue   # the value may be expressed differently (e.g. a date offset): cannot be established
        found += 1
        ok = {">": (exp.GT, exp.GTE), ">=": (exp.GTE, exp.GT), "<": (exp.LT, exp.LTE), "<=": (exp.LTE, exp.LT),
              "=": (exp.EQ,), "!=": (exp.NEQ,)}[op]
        if matched not in ok:
            return Check("filters", FAIL, f"'{phrase.strip()}' asks for {op} {n} but the SQL compares the other way.")
    if found == 0:
        # The value may legitimately appear inside another expression ("date('now', '-60 years')"), but a
        # number the question asks about that appears nowhere in the SQL means the condition was dropped.
        text = tree.sql(dialect="sqlite")
        missing = [phrase.strip() for _op, n, phrase in wanted
                   if not re.search(rf"(?<![\d.]){re.escape(n)}(?![\d])", text)]
        if missing:
            return Check("filters", FAIL, f"The SQL does not use the value in '{missing[0]}' at all.")
        return Check("filters", SKIP, "The comparison values are not literal numbers in the SQL, so they could "
                                      "not be cross-checked.")
    return Check("filters", PASS, f"{found} numeric comparison(s) in the SQL match the question.")


QUALIFIER_RE = re.compile(
    r"\b(low|high|critical|abnormal|overdue|expired|expiring|pending|active|inactive|severe|cancel+ed|completed|"
    r"failed|rejected|approved|unpaid|paid|out of stock|out of service|occupied|available|missing|female|male|"
    r"emergency|without|with no|excluding)\b")   # numeric comparisons are checked by check_comparisons


def check_condition_present(sql: str, q: str) -> Check:
    """A question that narrows the rows ("low stock medicines", "critical results") needs a WHERE/HAVING/
    JOIN-filter somewhere. A model that drops the condition returns every row — the wrong answer."""
    tree = _parse(sql)
    m = QUALIFIER_RE.search(q)
    if tree is None or not m:
        return Check("conditions", SKIP, "The question does not obviously restrict the rows.")
    if any(s.args.get("where") or s.args.get("having") for s in tree.find_all(exp.Select)) \
            or any(j.args.get("on") and j.args["on"].find(exp.Literal) for j in tree.find_all(exp.Join)) \
            or tree.find(exp.Case) is not None or tree.find(exp.If) is not None:   # conditional aggregate / rate
        return Check("conditions", PASS, f"The SQL applies a condition (the question says '{m.group(0)}').")
    return Check("conditions", FAIL, f"The question restricts the rows ('{m.group(0)}') but the SQL has no "
                                     "WHERE or HAVING condition, so it would return every row.")


def check_sql(sql: str, q: str, intents: list[SortIntent], *, expected_order: list[tuple[str, str]] | None = None,
              expected_limit: int | None = None, from_plan: bool = False, max_rows: int | None = None) -> list[Check]:
    checks = [check_sort(sql, intents, expected_order if from_plan else None)]
    if from_plan:
        checks.append(check_limit(sql, q, expected_limit, max_rows) if expected_limit is not None
                      else Check("limit", SKIP, "No row limit was requested."))
    else:
        checks += [check_limit(sql, q, None, max_rows), check_aggregate(sql, q), check_grouping(sql, q),
                   check_comparisons(sql, q), check_condition_present(sql, q)]
    return checks


def _key(v):
    """SQLite ordering across storage classes: NULL < numbers < text."""
    if v is None:
        return (0, 0, "")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return (1, v, "")
    return (2, 0, str(v))


def check_rows(sql: str, columns: list[str], rows: list[list], expected_limit: int | None = None) -> list[Check]:
    """Verify the returned rows really are in ORDER BY order and within the limit."""
    out: list[Check] = []
    terms = order_terms(sql)
    lower = [c.lower() for c in columns]
    usable: list[tuple[int, str]] = []
    for name, direction in terms:
        if name in lower:
            usable.append((lower.index(name), direction))
        else:
            break   # ordered by an expression that is not a result column: later terms cannot be checked either
    if not terms:
        out.append(Check("result order", SKIP, "The query has no ORDER BY."))
    elif not usable:
        out.append(Check("result order", SKIP, "The rows are ordered by a value that is not shown in the result."))
    else:
        bad = None
        for i in range(1, len(rows)):
            a, b = rows[i - 1], rows[i]
            for idx, direction in usable:
                ka, kb = _key(a[idx]), _key(b[idx])
                if ka == kb:
                    continue
                if (ka > kb) if direction == "ASC" else (ka < kb):
                    bad = (i, columns[idx], direction)
                break
            if bad:
                break
        if bad:
            out.append(Check("result order", FAIL, f"Row {bad[0] + 1} is out of order for {bad[1]} {bad[2]}."))
        else:
            out.append(Check("result order", PASS, f"The {len(rows):,} returned rows are in the requested order ("
                             + ", ".join(f"{columns[i]} {d}" for i, d in usable) + ")."))
    if expected_limit is not None:
        ok = len(rows) <= expected_limit
        out.append(Check("result size", PASS if ok else FAIL,
                         f"{len(rows)} rows returned for a requested limit of {expected_limit}."))
    return out


def overall(checks: list[Check]) -> str:
    if any(c.status == FAIL for c in checks):
        return "failed"
    return "verified" if any(c.status == PASS for c in checks) else "nothing_to_verify"
