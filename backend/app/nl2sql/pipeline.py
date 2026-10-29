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

from app.config import get_settings
from app.db.hospital import DATA_QUALITY_NOTES, HospitalDB
from app.nl2sql import llm
from app.nl2sql.ambiguity import check_ambiguity
from app.nl2sql.rules import generate_rules
from app.nl2sql.schema_index import link, related_tables, restricted_requests, schema_snippet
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
                 skip_ambiguity: bool = False) -> PipelineResult:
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

    def use_rules(plan) -> bool:
        nonlocal validated
        try:
            validated = validate_sql(plan.sql, catalog, policy, settings.max_result_rows)
        except SQLValidationError as e:
            errors.append(f"Fallback SQL rejected: {e}")
            return False
        res.engine = ENGINE_RULES
        res.engine_detail = "Rule-based pattern matcher (not an AI model)"
        res.interpretation_steps.extend(plan.interpretation)
        if not plan.confident:
            res.warnings.append("Low-confidence interpretation: the rule engine did not use these words: "
                                + ", ".join(plan.uncovered) + ". Check the SQL before relying on the result.")
        return True

    if engine_pref == "hybrid" and rule_plan and rule_plan.confident:
        use_rules(rule_plan)

    model_status = llm.status() if validated is None and engine_pref in {"hybrid", "auto", "llm"} else None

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
                validated = validate_sql(sql, catalog, policy, settings.max_result_rows)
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
        if rule_plan:
            if use_rules(rule_plan) and errors:
                res.warnings.append("Local model unavailable or unsuccessful; used rule-based fallback. "
                                    + errors[-1])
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
    return done(res)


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
    res.duration_ms = int((time.perf_counter() - started) * 1000)
    return res
