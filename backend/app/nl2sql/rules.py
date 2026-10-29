"""Rule-based, schema-aware fallback for natural-language questions.

This is NOT an AI model. It recognises a limited set of question shapes and builds SQL from
the introspected schema:

* counts            "how many emergency admissions in 2025"
* group-bys         "encounters by department", "appointments per booking channel"
* aggregates        "average length of stay by admission type", "total net amount by payment status"
* top-N             "top 5 diagnoses", "most common presenting problems"
* time trends       "monthly encounters", "admissions per year"
* simple listings   "list equipment out of service"
* numeric filters   "admissions with length of stay over 10 days"

Filters use categorical values that actually occur in the database. When a question cannot
be mapped confidently the engine returns ``None`` rather than guessing.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field

from app.db.hospital import SchemaCatalog, TableInfo
from app.nl2sql.schema_index import (STOPWORDS, TABLE_SYNONYMS, LinkResult, column_phrases, normalize,
                                     phrase_in)
from app.security.permissions import DataPolicy

NUMERIC = {"INTEGER", "REAL", "NUMERIC", "FLOAT", "DOUBLE"}
GENERIC_VALUES = {"other", "new", "no", "yes", "unknown", "not applicable", "none documented", "none recorded",
                  "none identified", "not available", "self pay"}

GROUP_RE = re.compile(
    r"\b(?:grouped by|broken down by|breakdown by|split by|by|per|for each|for every|across|each)\s+"
    r"([a-z0-9 \-]+?)(?=\s+(?:in|for|where|with|during|from|over|since|and|order|sorted|that|who|which|last|this)\b|$)")
TOP_RE = re.compile(r"\b(?:top|first|highest|largest|biggest|lowest|smallest|bottom)\s+(\d{1,3})\b")
YEAR_RE = re.compile(r"\b(?:in|during|for|of|year)\s+(20\d\d)\b")
LAST_DAYS_RE = re.compile(r"\b(?:last|past|previous)\s+(\d{1,4})\s+(day|days|week|weeks|month|months)\b")
CMP_RE = re.compile(r"\b(more than|greater than|over|above|at least|exceeding|less than|fewer than|under|below|at most)"
                    r"\s+(\d+(?:\.\d+)?)\b")
CMP_OPS = {"more than": ">", "greater than": ">", "over": ">", "above": ">", "exceeding": ">", "at least": ">=",
           "less than": "<", "fewer than": "<", "under": "<", "below": "<", "at most": "<="}

AGG_WORDS = [
    (r"\b(average|avg|mean)\b", "AVG"),
    (r"\b(total|sum of|sum)\b", "SUM"),
    (r"\b(maximum|max|highest|longest|largest)\b", "MAX"),
    (r"\b(minimum|min|lowest|shortest|smallest)\b", "MIN"),
]
COUNT_RE = re.compile(r"\b(how many|count|number of|no of|volume|frequency|distribution|breakdown|how often)\b")
TREND_RE = re.compile(r"\b(monthly|per month|by month|each month|trend|over time)\b")
YEARLY_RE = re.compile(r"\b(yearly|annual|annually|per year|by year|each year)\b")
TOPWORD_RE = re.compile(r"\b(top|most common|most frequent|most|leading|commonest)\b")
LEASTWORD_RE = re.compile(r"\b(least common|least frequent|least|rarest|fewest)\b")
LIST_RE = re.compile(r"\b(list|show|display|which|find|get)\b")
MIN_TABLE_SCORE = 1.5
RATE_RE = re.compile(r"(\b(rate|rates|percentage|percent|proportion|share|ratio)\b|%)")

# Preferred date column per table when a time filter or trend is requested.
PREFERRED_DATE = {
    "encounters": "arrival_datetime", "admissions": "admission_datetime", "appointments": "appointment_datetime",
    "emergency_visits": "arrival_datetime", "invoices": "invoice_date", "payments": "payment_datetime",
    "lab_orders": "ordered_at", "lab_results": "resulted_at", "surgeries": "scheduled_start",
    "insurance_claims": "claim_submitted_date", "prescriptions": "prescribed_at", "referrals": "referral_date",
    "patient_feedback": "submitted_date", "observations": "observed_at", "radiology_studies": "performed_at",
}


@dataclass
class RulePlan:
    sql: str
    interpretation: list[str] = field(default_factory=list)
    # Words in the question the plan did not account for. Non-empty => low confidence,
    # because the rule engine may have ignored part of what was asked.
    uncovered: list[str] = field(default_factory=list)

    @property
    def confident(self) -> bool:
        return not self.uncovered


# Words the rule grammar itself consumes (question scaffolding, aggregates, time words).
GRAMMAR_WORDS = set("""
how many much count counts number numbers of no total totals sum average avg mean median maximum max minimum min
highest lowest longest shortest largest smallest biggest top first bottom most least common frequent commonest rarest
fewest leading list show display which what find get give me all the a an by per for each every across grouped broken
down breakdown split in during from over since and order sorted that who were was is are there with this year years
yearly annual annually month months monthly trend time last past previous day days week weeks distribution volume
frequency often more than greater above at exceeding less fewer under below have has had do does did records record
rows row data overall value values level levels distinct unique please tell can you rate rates percentage percent
proportion share ratio
""".split())


def _uncovered_words(q: str, covered_phrases: list[str]) -> list[str]:
    text = f" {q} "
    for ph in sorted({p for p in covered_phrases if p}, key=len, reverse=True):
        for v in sorted({ph, ph + "s", ph + "es", ph[:-1] + "ies" if ph.endswith("y") else ph}, key=len,
                        reverse=True):
            text = re.sub(rf"(?<![a-z0-9]){re.escape(v)}(?![a-z0-9])", " ", text)
    words = [w for w in re.findall(r"[a-z][a-z\-]*", text) if w not in GRAMMAR_WORDS and w not in STOPWORDS]
    return [w for w in words if len(w) > 2]


def _lit(v) -> str:
    return "'" + str(v).replace("'", "''") + "'"


def _q(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def _label_column(t: TableInfo, policy: DataPolicy) -> str | None:
    for c in t.columns:
        if c.type == "TEXT" and ("name" in c.name) and policy.can_read_column(t.name, c.name) \
                and c.name not in {"first_name", "last_name"}:
            return c.name
    return None


def _date_column(t: TableInfo) -> str | None:
    pref = PREFERRED_DATE.get(t.name)
    if pref and t.column(pref):
        return pref
    dates = [c for c in t.date_columns if c != "date_of_birth"]
    return dates[0] if dates else None


def _find_join_path(start: str, catalog: SchemaCatalog, policy: DataPolicy, predicate, max_hops: int = 2):
    """BFS over FK candidates. Returns list of (from_table, from_col, to_table, to_col) or None."""
    queue = deque([(start, [])])
    seen = {start}
    while queue:
        tname, path = queue.popleft()
        if path and predicate(catalog.get(tname)):
            return path
        if len(path) >= max_hops:
            continue
        t = catalog.get(tname)
        for c in t.columns:
            if c.references and c.references[0] not in seen and policy.can_read_table(c.references[0]) \
                    and policy.can_read_column(t.name, c.name):
                seen.add(c.references[0])
                queue.append((c.references[0], path + [(t.name, c.name, c.references[0], c.references[1])]))
    return None


class _Builder:
    def __init__(self, main: TableInfo, catalog: SchemaCatalog, policy: DataPolicy):
        self.main = main
        self.catalog = catalog
        self.policy = policy
        self.alias = {main.name: "t0"}
        self.joins: list[str] = []

    def ref(self, table: str, column: str) -> str:
        return f"{self.alias[table]}.{_q(column)}"

    def add_path(self, path) -> None:
        for frm, fcol, to, tcol in path:
            if to in self.alias:
                continue
            self.alias[to] = f"t{len(self.alias)}"
            self.joins.append(f"LEFT JOIN {_q(to)} {self.alias[to]} ON {self.ref(to, tcol)} = {self.ref(frm, fcol)}")

    def from_clause(self) -> str:
        return " ".join([f"FROM {_q(self.main.name)} t0"] + self.joins)


def _match_column(phrase: str, t: TableInfo, policy: DataPolicy, numeric: bool | None = None) -> str | None:
    best, best_len = None, 0
    for c in t.columns:
        if not policy.can_read_column(t.name, c.name):
            continue
        if numeric is True and (c.type not in NUMERIC or c.name.endswith("_id")):
            continue
        if numeric is False and c.type in NUMERIC:
            continue
        for ph in column_phrases(c.name):
            if ph in STOPWORDS or len(ph) < 2:
                continue
            if phrase_in(ph, phrase) and len(ph) > best_len:
                best, best_len = c.name, len(ph)
    return best


def _pick_main_table(q_wo_group: str, link: LinkResult, catalog: SchemaCatalog, group_phrase: str | None):
    ranked = link.ranked_tables()
    if not ranked:
        return None, False
    # Score again on the question without the group phrase so "encounters by department" picks encounters.
    scores = dict(link.table_scores)
    if group_phrase:
        for t in ranked:
            name = t.replace("_", " ")
            if phrase_in(name.rstrip("s"), group_phrase) and not phrase_in(name.rstrip("s"), q_wo_group):
                scores[t] = scores[t] * 0.3
    ordered = sorted(scores, key=lambda t: -scores[t])
    main = ordered[0]
    if scores[main] < MIN_TABLE_SCORE:
        return None, False  # no table is clearly named; do not guess one from a generic column like "status"
    distinct_patients = False
    if main == "patients" and len(ordered) > 1:
        second = ordered[1]
        st = catalog.get(second)
        if st and st.column("patient_id") and scores[second] >= 3:
            main, distinct_patients = second, True
    elif main != "patients" and "patients" in scores and catalog.get(main).column("patient_id") \
            and re.search(r"\bhow many (distinct |unique )?patients\b", q_wo_group):
        distinct_patients = True
    return catalog.get(main), distinct_patients


def generate_rules(question: str, catalog: SchemaCatalog, policy: DataPolicy, link: LinkResult,
                   examples: list[tuple[str, str]] | None = None) -> RulePlan | None:
    plan, builder = _generate(question, catalog, policy, link, examples)
    if plan is None or builder is None:
        return plan
    # Confidence: every content word must be explained by a table, column, value or grammar word.
    covered: list[str] = []
    for tname in builder.alias:
        t = catalog.get(tname)
        covered.append(tname.replace("_", " "))
        covered.append(tname.replace("_", " ").rstrip("s"))
        covered.extend(TABLE_SYNONYMS.get(tname, []))
        for c in t.columns:
            covered.extend(column_phrases(c.name))
    covered.extend(normalize(str(vm.value)) for vm in link.value_matches)
    plan.uncovered = _uncovered_words(normalize(question), covered)
    return plan


def _generate(question: str, catalog: SchemaCatalog, policy: DataPolicy, link: LinkResult,
              examples: list[tuple[str, str]] | None = None) -> tuple[RulePlan | None, "_Builder | None"]:
    q = normalize(question)

    # 1. Exact/near-exact match to a supplied text2sql example.
    for ex_q, ex_sql in examples or []:
        a, b = set(normalize(ex_q).split()) - STOPWORDS, set(q.split()) - STOPWORDS
        if a and a == b:
            return RulePlan(sql=ex_sql.rstrip(";"), interpretation=[f"Matched supplied example: '{ex_q}'"]), None

    group_m = GROUP_RE.search(q)
    group_phrase = group_m.group(1).strip() if group_m else None
    if group_phrase and group_phrase in {"status", "type"}:
        pass
    q_wo_group = (q[: group_m.start()] + " " + q[group_m.end():]).strip() if group_m else q

    main, distinct_patients = _pick_main_table(q_wo_group, link, catalog, group_phrase)
    if main is None:
        return None, None
    b = _Builder(main, catalog, policy)
    notes = [f"Main table: {main.name}"]

    # 2. Aggregate and measure.
    agg = None
    for pat, name in AGG_WORDS:
        if re.search(pat, q_wo_group):
            agg = name
            break
    measure = None
    if agg:
        measure = _match_column(q_wo_group, main, policy, numeric=True)
        if not measure:
            if agg in {"MAX", "MIN"}:
                agg = None  # "highest number of ..." style; treat as count/top
            else:
                return None, None
    is_count = bool(COUNT_RE.search(q)) or distinct_patients
    top_m = TOP_RE.search(q)
    top_word = TOPWORD_RE.search(q)
    least_word = LEASTWORD_RE.search(q)

    # 3. Grouping.
    group_expr = group_label = None
    date_col = _date_column(main)
    if YEARLY_RE.search(q) and date_col:
        group_expr, group_label = f"substr({b.ref(main.name, date_col)}, 1, 4)", "year"
    elif TREND_RE.search(q) and date_col:
        group_expr, group_label = f"substr({b.ref(main.name, date_col)}, 1, 7)", "month"
    elif group_phrase:
        if re.fullmatch(r"(month|months)", group_phrase) and date_col:
            group_expr, group_label = f"substr({b.ref(main.name, date_col)}, 1, 7)", "month"
        elif re.fullmatch(r"(year|years)", group_phrase) and date_col:
            group_expr, group_label = f"substr({b.ref(main.name, date_col)}, 1, 4)", "year"
        else:
            col = _match_column(group_phrase, main, policy, numeric=False)
            if col and not main.column(col).references:
                group_expr, group_label = b.ref(main.name, col), col
            else:
                def by_name(t):
                    if t is None:
                        return False
                    name = t.name.replace("_", " ")
                    return phrase_in(name.rstrip("s"), group_phrase) or phrase_in(name, group_phrase)

                def by_column(t):
                    if t is None:
                        return False
                    col_ = _match_column(group_phrase, t, policy, numeric=False)
                    return col_ is not None and not col_.endswith("_id")

                # Prefer a table whose name matches ("by department" -> departments), then a column match.
                path = (_find_join_path(main.name, catalog, policy, by_name)
                        or _find_join_path(main.name, catalog, policy, by_column))
                if path:
                    b.add_path(path)
                    target = catalog.get(path[-1][2])
                    tcol = _match_column(group_phrase, target, policy, numeric=False)
                    if not tcol or tcol.endswith("_id"):
                        tcol = _label_column(target, policy) or path[-1][3]
                    group_expr, group_label = b.ref(target.name, tcol), tcol
                    notes.append(f"Joined {' -> '.join([main.name] + [p[2] for p in path])} for labels")
                elif col:
                    group_expr, group_label = b.ref(main.name, col), col
                else:
                    return None, None
    elif (top_m or top_word or least_word) and not agg:
        # "top 5 diagnoses" -> group by the entity's label (joining a catalog if needed).
        col = None
        for c in main.columns:
            if c.references and policy.can_read_column(main.name, c.name):
                target = catalog.get(c.references[0])
                lbl = _label_column(target, policy) if target else None
                if lbl and (phrase_in(target.name.replace("_", " ").replace(" catalog", ""), q) or
                            phrase_in(lbl.replace("_", " "), q) or target.name.endswith("_catalog")):
                    b.add_path([(main.name, c.name, target.name, c.references[1])])
                    group_expr, group_label = b.ref(target.name, lbl), lbl
                    break
        if not group_expr:
            col = _match_column(q_wo_group, main, policy, numeric=False) or _label_column(main, policy)
            if col and not col.endswith("_id"):
                group_expr, group_label = b.ref(main.name, col), col
        if not group_expr:
            return None, None
    # 4. Filters.
    where: list[str] = []
    by_column: dict[str, list[str]] = {}
    for vm in link.value_matches:
        if vm.table != main.name or not policy.can_read_column(vm.table, vm.column):
            continue
        vn = normalize(str(vm.value))
        if vn in GENERIC_VALUES:
            continue
        if group_phrase and phrase_in(vn, group_phrase) and not phrase_in(vn, q_wo_group):
            continue
        if group_label == vm.column:
            continue
        by_column.setdefault(vm.column, [])
        if vm.value not in by_column[vm.column]:
            by_column[vm.column].append(vm.value)
    # "no-show rate", "percentage of emergency admissions": the matched value becomes the numerator.
    rate = None
    if RATE_RE.search(q) and by_column:
        rate_col = next(iter(by_column))
        rate_vals = by_column.pop(rate_col)
        rate_vals = [v for v in rate_vals if not any(v != o and normalize(v) in normalize(o) for o in rate_vals)]
        cond = " OR ".join(f"{b.ref(main.name, rate_col)} = {_lit(v)}" for v in rate_vals)
        alias = "pct_" + re.sub(r"[^a-z0-9]+", "_", normalize(rate_vals[0])).strip("_")
        rate = (f"ROUND(100.0 * SUM(CASE WHEN {cond} THEN 1 ELSE 0 END) / COUNT(*), 2)", alias)
        notes.append(f"Measure: percentage of rows where {rate_col} = {' or '.join(rate_vals)}")
    # Drop values that are substrings of a longer matched value in the same column ("Paid" vs "Partially paid").
    for col, vals in by_column.items():
        vals = [v for v in vals if not any(v != o and normalize(v) in normalize(o) for o in vals)]
        ref = b.ref(main.name, col)
        where.append(f"{ref} = {_lit(vals[0])}" if len(vals) == 1 else f"{ref} IN ({', '.join(map(_lit, vals))})")
        notes.append(f"Filter: {col} = {' or '.join(vals)}")

    year = YEAR_RE.search(q)
    if year and date_col:
        where.append(f"substr({b.ref(main.name, date_col)}, 1, 4) = {_lit(year.group(1))}")
        notes.append(f"Filter: {date_col} in {year.group(1)}")
    last = LAST_DAYS_RE.search(q)
    if last and date_col:
        n, unit = int(last.group(1)), last.group(2)
        days = n * (7 if unit.startswith("week") else 30 if unit.startswith("month") else 1)
        where.append(f"date({b.ref(main.name, date_col)}) >= date('now', '-{days} days')")
        notes.append(f"Filter: {date_col} within the last {days} days (relative to today)")
    if re.search(r"\bthis year\b", q) and date_col:
        where.append(f"substr({b.ref(main.name, date_col)}, 1, 4) = strftime('%Y', 'now')")
        notes.append(f"Filter: {date_col} in the current year")
    cmp = CMP_RE.search(q)
    if cmp:
        num_col = _match_column(q[cmp.end(): cmp.end() + 40] + " " + q_wo_group, main, policy, numeric=True)
        if num_col:
            where.append(f"{b.ref(main.name, num_col)} {CMP_OPS[cmp.group(1)]} {cmp.group(2)}")
            notes.append(f"Filter: {num_col} {CMP_OPS[cmp.group(1)]} {cmp.group(2)}")

    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    count_expr = "COUNT(DISTINCT t0.\"patient_id\")" if distinct_patients else "COUNT(*)"
    count_alias = "patients" if distinct_patients else "count"

    # 5. Assemble.
    if rate:
        value, alias = rate
        if group_expr:
            notes.append(f"Grouped by: {group_label}")
            order = f"ORDER BY {_q(group_label)}" if group_label in {"month", "year"} else f"ORDER BY {_q(alias)} DESC"
            sql = (f"SELECT {group_expr} AS {_q(group_label)}, {value} AS {_q(alias)}, COUNT(*) AS \"total\" "
                   f"{b.from_clause()}{where_sql} GROUP BY {group_expr} {order}")
        else:
            sql = f"SELECT {value} AS {_q(alias)}, COUNT(*) AS \"total\" {b.from_clause()}{where_sql}"
        return RulePlan(sql=sql, interpretation=notes), b

    if group_expr:
        if agg and measure:
            value = f"ROUND({agg}({b.ref(main.name, measure)}), 2)" if agg == "AVG" else f"{agg}({b.ref(main.name, measure)})"
            alias = f"{agg.lower()}_{measure}"
            notes.append(f"Measure: {agg}({measure})")
        else:
            value, alias = count_expr, count_alias
            notes.append("Measure: " + ("distinct patients" if distinct_patients else "row count"))
        notes.append(f"Grouped by: {group_label}")
        if group_label in {"month", "year"}:
            order = f"ORDER BY {_q(group_label)}"
            limit = ""
        else:
            direction = "ASC" if least_word and not top_word else "DESC"
            order = f"ORDER BY {_q(alias)} {direction}"
            n = int(top_m.group(1)) if top_m else (10 if (top_word or least_word) else None)
            limit = f" LIMIT {n}" if n else ""
        sql = (f"SELECT {group_expr} AS {_q(group_label)}, {value} AS {_q(alias)} {b.from_clause()}{where_sql}"
               f" GROUP BY {group_expr} {order}{limit}")
        return RulePlan(sql=sql, interpretation=notes), b

    if agg and measure:
        value = f"ROUND({agg}({b.ref(main.name, measure)}), 2)" if agg == "AVG" else f"{agg}({b.ref(main.name, measure)})"
        notes.append(f"Measure: {agg}({measure})")
        return RulePlan(sql=f"SELECT {value} AS {_q(agg.lower() + '_' + measure)} {b.from_clause()}{where_sql}",
                        interpretation=notes), b
    if is_count:
        notes.append("Measure: " + ("distinct patients" if distinct_patients else "row count"))
        return RulePlan(sql=f"SELECT {count_expr} AS {_q(count_alias)} {b.from_clause()}{where_sql}",
                        interpretation=notes), b
    if LIST_RE.search(q) or where:
        cols = [b.ref(main.name, c.name) for c in main.columns if policy.can_read_column(main.name, c.name)]
        n = int(top_m.group(1)) if top_m else 50
        notes.append(f"Listing up to {n} records")
        order = f" ORDER BY {b.ref(main.name, date_col)} DESC" if date_col else ""
        return RulePlan(sql=f"SELECT {', '.join(cols)} {b.from_clause()}{where_sql}{order} LIMIT {n}",
                        interpretation=notes), b
    return None, None
