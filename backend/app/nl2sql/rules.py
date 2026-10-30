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
    r"([a-z0-9 \-]+?)(?=\s+(?:in|for|where|with|during|from|over|since|and|order|sorted|that|who|which|last|this|"
    r"excluding|exclude|except|without|not|other|apart|between|before|after|or)\b|$)")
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
    # Instructions recognised but not applicable/contradictory ("ascending" and "descending").
    issues: list[str] = field(default_factory=list)
    conflict: bool = False  # contradictory instructions: ask the user rather than guess
    covered_phrases: list[str] = field(default_factory=list)
    sort: tuple[str, str] | None = None  # (target, direction) actually applied

    @property
    def confident(self) -> bool:
        return not self.uncovered and not self.issues


# --------------------------------------------------------------------------- sort intent
# (regex, target, direction). target: "value" = the measure (count/average/...), "label" = the
# grouping category, "time" = chronological. Reverse/longer phrases are listed first.
SORT_PATTERNS: list[tuple[str, str, str]] = [
    (r"reverse alphabetical(?:ly)?(?: order)?|z to a|z-a", "label", "DESC"),
    (r"alphabetical(?:ly)?(?: order)?|a to z|a-z", "label", "ASC"),
    (r"reverse chronological(?:ly)?(?: order)?|latest first|newest first|most recent first", "time", "DESC"),
    (r"chronological(?:ly)?(?: order)?|earliest first|oldest first", "time", "ASC"),
    (r"(?:in )?ascending(?: order)?|\basc\b|lowest to highest|smallest to largest|least to most|low to high|"
     r"increasing(?: order)?", "value", "ASC"),
    (r"(?:in )?descending(?: order)?|\bdesc\b|highest to lowest|largest to smallest|most to least|high to low|"
     r"decreasing(?: order)?", "value", "DESC"),
]
SORT_BY_RE = re.compile(r"\b(?:sorted|sort|ordered|order|rank|ranked)\s+(?:them\s+)?by\s+([a-z0-9 \-]+?)"
                        r"(?=\s+(?:ascending|descending|asc|desc|in|from|with|and|then|alphabetical|lowest|highest)\b|$)")


@dataclass
class SortIntent:
    target: str
    direction: str
    phrase: str
    column_phrase: str | None = None


def parse_sort(q: str) -> tuple[list[SortIntent], str]:
    """Return recognised sort instructions and the question with them removed (so words such
    as "highest" in "lowest to highest" are not mistaken for aggregates)."""
    intents: list[SortIntent] = []
    rest = f" {q} "
    by = SORT_BY_RE.search(rest)
    col_phrase = by.group(1).strip() if by else None
    for pat, target, direction in SORT_PATTERNS:
        for m in re.finditer(rf"(?<![a-z0-9])(?:{pat})(?![a-z0-9])", rest):
            intents.append(SortIntent(target, direction, m.group(0).strip(), col_phrase))
        rest = re.sub(rf"(?<![a-z0-9])(?:{pat})(?![a-z0-9])", " ", rest)
    if by and not intents:
        intents.append(SortIntent("column", "ASC", by.group(0).strip(), col_phrase))
    if by:
        rest = rest.replace(by.group(0), " ")
    return intents, re.sub(r"\s+", " ", rest).strip()


WHICH_SUPERLATIVE_RE = re.compile(
    r"\b(?:which|what)\s+([a-z0-9 \-]+?)\s+(?:has|have|had|is|are|was|were|with|shows?)\s+(?:the\s+)?"
    r"(highest|lowest|most|least|largest|smallest|longest|shortest|biggest|greatest|fewest)\b")
NEGATION_RE = r"(?:not|excluding|exclude|excludes|except|without|other than|apart from)"
BETWEEN_YEARS_RE = re.compile(r"\b(?:between|from)\s+(20\d\d)\s+(?:and|to|until|through)\s+(20\d\d)\b")
DATE_RANGE_RE = re.compile(r"\b(?:between|from)\s+(\d{4}-\d{2}(?:-\d{2})?)\s+(?:and|to|until|through)\s+"
                           r"(\d{4}-\d{2}(?:-\d{2})?)\b")
BEFORE_AFTER_RE = re.compile(r"\b(before|after|since)\s+(20\d\d(?:-\d{2}(?:-\d{2})?)?)\b")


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
    covered.extend(plan.covered_phrases)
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

    # Sort instructions are interpreted first and removed from the text used for everything
    # else, so "lowest to highest" is not read as MIN/MAX and "order" is not a table word.
    sorts, q = parse_sort(q)
    covered_extra = [s.phrase for s in sorts]
    issues: list[str] = []
    conflict = False

    group_m = GROUP_RE.search(q)
    group_phrase = group_m.group(1).strip() if group_m else None
    q_wo_group = (q[: group_m.start()] + " " + q[group_m.end():]).strip() if group_m else q
    # "Which ward has the highest average length of stay?" -> group by ward, rank by the measure.
    which_m = None if group_m else WHICH_SUPERLATIVE_RE.search(q)
    if which_m:
        group_phrase = which_m.group(1).strip()
        superlative = which_m.group(2)
        direction = "DESC" if superlative in {"highest", "most", "largest", "longest", "biggest", "greatest"} else "ASC"
        sorts.append(SortIntent("value", direction, superlative))
        covered_extra.extend([superlative, "has", "have"])
        q_wo_group = (q[: which_m.start()] + " " + q[which_m.end():]).strip()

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
    if which_m and not agg:
        numeric_col = _match_column(q_wo_group, main, policy, numeric=True)
        if numeric_col:
            issues.append(f"'{which_m.group(2)} {numeric_col.replace('_', ' ')}' could mean the average, total or "
                          "single maximum value — say which (e.g. 'highest average …').")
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
            # Identifier columns (diagnosis_id) are poor group labels: prefer a joined label instead.
            is_identifier = bool(col and (col == main.primary_key or col.endswith("_id")))
            if col and not main.column(col).references and not is_identifier:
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
    # Multi-word column names present in the question ("approved amount"): a value word inside
    # one of them ("approved") names the column, not a filter value.
    column_mentions = [ph for c in main.columns for ph in column_phrases(c.name)
                       if " " in ph and phrase_in(ph, q_wo_group)]
    for vm in link.value_matches:
        if vm.table != main.name or not policy.can_read_column(vm.table, vm.column):
            continue
        vn = normalize(str(vm.value))
        if vn in GENERIC_VALUES:
            continue
        if any(phrase_in(vn, ph) for ph in column_mentions) and not re.search(
                rf"\b{re.escape(vn)}\b(?!\s+(?:{'|'.join(re.escape(ph.split(' ', 1)[1]) for ph in column_mentions)}))",
                q_wo_group):
            continue
        negated = bool(re.search(rf"\b{NEGATION_RE}\s+(?:\w+\s+){{0,2}}{re.escape(vn)}\b", q))
        if group_phrase and phrase_in(vn, group_phrase) and not phrase_in(vn, q_wo_group):
            continue
        if group_label == vm.column and not negated:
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
    filtered_cols = 0
    for col, vals in by_column.items():
        vals = [v for v in vals if not any(v != o and normalize(v) in normalize(o) for o in vals)]
        ref = b.ref(main.name, col)
        # Negation: "not emergency", "excluding cancelled", "other than walk-in".
        neg = [v for v in vals if re.search(rf"\b{NEGATION_RE}\s+(?:\w+\s+){{0,2}}{re.escape(normalize(v))}\b", q)]
        pos = [v for v in vals if v not in neg]
        if neg and pos:
            issues.append(f"Both including and excluding values of {col} were requested.")
            conflict = True
        if neg:
            m = re.search(rf"\b({NEGATION_RE})\s+(?:\w+\s+){{0,2}}" + re.escape(normalize(neg[0])), q)
            covered_extra.append(m.group(1))
            where.append(f"({ref} IS NULL OR {ref} NOT IN ({', '.join(map(_lit, neg))}))")
            notes.append(f"Filter: {col} is not {' or '.join(neg)}")
        if pos:
            where.append(f"{ref} = {_lit(pos[0])}" if len(pos) == 1 else f"{ref} IN ({', '.join(map(_lit, pos))})")
            notes.append(f"Filter: {col} = {' or '.join(pos)}")
        filtered_cols += 1
    if filtered_cols >= 2 and re.search(r"\bor\b", q):
        issues.append("Conditions joined by OR across different fields are not supported by the rule engine.")

    between = BETWEEN_YEARS_RE.search(q)
    drange = DATE_RANGE_RE.search(q)
    before_after = BEFORE_AFTER_RE.search(q)
    if (between or drange or before_after) and not date_col:
        issues.append("A date range was requested but this data has no date column.")
    if between and date_col:
        y1, y2 = sorted([between.group(1), between.group(2)])
        where.append(f"substr({b.ref(main.name, date_col)}, 1, 4) BETWEEN {_lit(y1)} AND {_lit(y2)}")
        notes.append(f"Filter: {date_col} from {y1} to {y2} (inclusive)")
        covered_extra.append(between.group(0).split()[0])
    elif drange and date_col:
        d1, d2 = sorted([drange.group(1), drange.group(2)])
        n = len(d2)
        where.append(f"substr({b.ref(main.name, date_col)}, 1, {n}) BETWEEN {_lit(d1)} AND {_lit(d2)}")
        notes.append(f"Filter: {date_col} from {d1} to {d2} (inclusive)")
        covered_extra.append(drange.group(0).split()[0])
    elif before_after and date_col:
        word, val = before_after.group(1), before_after.group(2)
        ref = f"substr({b.ref(main.name, date_col)}, 1, {len(val)})"
        op = {"before": "<", "after": ">", "since": ">="}[word]
        where.append(f"{ref} {op} {_lit(val)}")
        notes.append(f"Filter: {date_col} {word} {val}")
        covered_extra.append(word)

    year = YEAR_RE.search(q)
    if year and date_col and not (between or drange or before_after):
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

    # 5. Sorting. Explicit instructions win over defaults; contradictions are not guessed.
    pairs = {(s.target, s.direction) for s in sorts}
    if len(pairs) > 1:
        if len({t for t, _ in pairs}) == 1:  # same target, opposite directions
            issues.append("Conflicting sort directions: " + ", ".join(f"'{s.phrase}'" for s in sorts) + ".")
            conflict = True
        else:
            issues.append("Multiple sort instructions (" + ", ".join(f"'{s.phrase}'" for s in sorts) +
                          ") are not supported by the rule engine.")
    bottom = bool(top_m and re.match(r"(lowest|smallest|bottom)", top_m.group(0)))
    rank_desc = bool(top_word or (top_m and not bottom))
    rank_asc = bool(least_word or bottom)
    if rank_desc and rank_asc:
        issues.append("Both highest/top and lowest/least were requested.")
        conflict = True
    sort = sorts[0] if sorts else None

    def order_for(label: str, alias: str, is_time: bool) -> tuple[str, tuple[str, str] | None]:
        if sort is None:
            if is_time:
                return f"ORDER BY {_q(label)} ASC", ("time", "ASC")
            return f"ORDER BY {_q(alias)} {'ASC' if rank_asc and not rank_desc else 'DESC'}", \
                ("value", "ASC" if rank_asc and not rank_desc else "DESC")
        target = sort.target
        if target == "column":  # "sorted by status"
            ph = sort.column_phrase or ""
            if phrase_in(label.replace("_", " "), ph) or ph in {"month", "year", "date", "time"}:
                target = "time" if is_time else "label"
            elif ph in {"count", "number", "total", "value"} or phrase_in(alias.replace("_", " "), ph) \
                    or (measure and phrase_in(measure.replace("_", " "), ph)):
                target = "value"
            else:
                issues.append(f"Could not match the sort column '{ph}' to a column in the result.")
                return f"ORDER BY {_q(alias)} DESC", None
        if (rank_desc and target == "value" and sort.direction == "ASC" and (top_m or top_word)) or \
                (rank_asc and target == "value" and sort.direction == "DESC"):
            issues.append(f"'{sort.phrase}' contradicts the requested top/bottom ranking.")
        if target == "time" and not is_time:
            issues.append(f"'{sort.phrase}' needs a date, but the result is grouped by {label}.")
            return f"ORDER BY {_q(alias)} DESC", None
        col = alias if target == "value" else label
        notes.append(f"Sorted by {'the ' + alias if target == 'value' else label} "
                     f"{'ascending' if sort.direction == 'ASC' else 'descending'} ('{sort.phrase}')")
        return f"ORDER BY {_q(col)} {sort.direction}", (target, sort.direction)

    def finish(sql: str, applied: tuple[str, str] | None):
        return RulePlan(sql=sql, interpretation=notes, issues=issues, conflict=conflict,
                        covered_phrases=covered_extra, sort=applied), b

    # 6. Assemble.
    if rate:
        value, alias = rate
        if group_expr:
            notes.append(f"Grouped by: {group_label}")
            order, applied = order_for(group_label, alias, group_label in {"month", "year"})
            sql = (f"SELECT {group_expr} AS {_q(group_label)}, {value} AS {_q(alias)}, COUNT(*) AS \"total\" "
                   f"{b.from_clause()}{where_sql} GROUP BY {group_expr} {order}")
            return finish(sql, applied)
        if sort:
            issues.append(f"Sorting ('{sort.phrase}') does not apply to a single value.")
        return finish(f"SELECT {value} AS {_q(alias)}, COUNT(*) AS \"total\" {b.from_clause()}{where_sql}", None)

    if group_expr:
        if agg and measure:
            value = f"ROUND({agg}({b.ref(main.name, measure)}), 2)" if agg == "AVG" else f"{agg}({b.ref(main.name, measure)})"
            alias = f"{agg.lower()}_{measure}"
            notes.append(f"Measure: {agg}({measure})")
        else:
            value, alias = count_expr, count_alias
            notes.append("Measure: " + ("distinct patients" if distinct_patients else "row count"))
        notes.append(f"Grouped by: {group_label}")
        is_time = group_label in {"month", "year"}
        order, applied = order_for(group_label, alias, is_time)
        n = int(top_m.group(1)) if top_m else (10 if (top_word or least_word) and not is_time and not which_m
                                               else None)
        limit = f" LIMIT {n}" if n else ""
        sql = (f"SELECT {group_expr} AS {_q(group_label)}, {value} AS {_q(alias)} {b.from_clause()}{where_sql}"
               f" GROUP BY {group_expr} {order}{limit}")
        return finish(sql, applied)

    if (agg and measure) or is_count:
        if sort:
            issues.append(f"Sorting ('{sort.phrase}') does not apply to a single value.")
        if agg and measure:
            value = f"ROUND({agg}({b.ref(main.name, measure)}), 2)" if agg == "AVG" else f"{agg}({b.ref(main.name, measure)})"
            notes.append(f"Measure: {agg}({measure})")
            return finish(f"SELECT {value} AS {_q(agg.lower() + '_' + measure)} {b.from_clause()}{where_sql}", None)
        notes.append("Measure: " + ("distinct patients" if distinct_patients else "row count"))
        return finish(f"SELECT {count_expr} AS {_q(count_alias)} {b.from_clause()}{where_sql}", None)
    if LIST_RE.search(q) or where or sorts:
        cols = [b.ref(main.name, c.name) for c in main.columns if policy.can_read_column(main.name, c.name)]
        n = int(top_m.group(1)) if top_m else 50
        notes.append(f"Listing up to {n} records")
        applied = None
        order = f" ORDER BY {b.ref(main.name, date_col)} DESC" if date_col else ""
        if sort:
            col = None
            if sort.target == "time":
                col = date_col
            elif sort.column_phrase:
                col = _match_column(sort.column_phrase, main, policy)
            elif sort.target == "label":
                col = _label_column(main, policy)
            if col:
                order = f" ORDER BY {b.ref(main.name, col)} {sort.direction}"
                applied = (sort.target, sort.direction)
                notes.append(f"Sorted by {col} {'ascending' if sort.direction == 'ASC' else 'descending'}")
            else:
                issues.append(f"'{sort.phrase}' does not say which column to sort these records by "
                              "(e.g. 'sorted by admission date ascending').")
        return finish(f"SELECT {', '.join(cols)} {b.from_clause()}{where_sql}{order} LIMIT {n}", applied)
    return None, None
