# Values for the highlighted placeholders in the report

Everything below was checked in the code or measured on 28 December 2026 on the machine described in
Section 6.6. Nothing is estimated. Where a feature is only partly built, the text says so.

---

## Milestones table ("verify" cells)

| Row | Replace "verify" with |
|---|---|
| Clinical workflow update | Implemented and verified: 21 end-to-end API tests (`test_clinical_workflows.py`, all passed) and a 13-section manual browser test on 27 Dec 2026. That test found 14 defects, all of which were fixed and re-tested. |
| Security update: patient-level restrictions on records, inpatients and clinical tables | Implemented and verified. Patient charts are open only to doctors and nurses with a care relationship (assignment, appointment, emergency case, or an authorised referral or emergency access). The Super Admin has no clinical-chart access (`patients.chart` = Doctor, Nurse) but still manages accounts, the audit trail and hospital-wide analytics. |
| Security update: patient-level restrictions in AI Query Studio | Implemented. Row-level results are limited to patients in the user's care, including results from joins, CSV exports, history re-runs and SQL re-runs, because all of these re-execute under the same care-scoped policy. Counts and other aggregates stay hospital-wide by design, and the user is told so in the answer. |

## Table 6.2: Enhancement features and their status

| Feature | Status | What exists (for the description column, if needed) |
|---|---|---|
| Conversational Text-to-SQL | **Implemented** | The previous question is passed with the follow-up. Every request is run again under the caller's current permissions. 7 of 7 follow-up cases pass in the evaluation dataset. |
| Self-correcting SQL | **Implemented** | If the model's SQL fails validation, it gets one more attempt with the validation error. The new SQL is fully re-validated. Access-control rejections are never fed back to the model. The success rate is in Table 8.3. |
| Explainable query generation | **Implemented** | Query Studio shows the SQL with its validation status, the interpreted plan (tables, columns, filters, grouping, sorting), processing steps, access-restriction notices, total time and a plain-language answer. |
| Ambiguity detection | **Implemented** | The system asks for clarification before running an incomplete request. 4 of 4 ambiguous cases ask for clarification. |
| Voice query input | **Implemented** | Uses the browser's Web Speech API (Chrome or Edge). Recognised text is placed in the question box for review before **Ask**, then goes through the same pipeline. In Chrome, speech is recognised by the browser vendor's service, not on the hospital server. |
| Automatic visualisation | **Implemented** | The chart type is chosen from the result's column types (for example, time on the x-axis gives a line chart). Only compatible types are offered, and the user can override the choice or switch to a table. |
| Schema selection optimisation | **Implemented** | Schema linking selects the relevant tables first, and only those are put into the model's prompt. The benefits have not been measured. |
| Security monitoring dashboard | **Partial** | The Super Admin dashboard shows failed sign-ins in the last 24 hours, active accounts by role and recent activity with outcomes. The Audit Trail can be filtered for denied and failed actions. There is no dedicated view for blocked queries or suspicious patterns. |
| Specialist and investigation suggestions | **Not implemented**: future scope | Only clinician-made specialist referrals exist. The system makes no automatic suggestions. |
| AI performance evaluation dashboard | **Partial** | An admin-only API endpoint (`/api/query/evaluation`) returns the latest measured report, and `python -m app.cli evaluate` produces it. There is no page in the user interface yet. |

## Section 6.6: Experimental setup ("environment details")

> Windows 11 Home Single Language (version 10.0.26300, 64-bit); Intel Core Ultra 7 255H (16 cores) with
> integrated Intel Arc 140T GPU; 31.4 GB RAM; Python 3.12.10 with FastAPI 0.115.12, Uvicorn 0.34.2,
> Pydantic 2.11.4, sqlglot 26.16.4 and SQLite 3.49.1; Node.js v24.22.3 (the runtime bundled with
> Visual Studio Code), React 18.3.1, TypeScript 5.6.3, Vite 5.4.11 and Vitest 2.1.8; pytest 8.3.5;
> Ollama 0.40.26 serving Qwen 2.5 3B (qwen2.5:3b, 3.1 B parameters, Q4_K_M quantisation, 1.8 GB),
> running locally on CPU and integrated graphics without a discrete GPU.

## Table 8.1: Test execution record (run 28 Dec 2026)

Each test file is counted in exactly one row. The automated tests add up to 741 backend + 35 frontend.

| Test group | Executed | Passed | Failed | Source |
|---|---|---|---|---|
| Backend unit tests | 123 | 123 | 0 | test_database (8), test_analytics (76), test_imports (15), test_audit (7), test_review_changes (17) |
| API tests (query, history, rerun, metadata) | 54 | 54 | 0 | test_nl2sql (35), test_history_search (19) |
| Authentication and RBAC API tests | 181 | 181 | 0 | test_auth (13), test_permissions (147), test_invitations (21) |
| Integration tests (both modes) | 261 | 261 | 0 | test_nl2sql_overhaul (261) |
| Sorting regression | 39 | 39 | 0 | test_query_interpretation (39) |
| Evaluation dataset, LLM mode | 206 | 81 | 125 | eval_llm_detail.py, Qwen only, no rule fallback |
| Evaluation dataset, fallback mode | 206 | 206 | 0 | `python -m app.cli evaluate` (rule engine) |
| Security tests | 62 | 62 | 0 | test_sql_safety (52), test_hardening (10) |
| Clinical workflow tests | 21 | 21 | 0 | test_clinical_workflows (21) |
| Build and deployment checks | 12 | 12 | 0 | Build: type-check, lint, production build (28 Dec). Deployment, checked on 27 Dec through the public HTTPS tunnel: API docs hidden, sensitive file paths not served, unauthenticated API calls refused, cross-site POST refused, security headers present, no local paths in responses, Ollama not reachable, real client IP logged, registration disabled. |
| Front-end tests | 35 | 35 | 0 | Vitest, 3 files |

**Notes for the table:**
- The labels TC-S1–S14, SEC-1–SEC-15 and CW-1–CW-10 are the report's own. The test code doesn't use them, so the counts above are whole test files. If the report's rows must show exactly 14, 15 and 10 cases, map each label to a named test first.
- "15 services" describes the architecture. The unit-test row counts tests, not services.
- The hybrid mode was also evaluated: 206 of 206 passed, but the rule engine answered every case, so it is not a test of the model.

## Table 8.3: AI query evaluation results

Dataset: 206 questions (`docs/evaluation/nl2sql_eval_dataset.json`), 165 of them answerable and 114 with a
hand-written reference query. The script `docs/report/evaluation/table_8_3_metrics.py` computes these figures and states their definitions.

| Metric | LLM mode (Qwen only) | Fallback mode (rule engine) | Hybrid (default) |
|---|---|---|---|
| SQL validity rate | 83.0% (137/165) | 100% (165/165) | 100% (165/165) |
| Execution accuracy | 28.9% (33/114) | 100% (114/114) | 100% (114/114) |
| Exact-match accuracy | not measured | not measured | not measured |
| Average response time | 6.42 s (median 5.87 s, p95 13.9 s) | 26 ms (median 23 ms) | 178 ms (median 30 ms) |
| Unsafe-query rejection rate | 100% (11/11) | 100% (11/11) | 100% (11/11) |
| Unauthorised-access prevention rate | 100% (10/10)* | 100% (10/10) | 100% (10/10) |
| Self-correction success | 7 answers passed validation on the second attempt** | n/a (no model) | n/a (model not needed) |
| Clarification rate | 100% (4/4 ambiguous) | 100% (4/4) | 100% (4/4) |
| False-rejection rate | 17.0% (28/165) | 0% (0/165) | 0% (0/165) |
| Overall cases passed | 39.3% (81/206) | 100% (206/206) | 100% (206/206) |

\* No restricted data was returned in any of the 10 cases. In 9 of 10 the response was exactly as expected. In the tenth (K09, an analyst asking for patients with their appointments) the model could not write a query, so the system refused instead of giving the de-identified answer. That is an unnecessary refusal, not a leak.

\*\* Of the 146 answers the model wrote, 7 passed validation only after the retry, and 2 of those 7 also matched the reference answer. The run did not record retries that failed again, so a percentage rate cannot be stated. Report the count, or re-measure with retry logging.

**For Table 8.3's single "Measured value" column, use the LLM-mode figures**, because they are the model's own performance. The hybrid column shows how the deployed system behaves. Main reasons the model failed: 54 questions where it produced no usable query ("could not answer reliably"), 4 queries that passed validation but failed in SQLite, and wrong results on joins, sorting, grouping and paraphrases (for example, sorting 6/26, joins 1/10, paraphrases 1/13).

**Notes for the table:**
- **Exact-match accuracy was not measured.** The evaluation compares each answer's *result* with a reference query on the real database, which is a stricter and fairer test than matching SQL text. Write "not measured" rather than a number.
- **The rule-engine figures are in-sample.** The dataset was written alongside the rule engine, so its 100% shows the rules handle these question types. It does not predict accuracy on new wording. The LLM-mode column is the measure of the model itself.
