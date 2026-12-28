"""Natural-language → SQL pipeline.

 1. validate + normalise the input            (``normalize_question``)
 2. safety screening                          (``nlu.screen``: data changes, raw SQL, prompt injection)
 3. follow-up resolution                      (``nlu.merge_follow_up``)
 4. spelling / number / symbol normalisation  (``nlu.preprocess``, schema-aware)
 5. ambiguity check                           (``ambiguity.check_ambiguity``)
 6. schema linking + permission pre-check     (``schema_index.link`` / ``restricted_requests``)
 7. query planning                            (rule engine → structured plan; local model → structured plan)
 8. SQL validation                            (syntax → schema → permissions, ``sql.validator``)
 9. semantic verification of the SQL          (``verify.check_sql``: ordering, limit, aggregates, filters)
10. read-only execution                       (``sql.executor``: authorizer, timeout, row cap)
11. verification of the returned rows         (``verify.check_rows``)
12. answer, KPI, chart metadata               (all built from the same executed rows)

Every stage reports its own status; a stage that fails stops the pipeline and is reported as a
failure of that stage. "Executed" and "semantically verified" are separate statuses: SQL that ran is
never reported as a correct answer unless the checks say so. The response always states which engine
produced the SQL (local model or rule engine) and whether the rule engine was used as a fallback.
"""

from __future__ import annotations

import logging
import re
import time
import unicodedata
from dataclasses import asdict, dataclass, field

import sqlglot
from sqlglot import exp

from app.config import get_settings
from app.db.hospital import DATA_QUALITY_NOTES, HospitalDB
from app.nl2sql import answer, dates, llm, nlu, verify
from app.nl2sql.ambiguity import check_ambiguity
from app.nl2sql.rules import generate_rules, parse_sort
from app.nl2sql.schema_index import link, normalize, related_tables, restricted_requests, schema_snippet
from app.nl2sql.summarize import suggest_chart, summarize
from app.security.permissions import DataPolicy
from app.sql.executor import QueryExecutionError, execute_validated
from app.sql.validator import SQLValidationError, describe_sql, validate_sql

log = logging.getLogger("mednexus.nl2sql")

ENGINE_LLM = "local-model"
ENGINE_RULES = "rule-based-fallback"
ENGINE_USER = "user-sql"

STAGES = [("input", "Input validated"), ("generated", "SQL generated"), ("syntax", "Syntax validated"),
          ("schema", "Schema validated"), ("permission", "Permission approved"), ("executed", "Executed"),
          ("verified", "Semantically verified")]
SYNTAX_CODES = {"empty", "too_long", "parse_error", "multiple_statements", "not_select"}
SCHEMA_CODES = {"unknown_table", "unknown_column", "invalid_join", "too_complex"}
PERMISSION_CODES = {"restricted", "forbidden", "forbidden_function"}

# Failure categories reported to the client (see docs/NL2SQL.md).
ERROR_CATEGORIES = {
    "restricted": "permission_denied",
    "no_tables": "schema_mapping",
    "generation_failed": "sql_generation",
    "unsupported_question": "unsupported_operation",
    "unsupported_operation": "unsupported_operation",
    "prompt_injection": "unsupported_operation",
    "timeout": "timeout",
    "sql_error": "execution_failure",
    "execution_error": "execution_failure",
    "db_unavailable": "execution_failure",
    "verification_failed": "nlp_interpretation",
    "not_understood": "nlp_interpretation",
    "ambiguous": "ambiguous_request",
    **{c: "sql_validation" for c in SYNTAX_CODES | SCHEMA_CODES | {"forbidden", "forbidden_function", "invalid_sql"}},
}


UNSUPPORTED_FEATURES = re.compile(r"\b(median|standard deviation|std dev|variance|percentile|quartile|correlation|"
                                  r"regression|forecast|predict(?:ion)?|mode)\b")


class QuestionError(ValueError):
    pass


@dataclass
class PipelineResult:
    status: str  # success | error | needs_clarification | cannot_answer
    question: str
    interpretation: str | None = None
    interpretation_steps: list[str] = field(default_factory=list)
    sql: str | None = None
    engine: str | None = None
    engine_detail: str | None = None
    columns: list[str] = field(default_factory=list)
    rows: list[list] = field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    duration_ms: int = 0
    execution_ms: int = 0
    summary: str | None = None
    answer: str | None = None  # direct natural-language answer built from the result rows
    kpi: dict | None = None    # single-value results: rendered as a KPI card instead of a chart
    chart: dict | None = None
    error: str | None = None
    error_code: str | None = None
    clarification: dict | None = None
    tables: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # --- interpretation -------------------------------------------------------------------------
    normalized_question: str | None = None      # the question as it was read (typos fixed, follow-up merged)
    corrections: list[str] = field(default_factory=list)
    intent: str | None = None
    plan: dict | None = None                    # intent, tables, columns, filters, aggregations, order_by, ...
    follow_up: bool = False
    # --- statuses (kept separate on purpose) ----------------------------------------------------
    stages: list[dict] = field(default_factory=list)
    validation_status: str = "not_run"          # passed | failed | not_run
    permission_status: str = "not_run"          # approved | denied | not_run
    execution_status: str = "not_run"           # executed | failed | not_run
    verification: dict | None = None            # {"status": verified|checks_passed|unverified|failed, "checks": [...]}
    error_category: str | None = None
    hint: str | None = None
    # --- engine ---------------------------------------------------------------------------------
    mode: str | None = None                     # "llm" | "rules" | "user_sql"
    model: str | None = None
    model_available: bool | None = None
    fallback_used: bool = False
    fallback_reason: str | None = None
    column_meta: list[dict] = field(default_factory=list)
    dialect: str = "sqlite"

    def to_dict(self) -> dict:
        return asdict(self)


def normalize_question(text: str) -> str:
    if text is None:
        raise QuestionError("Please enter a question.")
    text = unicodedata.normalize("NFKC", text)
    text = "".join(ch for ch in text if ch.isprintable())
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) < 3:
        raise QuestionError("Please enter a question of at least 3 characters.")
    if len(text) > get_settings().max_question_length:
        raise QuestionError(f"Questions are limited to {get_settings().max_question_length} characters.")
    if not re.search(r"[A-Za-z]", text):
        raise QuestionError("Please enter a question in words.")
    return text


_EXAMPLE_CACHE: dict[str, tuple[object, list[tuple[str, str]]]] = {}


def _examples(hospital: HospitalDB, policy: DataPolicy) -> list[tuple[str, str]]:
    """Stored question/SQL examples this role may use. Validating them is expensive and the result only
    changes with the role or the schema, so it is kept per role and dropped whenever the catalog object is
    replaced (a committed import refreshes it)."""
    catalog = hospital.require()
    cached = _EXAMPLE_CACHE.get(policy.key)
    if cached and cached[0] is catalog:
        return cached[1]
    out: list[tuple[str, str]] = []
    if catalog.get("text2sql_examples"):
        conn = hospital.connect_readonly()
        try:
            rows = conn.execute("SELECT question, sql FROM text2sql_examples").fetchall()
        finally:
            conn.close()
        for q, s in rows:
            try:
                validate_sql(s, catalog, policy, 1000)
                out.append((q, s))
            except SQLValidationError:
                continue  # example uses tables this role cannot read
    _EXAMPLE_CACHE[policy.key] = (catalog, out)
    return out


PLAN_FORMAT = """Reply with ONE JSON object and nothing else, using exactly these keys:
{"intent": "retrieval|filtering|sorting|aggregation|grouping|comparison|join|date_time|analytical",
 "tables": ["..."], "columns": ["..."], "filters": ["column operator value"], "group_by": ["..."],
 "order_by": [{"column": "...", "direction": "ASC or DESC"}], "aggregations": ["COUNT|SUM|AVG|MIN|MAX(column)"],
 "joins": ["a.x = b.y"], "date_range": null, "limit": null, "assumptions": ["..."], "ambiguities": ["..."],
 "sql": "SELECT ..."}
If the question cannot be answered with these tables reply: {"cannot_answer": "<short reason>", "sql": null}"""


def build_prompt(question: str, tables: list[str], hospital: HospitalDB, policy: DataPolicy,
                 examples: list[tuple[str, str]], previous_error: str | None = None,
                 previous_sql: str | None = None, sort_intents: list | None = None) -> str:
    catalog = hospital.require()
    snippet = schema_snippet(tables, catalog, policy)
    notes = [n for t in tables for n in DATA_QUALITY_NOTES.get(t, [])]
    # Few-shot examples: the most similar questions first, then ones touching the linked tables
    # (irrelevant examples mislead small models).
    qwords = set(re.findall(r"[a-z]+", question.lower())) - {"the", "of", "a", "an", "by", "in", "for", "and"}

    def similarity(item) -> int:
        return len(qwords & set(re.findall(r"[a-z]+", item[0].lower())))

    relevant = [(q, s) for q, s in examples if similarity((q, s)) >= 2
                or any(re.search(rf"\b{t}\b", s) for t in tables[:4])]
    relevant.sort(key=lambda x: -similarity(x))
    ex = "\n".join(f"Q: {q}\nSQL: {s}" for q, s in relevant[:4])
    today = dates.today().isoformat()
    prompt = f"""You translate hospital questions into ONE SQLite SELECT query.
Rules:
- Use ONLY the tables and columns listed below. Never invent columns.
- Read-only: a single SELECT (WITH allowed). No INSERT/UPDATE/DELETE/PRAGMA/ATTACH.
- Dates are TEXT 'YYYY-MM-DD HH:MM:SS'. Use substr(col,1,7) for month, substr(col,1,4) for year.
  Today is {today}; resolve "last month", "this year" etc. to literal dates relative to it.
- A patient's age is (strftime('%Y','{today}') - substr(date_of_birth,1,4)); there is no age column.
- Join only on the relationships shown with "->". Join lookup tables to show names instead of ids.
- Sorting: ascending / lowest to highest / A to Z / earliest first => ASC.
  descending / highest to lowest / Z to A / latest first => DESC.
  "oldest patients first" => highest age first. Sort by several columns in the order they are asked.
- "top N" / "bottom N" => ORDER BY the measure (DESC for top, ASC for bottom) with LIMIT N.
- Use IS NULL / IS NOT NULL for missing values (never "= NULL"). Use NULLIF(x, 0) when dividing.
- Use explicit column aliases for aggregates. Use ROUND(x, 2) for averages.
- Add LIMIT 100 for listings unless the question asks for a number of rows.

Schema:
{snippet}
"""
    if notes:
        prompt += "\nData notes:\n" + "\n".join(f"- {n}" for n in notes) + "\n"
    if ex:
        prompt += f"\nExamples (SQL only shown):\n{ex}\n"
    explicit = [i for i in (sort_intents or []) if i.explicit]
    if explicit:
        prompt += "\nThe question's sort instructions, in order: " + "; ".join(
            f"{i.column_phrase or i.target} {i.direction} ('{i.phrase}')" for i in explicit) + "\n"
    if previous_error and previous_sql:
        prompt += (f"\nYour previous answer was rejected.\nPrevious SQL: {previous_sql}\nError: {previous_error}\n"
                   "Write a corrected query.\n")
    prompt += f"\n{PLAN_FORMAT}\n\nQ: {question}\nJSON:"
    return prompt


def _llm_tables(question_link, hospital: HospitalDB, policy: DataPolicy) -> list[str]:
    catalog = hospital.require()
    ranked = question_link.ranked_tables()[:5]
    out = list(ranked)
    for t in ranked[:3]:
        for r in related_tables(catalog.get(t), catalog, policy):
            if r not in out:
                out.append(r)
    return out[:9]


class _Trace:
    """Per-stage status of one pipeline run."""

    def __init__(self) -> None:
        self.state: dict[str, tuple[str, str]] = {}

    def mark(self, key: str, status: str, detail: str = "") -> None:
        self.state[key] = (status, detail)

    def export(self) -> list[dict]:
        out = []
        for key, label in STAGES:
            status, detail = self.state.get(key, ("not_run", ""))
            out.append({"key": key, "label": label, "status": status, "detail": detail})
        return out

    def validation_failed(self, code: str, message: str) -> None:
        if code in SYNTAX_CODES:
            self.mark("syntax", "failed", message)
        elif code in PERMISSION_CODES:
            self.mark("syntax", "passed")
            self.mark("permission", "failed", message)
        else:
            self.mark("syntax", "passed")
            self.mark("schema", "failed", message)

    def validation_passed(self) -> None:
        self.mark("syntax", "passed", "One read-only SELECT statement.")
        self.mark("schema", "passed", "All tables, columns and joins exist in the hospital schema.")
        self.mark("permission", "passed", "Only tables, columns and rows permitted for this role are read.")


def _column_meta(columns: list[str], rows: list[list]) -> list[dict]:
    meta = []
    for i, name in enumerate(columns):
        kinds = {("integer" if isinstance(r[i], int) and not isinstance(r[i], bool) else
                  "real" if isinstance(r[i], float) else "null" if r[i] is None else "text") for r in rows[:200]}
        kinds.discard("null") if len(kinds) > 1 else None
        kind = "number" if kinds == {"integer", "real"} else (next(iter(kinds)) if len(kinds) == 1 else
                                                               "mixed" if kinds else "unknown")
        meta.append({"name": name, "type": kind})
    return meta


HINTS = {
    "restricted": "Ask for data your role can access, or ask an administrator if you need this access.",
    "no_tables": "Name the data you want (for example admissions, appointments, lab results). The Data Explorer "
                 "lists what is available.",
    "unsupported_question": "Rephrase it as one of the supported shapes: a count, a listing with conditions, a "
                            "breakdown 'by' a category, a top-N ranking or a trend over time.",
    "generation_failed": "Try rephrasing it, or name the table and the condition explicitly.",
    "timeout": "Narrow the question (add a date range or a condition) so less data has to be scanned.",
    "sql_error": "This is a problem with the generated query, not with your data. Try rephrasing the question.",
    "verification_failed": "The generated query did not match what was asked, so it was not shown as an answer. "
                           "Rephrase the question, stating the order or limit explicitly.",
    "unsupported_operation": "Ask a question that reads data, for example 'how many patients are there?'.",
    "prompt_injection": "Ask a question about the hospital data.",
}


def run_question(question: str, hospital: HospitalDB, policy: DataPolicy, *, engine_pref: str | None = None,
                 skip_ambiguity: bool = False, accept_interpretation: bool = False,
                 previous_question: str | None = None) -> PipelineResult:
    settings = get_settings()
    started = time.perf_counter()
    question = normalize_question(question)
    res = PipelineResult(status="error", question=question)
    trace = _Trace()
    trace.mark("input", "passed", "Question length and characters are valid.")
    catalog = hospital.require()
    engine_pref = engine_pref or settings.nl_engine
    if settings.nl_engine == "rules":
        engine_pref = "rules"
    wants_model = engine_pref in {"hybrid", "auto", "llm"}

    def done(r: PipelineResult) -> PipelineResult:
        r.duration_ms = int((time.perf_counter() - started) * 1000)
        r.stages = trace.export()
        if r.status == "needs_clarification":
            kind = (r.clarification or {}).get("kind")
            r.error_category = "nlp_interpretation" if kind == "partial" else "ambiguous_request"
        elif r.status != "success":
            r.error_category = ERROR_CATEGORIES.get(r.error_code or "", "sql_generation")
            r.hint = r.hint or HINTS.get(r.error_code or "")
        if r.duration_ms > settings.slow_query_ms:
            log.warning("slow question (%d ms, engine=%s, status=%s)", r.duration_ms, r.engine, r.status)
        return r

    def fail(status: str, code: str, message: str) -> PipelineResult:
        res.status, res.error_code, res.error = status, code, message
        return done(res)

    # --- safety screening ---------------------------------------------------------------------
    blocked = nlu.screen(question)
    if blocked:
        trace.mark("input", "failed", "Not a read-only question about hospital data.")
        return fail("cannot_answer", blocked[0], blocked[1])

    # --- follow-up + normalisation ----------------------------------------------------------------
    text = question
    if previous_question:
        text = nlu.merge_follow_up(question, previous_question)
        res.follow_up = True
        res.interpretation_steps.append(f"Follow-up read as: “{text}”")
    prep = nlu.preprocess(text, catalog)
    text = prep.text
    res.normalized_question = text
    res.corrections = prep.notes
    res.interpretation_steps.extend(prep.notes)

    if not skip_ambiguity:
        amb = check_ambiguity(text, policy)
        if amb:
            res.status = "needs_clarification"
            amb.setdefault("kind", "ambiguity")
            res.clarification = amb
            res.interpretation = amb["message"]
            return done(res)

    linked = link(text, catalog, policy)

    # Explain access restrictions instead of answering a different question.
    full = link(text, catalog, DataPolicy("ADMIN"))
    full_ranked = full.ranked_tables()
    # …either because the best-matching table is off limits, or because a table the role cannot read
    # is named outright (score >= 5 means its name appears in the question).
    named_blocked = [t for t in full_ranked[:4] if not policy.can_read_table(t) and full.table_scores[t] >= 5]
    if full_ranked and ((not policy.can_read_table(full_ranked[0]) and full.table_scores[full_ranked[0]] >= 3)
                        or named_blocked):
        blocked_tables = [t for t in full_ranked[:4] if not policy.can_read_table(t) and full.table_scores[t] >= 3]
        res.permission_status = "denied"
        trace.mark("permission", "failed", "The question needs tables this role cannot read.")
        return fail("cannot_answer", "restricted",
                    f"This question needs data from {', '.join(blocked_tables)}, which the {policy.role} role is not "
                    "permitted to access. Ask an administrator if you need this access.")
    denied = restricted_requests(text, catalog, policy, linked.ranked_tables()[:4])
    if denied:
        res.permission_status = "denied"
        trace.mark("permission", "failed", "The question asks for restricted fields.")
        return fail("cannot_answer", "restricted",
                    f"The question asks for {', '.join(denied)}, which is restricted for the {policy.role} role "
                    "(de-identified access). Rephrase it without identifying fields, e.g. as a count or breakdown.")

    res.interpretation_steps.append(
        "Relevant tables: " + (", ".join(linked.ranked_tables()[:5]) or "none found among tables your role can access"))
    if linked.value_matches:
        vm = linked.value_matches[:6]
        res.interpretation_steps.append("Recognised values: " + ", ".join(f"{v.table}.{v.column}='{v.value}'" for v in vm))
    if not linked.ranked_tables():
        return fail("cannot_answer", "no_tables",
                    "I couldn't relate this question to any table you are permitted to query. "
                    "Try naming the data (e.g. admissions, appointments, lab results) or check the Data Explorer.")

    examples = _examples(hospital, policy)
    validated = None
    errors: list[str] = []
    checks: list[verify.Check] = []
    q_norm = normalize(text)
    sort_intents, _ = parse_sort(q_norm)

    # Statistics SQLite cannot compute are refused for every engine: a model asked for a median
    # would quietly return an average under that name.
    feature = UNSUPPORTED_FEATURES.search(q_norm)
    if feature:
        return fail("cannot_answer", "unsupported_question",
                    f"'{feature.group(0).capitalize()}' cannot be computed by this system (SQLite has no such "
                    "function), so the question was not run. Averages, totals, counts, minimums, maximums and "
                    "percentages are supported.")

    # --- Rule engine (hybrid: used first when it accounts for the whole question) ------
    rule_plan = generate_rules(text, catalog, policy, linked, examples, list(prep.literals.values())) \
        if engine_pref in {"hybrid", "auto", "rules"} else None

    used_plan = None
    rules_refused: list[str] = []

    def use_rules(plan) -> bool:
        nonlocal validated, used_plan, checks
        try:
            candidate = validate_sql(plan.sql, catalog, policy, settings.max_result_rows)
        except SQLValidationError as e:
            errors.append(f"Fallback SQL rejected: {e}")
            trace.mark("generated", "passed", "Built by the rule engine.")
            trace.validation_failed(e.code, str(e))
            if e.code == "restricted":
                rules_refused.append(str(e))
            return False
        from_plan = bool(plan.plan) and plan.plan.get("intent") != "example"
        plan_checks = verify.check_sql(candidate.sql, q_norm, sort_intents, expected_order=plan.order,
                                       expected_limit=plan.limit, from_plan=from_plan) if from_plan else []
        if any(c.status == verify.FAIL for c in plan_checks):
            errors.append("Rule SQL failed verification: " + "; ".join(c.detail for c in plan_checks
                                                                       if c.status == verify.FAIL))
            return False
        validated, checks = candidate, plan_checks
        res.engine = ENGINE_RULES
        res.engine_detail = "Rule-based pattern matcher (not an AI model)"
        res.mode = "rules"
        res.interpretation_steps.extend(plan.interpretation)
        res.plan = dict(plan.plan) if plan.plan else None
        res.intent = (plan.plan or {}).get("intent")
        used_plan = plan
        if not plan.confident:
            res.warnings.append("You chose to run a partial interpretation. " + _plan_gaps(plan)
                                + " Check the SQL before relying on the result.")
        return True

    # Contradictory instructions are never guessed, whichever engine is selected.
    if rule_plan and rule_plan.conflict and not accept_interpretation:
        return done(_clarify_conflict(res, rule_plan, text))

    if engine_pref == "hybrid" and rule_plan and rule_plan.confident:
        use_rules(rule_plan)
    elif accept_interpretation and rule_plan and not rule_plan.conflict:
        use_rules(rule_plan)  # the user explicitly accepted the partial interpretation

    # The rule engine's *explicit* findings are never overridden by the model:
    # * a query refused because it reads restricted data stays refused;
    # * an instruction it recognised but found contradictory or unsupported ("top 5 … ascending",
    #   "OR across different fields", "sort … which column?") goes back to the user.
    # The model is only asked to fill vocabulary gaps (words the rules did not recognise).
    if validated is None and rules_refused:
        res.permission_status = "denied"
        return fail("cannot_answer", "restricted", rules_refused[0])
    if validated is None and rule_plan and rule_plan.issues and not accept_interpretation:
        if wants_model:
            probe = llm.status()
            res.model_available, res.model = bool(probe["available"]), probe.get("model")
        return done(_clarify_partial(res, rule_plan, text, errors))

    model_status = llm.status() if validated is None and wants_model else None
    if wants_model:
        probe = model_status or llm.status()
        res.model_available = bool(probe["available"])
        res.model = probe.get("model")

    # --- Local model --------------------------------------------------------------
    model_failed_reason = None
    if model_status and model_status["available"]:
        tables = _llm_tables(linked, hospital, policy)
        prev_err = prev_sql = None
        for attempt in range(2):
            try:
                raw = llm.generate(build_prompt(text, tables, hospital, policy, examples, prev_err, prev_sql,
                                                sort_intents), max_tokens=700)
            except llm.ModelUnavailable as e:
                errors.append(str(e))
                model_failed_reason = "the local model did not respond"
                break
            structured = llm.parse_structured(raw)
            sql = structured["sql"] if structured else llm.extract_sql(raw)
            if not sql:
                reason = (structured or {}).get("cannot_answer") or llm.cannot_answer_reason(raw)
                errors.append(f"Model could not answer: {reason or 'no SQL produced'}")
                model_failed_reason = "the local model could not produce a query"
                break
            sql = _float_division(sql)
            try:
                if structured:
                    _check_model_plan(structured, catalog, policy)
                candidate = validate_sql(sql, catalog, policy, settings.max_result_rows)
                model_checks = verify.check_sql(candidate.sql, q_norm, sort_intents)
                if candidate.limit_added:
                    model_checks = [c if c.name != "limit" else verify.check_limit("SELECT 1", q_norm)
                                    for c in model_checks]
                failed = [c for c in model_checks if c.status == verify.FAIL]
                if failed:  # valid SQL that ignores the requested ordering/limit/filter is a wrong answer
                    raise SQLValidationError(" ".join(c.detail for c in failed), "sort_mismatch"
                                             if failed[0].name == "sorting" else "semantic_mismatch")
                validated, checks = candidate, model_checks
                res.engine = ENGINE_LLM
                res.mode = "llm"
                res.engine_detail = f"{model_status['provider']}: {model_status['model']}" + \
                    (" (self-corrected after validation error)" if attempt else "")
                res.plan = _model_plan(structured, candidate) if structured else None
                res.intent = (res.plan or {}).get("intent")
                trace.mark("generated", "passed", "Generated by the local model"
                           + (" (second attempt after a rejected query)." if attempt else "."))
                break
            except SQLValidationError as e:
                errors.append(f"Model SQL rejected: {e}")
                prev_err, prev_sql = str(e), sql
                model_failed_reason = "the local model's query was rejected by validation"
                if e.code == "restricted":
                    break  # do not coach the model around access controls
    elif model_status:
        errors.append(model_status["detail"])
        model_failed_reason = "the local model is not running"

    # --- Rule-based fallback ----------------------------------------------------------
    if validated is None and engine_pref in {"hybrid", "auto", "rules"}:
        if rule_plan and rule_plan.confident:
            use_rules(rule_plan)
        elif rule_plan:
            # Partially understood: do NOT execute a materially different interpretation silently.
            if wants_model:
                res.fallback_used, res.fallback_reason = True, model_failed_reason
            return done(_clarify_partial(res, rule_plan, text, errors))
        else:
            errors.append("The rule-based fallback does not support this question shape.")
    if validated is not None and res.mode == "rules" and wants_model and model_failed_reason:
        res.fallback_used, res.fallback_reason = True, model_failed_reason

    if validated is None:
        restricted = next((e for e in errors if "restricted" in e or "not available to the" in e), None)
        if wants_model and model_failed_reason:
            res.fallback_used, res.fallback_reason = True, model_failed_reason
        if restricted:
            res.permission_status = "denied"
            trace.mark("permission", "failed", "The generated query touched restricted data.")
            return fail("cannot_answer", "restricted", restricted)
        trace.mark("generated", "failed", "No engine produced a query that passed validation.")
        if res.model_available:
            return fail("cannot_answer", "generation_failed",
                        "I couldn't answer this question reliably. Try rephrasing it, or name the data "
                        "you want (for example admissions, lab results or appointments).")
        feature = UNSUPPORTED_FEATURES.search(q_norm)
        if feature:
            return fail("cannot_answer", "unsupported_question",
                        f"'{feature.group(0).capitalize()}' is not something the built-in query rules can compute "
                        "(SQLite has no such function), so the question was not run. Averages, totals, counts, "
                        "minimums, maximums and percentages are supported.")
        return fail("cannot_answer", "unsupported_question",
                    "This question is outside what the built-in query rules understand, so it was not run. "
                    "Supported shapes are counts, listings with conditions, breakdowns 'by' a category, "
                    "top-N rankings and trends over time.")

    if not trace.state.get("generated"):
        trace.mark("generated", "passed", "Built by the rule engine from the schema.")
    trace.validation_passed()
    res.validation_status, res.permission_status = "passed", "approved"
    res.sql = validated.sql
    res.tables = validated.tables
    res.interpretation = describe_sql(validated.sql, hide_limit=validated.limit_added)
    try:
        out = execute_validated(hospital, validated, policy)
    except QueryExecutionError as e:
        res.execution_status = "failed"
        trace.mark("executed", "failed", str(e))
        if e.code == "restricted":
            res.permission_status = "denied"
        return fail("error", e.code, str(e))
    res.execution_status = "executed"
    trace.mark("executed", "passed", f"{out.row_count:,} rows in {out.duration_ms} ms (read-only connection).")
    if out.duration_ms > settings.slow_query_ms:
        log.warning("slow query (%d ms): %s", out.duration_ms, " ".join(validated.sql.split())[:300])
        res.warnings.append(f"This query took {out.duration_ms:,} ms in the database.")

    # --- verification of what actually came back ------------------------------------------------
    plan_limit = used_plan.limit if used_plan else None
    checks = checks + verify.check_rows(validated.sql, out.columns, out.rows, plan_limit)
    state = verify.overall(checks)
    if state == "failed":
        trace.mark("verified", "failed", "; ".join(c.detail for c in checks if c.status == verify.FAIL))
        res.verification = {"status": "failed", "checks": [c.to_dict() for c in checks]}
        return fail("error", "verification_failed",
                    "The query ran, but its result does not match what was asked ("
                    + "; ".join(c.detail for c in checks if c.status == verify.FAIL) + "). It is not shown as an answer.")
    if used_plan is not None and not used_plan.confident:
        vstatus, vdetail = "unverified", "A partial interpretation was run at your request."
    elif res.engine == ENGINE_LLM:
        vstatus = "checks_passed"
        vdetail = ("Written by the local AI model. It passed the automatic checks (ordering, limit, aggregates, "
                   "conditions), but those checks cannot prove the query answers the question — review the SQL "
                   "before relying on the result.")
        res.warnings.append("This answer was written by the AI model and is not verified against an interpreted "
                            "plan. Check the SQL below before relying on it.")
    elif used_plan is not None and not used_plan.plan.get("shape"):
        vstatus, vdetail = "verified", "Matched a supplied, pre-validated example query."
    else:
        vstatus, vdetail = "verified", "The SQL was built from the interpreted plan and the result matches it."
    res.verification = {"status": vstatus, "detail": vdetail, "checks": [c.to_dict() for c in checks]}
    trace.mark("verified", "passed" if vstatus == "verified" else "partial", vdetail)

    res.status = "success"
    res.columns, res.rows, res.row_count = out.columns, out.rows, out.row_count
    res.truncated, res.execution_ms = out.truncated, out.duration_ms
    res.column_meta = _column_meta(out.columns, out.rows)
    if validated.patient_scoped:
        res.warnings.append("Row-level results are limited to patients in your care (assignments, appointments, "
                            "emergency cases and authorised referrals). Counts and breakdowns cover the whole hospital.")
    if out.truncated:
        res.warnings.append(f"Showing the first {out.row_count:,} rows; the full result is larger.")
    if used_plan:
        res.warnings.extend(a for a in used_plan.assumptions if a not in res.warnings)
    res.summary = summarize(out.columns, out.rows, out.truncated)
    res.chart = suggest_chart(out.columns, out.rows)
    applied_sort = used_plan.sort if used_plan else _sql_sort(validated.sql)
    composed = answer.compose(text, validated.sql, out.columns, out.rows, out.truncated, applied_sort)
    res.answer, res.kpi = composed["answer"], composed["kpi"]
    return done(res)


def _check_model_plan(plan: dict, catalog, policy: DataPolicy) -> None:
    """The model's structured plan is validated before its SQL is even parsed."""
    for t in plan.get("tables") or []:
        if catalog.get(t) is None:
            raise SQLValidationError(f"The plan lists table '{t}', which does not exist. Use only the schema given.",
                                     "unknown_table")
        if not policy.can_read_table(t):
            raise SQLValidationError(f"Table '{t}' is not available to the {policy.role} role.", "restricted")
    for o in plan.get("order_by") or []:
        if isinstance(o, dict) and str(o.get("direction", "")).upper() not in {"ASC", "DESC", ""}:
            raise SQLValidationError("order_by.direction must be ASC or DESC.", "invalid_plan")


def _model_plan(structured: dict, validated) -> dict:
    """What the model said it would do, corrected against the SQL that was actually validated: tables,
    ordering and limit always come from the parsed SQL, never from the model's own description."""
    order = verify.order_terms(validated.sql)
    return {
        "intent": structured.get("intent") or "unspecified",
        "intents": [structured.get("intent")] if structured.get("intent") else [],
        "shape": "model",
        "tables": validated.tables,
        "columns": [str(c) for c in structured.get("columns") or []][:20],
        "filters": [str(f) for f in structured.get("filters") or []][:12],
        "aggregations": [str(a) for a in structured.get("aggregations") or []][:8],
        "group_by": [str(g) for g in structured.get("group_by") or []][:6],
        "order_by": [{"column": c, "direction": d} for c, d in order],
        "limit": None if validated.limit_added else verify.outer_limit(validated.sql),
        "offset": None,
        "joins": [str(j) for j in structured.get("joins") or []][:8],
        "assumptions": [str(a) for a in structured.get("assumptions") or []][:6],
        "ambiguities": [str(a) for a in structured.get("ambiguities") or []][:6],
    }


def _plan_gaps(plan) -> str:
    parts = []
    if plan.uncovered:
        parts.append("Not understood: " + ", ".join(f"'{w}'" for w in plan.uncovered) + ".")
    parts.extend(plan.issues)
    return " ".join(parts)


def _clarify_partial(res: PipelineResult, plan, question: str, errors: list[str]) -> PipelineResult:
    res.status = "needs_clarification"
    res.interpretation = describe_sql(plan.sql)
    res.interpretation_steps.extend(plan.interpretation)
    res.plan = dict(plan.plan) if plan.plan else None
    res.intent = (plan.plan or {}).get("intent")
    res.sql = None
    res.clarification = {
        "kind": "partial",
        "term": None,
        "message": "I only partly understood this question. " + _plan_gaps(plan) +
                   " Rephrase it, or run the closest interpretation shown below.",
        "options": [{"label": "Run this interpretation anyway", "description": res.interpretation,
                     "question": question, "accept": True}],
        "sql_preview": plan.sql,
    }
    return res


def _clarify_conflict(res: PipelineResult, plan, question: str) -> PipelineResult:
    res.status = "needs_clarification"
    q = normalize(question)
    sorts, _ = parse_sort(q)
    options = []
    for keep in sorts:
        rewritten = q
        for other in sorts:
            if other is not keep:
                rewritten = re.sub(rf"(?<![a-z0-9]){re.escape(other.phrase)}(?![a-z0-9])", " ", rewritten)
        rewritten = re.sub(r"\s+", " ", rewritten).strip()
        label = ("Ascending" if keep.direction == "ASC" else "Descending") + f" ('{keep.phrase}')"
        if rewritten not in [o["question"] for o in options]:
            options.append({"label": label, "description": f"Sort {keep.column_phrase or keep.target} "
                                                           f"{keep.direction.lower()}", "question": rewritten})
    res.clarification = {"kind": "conflict", "term": None,
                         "message": "This question contains contradictory instructions. " + " ".join(plan.issues)
                                    + (" Which did you mean?" if options else " Please rephrase it."),
                         "options": options}
    return res


def _float_division(sql: str) -> str:
    """SQLite divides two integers as integers, so a model-written ratio such as
    ``SUM(...) * 100 / COUNT(*)`` silently truncates (19 instead of 19.12). Every division in
    model-written SQL is made a real-number division. Rule-built SQL already uses ``100.0``, and SQL
    typed by a user is never rewritten."""
    try:
        statements = sqlglot.parse(sql, read="sqlite")
    except sqlglot.errors.SqlglotError:
        return sql  # unparseable text goes to the validator unchanged, which rejects it
    if len(statements) != 1 or statements[0] is None:
        return sql  # never reshape multi-statement text: the validator must see exactly what was written
    tree = statements[0]

    def widen(node):
        if isinstance(node, exp.Div) and not isinstance(node.this, exp.Cast):
            return exp.Div(this=exp.Cast(this=node.this.copy(), to=exp.DataType.build("REAL")),
                           expression=node.expression.copy())
        return node

    return tree.transform(widen).sql(dialect="sqlite")


def check_sort(sql: str, intents) -> str | None:
    """Verify generated SQL honours the sort instructions in the question (None = no problem)."""
    c = verify.check_sort(sql, list(intents))
    return c.detail if c.status == verify.FAIL else None


def _sql_sort(sql: str) -> tuple[str, str] | None:
    try:
        tree = sqlglot.parse_one(sql, read="sqlite")
    except sqlglot.errors.SqlglotError:
        return None
    order = tree.args.get("order")
    if not order or not order.expressions:
        return None
    first = order.expressions[0]
    direction = "DESC" if first.args.get("desc") else "ASC"
    select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    agg_aliases = {p.alias.lower() for p in (select.expressions if select is not None else [])
                   if isinstance(p, exp.Alias) and p.find(exp.AggFunc)}
    node = first.this
    is_value = bool(node.find(exp.AggFunc)) or (isinstance(node, exp.Column) and node.name.lower() in agg_aliases)
    return ("value" if is_value else "label"), direction


def run_sql_text(sql: str, hospital: HospitalDB, policy: DataPolicy) -> PipelineResult:
    """Run user-edited SQL through the same validation/execution path."""
    settings = get_settings()
    started = time.perf_counter()
    res = PipelineResult(status="error", question="(edited SQL)", engine=ENGINE_USER, mode="user_sql",
                         engine_detail="SQL written or edited by the user", intent="user_sql")
    trace = _Trace()
    trace.mark("input", "passed")
    trace.mark("generated", "skipped", "Written by the user.")

    def done() -> PipelineResult:
        res.duration_ms = int((time.perf_counter() - started) * 1000)
        res.stages = trace.export()
        if res.status != "success":
            res.error_category = ERROR_CATEGORIES.get(res.error_code or "", "sql_validation")
            res.hint = HINTS.get(res.error_code or "")
        return res

    try:
        validated = validate_sql(sql, hospital.require(), policy, settings.max_result_rows, strict_joins=False)
    except SQLValidationError as e:
        res.error, res.error_code = str(e), e.code
        res.validation_status = "failed"
        if e.code == "restricted":
            res.permission_status = "denied"
        trace.validation_failed(e.code, str(e))
        return done()
    trace.validation_passed()
    res.validation_status, res.permission_status = "passed", "approved"
    res.sql, res.tables = validated.sql, validated.tables
    res.interpretation = describe_sql(validated.sql, hide_limit=validated.limit_added)
    res.warnings.extend(validated.notes)
    try:
        out = execute_validated(hospital, validated, policy)
    except QueryExecutionError as e:
        res.error, res.error_code = str(e), e.code
        res.execution_status = "failed"
        trace.mark("executed", "failed", str(e))
        return done()
    res.execution_status = "executed"
    trace.mark("executed", "passed", f"{out.row_count:,} rows in {out.duration_ms} ms (read-only connection).")
    checks = verify.check_rows(validated.sql, out.columns, out.rows)
    if any(c.status == verify.FAIL for c in checks):
        res.error_code = "verification_failed"
        res.error = "The rows returned are not in the order the SQL asks for."
        trace.mark("verified", "failed", res.error)
        return done()
    res.verification = {"status": "not_applicable", "detail": "SQL written by the user: there is no question to "
                        "verify it against. Row order was checked against its ORDER BY.",
                        "checks": [c.to_dict() for c in checks]}
    trace.mark("verified", "skipped", "User-written SQL.")
    res.status = "success"
    res.columns, res.rows, res.row_count = out.columns, out.rows, out.row_count
    res.truncated, res.execution_ms = out.truncated, out.duration_ms
    res.column_meta = _column_meta(out.columns, out.rows)
    if validated.patient_scoped:
        res.warnings.append("Row-level results are limited to patients in your care (assignments, appointments, "
                            "emergency cases and authorised referrals). Counts and breakdowns cover the whole hospital.")
    res.summary = summarize(out.columns, out.rows, out.truncated)
    res.chart = suggest_chart(out.columns, out.rows)
    composed = answer.compose("", validated.sql, out.columns, out.rows, out.truncated, _sql_sort(validated.sql))
    res.answer, res.kpi = composed["answer"], composed["kpi"]
    return done()
