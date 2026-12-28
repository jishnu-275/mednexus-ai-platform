"""Rule-based, schema-aware query planner.

This is NOT an AI model. It is the deterministic engine used when it fully understands a question
and as the fallback when the local model is unavailable. It builds a structured plan (intent, tables,
columns, filters, aggregation, grouping, ordering, limit) from the introspected schema and renders
SQLite SQL from it. Supported shapes:

* retrieval      "show all patients", "list distinct cities of patients"
* filtering      comparisons (>, >=, <, <=, =, !=, BETWEEN), AND / OR, IN / NOT IN on stored category
                 values, LIKE ("names starting with A"), IS NULL / IS NOT NULL, derived patient age
* dates          years, ISO ranges, before/after, and relative periods ("last month", "past 30 days")
* sorting        one or several columns, each with its own direction
* aggregation    COUNT / COUNT DISTINCT / SUM / AVG / MIN / MAX, percentages (CASE), share of total and
                 ranks (window functions)
* grouping       GROUP BY a column or a joined lookup table, time buckets, HAVING
* joins          only along relationships present in the schema catalog (never invented)
* subqueries     EXISTS / NOT EXISTS ("patients without appointments"), comparison with an average
* limits         top/bottom N, LIMIT, OFFSET

Anything outside these shapes is reported as not understood: every content word must be explained by
a table, column, stored value or recognised instruction, otherwise the plan is marked low-confidence
and is never executed silently.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field

from app.db.hospital import SchemaCatalog, TableInfo
from app.nl2sql import dates
from app.nl2sql.schema_index import (COLUMN_SYNONYMS, ENTITY_SYNONYMS, STOPWORDS, TABLE_SYNONYMS, LinkResult,
                                     _phrase_pattern, column_phrases, normalize, phrase_in)
from app.nl2sql.sorting import SUPERLATIVES, SortIntent, parse_sort  # noqa: F401  (parse_sort re-exported)
from app.security.permissions import DataPolicy

NUMERIC = {"INTEGER", "REAL", "NUMERIC", "FLOAT", "DOUBLE"}
GENERIC_VALUES = {"other", "new", "no", "yes", "unknown", "not applicable", "none documented", "none recorded",
                  "none identified", "not available", "self pay"}

GROUP_RE = re.compile(
    r"\b(?:grouped by|group by|broken down by|breakdown by|split by|by|per|for each|for every|in each|across|each)\s+"
    r"([a-z0-9 \-]+?)(?=\s+(?:in|for|where|with|during|from|over|since|and|order|sorted|that|who|which|last|this|"
    r"excluding|exclude|except|without|not|other|apart|between|before|after|or|having|whose|on|among|"
    r"average|avg|mean|total|sum|maximum|minimum)\b|$)")
TOP_RE = re.compile(r"\b(?:top|first|highest|largest|biggest|lowest|smallest|bottom)\s+(\d{1,4})\b")
LIMIT_RE = re.compile(r"\b(?:limit(?:ed)?(?:\s+to)?|only|just)\s+(\d{1,4})\b(?!\s+(?:day|week|month|year))|"
                      r"\b(\d{1,4})\s+(?:rows|records|results|entries)\b")
SHOW_N_RE = re.compile(r"\b(?:show|list|display|get|give me|retrieve|fetch|find)\s+(?:me\s+)?(?:the\s+)?(\d{1,4})\s+(?=[a-z])")
OFFSET_RE = re.compile(r"\b(?:skip(?:ping)?|offset|after the first)\s+(?:the\s+first\s+)?(\d{1,5})\b")
YEAR_RE = re.compile(r"\b(?:in|during|for|of|year)\s+(20\d\d)\b")
AGG_WORDS = [
    (r"\b(average|avg|mean)\b", "AVG"),
    (r"\b(total|sum of|sum)\b", "SUM"),
    (r"\b(maximum|max|highest|longest|largest|greatest|biggest)\b", "MAX"),
    (r"\b(minimum|min|lowest|shortest|smallest)\b", "MIN"),
]
COUNT_RE = re.compile(r"\b(how many|count|number of|no of|volume|frequency|distribution|breakdown|how often)\b")
TREND_RE = re.compile(r"\b(monthly|per month|by month|each month|trend|over time)\b")
YEARLY_RE = re.compile(r"\b(yearly|annual|annually|per year|by year|each year)\b")
QUARTERLY_RE = re.compile(r"\b(quarterly|per quarter|by quarter|each quarter)\b")
TOPWORD_RE = re.compile(r"\b(top|most common|most frequent|most|leading|commonest)\b")
LEASTWORD_RE = re.compile(r"\b(least common|least frequent|least|rarest|fewest)\b")
LIST_RE = re.compile(r"\b(list|show|display|which|find|get|retrieve|fetch|give|view|see)\b")
MIN_TABLE_SCORE = 1.5
RATE_RE = re.compile(r"(\b(rate|rates|percentage|percent|proportion|share|ratio)\b|%)")
COMPARE_RE = re.compile(r"\b(compare|compared|comparison|versus|vs)\b")
DISTINCT_RE = re.compile(r"\b(distinct|unique|different)\b")
RANK_RE = re.compile(r"\b(rank|ranked|ranking)\b")
RUNNING_RE = re.compile(r"\b(running|cumulative)\s+(total|count|sum)\b")
AGE_BAND_RE = re.compile(r"\bage\s+(group|groups|band|bands|bracket|brackets|range|ranges)\b")

# Preferred date column per table when a time filter or trend is requested.
PREFERRED_DATE = {
    "encounters": "arrival_datetime", "admissions": "admission_datetime", "appointments": "appointment_datetime",
    "emergency_visits": "arrival_datetime", "invoices": "invoice_date", "payments": "payment_datetime",
    "lab_orders": "ordered_at", "lab_results": "resulted_at", "surgeries": "scheduled_start",
    "insurance_claims": "claim_submitted_date", "prescriptions": "prescribed_at", "referrals": "referral_date",
    "patient_feedback": "submitted_date", "observations": "observed_at", "radiology_studies": "performed_at",
}
# When two tables are only related through a third (patients ↔ departments), these are tried first.
BRIDGE_PREFERENCE = ["encounters", "admissions", "appointments"]

CMP_OPS = {
    "not more than": "<=", "no more than": "<=", "not less than": ">=", "no less than": ">=",
    "not equal to": "!=", "different from": "!=",
    "more than": ">", "greater than": ">", "higher than": ">", "larger than": ">", "bigger than": ">",
    "longer than": ">", "older than": ">", "over": ">", "above": ">", "exceeding": ">", "exceeds": ">",
    "exceed": ">", "beyond": ">", "upwards of": ">",
    "at least": ">=", "a minimum of": ">=", "minimum of": ">=",
    "less than": "<", "fewer than": "<", "lower than": "<", "smaller than": "<", "shorter than": "<",
    "younger than": "<", "under": "<", "below": "<",
    "at most": "<=", "up to": "<=", "a maximum of": "<=", "maximum of": "<=",
    "equal to": "=", "equals": "=", "exactly": "=",
}
_CMP_ALT = "|".join(re.escape(k) for k in sorted(CMP_OPS, key=len, reverse=True))
_UNIT = r"years?\s+old|years?\s+of\s+age|years?|yrs?|days?|minutes?|mins?|hours?|inr|rupees|percent|%"
_POST = (r"(?:or|and)\s+(?:more|older|above|over|greater|higher|upwards|up|less|younger|below|under|fewer|lower)"
         r"(?!\s+than)(?!\s+\d)")
CMP_RE = re.compile(
    rf"\b(?P<not>not\s+)?(?P<op>{_CMP_ALT})\s+(?:the\s+)?(?P<agecue>age\s+of\s+)?(?P<n>\d+(?:\.\d+)?)(?![\d\-])"
    rf"(?:\s*(?P<unit>{_UNIT}))?(?:\s+(?P<post>{_POST}))?")
POST_CMP_RE = re.compile(rf"\b(?P<n>\d+(?:\.\d+)?)(?![\d\-])(?:\s*(?P<unit>{_UNIT}))?\s+(?P<post>{_POST})\b")
IS_N_RE = re.compile(rf"\b(?:is|are|was|were)\s+(?P<not>not\s+)?(?P<n>\d+(?:\.\d+)?)(?![\d\-])(?:\s*(?P<unit>{_UNIT}))?")
AGED_RE = re.compile(r"\baged?\s+(?P<n>\d{1,3})\b(?!\s*(?:to|-|and|or))|\b(?P<n2>\d{1,3})\s+years?\s+old\b")
BETWEEN_RE = re.compile(
    rf"\b(?P<not>not\s+)?(?:between|from)\s+(?:the\s+)?(?P<agecue>ages?\s+(?:of\s+)?)?(?P<a>\d+(?:\.\d+)?)\s+"
    rf"(?:and|to|until|through)\s+(?P<b>\d+(?:\.\d+)?)(?![\d\-])(?:\s*(?P<unit>{_UNIT}))?")
DATE_RANGE_RE = re.compile(r"\b(?:between|from)\s+(\d{4}-\d{2}(?:-\d{2})?)\s+(?:and|to|until|through)\s+"
                           r"(\d{4}-\d{2}(?:-\d{2})?)\b")
BEFORE_AFTER_RE = re.compile(r"\b(before|after|since|until)\s+(20\d\d(?:-\d{2}(?:-\d{2})?)?)\b")
SUBQ_AVG_RE = re.compile(
    r"\b(?P<op>above|over|greater than|more than|higher than|exceeding|exceeds|below|under|less than|lower than)\s+"
    r"(?:the\s+)?(?:overall\s+)?(?:average|avg|mean)\b")
LIKE_RE = re.compile(
    r"\b(?P<neg>(?:do(?:es)?\s+not|don\s+t|doesn\s+t|not)\s+)?(?P<kind>start(?:s|ing)?\s+with|begin(?:s|ning)?\s+with|"
    r"end(?:s|ing)?\s+(?:with|in)|contain(?:s|ing)?|include(?:s|ing)?|matching|named|called)\s+(?:the\s+)?"
    r"(?:(?:letters?|word|words|text|string|phrase|name)\s+)?(?P<val>[a-z0-9][a-z0-9\-]*)")
WHICH_SUPERLATIVE_RE = re.compile(
    r"\b(?:which|what)\s+([a-z0-9 \-]+?)\s+(?:has|have|had|is|are|was|were|with|shows?|recorded|records?)\s+(?:the\s+)?"
    r"(highest|lowest|most|more|least|fewer|largest|smallest|longest|shortest|biggest|greatest|fewest)\b")
NEGATION_RE = r"(?:not|excluding|exclude|excludes|except|without|other than|apart from)"
_VERBS = r"has|have|had|sees?|saw|gets?|got|records?|recorded|handles?|handled|treats?|treated|receives?|received"
_SUPS = r"most|more|fewest|least|fewer|highest|largest|greatest|biggest|lowest|smallest|maximum|minimum"
_HAVE = r"with|having|that have|which have|who have|that has|that had|who had|which has"
_NOT_EXISTS = re.compile(r"(?:without|with no|with zero|having no|who have no|that have no|which have no|who had no|"
                         r"have no|has no|had no|"
                         r"who do not have|that do not have|who never had|who have never had|that never had|"
                         r"with out)(?:\s+(?:any|a|an))?")
_EXISTS = re.compile(r"(?:(?:who|that|which)\s+(?:have|has|had)(?:\s+had)?|having)(?:\s+(?:at least 1|a|an|any|some))?")
_JOIN_BETWEEN = re.compile(
    r"(?:(?:names?|details|records)\s+)?(?:(?:with|and|plus|including)\s+(?:their|its|his|her|the corresponding|"
    r"corresponding|related|associated|respective)|along with(?:\s+(?:their|its|the))?|"
    r"together with(?:\s+(?:their|its|the))?|joined (?:with|to)(?:\s+(?:their|its|the))?)")

# Words the grammar itself consumes (question scaffolding). Words that express a *condition* are not
# listed here on purpose: they only count as understood when an extractor actually used them.
GRAMMAR_WORDS = set("""
how many much count counts number numbers of no total totals sum average avg mean maximum max minimum min
highest lowest longest shortest largest smallest biggest greatest top first bottom most least common frequent
commonest rarest fewest leading list show display which what find get give me all the a an by per for each every
across grouped group broken down breakdown split in during from over since and order sorted that who were was is
are there with this year years yearly annual annually month months monthly quarter quarterly trend time last past
previous day days week weeks distribution volume frequency often more than greater above at exceeding less fewer
under below have has had do does did records record rows row data overall value values level levels distinct
unique please tell can you rate rates percentage percent proportion share ratio
retrieve fetch view see select hospital whose where sort sorted ordered arrange arranged organise organised
organize organized results entries entry details information info their its them those these also just only
currently current being been come comes coming among amongst
""".split())


@dataclass
class RulePlan:
    sql: str
    interpretation: list[str] = field(default_factory=list)
    # Words in the question the plan did not account for. Non-empty => low confidence.
    uncovered: list[str] = field(default_factory=list)
    # Instructions recognised but not applicable/contradictory ("ascending" and "descending").
    issues: list[str] = field(default_factory=list)
    conflict: bool = False  # contradictory instructions: ask the user rather than guess
    covered_phrases: list[str] = field(default_factory=list)
    sort: tuple[str, str] | None = None  # (target, direction) of the primary ordering actually applied
    leftover: str = ""                   # question text not consumed by any extractor
    # Structured plan, used for the interpretation panel and for semantic verification.
    plan: dict = field(default_factory=dict)
    order: list[tuple[str, str]] = field(default_factory=list)   # [(result column / expression, ASC|DESC)]
    limit: int | None = None
    assumptions: list[str] = field(default_factory=list)

    @property
    def confident(self) -> bool:
        return not self.uncovered and not self.issues


# --------------------------------------------------------------------------- helpers
def _strip_covered(q: str, covered_phrases: list[str]) -> str:
    text = f" {q} "
    for ph in sorted({p for p in covered_phrases if p}, key=len, reverse=True):
        for v in sorted({ph, ph + "s", ph + "es", ph[:-1] + "ies" if ph.endswith("y") else ph}, key=len,
                        reverse=True):
            text = re.sub(rf"(?<![a-z0-9]){re.escape(v)}(?![a-z0-9])", " ", text)
    return text


def _uncovered_words(q: str, covered_phrases: list[str]) -> list[str]:
    text = _strip_covered(q, covered_phrases)
    words = [w for w in re.findall(r"[a-z][a-z\-]*", text) if w not in GRAMMAR_WORDS and w not in STOPWORDS]
    return [w for w in words if len(w) > 2]


def _lit(v) -> str:
    return "'" + str(v).replace("'", "''") + "'"


def _q(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def _num(text: str) -> str:
    return text if "." in text else str(int(text))


def _human(col: str) -> str:
    return col.replace("_inr", "").replace("_", " ")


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
    dates_ = [c for c in t.date_columns if c != "date_of_birth"]
    return dates_[0] if dates_ else None


def phrases_for(table: str, column: str) -> list[str]:
    """Human phrases for a column: its name plus synonyms grounded in the schema."""
    out = list(column_phrases(column))
    for ph in COLUMN_SYNONYMS.get((table, column), []):
        if ph not in out:
            out.append(ph)
    return sorted(out, key=len, reverse=True)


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


def _relation(dim: str, fact: str, catalog: SchemaCatalog, policy: DataPolicy) -> dict | None:
    """How rows of ``fact`` relate to ``dim``: directly through foreign keys, or through a third table
    that references both (patients ↔ departments via encounters). Only catalog relationships are used."""
    def is_dim(t):
        return t is not None and t.name == dim

    path = _find_join_path(fact, catalog, policy, is_dim)
    if path:
        return {"main": fact, "path": path, "distinct": None, "bridge": None}
    f = catalog.get(fact)
    if not f or not f.primary_key:
        return None
    cands = []
    for t in catalog.tables.values():
        if t.name in (fact, dim) or not policy.can_read_table(t.name):
            continue
        fk = next((c.name for c in t.columns if c.references == (fact, f.primary_key)
                   and policy.can_read_column(t.name, c.name)), None)
        if not fk:
            continue
        p = _find_join_path(t.name, catalog, policy, is_dim)
        if p:
            pref = BRIDGE_PREFERENCE.index(t.name) if t.name in BRIDGE_PREFERENCE else 99
            cands.append((pref, len(p), -t.row_count, t.name, fk, p))
    if not cands:
        return None
    cands.sort()
    _, _, _, name, fk, p = cands[0]
    return {"main": name, "path": p, "distinct": fk, "bridge": name}


@dataclass
class Mention:
    start: int
    end: int
    table: str
    text: str


def table_mentions(q: str, catalog: SchemaCatalog, policy: DataPolicy, link: LinkResult | None = None) -> list[Mention]:
    """Where the question names a table (by name or entity synonym), longest match first."""
    found: list[Mention] = []
    for t in catalog.tables.values():
        if not policy.can_read_table(t.name):
            continue
        name = t.name.replace("_", " ")
        phrases = {name, name[:-1] if name.endswith("s") else name, *ENTITY_SYNONYMS.get(t.name, [])}
        for ph in phrases:
            for m in _phrase_pattern(ph).finditer(q):
                found.append(Mention(m.start(), m.end(), t.name, m.group(0)))
    scores = link.table_scores if link else {}
    found.sort(key=lambda m: (-(m.end - m.start), -scores.get(m.table, 0), m.start))
    kept: list[Mention] = []
    for m in found:
        if all(m.end <= k.start or m.start >= k.end for k in kept):
            kept.append(m)
    return sorted(kept, key=lambda m: m.start)


class _Builder:
    def __init__(self, main: TableInfo, catalog: SchemaCatalog, policy: DataPolicy):
        self.main = main
        self.catalog = catalog
        self.policy = policy
        self.alias = {main.name: "t0"}
        self.joins: list[str] = []
        self.join_notes: list[str] = []

    def ref(self, table: str, column: str) -> str:
        return f"{self.alias[table]}.{_q(column)}"

    def add_path(self, path) -> None:
        for frm, fcol, to, tcol in path:
            if to in self.alias:
                continue
            self.alias[to] = f"t{len(self.alias)}"
            self.joins.append(f"LEFT JOIN {_q(to)} {self.alias[to]} ON {self.ref(to, tcol)} = {self.ref(frm, fcol)}")
            self.join_notes.append(f"{frm}.{fcol} = {to}.{tcol}")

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
        for ph in phrases_for(t.name, c.name):
            if ph in STOPWORDS or len(ph) < 2:
                continue
            if phrase_in(ph, phrase) and len(ph) > best_len:
                best, best_len = c.name, len(ph)
    return best


def _nearest_column(window: str, t: TableInfo, policy: DataPolicy, numeric: bool | None = True,
                    last: bool = True) -> str | None:
    """The column whose phrase occurs closest to the end (or start) of ``window``."""
    best: tuple[int, int, str] | None = None
    for c in t.columns:
        if not policy.can_read_column(t.name, c.name):
            continue
        if numeric is True and (c.type not in NUMERIC or c.name.endswith("_id")):
            continue
        if numeric is False and c.type in NUMERIC:
            continue
        for ph in phrases_for(t.name, c.name):
            if ph in STOPWORDS or len(ph) < 3:
                continue
            for m in _phrase_pattern(ph).finditer(window):
                key = (m.end() if last else -m.start(), len(ph), c.name)
                if best is None or key > best:
                    best = key
    return best[2] if best else None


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
            name = second.replace("_", " ")
            # "count encounters … for female patients" counts encounters; "how many patients had
            # emergency admissions" counts patients.
            counts_rows = bool(re.search(rf"\b(?:count|number of|how many|total)\s+(?:of\s+)?(?:the\s+)?"
                                         rf"{re.escape(name.rstrip('s'))}", q_wo_group))
            main, distinct_patients = second, not counts_rows
    elif main != "patients" and "patients" in scores and catalog.get(main).column("patient_id") \
            and re.search(r"\bhow many (distinct |unique )?patients\b", q_wo_group):
        distinct_patients = True
    return catalog.get(main), distinct_patients


def generate_rules(question: str, catalog: SchemaCatalog, policy: DataPolicy, link: LinkResult,
                   examples: list[tuple[str, str]] | None = None,
                   literals: list[str] | None = None) -> RulePlan | None:
    plan, builder = _generate(question, catalog, policy, link, examples, literals or [])
    if plan is None or builder is None:
        return plan
    # Confidence: every content word must be explained by a table, column, value or grammar word.
    covered: list[str] = []
    for tname in builder.alias:
        t = catalog.get(tname)
        covered.append(tname.replace("_", " "))
        covered.append(tname.replace("_", " ").rstrip("s"))
        covered.extend(TABLE_SYNONYMS.get(tname, []))
        covered.extend(ENTITY_SYNONYMS.get(tname, []))
        for c in t.columns:
            covered.extend(phrases_for(tname, c.name))
    covered.extend(plan.covered_phrases)
    left = _strip_covered(plan.leftover, covered)
    plan.uncovered = _uncovered_words(plan.leftover, covered)
    if re.search(r"\bor\b", left) and not plan.conflict:
        plan.issues.append("An 'or' between different kinds of conditions is not supported yet — ask it as two "
                           "questions, or join the conditions with 'and'.")
    return plan


def _generate(question: str, catalog: SchemaCatalog, policy: DataPolicy, link: LinkResult,
              examples: list[tuple[str, str]] | None, literals: list[str]):
    q0 = normalize(question)
    # Exact match (ignoring only articles) to a supplied text2sql example.
    filler = {"the", "a", "an", "of", "are", "is", "there", "please"}
    for ex_q, ex_sql in examples or []:
        a, b = set(normalize(ex_q).split()) - filler, set(q0.split()) - filler
        if a and a == b:
            return RulePlan(sql=ex_sql.rstrip(";"), interpretation=[f"Matched supplied example: '{ex_q}'"],
                            plan={"intent": "example", "intents": ["example"]}), None
    # Sort instructions are interpreted first and removed from the text used for everything else, so
    # "lowest to highest" is not read as MIN/MAX and "order" is not a table word.
    sorts, q = parse_sort(q0)
    return _Planner(q, sorts, catalog, policy, link, literals).run()


class _Planner:
    def __init__(self, q: str, sorts: list[SortIntent], catalog: SchemaCatalog, policy: DataPolicy,
                 link: LinkResult, literals: list[str]):
        self.w = q                      # working text: consumed spans are blanked out
        self.sorts = sorts
        self.catalog, self.policy, self.link = catalog, policy, link
        self.literals = sorted((normalize(x), x) for x in literals)
        self.notes: list[str] = []
        self.issues: list[str] = []
        self.assumptions: list[str] = []
        self.covered: list[str] = []
        self.conflict = False
        self.main: TableInfo | None = None
        self.b: _Builder | None = None
        self.distinct_fk: str | None = None       # COUNT(DISTINCT t0.<fk>) instead of COUNT(*)
        self.distinct_label = "patients"
        self.group_expr: str | None = None
        self.group_label: str | None = None
        self.group_phrase: str | None = None
        self.which_m = None
        self.forced_count = False
        self.fact_text: str | None = None
        self.where: list[str] = []
        self.having: list[str] = []
        self.filters: list[str] = []              # human-readable filters
        self.exists_sql: str | None = None
        self.join_listing: TableInfo | None = None
        self.rank_listing: tuple[str, str, str] | None = None   # (expr, label, direction)
        self.limit: int | None = None
        self.offset: int | None = None
        self.top_m = None
        self.compare = False
        self.ranges: list[dates.DateRange] = []
        self.period_case: tuple[str, str] | None = None
        self.age_used = False
        self.numeric_refs: list[tuple[str, str]] = []           # numeric columns used in conditions
        self.joins_used: list[str] = []

    # ------------------------------------------------------------------ small utilities
    def eat(self, start: int, end: int) -> None:
        self.w = self.w[:start] + " " * (end - start) + self.w[end:]

    def eat_re(self, pattern: str | re.Pattern, count: int = 0) -> bool:
        pat = re.compile(pattern) if isinstance(pattern, str) else pattern
        hit = False
        for m in list(pat.finditer(self.w))[: count or None]:
            self.eat(m.start(), m.end())
            hit = True
        return hit

    def ref(self, col: str) -> str:
        return self.b.ref(self.main.name, col)

    def dob_ref(self) -> str | None:
        """Reference to a readable date_of_birth: on the main table, or one reached through the schema."""
        if self.main.column("date_of_birth"):
            return self.ref("date_of_birth")
        path = _find_join_path(self.main.name, self.catalog, self.policy,
                               lambda t: t is not None and t.column("date_of_birth") is not None)
        if not path:
            return None
        self.b.add_path(path)
        return self.b.ref(path[-1][2], "date_of_birth")

    def age_sql(self, ref: str | None = None) -> str | None:
        """Completed years between date of birth and today (in the configured timezone)."""
        ref = ref or self.dob_ref()
        if ref is None:
            return None
        d = dates.today()
        self.age_used = True
        # (YYYYMMDD today - YYYYMMDD born) / 10000 with integer division = completed years, exactly.
        return (f"(({d.year}{d.month:02d}{d.day:02d} - CAST(replace(substr({ref}, 1, 10), '-', '') AS INTEGER))"
                f" / 10000)")

    def name_expr(self, t: TableInfo, asked_for_name: bool = False) -> str | None:
        """A person's full name, or the table's label column. When the question explicitly asks about
        names (``asked_for_name``) the name columns are referenced even if the role may not read them:
        the validator then refuses the query as restricted instead of answering something else."""
        readable = self.policy.can_read_column(t.name, "first_name") and self.policy.can_read_column(t.name, "last_name")
        if t.column("first_name") and t.column("last_name") and (readable or asked_for_name):
            a = self.b.alias[t.name]
            return f"({a}.\"first_name\" || ' ' || {a}.\"last_name\")"
        lbl = _label_column(t, self.policy)
        return self.b.ref(t.name, lbl) if lbl else None

    # ------------------------------------------------------------------ pipeline
    def run(self):
        ranges, self.w = dates.extract(self.w)
        self.ranges = ranges
        for r in ranges:
            if r.assumption:
                self.assumptions.append(r.assumption)
        if COMPARE_RE.search(self.w):
            self.compare = True
            self.eat_re(COMPARE_RE)
            self.eat_re(r"\b(?:with|to|against)\b(?=\s*$)")
        if not self.detect_structure():
            return None, None
        self.extract_limits()
        self.extract_null_like()
        self.extract_comparisons()
        self.extract_dates()
        self.extract_values()
        return self.assemble()

    # ------------------------------------------------------------------ structure
    def set_main(self, table: str) -> None:
        self.main = self.catalog.get(table)
        self.b = _Builder(self.main, self.catalog, self.policy)

    def group_by_table(self, dim: str, path, phrase: str | None = None) -> None:
        self.b.add_path(path)
        target = self.catalog.get(dim)
        tcol = _match_column(phrase, target, self.policy, numeric=False) if phrase else None
        if not tcol or tcol.endswith("_id"):
            tcol = _label_column(target, self.policy) or path[-1][3]
        self.group_expr, self.group_label = self.b.ref(target.name, tcol), tcol
        self.notes.append(f"Joined {' -> '.join([self.main.name] + [p[2] for p in path])} for labels")

    def use_relation(self, dim: str, fact: str, rel: dict, phrase: str | None = None) -> None:
        self.set_main(rel["main"])
        if rel["distinct"]:
            self.distinct_fk = rel["distinct"]
            self.distinct_label = fact
            self.covered.extend([fact.replace("_", " "), fact.replace("_", " ").rstrip("s"),
                                 *ENTITY_SYNONYMS.get(fact, [])])
            self.assumptions.append(
                f"{fact.replace('_', ' ').capitalize()} are linked to {dim.replace('_', ' ')} through "
                f"{rel['bridge']}; each one is counted once per {dim.replace('_', ' ').rstrip('s')}.")
        self.group_by_table(dim, rel["path"], phrase)
        self.forced_count = True

    def detect_structure(self) -> bool:
        w = self.w
        ments = table_mentions(w, self.catalog, self.policy, self.link)
        self.mention_texts = [m.text for m in ments]
        # --- A without B / A who have B / A with their B ------------------------------------------
        for i, a in enumerate(ments):
            for b in ments[i + 1:]:
                if a.table == b.table:
                    continue
                between = w[a.end:b.start].strip()
                kind = ("not_exists" if _NOT_EXISTS.fullmatch(between) else
                        "exists" if _EXISTS.fullmatch(between) else
                        "join" if _JOIN_BETWEEN.fullmatch(between) else None)
                cut = a.end
                if not kind:
                    # "patients older than 50 have no appointments": conditions may sit in between
                    tail = re.search(rf"(?:{_NOT_EXISTS.pattern})\s*$", w[a.end:b.start])
                    if tail and not any(m.start >= a.end and m.end <= b.start for m in ments):
                        kind, cut, between = "not_exists", a.end + tail.start(), tail.group(0).strip()
                if not kind:
                    continue
                up = _find_join_path(b.table, self.catalog, self.policy, lambda t: t is not None and t.name == a.table)
                down = _find_join_path(a.table, self.catalog, self.policy, lambda t: t is not None and t.name == b.table)
                self.eat(cut, b.start)
                self.eat_re(r"\b(?:details|information|info|data|records)\b")
                if kind == "join":
                    if up:      # b is the "many" side: one row per b
                        self.set_main(b.table)
                        self.b.add_path(up)
                        self.join_listing = self.catalog.get(a.table)
                        self.notes.append(f"One row per {b.table.replace('_', ' ').rstrip('s')} "
                                          f"(a {a.table.replace('_', ' ').rstrip('s')} can appear several times)")
                    elif down:
                        self.set_main(a.table)
                        self.b.add_path(down)
                        self.join_listing = self.catalog.get(b.table)
                    else:
                        self.set_main(a.table)
                        self.issues.append(f"The database has no direct relationship between {a.table} and "
                                           f"{b.table}, so they cannot be joined reliably.")
                    return True
                self.set_main(a.table)
                if not up:
                    self.issues.append(f"The database has no relationship from {b.table} to {a.table}, so "
                                       f"'{a.text} {between} {b.text}' cannot be checked.")
                    return True
                self.exists_sql = self._exists(up, kind == "exists")
                self.filters.append(f"{'has' if kind == 'exists' else 'has no'} {b.table.replace('_', ' ')}")
                self.covered.extend([b.table.replace("_", " "), b.table.replace("_", " ").rstrip("s"),
                                     *ENTITY_SYNONYMS.get(b.table, [])])
                return True
        # --- <dimension> with the most <fact>, which <dimension> has more <fact>, ... -------------
        for a in ments:
            for b in ments:
                if a.table == b.table:
                    continue
                at, bt = re.escape(a.text), re.escape(b.text)
                cnt = r"(?:\s+(?:number|count|volume|amount)\s+of)?"
                pats = [
                    ("which", rf"\b(?:which|what)\s+{at}\s+(?:{_VERBS})\s+(?:the\s+)?(?P<sup>{_SUPS}){cnt}\s+{bt}\b"),
                    ("sup", rf"\b{at}\s+(?:{_HAVE})\s+(?:the\s+)?(?P<sup>{_SUPS}){cnt}\s+{bt}\b"),
                    ("having", rf"\b{at}\s+(?:{_HAVE})\s+(?P<not>not\s+)?(?P<cmp>{_CMP_ALT})\s+(?P<n>\d+)\s+{bt}\b"),
                    ("by_count", rf"\b{at}\s+by\s+(?:the\s+)?(?:(?:number|count|volume|total)\s+of\s+{bt}"
                                 rf"|{bt}\s+(?:count|counts|volume|numbers?|totals?))\b"),
                    ("by", rf"\b{at}\s+by\s+(?:the\s+)?{bt}\b"),
                    ("count", rf"\b{at}\s+(?:and|with|plus)\s+(?:their|its|the)\s+(?:(?:number|count|total)\s+of\s+{bt}"
                              rf"|{bt}\s+(?:count|counts|numbers?|totals?))\b"),
                ]
                for kind, pat in pats:
                    m = re.search(pat, w)
                    if not m:
                        continue
                    if kind == "by" and (
                            _find_join_path(a.table, self.catalog, self.policy,
                                            lambda t, n=b.table: t is not None and t.name == n)
                            or not _find_join_path(b.table, self.catalog, self.policy,
                                                   lambda t, n=a.table: t is not None and t.name == n)):
                        # "encounters by department" / "patients by department" is the ordinary
                        # measure-by-category shape; only "departments by encounters" ranks the left side.
                        continue
                    rel = _relation(a.table, b.table, self.catalog, self.policy)
                    if not rel:
                        continue
                    self.fact_text = b.text
                    self.eat(m.start(), m.end())
                    self.use_relation(a.table, b.table, rel)
                    self.covered.extend([a.text, b.text])
                    if kind in {"which", "sup"}:
                        sup = m.group("sup")
                        direction = "ASC" if sup in {"fewest", "least", "fewer", "lowest", "smallest", "minimum"} else "DESC"
                        self.sorts.insert(0, SortIntent("value", direction, sup))
                        self.which_m = m if kind == "which" else None
                    if kind == "having":
                        op = CMP_OPS[m.group("cmp")]
                        if m.group("not"):
                            op = {">": "<=", ">=": "<", "<": ">=", "<=": ">", "=": "!=", "!=": "="}[op]
                        self.having.append(("count", op, m.group("n")))
                        self.filters.append(f"number of {b.table.replace('_', ' ')} {op} {m.group('n')}")
                    return True
        # --- the counted table is named only inside a sort instruction ---------------------------
        # "sort departments from highest patient count to lowest", "... in descending order of patient count"
        for s in self.sorts:
            if not s.column_phrase:
                continue
            for b in table_mentions(s.column_phrase, self.catalog, self.policy, self.link):
                for a in ments:
                    if a.table == b.table or _match_column(s.column_phrase, self.catalog.get(a.table), self.policy):
                        continue
                    rel = _relation(a.table, b.table, self.catalog, self.policy)
                    if rel:
                        self.fact_text = b.text
                        self.use_relation(a.table, b.table, rel)
                        self.covered.extend([a.text, b.text])
                        return True
        # --- generic: "<measure> by <group>", "which <group> has the highest <measure>" ----------
        group_m = GROUP_RE.search(w)
        self.group_phrase = group_m.group(1).strip() if group_m else None
        q_wo_group = (w[: group_m.start()] + " " + w[group_m.end():]).strip() if group_m else w
        which_m = None if group_m else WHICH_SUPERLATIVE_RE.search(w)
        if which_m:
            self.group_phrase = which_m.group(1).strip()
            superlative = which_m.group(2)
            direction = "DESC" if superlative in {"highest", "most", "more", "largest", "longest", "biggest",
                                                  "greatest"} else "ASC"
            self.sorts.append(SortIntent("value", direction, superlative))
            self.covered.extend([superlative, "has", "have"])
            q_wo_group = (w[: which_m.start()] + " " + w[which_m.end():]).strip()
            self.which_m = which_m
        self.q_wo_group = q_wo_group
        main, distinct_patients = _pick_main_table(q_wo_group, self.link, self.catalog, self.group_phrase)
        if main is None:
            return False
        self.set_main(main.name)
        if distinct_patients:
            self.distinct_fk, self.distinct_label = "patient_id", "patients"
        return True

    def _exists(self, path, positive: bool) -> str:
        """Correlated subquery along a catalog FK path from the child table up to the main table."""
        hops = list(path)
        first = hops[0][0]
        alias = {first: "x0"}
        joins = []
        for frm, fcol, to, tcol in hops[:-1]:
            alias[to] = f"x{len(alias)}"
            joins.append(f"JOIN {_q(to)} {alias[to]} ON {alias[to]}.{_q(tcol)} = {alias[frm]}.{_q(fcol)}")
        frm, fcol, _to, tcol = hops[-1]
        sql = (f"SELECT 1 FROM {_q(first)} x0 {' '.join(joins)} WHERE {alias[frm]}.{_q(fcol)} = t0.{_q(tcol)}")
        return f"{'' if positive else 'NOT '}EXISTS ({re.sub(r'  +', ' ', sql)})"

    # ------------------------------------------------------------------ limits
    def extract_limits(self) -> None:
        m = OFFSET_RE.search(self.w)
        if m:
            self.offset = int(m.group(1))
            self.eat(m.start(), m.end())
        self.top_m = TOP_RE.search(self.w)
        if self.top_m:
            self.limit = int(self.top_m.group(1))
        else:
            m = LIMIT_RE.search(self.w) or SHOW_N_RE.search(self.w)
            if m:
                self.limit = int(next(g for g in m.groups() if g))
                digits = re.search(r"\d+", m.group(0))
                self.eat(m.start() + digits.start(), m.start() + digits.end())
                self.eat_re(r"\b(?:limit(?:ed)?(?:\s+to)?|only|just)\s+(?=\s)")

    # ------------------------------------------------------------------ NULL / LIKE
    def extract_null_like(self) -> None:
        main, pol = self.main, self.policy
        cols = sorted(((ph, c) for c in main.columns if pol.can_read_column(main.name, c.name)
                       and c.name != main.primary_key and not c.name.endswith("_id")   # keys name entities, not values
                       for ph in phrases_for(main.name, c.name) if len(ph) >= 3 and ph not in STOPWORDS),
                      key=lambda x: -len(x[0]))
        for ph, c in cols:
            p = _phrase_pattern(ph).pattern
            not_null = [rf"{p}\s+(?:(?:is|are|was|were)\s+)?(?:not\s+null|not\s+missing|not\s+empty|not\s+blank|recorded|"
                        rf"available|present|entered)\b",
                        rf"\b(?:with|having|has|have|that\s+have|which\s+have)\s+(?:a|an|any|some)\s+{p}"
                        rf"(?:\s+(?:recorded|available|value|entered))?(?!\s+(?:of|above|over|below|under|more|less|"
                        rf"greater|at|between|equal|is|that|which|not|no|exceeding|higher|lower|smaller|larger|"
                        rf"exactly|fewer))",
                        rf"\bnon-?null\s+{p}"]
            is_null = [rf"\b(?:with|having|has|have|had|that\s+have|which\s+have)\s+no\s+{p}"
                       rf"(?:\s+(?:recorded|available|value|values|set|entered))?",
                       rf"\b(?:without|missing|lacking)\s+(?:a\s+|an\s+|any\s+|the\s+)?{p}",
                       rf"\b(?:null|missing|empty|blank)\s+{p}",
                       rf"{p}\s+(?:(?:is|are|was|were)\s+)?(?:null|missing|empty|blank|not\s+recorded|not\s+available|"
                       rf"not\s+set|not\s+known|not\s+entered)\b",
                       rf"\bno\s+{p}\s+(?:recorded|available|entered|set)\b"]
            for pats, sql, word in ((not_null, "IS NOT NULL", "is recorded"), (is_null, "IS NULL", "is missing")):
                for pat in pats:
                    m = re.search(pat, self.w)
                    if m:
                        self.where.append(f"{self.ref(c.name)} {sql}")
                        self.filters.append(f"{c.name} {word}")
                        self.notes.append(f"Filter: {c.name} {sql}")
                        self.eat(m.start(), m.end())
                        break
        # LIKE: "names starting with A", "containing the word cardio"
        while True:
            m = LIKE_RE.search(self.w)
            if not m:
                break
            val, end = m.group("val"), m.end()
            for norm, raw in self.literals:   # a quoted multi-word value is taken whole
                if self.w[m.start("val"):].startswith(norm):
                    val, end = raw, m.start("val") + len(norm)
                    break
            window = self.w[max(0, m.start() - 40):m.start()]
            col = _nearest_column(window, main, pol, numeric=False)
            expr = None
            if col and not col.endswith("_id"):
                expr = self.ref(col)
            elif re.search(r"\bnames?\b", window) or not col:
                expr = self.name_expr(main, asked_for_name=bool(re.search(r"\bnames?\b", window)))
                col = "name"
            if expr is None:
                self.issues.append(f"'{m.group(0).strip()}' does not say which text field to search.")
                self.eat(m.start(), end)
                continue
            kind = m.group("kind")
            esc = str(val).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            patt = f"{esc}%" if kind.startswith(("start", "begin")) else f"%{esc}" if kind.startswith("end") else f"%{esc}%"
            neg = "NOT " if m.group("neg") else ""
            self.where.append(f"{expr} {neg}LIKE {_lit(patt)} ESCAPE '\\'")
            word = "starts with" if patt.endswith("%") and not patt.startswith("%") else \
                "ends with" if patt.startswith("%") and not patt.endswith("%") else "contains"
            self.filters.append(f"{col} {'does not ' + word.replace('s with', ' with').replace('contains', 'contain') if neg else word} '{val}'")
            self.notes.append(f"Filter: {col} {neg}LIKE '{patt}' (case-insensitive)")
            self.eat(m.start(), end)
            lead = re.search(r"(?:\b(?:whose|where|with|that|which)\s+)?(?:\b(?:full\s+)?names?\s+)?"
                             r"(?:\b(?:that|which)\s+)?\s*$", self.w[:m.start()])
            if lead and lead.group(0).strip():
                self.eat(lead.start(), m.start())

    # ------------------------------------------------------------------ numeric comparisons
    def _cmp_target(self, start: int, end: int, opword: str, unit: str | None, agecue: bool):
        """Which column a comparison refers to → (sql expression, label, kind) or None."""
        main, pol = self.main, self.policy
        before = self.w[max(0, start - 45):start]
        after = self.w[end:end + 32]
        unit = unit or ""
        age_before = re.search(r"\b(?:ages?|aged)\s*(?:is|are|was|of|who|that)?\s*$", before)
        if opword in {"older than", "younger than"} or agecue or "old" in unit or "of age" in unit or age_before:
            expr = self.age_sql()
            if expr is None:
                self.issues.append("Age is derived from a patient's date of birth, which this data is not linked to.")
                return None
            if age_before:
                s = start - (len(before) - age_before.start())
                self.eat(s, start)
            return expr, "age", "age"
        # "departments with more than 500 encounters" / "... more than 20 records"
        if self.group_expr or self.group_phrase:
            fact = re.match(r"\s*(?:records|rows|entries|cases|times)\b", after)
            names = {self.main.name.replace("_", " "), self.main.name.replace("_", " ").rstrip("s"),
                     *ENTITY_SYNONYMS.get(self.main.name, [])}
            hit = fact or next((mm for n in names for mm in [_phrase_pattern(n).match(after.lstrip())] if mm), None)
            if hit:
                return "COUNT(*)", "count", "having"
        col = _nearest_column(before, main, pol, numeric=True)
        if col is None and after.strip():
            col = _nearest_column(after, main, pol, numeric=True, last=False)
        if col is None and unit.startswith(("year", "yr")) and self.dob_ref() is not None:
            return self.age_sql(), "age", "age"
        if col is None:
            col = _match_column(self.w, main, pol, numeric=True)
        if col is None and main.column("date_of_birth"):
            self.assumptions.append("No field was named for the number, so it was read as the patient's age.")
            return self.age_sql(), "age", "age"
        if col is None:
            return None
        self.numeric_refs.append((self.ref(col), col))
        return self.ref(col), col, "column"

    def extract_comparisons(self) -> None:
        conds: list[tuple[int, int, str, str, str]] = []   # (start, end, sql, human, kind)
        # compared with the average of the same column (scalar subquery)
        m = SUBQ_AVG_RE.search(self.w)
        if m:
            after = self.w[m.end():m.end() + 40]
            col = _nearest_column(after, self.main, self.policy, numeric=True, last=False) or \
                _nearest_column(self.w[:m.start()], self.main, self.policy, numeric=True)
            op = ">" if m.group("op") in {"above", "over", "greater than", "more than", "higher than", "exceeding",
                                          "exceeds"} else "<"
            if col:
                sub = f"(SELECT AVG(s.{_q(col)}) FROM {_q(self.main.name)} s)"
                conds.append((m.start(), m.end(), f"{self.ref(col)} {op} {sub}",
                              f"{col} {'above' if op == '>' else 'below'} the overall average", "column"))
            elif re.search(r"\bage\b", after) and self.main.column("date_of_birth"):
                inner = self.age_sql("s.\"date_of_birth\"")
                sub = f"(SELECT AVG({inner}) FROM {_q(self.main.name)} s)"
                conds.append((m.start(), m.end(), f"{self.age_sql()} {op} {sub}",
                              f"age {'above' if op == '>' else 'below'} the average age", "age"))
                self.eat_re(r"\bage\b", 1)
            else:
                self.issues.append(f"'{m.group(0)}' does not say which value to compare with its average.")
            self.eat(m.start(), m.end())

        for m in list(BETWEEN_RE.finditer(self.w)):
            a, b_ = m.group("a"), m.group("b")
            before = self.w[max(0, m.start() - 30):m.start()]
            numeric_cue = bool(m.group("agecue") or m.group("unit") or re.search(r"\bages?\s*$", before)
                               or _nearest_column(before[-22:], self.main, self.policy, numeric=True))
            if re.fullmatch(r"20\d\d", a) and re.fullmatch(r"20\d\d", b_) and not numeric_cue:
                continue  # a year range: handled with the dates
            target = self._cmp_target(m.start(), m.end(), "between", m.group("unit"), bool(m.group("agecue")))
            if target is None:
                self.issues.append(f"'{m.group(0).strip()}' does not say which field the range applies to.")
                self.eat(m.start(), m.end())
                continue
            lo, hi = sorted([float(a), float(b_)])
            lo_s, hi_s = (_num(a), _num(b_)) if float(a) <= float(b_) else (_num(b_), _num(a))
            neg = "NOT " if m.group("not") else ""
            conds.append((m.start(), m.end(), f"{target[0]} {neg}BETWEEN {lo_s} AND {hi_s}",
                          f"{target[1]} {'not ' if neg else ''}between {lo_s} and {hi_s}", target[2]))
            self.eat(m.start(), m.end())

        def add(m, op: str, opword: str, unit, agecue=False):
            target = self._cmp_target(m.start(), m.end(), opword, unit, agecue)
            if target is None:
                if not self.issues or "date of birth" not in self.issues[-1]:
                    self.issues.append(f"'{m.group(0).strip()}' does not say which field to compare "
                                       f"(for example 'length of stay over 10').")
            else:
                conds.append((m.start(), m.end(), f"{target[0]} {op} {_num(m.group('n'))}",
                              f"{target[1]} {op} {_num(m.group('n'))}", target[2]))
            self.eat(m.start(), m.end())

        flip = {">": "<=", ">=": "<", "<": ">=", "<=": ">", "=": "!=", "!=": "="}
        while True:
            m = CMP_RE.search(self.w)
            if not m:
                break
            op = CMP_OPS[m.group("op")]
            if m.group("not"):
                op = flip[op]
            post = m.group("post") or ""
            if post and op in {">", "<"}:
                pass
            add(m, op, m.group("op"), m.group("unit"), bool(m.group("agecue")))
        while True:
            m = POST_CMP_RE.search(self.w)
            if not m:
                break
            up = bool(re.search(r"more|older|above|over|greater|higher|up", m.group("post")))
            add(m, ">=" if up else "<=", "", m.group("unit"))
        while True:
            m = AGED_RE.search(self.w)
            if not m:
                break
            n = m.group("n") or m.group("n2")
            expr = self.age_sql()
            if expr is None:
                self.issues.append("Age is derived from a patient's date of birth, which this data is not linked to.")
            else:
                conds.append((m.start(), m.end(), f"{expr} = {n}", f"age = {n}", "age"))
            self.eat(m.start(), m.end())
        while True:
            m = IS_N_RE.search(self.w)
            if not m:
                break
            before = self.w[max(0, m.start() - 30):m.start()]
            if not (re.search(r"\bages?\s*$", before) or _nearest_column(before[-25:], self.main, self.policy, True)):
                break
            add(m, "!=" if m.group("not") else "=", "", m.group("unit"))

        conds.sort()
        if not conds:
            return
        # Connect consecutive conditions: "or" between them → OR, otherwise AND (AND binds tighter).
        groups: list[list[tuple]] = [[conds[0]]]
        for prev, cur in zip(conds, conds[1:]):
            between = self.w[prev[1]:cur[0]]
            if re.search(r"\bor\b", between):
                groups.append([cur])
                mm = re.search(r"\bor\b", between)
                self.eat(prev[1] + mm.start(), prev[1] + mm.end())
            else:
                groups[-1].append(cur)
        for kind_filter, sink in (("having", self.having_raw()), ("row", self.where)):
            parts = []
            for g in groups:
                items = [c for c in g if (c[4] == "having") == (kind_filter == "having")]
                if items:
                    parts.append(" AND ".join(c[2] for c in items))
            if not parts:
                continue
            sink.append(parts[0] if len(parts) == 1 else "(" + " OR ".join(f"({p})" if " AND " in p else p for p in parts) + ")")
        if len(groups) > 1 and any(c[4] == "having" for c in conds) and any(c[4] != "having" for c in conds):
            self.issues.append("An 'or' between a row condition and a group-count condition is not supported.")
        if len(groups) > 1 and any(len(g) > 1 for g in groups):
            self.assumptions.append("'and' was applied before 'or' when combining the conditions.")
        for c in conds:
            self.filters.append(c[3])
            self.notes.append(f"Filter: {c[3]}")
        if len(groups) > 1:
            self.notes.append("Conditions joined with OR as written")

    _having_raw: list[str] | None = None

    def having_raw(self) -> list[str]:
        if self._having_raw is None:
            self._having_raw = []
        return self._having_raw

    # ------------------------------------------------------------------ dates
    def date_column(self) -> str | None:
        main = self.main
        default = _date_column(main)
        for c in main.columns:      # "discharged last month" → discharge_datetime
            if not c.is_date or c.name in {default, "date_of_birth"}:
                continue
            stem = c.name.split("_")[0]
            if len(stem) >= 5 and stem not in main.name and re.search(rf"\b{stem}(?:d|ed|s)?\b", self.w):
                self.eat_re(rf"\b{stem}(?:d|ed)\b")
                return c.name
        return default

    def extract_dates(self) -> None:
        w = self.w
        between = re.search(r"\b(?:between|from)\s+(20\d\d)\s+(?:and|to|until|through)\s+(20\d\d)\b", w)
        drange = DATE_RANGE_RE.search(w)
        before_after = BEFORE_AFTER_RE.search(w)
        year = YEAR_RE.search(w)
        needs = bool(between or drange or before_after or year or self.ranges)
        col = self.date_column()
        self.date_col = col
        if needs and not col:
            self.issues.append(f"A date or period was requested but {self.main.name} has no date column to filter on.")
            for m in (between, drange, before_after, year):
                if m:
                    self.eat_re(re.escape(m.group(0)), 1)
            return
        if not col:
            return
        ref = self.ref(col)
        iso = self.main.column(col).date_iso
        if needs and not iso:
            self.assumptions.append(f"{col} is not stored in ISO format; SQLite's date() is used to compare it.")
        text = ref if iso else f"date({ref})"
        if between:
            y1, y2 = sorted([between.group(1), between.group(2)])
            self.where.append(f"substr({text}, 1, 4) BETWEEN {_lit(y1)} AND {_lit(y2)}")
            self._date_note(f"{col} from {y1} to {y2} (inclusive)")
            self.eat(between.start(), between.end())
        elif drange:
            d1, d2 = sorted([drange.group(1), drange.group(2)])
            self.where.append(f"substr({text}, 1, {len(d2)}) BETWEEN {_lit(d1)} AND {_lit(d2)}")
            self._date_note(f"{col} from {d1} to {d2} (inclusive)")
            self.eat(drange.start(), drange.end())
        elif before_after:
            word, val = before_after.group(1), before_after.group(2)
            op = {"before": "<", "after": ">", "since": ">=", "until": "<="}[word]
            self.where.append(f"substr({text}, 1, {len(val)}) {op} {_lit(val)}")
            self._date_note(f"{col} {word} {val}")
            self.eat(before_after.start(), before_after.end())
        elif year:
            self.where.append(f"substr({text}, 1, 4) = {_lit(year.group(1))}")
            self._date_note(f"{col} in {year.group(1)}")
            self.eat(year.start(), year.end())
        if len(self.ranges) >= 2 and self.compare:
            cases = " ".join(f"WHEN {dates.condition(ref, r, iso)} THEN {_lit(r.name)}" for r in self.ranges)
            self.period_case = (f"CASE {cases} END", "period")
            self.where.append("(" + " OR ".join(dates.condition(ref, r, iso) for r in self.ranges) + ")")
            for r in self.ranges:
                self._date_note(f"{col} in {r.label}")
        elif len(self.ranges) >= 2:
            self.where.append("(" + " OR ".join(dates.condition(ref, r, iso) for r in self.ranges) + ")")
            for r in self.ranges:
                self._date_note(f"{col} in {r.label}")
        elif self.ranges:
            self.where.append(dates.condition(ref, self.ranges[0], iso))
            self._date_note(f"{col} in {self.ranges[0].label}")

    def _date_note(self, text: str) -> None:
        self.filters.append(text)
        self.notes.append(f"Filter: {text}")
        self.has_date_filter = True

    has_date_filter = False

    # ------------------------------------------------------------------ stored category values
    def extract_values(self) -> None:
        main, pol, w = self.main, self.policy, self.w
        q_wo_group = getattr(self, "q_wo_group", w)
        by_column: dict[tuple[str, str], list[str]] = {}
        column_mentions = [ph for c in main.columns for ph in column_phrases(c.name)
                           if " " in ph and phrase_in(ph, q_wo_group)]
        seen_main = {normalize(str(vm.value)) for vm in self.link.value_matches if vm.table == main.name}
        paths: dict[str, list | None] = {}
        for vm in self.link.value_matches:
            vn = normalize(str(vm.value))
            if vn in GENERIC_VALUES or not phrase_in(vn, w):
                continue
            if vm.table != main.name:
                if vn in seen_main or vm.table in {"schema_dictionary", "dataset_manifest", "text2sql_examples"}:
                    continue
                if any(phrase_in(vn, t) for t in getattr(self, "mention_texts", [])):
                    continue  # "doctors with their departments": "doctors" names the table, not staff.role
                if vm.table not in paths:
                    paths[vm.table] = [] if vm.table in self.b.alias else _find_join_path(
                        main.name, self.catalog, pol, lambda t, n=vm.table: t is not None and t.name == n)
                if paths[vm.table] is None:
                    continue
            if not pol.can_read_column(vm.table, vm.column):
                continue
            if vm.table == main.name and any(phrase_in(vn, ph) for ph in column_mentions) and not re.search(
                    rf"\b{re.escape(vn)}\b(?!\s+(?:{'|'.join(re.escape(ph.split(' ', 1)[1]) for ph in column_mentions)}))",
                    q_wo_group):
                continue
            negated = bool(re.search(rf"\b{NEGATION_RE}\s+(?:\w+\s+){{0,2}}{re.escape(vn)}\b", w))
            if self.group_phrase and phrase_in(vn, self.group_phrase) and not phrase_in(vn, q_wo_group):
                continue
            if self.group_label == vm.column and not negated and not self.compare:
                continue
            by_column.setdefault((vm.table, vm.column), [])
            if vm.value not in by_column[(vm.table, vm.column)]:
                by_column[(vm.table, vm.column)].append(vm.value)
        # A value found only on joined tables is used once, on the closest table.
        used_join_values: set[str] = set()
        for key in sorted(by_column, key=lambda k: (k[0] != main.name, len(paths.get(k[0]) or []))):
            if key[0] == main.name:
                continue
            vals = [v for v in by_column[key] if normalize(str(v)) not in used_join_values]
            used_join_values.update(normalize(str(v)) for v in vals)
            by_column[key] = vals
        by_column = {k: v for k, v in by_column.items() if v}

        # "no-show rate", "percentage of emergency admissions": the matched value becomes the numerator.
        self.rate = None
        if RATE_RE.search(w) and by_column and not self.compare:
            rate_key = next(iter(by_column))
            rate_vals = by_column.pop(rate_key)
            rate_vals = [v for v in rate_vals if not any(v != o and normalize(v) in normalize(o) for o in rate_vals)]
            if rate_key[0] != main.name:
                self.b.add_path(paths[rate_key[0]])
            rref = self.b.ref(*rate_key)
            cond = " OR ".join(f"{rref} = {_lit(v)}" for v in rate_vals)
            alias = "pct_" + re.sub(r"[^a-z0-9]+", "_", normalize(rate_vals[0])).strip("_")
            self.rate = (f"ROUND(100.0 * SUM(CASE WHEN {cond} THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0), 2)", alias)
            self.notes.append(f"Measure: percentage of rows where {rate_key[1]} = {' or '.join(rate_vals)}")
            self.covered.extend(normalize(str(v)) for v in rate_vals)
        filtered_cols = 0
        for (table, col), vals in by_column.items():
            # Drop values that are substrings of a longer matched value ("Paid" vs "Partially paid").
            vals = [v for v in vals if not any(v != o and normalize(v) in normalize(o) for o in vals)]
            if table != main.name:
                self.b.add_path(paths[table])
                self.notes.append(f"Joined {table} to filter on {col}")
            ref = self.b.ref(table, col)
            neg = [v for v in vals if re.search(rf"\b{NEGATION_RE}\s+(?:\w+\s+){{0,2}}{re.escape(normalize(v))}\b", w)]
            pos = [v for v in vals if v not in neg]
            self.covered.extend(normalize(str(v)) for v in vals)
            if neg and pos:
                self.issues.append(f"Both including and excluding values of {col} were requested.")
                self.conflict = True
            if neg:
                m = re.search(rf"\b({NEGATION_RE})\s+(?:\w+\s+){{0,2}}" + re.escape(normalize(neg[0])), w)
                self.covered.append(m.group(1))
                self.where.append(f"({ref} IS NULL OR {ref} NOT IN ({', '.join(map(_lit, neg))}))")
                self.filters.append(f"{col} is not {' or '.join(neg)}")
                self.notes.append(f"Filter: {col} is not {' or '.join(neg)}")
            if pos:
                self.where.append(f"{ref} = {_lit(pos[0])}" if len(pos) == 1 else f"{ref} IN ({', '.join(map(_lit, pos))})")
                self.filters.append(f"{col} = {' or '.join(pos)}")
                self.notes.append(f"Filter: {col} = {' or '.join(pos)}")
                # "Cardiology or Neurology": the "or" belongs to this list of values.
                for a in pos:
                    for b_ in pos:
                        if a != b_:
                            self.eat_re(rf"(?<=\b{re.escape(normalize(a))})\s+(?:or|and)\s+(?={re.escape(normalize(b_))}\b)")
                if self.compare and len(pos) >= 2 and not self.group_expr:
                    self.group_expr, self.group_label = ref, col
            filtered_cols += 1
        if filtered_cols >= 2 and re.search(r"\bor\b", self.w):
            self.issues.append("Conditions joined by OR across different fields are not supported yet.")
            self.eat_re(r"\bor\b")

    # ------------------------------------------------------------------ ordering
    def _conflicts(self, terms: list[tuple[str, str, SortIntent]]) -> None:
        seen: dict[str, tuple[str, SortIntent]] = {}
        for col, direction, s in terms:
            if col in seen and seen[col][0] != direction:
                self.issues.append("Conflicting sort directions: " + ", ".join(f"'{x.phrase}'" for x in self.sorts) + ".")
                self.conflict = True
                return
            seen.setdefault(col, (direction, s))

    def order_grouped(self, label: str, alias: str, is_time: bool, measure: str | None, rank_desc: bool,
                      rank_asc: bool, top_word) -> tuple[str, list[tuple[str, str]], tuple[str, str] | None]:
        if not self.sorts:
            if is_time:
                return f"ORDER BY {_q(label)} ASC", [(label, "ASC")], ("time", "ASC")
            d = "ASC" if rank_asc and not rank_desc else "DESC"
            return f"ORDER BY {_q(alias)} {d}", [(alias, d)], ("value", d)
        terms: list[tuple[str, str, SortIntent]] = []
        applied = None
        for i, s in enumerate(self.sorts):
            target = s.target
            ph = s.column_phrase or ""
            if ph or target == "column":
                group_words = {label.replace("_", " "), (self.group_phrase or "\0")}
                if any(phrase_in(g, ph) or phrase_in(ph, g) for g in group_words if g.strip("\0")) \
                        or ph in {"month", "year", "date", "time", "name", "names", "period"}:
                    target = "time" if is_time else "label"
                elif re.search(r"\b(count|counts|number|numbers|total|value|values|volume|frequency|amount|"
                               r"percentage|rate|share)\b", ph) or phrase_in(alias.replace("_", " "), ph) \
                        or (measure and phrase_in(measure.replace("_", " "), ph)) \
                        or (self.fact_text and phrase_in(self.fact_text, ph)) \
                        or phrase_in(self.main.name.replace("_", " ").rstrip("s"), ph) \
                        or (measure and any(phrase_in(p, ph) for p in phrases_for(self.main.name, measure))):
                    target = "value"
                elif target == "column":
                    self.issues.append(f"Could not match the sort column '{ph}' to a column in the result.")
                    continue
            if i == 0 and ((rank_desc and target == "value" and s.direction == "ASC" and (self.top_m or top_word)) or
                           (rank_asc and target == "value" and s.direction == "DESC")):
                self.issues.append(f"'{s.phrase}' contradicts the requested top/bottom ranking.")
            if target == "time" and not is_time:
                self.issues.append(f"'{s.phrase}' needs a date, but the result is grouped by {label}.")
                continue
            col = alias if target == "value" else label
            terms.append((col, s.direction, s))
            if applied is None:
                applied = (target, s.direction)
            self.notes.append(f"Sorted by {'the ' + alias if target == 'value' else label} "
                              f"{'ascending' if s.direction == 'ASC' else 'descending'} ('{s.phrase}')")
        self._conflicts(terms)
        if not terms:
            return f"ORDER BY {_q(alias)} DESC", [(alias, "DESC")], None
        dedup: list[tuple[str, str]] = []
        for col, d, _s in terms:
            if col not in [c for c, _ in dedup]:
                dedup.append((col, d))
        return "ORDER BY " + ", ".join(f"{_q(c)} {d}" for c, d in dedup), dedup, applied

    def order_listing(self, extra: dict[str, str]) -> tuple[str, list[tuple[str, str]], tuple[str, str] | None]:
        """ORDER BY for row listings. ``extra`` maps result aliases (e.g. "age") to expressions."""
        main, pol = self.main, self.policy
        terms: list[tuple[str, str, str, SortIntent]] = []   # (sql expr, label, direction, intent)
        applied = None
        date_col = getattr(self, "date_col", None) or _date_column(main)
        for s in self.sorts:
            ph = (s.column_phrase or "").strip()
            is_entity = bool(ph) and any(phrase_in(n, ph) for n in (
                main.name.replace("_", " "), main.name.replace("_", " ").rstrip("s"), *ENTITY_SYNONYMS.get(main.name, [])))
            expr = label = None
            direction = s.direction
            col = None
            if ph and re.search(r"\bages?\b", ph):
                expr, label = self.age_sql(), "age"
                if expr is None:
                    self.issues.append("Age is derived from a patient's date of birth, which this data is not "
                                       "linked to.")
                    continue
                if s.age_word:   # "oldest" is chronological-ascending; as an age it is descending
                    direction = "DESC" if s.age_word == "oldest" else "ASC"
            matched = _match_column(ph, main, pol) if ph else None
            if is_entity and matched and (matched == main.primary_key or matched.endswith("_id")):
                matched = None   # "oldest patients first": "patients" names the rows, not the patient_id column
            if ph and re.search(r"\bages?\b", ph):
                pass
            elif ph and not (is_entity and not matched):
                col = matched
                if col is None and re.search(r"\bnames?\b", ph):
                    expr, label = self.name_expr(main), "name"
                elif col is None:
                    for t in self.b.alias:   # a joined table's column ("sorted by department name")
                        tcol = _match_column(ph, self.catalog.get(t), pol)
                        if tcol:
                            expr, label = self.b.ref(t, tcol), tcol
                            break
                    if expr is None:
                        self.issues.append(f"Could not match the sort column '{ph}' to a column of {main.name}.")
                        continue
            if expr is None and col is None:
                if s.age_word and main.column("date_of_birth"):
                    expr, label = self.age_sql(), "age"
                    direction = "DESC" if s.age_word == "oldest" else "ASC"
                elif s.target == "time":
                    col = date_col
                elif s.target == "label":
                    expr, label = self.name_expr(main), (_label_column(main, pol) or "name")
                elif s.target == "value" and self.numeric_refs:
                    expr, label = self.numeric_refs[0]
                elif s.target == "value" and self.age_used:
                    expr, label = self.age_sql(), "age"
                if expr is None and col is None:
                    self.issues.append(f"'{s.phrase}' does not say which column to sort these records by "
                                       "(e.g. 'sorted by admission date ascending').")
                    continue
            if col is not None:
                expr, label = self.ref(col), col
                if s.age_word and col == "date_of_birth":
                    direction = "ASC" if s.age_word == "oldest" else "DESC"
            terms.append((expr, label, direction, s))
            if applied is None:
                applied = (s.target if s.target != "column" else "value", direction)
            self.notes.append(f"Sorted by {label} {'ascending' if direction == 'ASC' else 'descending'} ('{s.phrase}')")
        self._conflicts([(lbl, d, s) for _e, lbl, d, s in terms])
        dedup: list[tuple[str, str, str]] = []
        for expr, label, d, _s in terms:
            if label not in [x[1] for x in dedup]:
                dedup.append((expr, label, d))
        if not dedup:
            return "", [], None
        sql = " ORDER BY " + ", ".join(f"{_q(lbl) if lbl in extra else e} {d}" for e, lbl, d in dedup)
        return sql, [(lbl, d) for _e, lbl, d in dedup], applied

    # ------------------------------------------------------------------ assembly
    def assemble(self):
        main, b, pol, w = self.main, self.b, self.policy, self.w
        q_wo_group = getattr(self, "q_wo_group", w)
        notes = self.notes
        notes.insert(0, f"Main table: {main.name}")
        issues = self.issues
        which_m = self.which_m
        top_m = self.top_m
        # Text with consumed spans removed, minus the group phrase, for aggregate detection.
        running = bool(RUNNING_RE.search(w))
        ranked = bool(RANK_RE.search(w)) or any(s.ranked for s in self.sorts)
        self.eat_re(RUNNING_RE)
        self.eat_re(RANK_RE)
        w = self.w
        agg_text = w
        if self.group_phrase:
            agg_text = re.sub(rf"\b{re.escape(self.group_phrase)}\b", " ", agg_text, count=1)
        agg = None
        for pat, name in AGG_WORDS:
            if re.search(pat, agg_text):
                agg = name
                break
        if re.search(r"\bmedian\b", w):
            issues.append("Median is not supported by the rule engine (SQLite has no median function); "
                          "try average, minimum or maximum.")
        measure = measure_expr = None
        if agg:
            measure = _match_column(agg_text, main, pol, numeric=True)
            if measure:
                measure_expr = self.ref(measure)
            elif re.search(r"\bages?\b", agg_text) and self.dob_ref() is not None:
                measure, measure_expr = "age", self.age_sql()
                self.eat_re(r"\bages?\b")
            elif agg in {"MAX", "MIN"}:
                agg = None  # "highest number of ..." style; treat as count/top
            else:
                return None, None
        if which_m and not agg and not self.forced_count and hasattr(which_m, "re") \
                and which_m.re is WHICH_SUPERLATIVE_RE:
            numeric_col = _match_column(q_wo_group, main, pol, numeric=True)
            if numeric_col:
                issues.append(f"'{which_m.group(2)} {numeric_col.replace('_', ' ')}' could mean the average, total or "
                              "single maximum value — say which (e.g. 'highest average …').")
        distinct_word = DISTINCT_RE.search(w)
        is_count = bool(COUNT_RE.search(w)) or bool(self.distinct_fk) or self.forced_count
        top_word = TOPWORD_RE.search(w)
        least_word = LEASTWORD_RE.search(w)
        if self.forced_count:   # the superlative already became a sort instruction
            top_word = least_word = None

        # ---- grouping ------------------------------------------------------------------------
        date_col = getattr(self, "date_col", None)
        group_expr, group_label, group_phrase = self.group_expr, self.group_label, self.group_phrase
        if group_expr is None and self.period_case:
            group_expr, group_label = self.period_case
        if group_expr is None:
            if AGE_BAND_RE.search(w) and self.dob_ref() is not None:
                a = self.age_sql()
                group_expr = (f"CASE WHEN {a} < 18 THEN '0-17' WHEN {a} < 40 THEN '18-39' WHEN {a} < 60 THEN '40-59' "
                              f"WHEN {a} < 80 THEN '60-79' ELSE '80+' END")
                group_label = "age_group"
                self.eat_re(AGE_BAND_RE)
                self.assumptions.append("Age groups used: 0-17, 18-39, 40-59, 60-79, 80+.")
                is_count = is_count or not agg
            elif YEARLY_RE.search(w) and date_col:
                group_expr, group_label = f"substr({self.ref(date_col)}, 1, 4)", "year"
            elif QUARTERLY_RE.search(w) and date_col:
                r = self.ref(date_col)
                group_expr = (f"substr({r}, 1, 4) || '-Q' || ((CAST(substr({r}, 6, 2) AS INTEGER) + 2) / 3)")
                group_label = "quarter"
            elif TREND_RE.search(w) and date_col:
                group_expr, group_label = f"substr({self.ref(date_col)}, 1, 7)", "month"
            elif group_phrase:
                if re.fullmatch(r"(month|months)", group_phrase) and date_col:
                    group_expr, group_label = f"substr({self.ref(date_col)}, 1, 7)", "month"
                elif re.fullmatch(r"(year|years)", group_phrase) and date_col:
                    group_expr, group_label = f"substr({self.ref(date_col)}, 1, 4)", "year"
                elif re.fullmatch(r"(quarter|quarters)", group_phrase) and date_col:
                    r = self.ref(date_col)
                    group_expr = f"substr({r}, 1, 4) || '-Q' || ((CAST(substr({r}, 6, 2) AS INTEGER) + 2) / 3)"
                    group_label = "quarter"
                else:
                    col = _match_column(group_phrase, main, pol, numeric=False)
                    # Identifier columns (diagnosis_id) are poor group labels: prefer a joined label instead.
                    is_identifier = bool(col and (col == main.primary_key or col.endswith("_id")))
                    if col and not main.column(col).references and not is_identifier:
                        group_expr, group_label = self.ref(col), col
                    else:
                        def by_name(t):
                            if t is None:
                                return False
                            name = t.name.replace("_", " ")
                            return phrase_in(name.rstrip("s"), group_phrase) or phrase_in(name, group_phrase)

                        def by_column(t):
                            if t is None:
                                return False
                            col_ = _match_column(group_phrase, t, pol, numeric=False)
                            return col_ is not None and not col_.endswith("_id")

                        # Prefer a table whose name matches ("by department" -> departments), then a column match.
                        path = (_find_join_path(main.name, self.catalog, pol, by_name)
                                or _find_join_path(main.name, self.catalog, pol, by_column))
                        num_col = _match_column(group_phrase, main, pol, numeric=True)
                        if path:
                            self.group_by_table(path[-1][2], path, group_phrase)
                            group_expr, group_label = self.group_expr, self.group_label
                        elif col:
                            group_expr, group_label = self.ref(col), col
                        elif (num_col or re.search(r"\bages?\b", group_phrase)) and (top_m or top_word or least_word
                                                                                  or self.sorts) and not agg:
                            # "top 10 invoices by net amount": a ranking of rows, not a grouping
                            bottom = bool(least_word or (top_m and re.match(r"(lowest|smallest|bottom)", top_m.group(0))))
                            expr = self.ref(num_col) if num_col else self.age_sql()
                            self.rank_listing = (expr, num_col or "age", "ASC" if bottom else "DESC")
                        else:
                            # no direct path: related through a third table? (patients by department)
                            dim = next((t.name for t in self.catalog.tables.values()
                                        if pol.can_read_table(t.name) and t.name != main.name and by_name(t)), None)
                            rel = _relation(dim, main.name, self.catalog, pol) if dim else None
                            if rel and rel["distinct"]:
                                if self.where or b.joins:
                                    return None, None  # filters were built on the other table: do not guess
                                self.use_relation(dim, main.name, rel, group_phrase)
                                main, b = self.main, self.b
                                group_expr, group_label = self.group_expr, self.group_label
                                is_count = True
                            else:
                                return None, None
            elif (top_m or top_word or least_word) and not agg and not self.join_listing \
                    and not (top_m and top_m.group(0).startswith("first")):   # "first 10 admissions" = a row limit
                # "top 5 diagnoses" -> group by the entity's label (joining a catalog if needed).
                for c in main.columns:
                    if c.references and pol.can_read_column(main.name, c.name):
                        target = self.catalog.get(c.references[0])
                        lbl = _label_column(target, pol) if target else None
                        if lbl and (phrase_in(target.name.replace("_", " ").replace(" catalog", ""), w) or
                                    phrase_in(lbl.replace("_", " "), w) or target.name.endswith("_catalog")):
                            b.add_path([(main.name, c.name, target.name, c.references[1])])
                            group_expr, group_label = b.ref(target.name, lbl), lbl
                            break
                if not group_expr:
                    col = _match_column(q_wo_group, main, pol, numeric=False) or _label_column(main, pol)
                    if col and not col.endswith("_id"):
                        group_expr, group_label = self.ref(col), col
                if not group_expr and not (top_m and (LIST_RE.search(w) or self.sorts)):
                    return None, None
        if self.compare and not group_expr:
            issues.append("Say what to compare — two values of the same field (for example 'compare Cardiology "
                          "and Neurology encounters') or two periods ('this month with last month').")

        # ---- WHERE / HAVING ------------------------------------------------------------------
        where = list(self.where)
        if self.exists_sql:
            where.append(self.exists_sql)
        where_sql = (" WHERE " + " AND ".join(where)) if where else ""
        count_expr = f"COUNT(DISTINCT t0.{_q(self.distinct_fk)})" if self.distinct_fk else "COUNT(*)"
        count_alias = self.distinct_label if self.distinct_fk else "count"

        bottom = bool(top_m and re.match(r"(lowest|smallest|bottom)", top_m.group(0)))
        rank_desc = bool(top_word or (top_m and not bottom))
        rank_asc = bool(least_word or bottom)
        if rank_desc and rank_asc:
            issues.append("Both highest/top and lowest/least were requested.")
            self.conflict = True
        limit, offset = self.limit, self.offset

        def tail(n: int | None) -> str:
            if offset and not n:
                n = 1000
            return (f" LIMIT {n}" if n else "") + (f" OFFSET {offset}" if offset else "")

        def finish(sql: str, applied, shape: str, order: list[tuple[str, str]], n: int | None,
                   columns: list[str], aggs: list[str]):
            intents = []
            if self.compare:
                intents.append("comparison")
            if shape in {"rate", "share"} or which_m is not None or ranked or running:
                intents.append("analytical")
            if group_expr:
                intents.append("grouping")
            if aggs:
                intents.append("aggregation")
            if b.joins or self.exists_sql:
                intents.append("join")
            if self.has_date_filter:
                intents.append("date_time")
            if where:
                intents.append("filtering")
            if any(s.explicit for s in self.sorts) and order:
                intents.append("sorting")
            if shape == "listing" or not intents:
                intents.append("retrieval")
            priority = ["comparison", "analytical", "grouping", "aggregation", "join", "filtering", "date_time",
                        "sorting", "retrieval"]
            if shape == "listing":   # for a row listing the dominant operation is the most specific clause
                priority = ["join", "filtering", "date_time", "sorting", "retrieval"]
            primary = next((p for p in priority if p in intents), "retrieval")
            plan = {
                "intent": primary, "intents": intents, "shape": shape,
                "tables": list(b.alias), "columns": columns,
                "filters": list(self.filters), "aggregations": aggs,
                "group_by": [group_label] if group_expr else [],
                "order_by": [{"column": c, "direction": d} for c, d in order],
                "limit": n, "offset": offset,
                "joins": list(b.join_notes) + (["correlated subquery"] if self.exists_sql else []),
                "assumptions": list(self.assumptions),
                "ambiguities": list(issues),
            }
            return RulePlan(sql=sql, interpretation=notes, issues=issues, conflict=self.conflict,
                            covered_phrases=self.covered, sort=applied, leftover=self.w, plan=plan, order=order,
                            limit=n, assumptions=self.assumptions), b

        def having_sql(value: str) -> str:
            parts = [f"{value} {op} {n}" for kind, op, n in self.having]
            parts += [h.replace("COUNT(*)", value if value.startswith("COUNT") else "COUNT(*)") for h in self.having_raw()]
            return (" HAVING " + " AND ".join(parts)) if parts else ""

        # ---- rate (percentage of rows matching a value) ------------------------------------------
        rate = getattr(self, "rate", None)
        if rate:
            value, alias = rate
            if group_expr:
                notes.append(f"Grouped by: {group_label}")
                order_sql, order, applied = self.order_grouped(group_label, alias, group_label in {"month", "year", "quarter"},
                                                               None, rank_desc, rank_asc, top_word)
                sql = (f"SELECT {group_expr} AS {_q(group_label)}, {value} AS {_q(alias)}, COUNT(*) AS \"total\" "
                       f"{b.from_clause()}{where_sql} GROUP BY {group_expr} {order_sql}{tail(limit)}")
                return finish(sql, applied, "rate", order, limit, [group_label, alias, "total"], [f"percentage ({alias})"])
            if self.sorts:
                issues.append(f"Sorting ('{self.sorts[0].phrase}') does not apply to a single value.")
            return finish(f"SELECT {value} AS {_q(alias)}, COUNT(*) AS \"total\" {b.from_clause()}{where_sql}", None,
                          "rate", [], None, [alias, "total"], [f"percentage ({alias})"])

        # ---- grouped ---------------------------------------------------------------------------
        if group_expr:
            if agg and measure:
                value = f"ROUND({agg}({measure_expr}), 2)" if agg == "AVG" else f"{agg}({measure_expr})"
                alias = f"{agg.lower()}_{measure}"
                notes.append(f"Measure: {agg}({measure})")
                agg_label = f"{agg}({measure})"
            else:
                value, alias = count_expr, count_alias
                notes.append("Measure: " + (f"distinct {self.distinct_label}" if self.distinct_fk else "row count"))
                agg_label = f"COUNT(DISTINCT {self.distinct_fk})" if self.distinct_fk else "COUNT(*)"
            notes.append(f"Grouped by: {group_label}")
            is_time = group_label in {"month", "year", "quarter"}
            order_sql, order, applied = self.order_grouped(group_label, alias, is_time, measure, rank_desc, rank_asc,
                                                           top_word)
            n = limit if limit else (10 if (top_word or least_word) and not is_time and not which_m else None)
            select = [f"{group_expr} AS {_q(group_label)}", f"{value} AS {_q(alias)}"]
            cols, aggs = [group_label, alias], [agg_label]
            if RATE_RE.search(w) and not (agg and measure):
                select.append(f"ROUND(100.0 * {value} / NULLIF(SUM({value}) OVER (), 0), 2) AS \"pct_of_total\"")
                cols.append("pct_of_total")
                aggs.append("share of total (window)")
                notes.append("Added each group's percentage share of the total")
            if running and is_time:
                select.append(f"SUM({value}) OVER (ORDER BY {group_expr}) AS \"running_total\"")
                cols.append("running_total")
                aggs.append("running total (window)")
            elif running:
                issues.append("A running total needs a time grouping (for example 'by month').")
            if ranked:
                d = order[0][1] if order and order[0][0] == alias else "DESC"
                select.append(f"RANK() OVER (ORDER BY {value} {d}) AS \"rank\"")
                cols.append("rank")
                aggs.append("rank (window)")
            sql = (f"SELECT {', '.join(select)} {b.from_clause()}{where_sql}"
                   f" GROUP BY {group_expr}{having_sql(value)} {order_sql}{tail(n)}")
            return finish(sql, applied, "share" if "pct_of_total" in cols else "grouped", order, n, cols, aggs)
        if self.having or self.having_raw():
            issues.append("A condition on a group count needs a grouping (for example 'departments with more "
                          "than 500 encounters').")

        # ---- "highest net amount in ascending order": list the values in the requested order ------
        explicit_sort = [s for s in self.sorts if s.explicit]
        if agg in {"MAX", "MIN"} and measure and explicit_sort and not is_count:
            self.assumptions.append(
                f"Listed {main.name} by {_human(measure)} in the requested order; the "
                f"{'highest' if agg == 'MAX' else 'lowest'} value is the "
                f"{'last' if (agg == 'MAX') == (explicit_sort[0].direction == 'ASC') else 'first'} row.")
            for s in self.sorts:
                if s.column_phrase is None and s.target == "value":
                    s.column_phrase = measure.replace("_", " ")
            agg = None

        # ---- single value --------------------------------------------------------------------------
        if (agg and measure) or (is_count and not self.rank_listing):
            if self.sorts:
                issues.append(f"Sorting ('{self.sorts[0].phrase}') does not apply to a single value.")
            if agg and measure:
                value = f"ROUND({agg}({measure_expr}), 2)" if agg == "AVG" else f"{agg}({measure_expr})"
                notes.append(f"Measure: {agg}({measure})")
                return finish(f"SELECT {value} AS {_q(agg.lower() + '_' + measure)} {b.from_clause()}{where_sql}",
                              None, "scalar", [], None, [f"{agg.lower()}_{measure}"], [f"{agg}({measure})"])
            if distinct_word and not self.distinct_fk:
                dcol = _nearest_column(w[distinct_word.end():distinct_word.end() + 40], main, pol, numeric=None, last=False)
                if dcol:
                    notes.append(f"Measure: distinct {dcol} values")
                    return finish(f"SELECT COUNT(DISTINCT {self.ref(dcol)}) AS {_q('distinct_' + dcol)} "
                                  f"{b.from_clause()}{where_sql}", None, "scalar", [], None, [f"distinct_{dcol}"],
                                  [f"COUNT(DISTINCT {dcol})"])
            notes.append("Measure: " + (f"distinct {self.distinct_label}" if self.distinct_fk else "row count"))
            return finish(f"SELECT {count_expr} AS {_q(count_alias)} {b.from_clause()}{where_sql}", None, "scalar",
                          [], None, [count_alias], ["COUNT(DISTINCT patient_id)" if self.distinct_fk else "COUNT(*)"])

        # ---- row listing ---------------------------------------------------------------------------
        mentioned = any(phrase_in(n, w) for n in (main.name.replace("_", " "), main.name.replace("_", " ").rstrip("s"),
                                                 *ENTITY_SYNONYMS.get(main.name, [])))
        if not (LIST_RE.search(w) or where or self.sorts or self.join_listing or self.rank_listing or mentioned
                or self.limit):
            return None, None
        extra: dict[str, str] = {}
        if distinct_word:
            dcol = _nearest_column(w[distinct_word.end():distinct_word.end() + 40], main, pol, numeric=None, last=False)
            if dcol:
                order_sql, order, applied = self.order_listing({})
                if not order:
                    order_sql, order = f" ORDER BY {self.ref(dcol)} ASC", [(dcol, "ASC")]
                notes.append(f"Distinct values of {dcol}")
                sql = f"SELECT DISTINCT {self.ref(dcol)} {b.from_clause()}{where_sql}{order_sql}{tail(limit)}"
                return finish(sql, applied, "listing", order, limit, [dcol], [])
        cols = self.projection()
        select = [self.ref(c) for c in cols]
        names = list(cols)
        if self.join_listing is not None:
            jt = self.join_listing
            nm = self.name_expr(jt) if jt.column("first_name") else None
            if nm:
                select.append(f"{nm} AS {_q(jt.name.rstrip('s') + '_name')}")
                names.append(jt.name.rstrip("s") + "_name")
            for c in jt.columns:
                if pol.can_read_column(jt.name, c.name) and not c.name.endswith("_id") \
                        and c.name not in {"first_name", "last_name", "synthetic_record"}:
                    alias = c.name if c.name not in names else f"{jt.name.rstrip('s')}_{c.name}"
                    select.append(f"{b.ref(jt.name, c.name)} AS {_q(alias)}")
                    names.append(alias)
            notes.append(f"Joined {jt.name} ({'; '.join(b.join_notes)})")
        for t in list(b.alias):     # readable label of a table joined only to filter
            if t != main.name and (self.join_listing is None or t != self.join_listing.name):
                lbl = _label_column(self.catalog.get(t), pol)
                if lbl and lbl not in names:
                    select.append(f"{b.ref(t, lbl)} AS {_q(lbl)}")
                    names.append(lbl)
        if self.rank_listing:
            expr, label, direction = self.rank_listing
            if label == "age":
                self.age_used = True
            if not self.sorts:
                self.sorts.append(SortIntent("column", direction, f"by {label.replace('_', ' ')}",
                                             label.replace("_", " "), None, True))
        # Ordering is resolved first: sorting by age makes the derived age a result column.
        order_sql, order, applied = self.order_listing({"age": ""})
        if self.age_used and self.dob_ref() is not None:
            select.append(f"{self.age_sql()} AS \"age\"")
            names.append("age")
        if not order and not self.sorts and getattr(self, "date_col", None) and not self.join_listing:
            order_sql = f" ORDER BY {self.ref(self.date_col)} DESC"
            order = [(self.date_col, "DESC")]
            notes.append(f"Most recent first (by {self.date_col}) — no order was requested")
        n = limit
        notes.append(f"Listing {'up to ' + str(n) if n else 'all matching'} records")
        sql = f"SELECT {', '.join(select)} {b.from_clause()}{where_sql}{order_sql}{tail(n)}"
        return finish(sql, applied, "listing", order, n, names, [])

    def projection(self) -> list[str]:
        """Columns to show: all readable columns, or only those the question names
        ("show the city and blood group of patients")."""
        main, pol = self.main, self.policy
        allc = [c.name for c in main.columns if pol.can_read_column(main.name, c.name)]
        names = "|".join(re.escape(n) for n in sorted(
            {main.name.replace("_", " "), main.name.replace("_", " ").rstrip("s"), *ENTITY_SYNONYMS.get(main.name, [])},
            key=len, reverse=True))
        m = re.search(rf"\b(?:show|list|display|get|give me|retrieve|fetch|select|view)\s+(?:me\s+)?(?:only\s+)?(?:the\s+)?"
                      rf"(?P<cols>[a-z0-9_ \-]+?)\s+(?:of|for|from)\s+(?:all\s+|the\s+|each\s+|every\s+)?(?:{names})s?\b",
                      self.w)
        if not m:
            return allc
        text = m.group("cols")
        picked: list[tuple[int, str]] = []
        rest = text
        for c in sorted(main.columns, key=lambda c: -len(c.name)):
            if not pol.can_read_column(main.name, c.name):
                continue
            for ph in phrases_for(main.name, c.name):
                mm = _phrase_pattern(ph).search(rest)
                if mm and len(ph) >= 3:
                    picked.append((text.find(mm.group(0)), c.name))
                    rest = rest[:mm.start()] + " " * (mm.end() - mm.start()) + rest[mm.end():]
                    break
        if re.search(r"\bnames?\b", rest) and main.column("first_name"):
            picked += [(text.find("name"), "first_name"), (text.find("name") + 1, "last_name")]
            rest = re.sub(r"\bnames?\b", " ", rest)
            self.eat_re(r"\bnames?\b", 1)
        if not picked or re.sub(r"\b(?:and|the|their|its|all)\b", " ", rest).strip():
            return allc
        cols = [c for _, c in sorted(picked)]
        if main.primary_key and main.primary_key not in cols and pol.can_read_column(main.name, main.primary_key):
            cols.insert(0, main.primary_key)
        self.notes.append("Columns shown: " + ", ".join(cols))
        return cols
