# RBAC, workspaces & onboarding — audit and implementation plan

Branch: `feature/rbac-workspaces` (baseline commit `57797e7`, 232 backend + 9 frontend tests passing).
App DB backed up to `var/backups/app_db_before_rbac_*.sqlite` before any migration.

## 1. Audit findings

| Area | Existing (reusable) | Problem / gap |
|---|---|---|
| Auth | Argon2id, server sessions (role re-read from `users` on every request), CSRF, lockout, CLI admin provisioning | Login response built *before* `last_login_at` is written → "Last sign-in: —" after first login. No password visibility toggle. Forced password change leaves user on Settings. |
| RBAC | `permissions.py`: capabilities + table/column `DataPolicy`; validator + SQLite authorizer enforce it | All roles share one navigation (Admin ≈ Doctor). No page-level permissions. No row-level rules. DOCTOR has workforce/feedback, STAFF has patients/encounters/admissions — wider than the requested matrix. Explorer returns 404 (not 403) for forbidden tables. |
| User mgmt | List/create/update/reset endpoints, audit, session revocation on role change | **Privilege escalation**: `PATCH /api/admin/users/{id}` accepts `role=ADMIN`. Admin accounts editable. Role saved instantly on dropdown change (no confirmation). New staff get admin-generated temporary passwords (no invitation flow). |
| App DB | `CREATE TABLE IF NOT EXISTS` script | No versioned migrations; no employee metadata, invitations or app settings tables. |
| Query Studio | Hybrid rule/LLM pipeline, validation, summary, single chart suggestion | Sort direction ignored (`beds … ascending` → `DESC`); low-confidence plans still executed and reported as Success; summary is generic (not an answer); no KPI card; one chart type; suggestions auto-execute and always expanded. Negation/“or”/date-range not handled. |
| History | LIKE search | No typo tolerance or ranking. |
| Dropdowns | Mixed ordering | Not consistently alphabetical; ordinal values (severity, triage…) sorted alphabetically by DB. |
| Audit UI | Table + raw JSON | Truncated JSON only; no readable details. |
| Layout | Responsive shell | Grid children without `min-w-0` → horizontal page overflow on Users & Roles. |
| Data | — | No patient↔nurse assignment exists in the clinical DB (only `immunizations.administered_by_staff_id`); app accounts are not linked to staff records. “Assigned Patients” is therefore implemented as **Current Inpatients** (admitted, not yet discharged) and documented as such. `clinical_notes` has no “nursing” note type. |

## 2. Plan (stages)

1. **Core security & RBAC** — per-role table/column/row policy aligned to the matrix; page permissions served by `/api/auth/me`; row filters applied by rewriting table references in the validator (authorizer still backstops columns); 403 for forbidden resources (audited); escalation fix + admin protection; builder table scopes per role; tests.
2. **Onboarding** — versioned app-DB migrations; `employee_id/department/designation` on users; `invitations` (hashed single-use tokens, expiry, partial unique indexes, atomic accept); email via SMTP or dev outbox; admin invitation APIs; public invitation verify/accept with rate limiting; remove direct temp-password account creation; keep admin password reset; last-sign-in fix; tests.
3. **Workspaces** — backend workspace catalogue (page → tables, metrics, analyses) gated per role; generic workspace page reusing explorer components; patient chart view; per-role dashboards & navigation; Access Denied page; admin System Settings (DB-stored overrides).
4. **Query Studio** — sort interpretation, negation, date ranges, conflict detection; partially-understood → clarification (“run this interpretation?”), not Success; deterministic natural-language answers; KPI cards; auto + manual chart types (bar, h-bar, grouped, stacked, line, area, pie, donut, scatter, histogram, box plot, heatmap) from one result set; collapsible Try Asking that only fills the input.
5. **History & dropdowns** — fuzzy ranked search (normalisation + Damerau–Levenshtein + prefix); shared option sorter with ordinal exceptions (backend + frontend).
6. **UI** — password visibility everywhere, role-change confirmation dialog, readable audit details, overflow fixes.
7. **Regression** — full backend/frontend suites, per-role live E2E and browser screenshots.
