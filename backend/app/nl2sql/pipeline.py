"""Natural-language → SQL pipeline.

normalise → ambiguity check → schema linking → generate (local model, or rule fallback)
→ validate (parser + role policy) → execute (read-only, authorizer, timeout) → summarise.

Every response states which engine produced the SQL. Failures are reported as failures.
"""

from __future__ import annotations

import re
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import date

import sqlglot
from sqlglot import exp

from app.config import get_settings
from app.db.hospital import DATA_QUALITY_NOTES, HospitalDB
from app.nl2sql import answer, llm
from app.nl2sql.ambiguity import check_ambiguity
from app.nl2sql.rules import generate_rules, parse_sort
from app.nl2sql.schema_index import link, normalize, related_tables, restricted_requests, schema_snippet
from app.nl2sql.summarize import suggest_chart, summarize
from app.security.permissions import DataPolicy
from app.sql.executor import QueryExecutionError, execute_validated
from app.sql.validator import SQLValidationError, describe_sql, validate_sql

ENGINE_LLM = "local-model"
ENGINE_RULES = "rule-based-fallback"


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
    return text


def _examples(hospital: HospitalDB, policy: DataPolicy) -> list[tuple[str, str]]:
    catalog = hospital.require()
    if not catalog.get("text2sql_examples"):
        return []
    conn = hospital.connect_readonly()
    try:
        rows = conn.execute("SELECT question, sql FROM text2sql_examples").fetchall()
    finally:
        conn.close()
    out = []
    for q, s in rows:
        try:
            validate_sql(s, catalog, policy, 1000)
            out.append((q, s))
        except SQLValidationError:
            continue  # example uses tables this role cannot read
    return out


def build_prompt(question: str, tables: list[str], hospital: HospitalDB, policy: DataPolicy,
                 examples: list[tuple[str, str]], previous_error: str | None = None,
                 previous_sql: str | None = None) -> str:
    catalog = hospital.require()
    snippet = schema_snippet(tables, catalog, policy)
    notes = [n for t in tables for n in DATA_QUALITY_NOTES.get(t, [])]
    # Few-shot examples that touch the linked tables (irrelevant examples mislead small models).
    relevant = [(q, s) for q, s in examples if any(re.search(rf"\b{t}\b", s) for t in tables[:4])]
    ex = "\n".join(f"Q: {q}\nSQL: {s}" for q, s in relevant[:4])
    prompt = f"""You translate hospital questions into ONE SQLite SELECT query.
Rules:
- Use ONLY the tables and columns listed below. Never invent columns.
- Read-only: a single SELECT (WITH allowed). No INSERT/UPDATE/DELETE/PRAGMA/ATTACH.
- Dates are TEXT 'YYYY-MM-DD HH:MM:SS'. Use substr(col,1,7) for month, substr(col,1,4) for year,
  date('now') for today ({date.today().isoformat()}).
- Join lookup tables to show readable names instead of ids when useful.
- Use explicit column aliases for aggregates. Use ROUND(x, 2) for averages.
- Add LIMIT 100 for listings unless the question asks for a number of rows.
- If the question cannot be answered with these tables, reply exactly: CANNOT_ANSWER: <short reason>
- Reply with the SQL only, no explanation.

Schema:
{snippet}
"""
    if notes:
        prompt += "\nData notes:\n" + "\n".join(f"- {n}" for n in notes) + "\n"
    if ex:
        prompt += f"\nExamples:\n{ex}\n"
    if previous_error and previous_sql:
        prompt += (f"\nYour previous answer was rejected.\nPrevious SQL: {previous_sql}\nError: {previous_error}\n"
                   "Write a corrected query.\n")
    prompt += f"\nQ: {question}\nSQL:"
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


def run_question(question: str, hospital: HospitalDB, policy: DataPolicy, *, engine_pref: str | None = None,
                 skip_ambiguity: bool = False, accept_interpretation: bool = False) -> PipelineResult:
    settings = get_settings()
    started = time.perf_counter()
    question = normalize_question(question)
    res = PipelineResult(status="error", question=question)
    catalog = hospital.require()
    engine_pref = engine_pref or settings.nl_engine
    if settings.nl_engine == "rules":
        engine_pref = "rules"

    def done(r: PipelineResult) -> PipelineResult:
        r.duration_ms = int((time.perf_counter() - started) * 1000)
        return r

    if not skip_ambiguity:
        amb = check_ambiguity(question, policy)
        if amb:
            res.status = "needs_clarification"
            res.clarification = amb
            res.interpretation = amb["message"]
            return done(res)

    linked = link(question, catalog, policy)

    # Explain access restrictions instead of answering a different question.
    full = link(question, catalog, DataPolicy("ADMIN"))
    full_ranked = full.ranked_tables()
    if full_ranked and not policy.can_read_table(full_ranked[0]) and full.table_scores[full_ranked[0]] >= 3:
        blocked = [t for t in full_ranked[:3] if not policy.can_read_table(t) and full.table_scores[t] >= 3]
        res.status = "cannot_answer"
        res.error_code = "restricted"
        res.error = (f"This question needs data from {', '.join(blocked)}, which the {policy.role} role is not "
                     "permitted to access. Ask an administrator if you need this access.")
        return done(res)
    denied = restricted_requests(question, catalog, policy, linked.ranked_tables()[:4])
    if denied:
        res.status = "cannot_answer"
        res.error_code = "restricted"
        res.error = (f"The question asks for {', '.join(denied)}, which is restricted for the {policy.role} role "
                     "(de-identified access). Rephrase it without identifying fields, e.g. as a count or breakdown.")
        return done(res)

    res.interpretation_steps.append(
        "Relevant tables: " + (", ".join(linked.ranked_tables()[:5]) or "none found among tables your role can access"))
    if linked.value_matches:
        vm = linked.value_matches[:6]
        res.interpretation_steps.append("Recognised values: " + ", ".join(f"{v.table}.{v.column}='{v.value}'" for v in vm))
    if not linked.ranked_tables():
        res.status = "cannot_answer"
        res.error = ("I couldn't relate this question to any table you are permitted to query. "
                     "Try naming the data (e.g. admissions, appointments, lab results) or check the Data Explorer.")
        res.error_code = "no_tables"
        return done(res)

    examples = _examples(hospital, policy)
    validated = None
    errors: list[str] = []

    # --- Rule engine (hybrid: used first when it accounts for the whole question) ------
    rule_plan = generate_rules(question, catalog, policy, linked, examples) \
        if engine_pref in {"hybrid", "auto", "rules"} else None

    used_plan = None

    def use_rules(plan) -> bool:
        nonlocal validated, used_plan
        try:
            validated = validate_sql(plan.sql, catalog, policy, settings.max_result_rows)
        except SQLValidationError as e:
            errors.append(f"Fallback SQL rejected: {e}")
            return False
        res.engine = ENGINE_RULES
        res.engine_detail = "Rule-based pattern matcher (not an AI model)"
        res.interpretation_steps.extend(plan.interpretation)
        used_plan = plan
        if not plan.confident:
            res.warnings.append("You chose to run a partial interpretation. " + _plan_gaps(plan)
                                + " Check the SQL before relying on the result.")
        return True

    # Contradictory instructions are never guessed, whichever engine is selected.
    if rule_plan and rule_plan.conflict and not accept_interpretation:
        return done(_clarify_conflict(res, rule_plan, question))

    if engine_pref == "hybrid" and rule_plan and rule_plan.confident:
        use_rules(rule_plan)
    elif accept_interpretation and rule_plan and not rule_plan.conflict:
        use_rules(rule_plan)  # the user explicitly accepted the partial interpretation

    model_status = llm.status() if validated is None and engine_pref in {"hybrid", "auto", "llm"} else None
    sort_intents, _ = parse_sort(normalize(question))

    # --- Local model --------------------------------------------------------------
    if model_status and model_status["available"]:
        tables = _llm_tables(linked, hospital, policy)
        prev_err = prev_sql = None
        for attempt in range(2):
            try:
                raw = llm.generate(build_prompt(question, tables, hospital, policy, examples, prev_err, prev_sql))
            except llm.ModelUnavailable as e:
                errors.append(str(e))
                break
            sql = llm.extract_sql(raw)
            if not sql:
                reason = llm.cannot_answer_reason(raw)
                errors.append(f"Model could not answer: {reason or 'no SQL produced'}")
                break
            try:
                candidate = validate_sql(sql, catalog, policy, settings.max_result_rows)
                sort_problem = check_sort(candidate.sql, sort_intents)
                if sort_problem:  # valid SQL that ignores the requested ordering is a wrong answer
                    raise SQLValidationError(sort_problem, "sort_mismatch")
                validated = candidate
                res.engine = ENGINE_LLM
                res.engine_detail = f"{model_status['provider']}: {model_status['model']}" + \
                    (" (self-corrected after validation error)" if attempt else "")
                break
            except SQLValidationError as e:
                errors.append(f"Model SQL rejected: {e}")
                prev_err, prev_sql = str(e), sql
                if e.code == "restricted":
                    break  # do not coach the model around access controls
    elif model_status:
        errors.append(model_status["detail"])

    # --- Rule-based fallback ----------------------------------------------------------
    if validated is None and engine_pref in {"hybrid", "auto", "rules"}:
        if rule_plan and rule_plan.confident:
            if use_rules(rule_plan) and errors:
                res.warnings.append("Local model unavailable or unsuccessful; used the rule engine. " + errors[-1])
        elif rule_plan:
            # Partially understood: do NOT execute a materially different interpretation silently.
            return done(_clarify_partial(res, rule_plan, question, errors))
        else:
            errors.append("The rule-based fallback does not support this question shape.")

    if validated is None:
        res.status = "cannot_answer"
        restricted = next((e for e in errors if "restricted" in e or "not available to the" in e), None)
        res.error = restricted or ("The question could not be converted into a safe, valid query. "
                                   + " ".join(errors[-2:]))
        res.error_code = "restricted" if restricted else "generation_failed"
        return done(res)

    res.sql = validated.sql
    res.tables = validated.tables
    res.interpretation = describe_sql(validated.sql, hide_limit=validated.limit_added)
    for t in validated.tables:
        res.warnings.extend(DATA_QUALITY_NOTES.get(t, [])[:1])
    try:
        out = execute_validated(hospital, validated, policy)
    except QueryExecutionError as e:
        res.status = "error"
        res.error = str(e)
        res.error_code = e.code
        return done(res)
    res.status = "success"
    res.columns, res.rows, res.row_count = out.columns, out.rows, out.row_count
    res.truncated, res.execution_ms = out.truncated, out.duration_ms
    if out.truncated:
        res.warnings.append(f"Showing the first {out.row_count:,} rows; the full result is larger.")
    res.summary = summarize(out.columns, out.rows, out.truncated)
    res.chart = suggest_chart(out.columns, out.rows)
    applied_sort = used_plan.sort if used_plan else _sql_sort(validated.sql)
    composed = answer.compose(question, validated.sql, out.columns, out.rows, out.truncated, applied_sort)
    res.answer, res.kpi = composed["answer"], composed["kpi"]
    return done(res)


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
    model_note = f" (The local model could not answer either: {errors[-1]})" if errors else ""
    res.clarification = {
        "kind": "partial",
        "term": None,
        "message": "I only partly understood this question. " + _plan_gaps(plan) + model_note +
                   " Rephrase it, or run the closest interpretation shown below.",
        "options": [{"label": "Run this interpretation anyway", "description": res.interpretation,
                     "question": question, "accept": True}],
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
            options.append({"label": label, "description": f"Sort {keep.target} {keep.direction.lower()}",
                            "question": rewritten})
    res.clarification = {"kind": "conflict", "term": None,
                         "message": "This question contains contradictory instructions. " + " ".join(plan.issues)
                                    + (" Which did you mean?" if options else " Please rephrase it."),
                         "options": options}
    return res


def check_sort(sql: str, intents) -> str | None:
    """Verify generated SQL honours an explicit, unambiguous sort direction in the question."""
    directions = {i.direction for i in intents}
    if len(directions) != 1 or any(i.target == "column" for i in intents):
        return None
    want = directions.pop()
    got = _sql_sort(sql)
    if got is None:
        return f"The question asks for {'ascending' if want == 'ASC' else 'descending'} order but the SQL has no ORDER BY."
    if got[1] != want:
        return (f"The question asks for {'ascending' if want == 'ASC' else 'descending'} order but the SQL sorts "
                f"{'ascending' if got[1] == 'ASC' else 'descending'}.")
    return None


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
    res = PipelineResult(status="error", question="(edited SQL)", engine="user-sql",
                         engine_detail="SQL written or edited by the user")
    try:
        validated = validate_sql(sql, hospital.require(), policy, settings.max_result_rows, strict_joins=False)
        res.sql, res.tables = validated.sql, validated.tables
        res.interpretation = describe_sql(validated.sql, hide_limit=validated.limit_added)
        res.warnings.extend(validated.notes)
        out = execute_validated(hospital, validated, policy)
    except (SQLValidationError, QueryExecutionError) as e:
        res.error, res.error_code = str(e), getattr(e, "code", "invalid_sql")
        res.status = "error"
        res.duration_ms = int((time.perf_counter() - started) * 1000)
        return res
    res.status = "success"
    res.columns, res.rows, res.row_count = out.columns, out.rows, out.row_count
    res.truncated, res.execution_ms = out.truncated, out.duration_ms
    res.summary = summarize(out.columns, out.rows, out.truncated)
    res.chart = suggest_chart(out.columns, out.rows)
    composed = answer.compose("", validated.sql, out.columns, out.rows, out.truncated, _sql_sort(validated.sql))
    res.answer, res.kpi = composed["answer"], composed["kpi"]
    res.duration_ms = int((time.perf_counter() - started) * 1000)
    return res
