# MEDNEXUS AI — NL2SQL engine overhaul: development report

Branch: `feature/nl2sql-overhaul` (created from `main`; the uncommitted work that was already on `main`
was carried over untouched). Nothing is committed yet. Evidence files are in `docs/evaluation/`.

## 1. Initial audit (before changes)

| Area | Finding |
|---|---|
| Stack | React 18 + TypeScript + Vite, FastAPI, SQLite, sqlglot, Pytest/Vitest — all present and working. Pandas is not used by the query path. |
| Database | 57 tables / 91,913 rows, re-verified from the working copy. Original file opened read-only and SHA-256-checked; working copy + separate application DB. Correct. |
| Ollama / Qwen 2.5 3B | Installed (`qwen2.5:3b` present locally) but the server was **not running**, so every question used the rule fallback. The pipeline reported this honestly. |
| Validation & execution | Strong already: parser-based validator, role-filtered column qualification, row filters, SQLite authorizer, timeout, row cap. |
| Rule engine | Only fixed shapes. Probe of the brief's example questions: **all five "age > 50" phrasings failed** (no age concept), "departments with the most patients" failed, "oldest patients first" sorted by `patient_id`, "earliest appointments first" sorted by id, multiple sort columns unsupported, `OR`/`LIKE`/`IS NULL`/`HAVING`/`EXISTS`/relative dates unsupported, typos unsupported. |
| Statuses | One `status`; "success" meant "SQLite executed it". No semantic verification of rule SQL, no row-order check. |
| History | Stored question/SQL/status only; no intent, plan, verification, engine or fallback; no delete; no date filter. |
| Audit | Query events recorded, but refused/denied queries were indistinguishable from failures; no `ACCESS_DENIED` for query-level refusals. |
| Query Studio | SQL hidden behind "Show SQL"; no interpretation panel; no engine/fallback indicator. |
| Tests | 432 passed, 1 skipped (live-model test). |

## 2. Historical bugs — status

| # | Bug | Fix | Evidence |
|---|---|---|---|
| 1 | Ascending requests produced DESC | New `sorting.py` (direction vocabulary, per-column directions, `oldest/youngest` resolved against the column type), plan-vs-SQL check before execution, **returned-row order check after execution** | 32 sorting cases in the dataset; `test_direction_vocabulary` (20 phrases), `test_oldest_depends_on_the_column`, `test_wrong_direction_from_the_model_is_rejected_then_corrected` |
| 2 | False success status | Separate `validation_status`, `permission_status`, `execution_status`, `verification.status` and per-stage trace; failed verification returns no rows | `test_execution_and_semantic_status_are_separate`, UI test "never shows a success state…" |
| 3 | History search / rerun | Typo-tolerant search kept; date filters, detail view, delete added; rerun re-runs the whole pipeline under current permissions | `test_history_search_date_filter_and_delete`, `test_rerun_rechecks_current_permissions` |
| 4 | Try Asking layout | Collapsed by default (was already fixed; test kept) | `Try asking` UI test |
| 5 | Dropdown ordering | Existing `sortValues/sortOptions` kept; builder metrics keep their meaningful order | `lib.test.ts` |
| 6 | Chart builder missing aggregation/measure options | 26 of the builder's tables have no numeric column, so Average/Sum showed an empty measure list. Server now returns per-table metrics; Min/Max accept dates (earliest/latest) | `custom chart builder (Bug 6)` tests |
| 7 | Overlapping/clipped chart labels | Category axis switches to angled ticks with reserved height when labels don't fit; pie labels hidden on <5% slices | `chart labels (Bug 7)` test |
| 8 | Audit filtering | Query outcomes are now `success / denied / blocked / failed / not_answered / clarification`, plus an `ACCESS_DENIED` event for refused queries | `test_failed_and_denied_queries_are_audited` |
| 9 | SQL visibility | SQL panel always rendered (line numbers, highlighting, copy, dialect, validation badge); shows "no SQL was produced — why" when refused | UI test "always-visible SQL" |
| 10 | Result consistency | Answer, KPI, chart and table built from the same rows; two wording bugs found in live testing and fixed ("Found showing the first…", COUNT DISTINCT patients described as "number of encounters") | `test_explanation_matches_the_counted_column` |

## 3. Architecture and pipeline

`backend/app/nl2sql/` — each stage reports into `PipelineResult.stages`:

1. **Input validation & normalisation** (`pipeline.normalize_question`)
2. **Safety screening** (`nlu.screen`): data-changing requests, raw SQL, prompt-injection and tautology patterns are refused before anything else.
3. **Follow-up resolution** (`nlu.merge_follow_up`): the follow-up is merged into a stand-alone question and run through the *full* pipeline, so permissions are re-checked every time.
4. **Spelling / number / symbol normalisation** (`nlu.preprocess`): corrections are drawn only from words that exist in the schema, stored category values or the query grammar; every correction is reported.
5. **Ambiguity check** (`ambiguity.py`, unchanged)
6. **Schema linking + permission pre-check** (`schema_index.py`): entity and column synonyms (`ENTITY_SYNONYMS`, `COLUMN_SYNONYMS`) are applied only when the table/column exists and the role can read it.
7. **Query planning** — rule planner (`rules.py`, rewritten) produces a structured plan: intent, tables, columns, filters, aggregations, group by, ORDER BY terms with directions, limit/offset, joins, assumptions. Joins follow catalog relationships only; when two tables are related only through a third (patients ↔ departments via encounters) counts use `COUNT(DISTINCT …)` to avoid row inflation, and this is stated as an assumption.
8. **Local model** (`llm.py`): asked for a structured JSON plan (`format: json`); the plan's tables are checked before its SQL is parsed. The model is used **only to fill vocabulary gaps** — it can never override a refusal or a clarification the rule engine raised (see §8).
9. **SQL validation** (`sql/validator.py`): existing parser-based validation plus complexity limits (joins, nested subqueries, set operations).
10. **Semantic verification of the SQL** (`verify.py`): ORDER BY directions vs. the plan / the question, LIMIT, aggregate, grouping, numeric comparisons, and "a restricting question must have a condition".
11. **Read-only execution** (`sql/executor.py`, unchanged).
12. **Verification of the returned rows**: actual row order and row count are checked.
13. **Answer / KPI / chart metadata** (`answer.py`, `summarize.py`) from the same rows.
14. **History + audit** (`services/history.py`, `api/query.py`).

## 4. Supported natural-language capabilities and SQL (rule engine)

Listed live at `GET /api/query/capabilities` and in Query Studio ("What can I ask?"). In summary:
retrieval, column selection, DISTINCT, LIMIT/OFFSET; comparisons in words or symbols (`older than`, `at least`, `>=`, `not more than`, `or more`); BETWEEN; AND; OR between numeric conditions or values of one field; NOT / excluding; IN; LIKE / NOT LIKE (starts/ends/contains); IS NULL / IS NOT NULL; derived patient **age** from date of birth (exact completed years); COUNT, COUNT DISTINCT, SUM, AVG, MIN, MAX; percentages with CASE and `NULLIF`; GROUP BY a column, a joined lookup table, month/quarter/year, age group; HAVING; EXISTS / NOT EXISTS; scalar subquery (above/below the average); RANK, share of total, running total window functions; years, ISO ranges, before/after, `today`, `last month`, `past N days`, `Q2 2025`, `March 2025` — resolved in `MEDNEXUS_TIMEZONE` (default Asia/Kolkata) to literal dates shown in the SQL; multi-column ORDER BY; comparisons ("compare Cardiology and Neurology", "this year with last year"); follow-ups.

UNION/INTERSECT/EXCEPT, CTEs and LAG/LEAD are accepted by the validator (SQL editor or model) but not produced by the rule engine.

## 5. Not supported / limitations (honest list)

* OR between conditions of *different kinds* in rule mode (e.g. `older than 60 or from Mysuru`) → asks for clarification instead of guessing.
* Arithmetic between columns in natural language ("gross minus net") → clarification.
* Median, percentiles, standard deviation → refused (no SQLite function).
* Averages of per-entity counts ("lab orders per patient on average") → not answered.
* Query cancellation endpoint: not implemented; queries stop at the configured timeout.
* No new database indexes were added: the working hospital database is only written by the controlled import workflow, and the measured query times did not require them (see §10).
* Result rows are not stored in history (by design); only a single aggregate figure (KPI) is kept, and it is withheld if current permissions no longer allow the query.
* **The local 3B model is unreliable on its own** (see §8).

## 6. API changes

* `POST /api/query/ask` — new `follow_up_of`; response adds `query_id`, `normalized_question`, `corrections`, `intent`, `plan`, `stages`, `validation_status`, `permission_status`, `execution_status`, `verification`, `error_category`, `hint`, `mode`, `model`, `model_available`, `fallback_used`, `fallback_reason`, `column_meta`, `dialect`, `context_id`. Failure categories: `nlp_interpretation`, `ambiguous_request`, `schema_mapping`, `sql_generation`, `sql_validation`, `permission_denied`, `execution_failure`, `timeout`, `unsupported_operation`.
* `GET /api/query/capabilities` — engine mode (hybrid / rules / rules_fallback), model, limits, supported operations.
* `GET /api/query/evaluation` — latest evaluation report (administrators).
* `GET /api/history` — `date_from`, `date_to`.
* `GET /api/history/{id}` — stored interpretation/verification metadata; KPI withheld if no longer permitted.
* `DELETE /api/history/{id}` — soft delete of the caller's own entry (audited as `HISTORY_DELETE`).
* `GET /api/analytics/builder/tables` — adds `metrics` and `is_measure`.

**Note on an earlier decision:** a previous review hid the generating engine from staff. This brief explicitly requires showing the AI model and LLM/fallback mode, so `mode`/`model`/`fallback_used` are now returned and shown. Internal labels (`engine`, `engine_detail`) are still not sent to the client.

## 7. Database schema changes

Application DB only — migration 3 (`appdb._m3_query_history_details`) adds to `query_history`: `normalized_question, intent, validation_status, permission_status, execution_status, semantic_status, execution_ms, mode, model, fallback_used, error_code, error_category, context_id, parent_id, result_meta, deleted_at` and two indexes. Existing rows are preserved. The hospital databases are not modified; `test_original_database_untouched` checks the original's checksum.

## 8. LLM integration status (measured, not assumed)

* Ollama 0.40 with `qwen2.5:3b` (already downloaded; nothing new was installed) was started locally for testing and works end to end. Latency: roughly 5–19 s per model call on this machine.
* **Model-only run on 25 dataset questions: 12/25 passed** (`docs/evaluation/nl2sql_eval_llm_only_subset.txt`). Some failures are harness artifacts (the reference expects the rule engine's column names), but several are genuinely wrong answers, e.g. "patients older than 50" → 0 rows, "how many encounters in Cardiology" → 108 instead of 349, "wards with more than 20 beds" without HAVING, "% cancelled" returning a label instead of a percentage.
* The first hybrid run let the model override rule-engine clarifications and produced 8 wrong "successes" (e.g. AVG labelled as median; an injection tautology `OR '1'='1'` executed — still read-only and permission-bounded). Fixed: explicit rule findings (refusal, contradiction, unsupported feature, OR across fields) are never handed to the model; tautologies are screened.
* Two verifier checks were added from real model output: a question value that never appears in the SQL fails, and a restricting question ("low stock") without any WHERE/HAVING fails.
* Model answers are labelled **"AI answer — review the SQL"** (amber), never "Verified".

## 9. Automated test results (run on this machine)

| Suite | Result |
|---|---|
| Backend pytest (Ollama running) | **694 passed**, 0 skipped |
| Evaluation dataset, rule engine | **206/206** (`docs/evaluation/nl2sql_eval_report.json`) |
| Evaluation dataset, hybrid with live model | **206/206**, but no case was finally answered by the model (165 by rules, 41 refused/clarified) — this shows the guardrails hold, not model accuracy (`nl2sql_eval_report_hybrid.json`) |
| Model-only subset | 12/25 (see §8) |
| Frontend typecheck / ESLint / Vitest / build | clean / clean / **29 passed** / built |

The dataset covers 36 categories: retrieval, filters, AND/OR/NOT, comparison operators, sorting (32 cases incl. the 14 required regressions), multi-sorting, aggregation, grouping, HAVING, joins, subqueries, date ranges, relative dates, string matching, NULLs, percentages, CASE, window functions, follow-ups, ambiguity, unsupported/invalid input, invalid tables/columns, role restrictions, prompt injection, spelling, synonyms, paraphrases and complex multi-condition questions. Every success case is checked against a hand-written reference query on the real database, and ordering is checked on the rows actually returned.

## 10. Performance (this machine)

Rule engine, 206 questions end to end (including execution): mean 52 ms, median 37 ms, p95 122 ms, max 447 ms. With the model in the loop the mean rises to 160 ms over the dataset (most questions never reach the model); a question that does reach the model takes 5–19 s. Questions over `MEDNEXUS_SLOW_QUERY_MS` (default 1,500 ms) are logged and flagged in the audit details. Results are capped at 1,000 rows with a truncation flag, and the table view pages 50 rows at a time.

## 11. Frontend changes

Query Studio: engine banner (AI / fallback / rules mode), larger input with Clear and follow-up toggle, processing-stage strip, interpretation panel (intent, tables, columns, filters, aggregation, per-column sort direction, limit, assumptions, spelling corrections), always-visible SQL panel, execution info (time, rows, engine, fallback reason), separate Executed / Verified badges, verification checks, categorised errors with "what you can do", paged table, export, supported-operations panel. History: date filters, intent/verification badges, detail view with stored stages and SQL, delete. Audit: colours for the new outcomes. Chart builder and chart labels: see Bugs 6–7.

## 12. Commands

```
cd backend
.venv\Scripts\python -m pytest -q                       # backend tests
.venv\Scripts\python -m app.cli evaluate                # rule-engine evaluation → docs/evaluation/
.venv\Scripts\python -m app.cli evaluate --engine hybrid # needs `ollama serve` running
.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8010
cd ..\frontend
npm run typecheck ; npm run lint ; npm test ; npm run build
```

Settings added: `MEDNEXUS_TIMEZONE`, `MEDNEXUS_SLOW_QUERY_MS`, `MEDNEXUS_LLM_STRUCTURED_OUTPUT`, `MEDNEXUS_MAX_SQL_JOINS`, `MEDNEXUS_MAX_SQL_SUBQUERIES`, `MEDNEXUS_MAX_SQL_SET_OPERATIONS`.
