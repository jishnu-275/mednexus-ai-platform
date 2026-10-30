# MEDNEXUS AI

Healthcare analytics and natural-language querying over the supplied hospital database
(`Hospital_Compact_Varied.sqlite`, 57 tables, ~92k rows of **synthetic** data).

* **Query Studio**: plain-English questions are converted to read-only SQL. A local model
  (Ollama `qwen2.5:3b`) or a transparent rule engine does the conversion, the SQL is validated
  against your role, then executed and shown with the results.
* **Role-aware dashboards** and an **analytics** library, all computed live from the database.
* A **data explorer** that is schema-aware and filtered by role down to individual columns.
* **Query history**, plus a tamper-evident **audit trail** (append-only and hash-chained).
* A controlled **CSV / Excel / SQLite import** workflow: validate → map → preview → confirm →
  transactional commit with a backup.
* **Registration**, sign-in, five roles, and admin user management.

> The dataset is entirely synthetic and must not be used for clinical decisions.

---

## 1. Prerequisites

| Tool | Version used | Notes |
|---|---|---|
| Python | 3.12 | backend |
| Node.js | 24 LTS (20+ works) | frontend build. On the build machine a portable copy was installed at `%USERPROFILE%\.local\node-v24.21.0-win-x64` because Node was not on `PATH`. Add that folder to `PATH` or install Node normally. |
| Ollama | optional | local model for natural-language SQL. `ollama pull qwen2.5:3b`. Without it, the rule engine is used. |

No cloud services, paid APIs or API keys are required.

## 2. Project structure

```
New MP/
├── Hospital_Compact_Varied.zip          ← supplied archive (untouched)
├── data/original/                       ← extracted supplied files (DB marked read-only)
│   ├── Hospital_Compact_Varied.sqlite
│   └── *.csv, README.md, …
└── mednexus-ai/                         ← this application
    ├── backend/
    │   ├── app/
    │   │   ├── main.py                  FastAPI app, middleware, SPA serving
    │   │   ├── config.py                env-based settings (MEDNEXUS_*)
    │   │   ├── cli.py                   admin bootstrap, demo users, diagnostics
    │   │   ├── db/hospital.py           DB discovery, checksum, working copy, schema introspection
    │   │   ├── db/appdb.py              users, sessions, history, audit, imports
    │   │   ├── security/                passwords (Argon2id), sessions+CSRF, permissions, deps
    │   │   ├── sql/validator.py         parser-based SQL validation (sqlglot)
    │   │   ├── sql/executor.py          read-only execution + SQLite authorizer + timeout
    │   │   ├── nl2sql/                  schema linking, ambiguity, rules engine, Ollama client, pipeline
    │   │   ├── services/                analytics, imports, audit, history, users, export
    │   │   └── api/                     route modules
    │   ├── tests/                       pytest suite (232 tests)
    │   ├── requirements.txt, .env.example, pytest.ini
    ├── frontend/                        React 18 + TypeScript + Vite + Tailwind + Recharts
    │   └── src/{api,auth,components,lib,pages,test}
    └── var/                             runtime data (git-ignored; created automatically)
        ├── hospital_working.sqlite      working copy of the supplied DB
        ├── mednexus_app.sqlite          application DB
        ├── backups/                     pre-import backups
        └── uploads/                     staged upload files
```

## 3. Setup

```powershell
cd "mednexus-ai\backend"
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env          # then review values

cd ..\frontend
npm install
npm run build                   # produces frontend/dist, served by the backend
```

### Environment variables

All variables are prefixed `MEDNEXUS_` (see `backend/.env.example`). The important ones:

| Variable | Default | Purpose |
|---|---|---|
| `MEDNEXUS_ORIGINAL_DB` | auto-discovered | Path to the supplied SQLite file |
| `MEDNEXUS_WORKING_DB` | `var/hospital_working.sqlite` | Working copy (queries are read-only; imports write here) |
| `MEDNEXUS_APP_DB` | `var/mednexus_app.sqlite` | Accounts, sessions, history, audit |
| `MEDNEXUS_REGISTRATION_MODE` | `open` | `open` / `approval` / `disabled` |
| `MEDNEXUS_COOKIE_SECURE` | `false` | Set `true` behind HTTPS |
| `MEDNEXUS_NL_ENGINE` | `hybrid` | `hybrid` / `auto` / `llm` / `rules` |
| `MEDNEXUS_OLLAMA_URL` / `_MODEL` | `http://127.0.0.1:11434` / `qwen2.5:3b` | Local model |
| `MEDNEXUS_QUERY_TIMEOUT_SECONDS` | `8` | Per-query time limit |
| `MEDNEXUS_MAX_RESULT_ROWS` | `1000` | Rows returned per query |

## 4. The supplied database

If `MEDNEXUS_ORIGINAL_DB` is not set, the backend searches
`../data/original/Hospital_Compact_Varied.sqlite` relative to the project (and two other
documented locations). If the file isn't found, the app reports the exact missing path on the
status page and `/api/health`. It never creates a substitute database.

How the original is protected:

1. It is opened only with `mode=ro` and `PRAGMA query_only=ON`, and it is marked read-only on the filesystem.
2. On startup its SHA-256 is recorded and compared. The admin dashboard and
   `python -m app.cli verify-original` report whether it is unchanged. For the supplied file the hash is
   `b42881930ebfb34d30938595404c2d4901a643b8a97bb911be09f2aa711f3989`.
3. A **working copy** is created once with the SQLite backup API. Queries open the working copy
   read-only. Only a confirmed import writes to it, after a backup.
4. `connect_writable()` refuses to open the original path.

To reset to pristine data, stop the server and delete `var/hospital_working.sqlite`. It is
recreated from the original at the next start.

**Verified schema facts used by the app.** The database declares no PK/FK constraints.
Keys come from the `schema_dictionary` table's hints, plus three verified catalog
joins, and every inferred relationship is tested for orphans.

**Known data-quality issue.** Sodium's `test_code` is NULL in the SQLite file. The source CSV
uses the code `NA`, which was read as a missing value when the database was built. As a result
281 `lab_orders` and 332 `lab_results` rows have a NULL `test_code`, and joins to
`lab_test_catalog` exclude Sodium. The data is not modified. Internally, the lab views label
results without a code as *Sodium* (the only catalog test without one) and the note is passed to
the question model's prompt. The app UI does **not** show data-quality notes to hospital staff.
The importer parses CSV as raw text, so `NA` stays `NA`.

## 5. Running

```powershell
# one-time: create the first administrator (interactive, password is never echoed)
cd mednexus-ai\backend
.venv\Scripts\python -m app.cli create-admin
# recover any account (including administrators):  python -m app.cli reset-password --email you@hospital.org

# optional: one demo account per role, with random passwords printed once
.venv\Scripts\python -m app.cli seed-demo-users > ..\var\demo_credentials.txt

# start the backend (also serves the built frontend)
.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8010
```

Open <http://127.0.0.1:8010>. Interactive API docs are at <http://127.0.0.1:8010/docs>.

**"Invalid email or password" on a fresh clone?** Accounts are stored in `var/mednexus_app.sqlite`,
which is git-ignored on purpose (the repository never contains users or passwords). A new clone
starts with an empty account database, so nobody can sign in until you run `create-admin` (or
`seed-demo-users`) *on that machine*. Accounts and passwords are not shared between machines.
The supplied hospital database is also not in the repository: place `Hospital_Compact_Varied.sqlite`
in `data/original/` (or set `MEDNEXUS_ORIGINAL_DB`) before starting.

**Frontend dev server (hot reload):** with the backend running on 8010,

```powershell
cd mednexus-ai\frontend
npm run dev            # http://localhost:5173, proxies /api to 127.0.0.1:8010
```

Port 8010 is used because port 8000 was already taken by another program on the build
machine. To use another backend URL, set `MEDNEXUS_BACKEND_URL` for the dev server.

Diagnostics: `python -m app.cli status` shows the database paths, checksum, table count, model
availability and account counts.

## 6. Tests

```powershell
cd mednexus-ai\backend;  .venv\Scripts\python -m pytest          # 423 tests
cd mednexus-ai\frontend; npm test; npm run lint; npm run typecheck; npm run build   # 23 tests
```

Backend tests use the real supplied database (read-only), with a per-session temporary working
copy and app DB, so they never touch `var/`. They cover:

* DB discovery, checksum and schema
* registration, login, lockout and CSRF
* every role's allowed and forbidden endpoints, plus column-level restrictions
* 31 SQL attack inputs and the authorizer backstop
* timeouts and result limits
* NL answers checked against independent SQL
* ambiguity handling and model repair
* every metric and analysis, including double-count checks
* the full import workflow, including rollback, duplicates, foreign keys, formulas, XLSX and SQLite
* audit immutability

One test calls the real local model and is skipped automatically if Ollama is unavailable.

## 7. Authentication and roles

* Passwords are hashed with **Argon2id**. Neither plaintext passwords nor tokens are stored or logged.
* Sessions are opaque random tokens in an `HttpOnly; SameSite=Lax` cookie, and only a SHA-256 of
  the token is stored. Every state-changing request needs the per-session CSRF token
  (`X-CSRF-Token`), and cross-origin mutations are rejected.
* After 5 failed sign-ins, the account is locked out for 5 minutes.
* Every password field has a show/hide toggle. It is hidden by default and toggling never
  clears or stores the value.
* **Roles are decided server-side** on every request. The session re-reads the role from the
  application database, and `/api/auth/me` returns the role's pages. The frontend renders only
  those pages, but every API endpoint enforces them independently (default deny). A forbidden
  page or table returns **403**, which is audited, and the UI shows *Access denied* with a link
  back to the user's dashboard.

### Onboarding

| Who | How |
|---|---|
| Administrator | **CLI only:** `python -m app.cli create-admin`. There are no built-in credentials. Admin accounts are protected: their status cannot be changed and their password cannot be reset through the web UI or API. Recovery is with `python -m app.cli reset-password --email …`. |
| Doctor / Nurse / Operations Staff / Analyst | **Invitation:** Users & Roles → *Employee invitations* (or *Employee Invitations* in the nav). The admin enters name, hospital email, employee ID, department, designation and role. The employee opens the link, sees their bound details (read-only), and creates their own password. |
| Analyst (public) | Self-registration on `/register` always creates an **ANALYST** account. A `role` sent in the request is ignored and audited. Registration can be set to `open`, `approval` or `disabled` in *System Settings*. |

Invitation security:

* Tokens are 256-bit random values; only their SHA-256 is stored.
* The link puts the token in the URL fragment (`/invite#token=…`), so it never reaches server
  access logs. Tokens are never written to the audit log.
* Each invitation is single-use and expires after 48 hours (configurable in *System Settings*).
* Acceptance is atomic (a `BEGIN IMMEDIATE` conditional update plus account creation), so
  concurrent submissions can't both succeed.
* There can be only one pending invitation per email and per employee ID.
* Revoked and expired links are rejected. *Resend* rotates the token, so the old link dies.
* The public endpoints are rate-limited.

Email delivery (`backend/.env`):

* `MEDNEXUS_EMAIL_MODE=dev` (default) sends nothing. The message is written to `var/outbox/`,
  and the admin sees the link labelled **"No email was sent"**, to share with the employee.
* `MEDNEXUS_EMAIL_MODE=smtp` sends via `MEDNEXUS_SMTP_HOST`, `_PORT`, `_USERNAME`, `_PASSWORD`,
  `_FROM`, with `_STARTTLS`/`_SSL` options. Set `MEDNEXUS_PUBLIC_BASE_URL` to the address
  employees will open.
* A failed send is reported as **failed** and is never shown as delivered.

Temporary passwords: an admin can issue one for an existing employee account. The employee can
open only *Profile & Settings* until they change it, and is then taken to their dashboard.
Invited employees choose their own password and are not forced to change it.

**Roles are fixed.** An account keeps the role it was created with (by invitation, self-registration
or the CLI). No one, administrators included, can change a role afterwards: *Users & Roles* shows
the role as a read-only label, and `PATCH /api/admin/users/{id}` refuses any `role` change with
**403**. Each refused attempt is audited (`ROLE_CHANGE`, outcome `denied`) with the actor, the
target, the current role and the requested role. If someone needs a different role, invite them
again under that role.

### What hospital staff see

The UI is written for hospital employees, so internal details stay out of it:

* The question engine and model are never named. Query responses, history and audit details
  don't include the generator, and there is no engine choice in Settings. `python -m app.cli status`
  still reports model availability for IT staff.
* *System Settings* shows only the editable hospital settings, plus a plain *Service status*
  (records available, integrity check passed, how invitations are delivered). It shows no file
  paths, checksums, mail-server or security configuration.
* Data-quality notes are not shown in the explorer, workspace pages or query results.

### Permission matrix (enforced in `app/security/permissions.py`)

| Capability | Admin | Doctor | Nurse | Operations | Analyst |
|---|---|---|---|---|---|
| Patient records | ✓ | ✓ | Limited: no home city | – | De-identified: no names/DOB |
| Encounters, diagnoses | ✓ | ✓ | View only | – | De-identified |
| Vitals, medications, allergies | ✓ | ✓ | ✓ | – | De-identified |
| Laboratory | ✓ | ✓ | View only | – | De-identified |
| Imaging, surgery | ✓ | ✓ | – | – | De-identified: no report text or file URIs |
| Clinical notes | ✓ | ✓ | Initial assessments, progress notes, discharge summaries only (row-level) | – | Metadata only: no note text |
| Beds/wards | ✓ | ✓ | ✓ | ✓ | ✓ |
| Appointments | ✓ | Limited: no channel/wait | Limited: no channel/wait | ✓ | ✓ |
| Equipment, procurement | ✓ | – | – | ✓ | ✓ |
| Pharmacy inventory | ✓ | Limited: no unit cost | Limited: no unit cost | ✓ | ✓ |
| Billing & insurance | ✓ | – | – | Limited: no pre-authorisations | ✓ |
| Workforce | ✓ | Physician directory, no fees | Physician directory, no fees | Limited: no qualifications/experience | De-identified: no names |
| Payroll, security tables | ✓ | – | – | – | – |
| Export | ✓ | ✓ | – | ✓ | ✓ |
| Edit SQL in Query Studio | ✓ | ✓ | – | – | ✓ |
| Custom chart builder | All tables | Clinical | Patient care | Operations/finance | All permitted tables |
| Users, invitations, imports, audit, system settings | ✓ | – | – | – | – |

Restricted columns are removed by the server everywhere: query results, the explorer (schema
and records), analytics, exports and chart-builder options. The explorer only discloses
*how many* columns are hidden. Row filters are applied by rewriting each table reference into a
policy-restricted subquery inside the SQL validator, and the SQLite authorizer re-checks every
column read.

### Workspaces

| Role | Navigation |
|---|---|
| Administrator | Administration Dashboard · Hospital Data Explorer · Query Studio · Complete Analytics · Users & Roles · Employee Invitations · Data Import Management · Audit Trail · System Settings · Query History · Profile & Settings |
| Doctor | Doctor Dashboard · Patient Records (search + consolidated chart) · Patient Encounters · Diagnoses & Medical History · Laboratory Results · Imaging & Prescriptions · Clinical Query Studio · Clinical Analytics · My Query History · Profile & Settings |
| Nurse | Nursing Dashboard · Current Inpatients · Patient Vitals · Medication Records · Allergies · Laboratory Results · Nursing Notes · Query Studio · Patient-care Analytics · My Query History · Profile & Settings |
| Operations Staff | Operations Dashboard · Appointments · Bed Management · Equipment Management · Pharmacy Inventory · Procurement · Billing & Insurance · Workforce Overview · Query Studio · Operations Analytics · My Query History · Profile & Settings |
| Analyst | Analyst Dashboard · Query Studio · De-identified Data Explorer · Clinical / Operations / Financial Analytics · Custom Chart Builder · Query History · Profile & Settings |

*Assigned patients:* the hospital database records no nurse-to-patient assignment, and app
accounts are not linked to staff records. The Nurse workspace therefore shows **Current
Inpatients** (admitted and not yet discharged, as of now). No assignments are invented.

*Laboratory results by test and flag* (Doctor and Nurse *Laboratory Results* pages, and the
Clinical tab of the Admin/Doctor/Analyst analytics pages): two dropdowns, **Test** and **Flag**,
narrow one server-side summary (`GET /api/labs/flag-summary?test=&flag=`). With neither chosen,
every test is shown as a stacked bar of its flags. Choosing a flag shows how many results each
test has with that flag (for example, *how many are High for each test*). Choosing a test shows
that test's flag distribution, and choosing both gives a single count. Values are checked against
the lists the server returns, and the endpoint follows the role's lab-data permissions
(Operations Staff get 403).

## 8. Natural-language → SQL pipeline

1. **Normalise** the question (Unicode NFKC, control characters stripped, 3–500 characters).
2. **Ambiguity check.** Terms that map to multiple tables or metrics return explicit choices
   instead of a guess, limited to the choices the role can read:
   * "visits"
   * "revenue"
   * "procedures"
   * "wait time"
   * "occupancy"
   * "rating"
   * "recent"
3. **Restriction check.** If the question needs a table or column the role can't read, the app
   explains that rather than answering a different question.
4. **Schema linking.** Tables and columns are scored using names, synonyms, and the categorical
   values that actually occur in the database.
5. **Generation**, according to the engine mode:
   * `hybrid` (default): the **rule engine** answers if it accounts for every meaningful word.
     Otherwise the **local model** (Ollama `qwen2.5:3b`) is given only the permitted schema,
     data notes and relevant supplied `text2sql_examples`.
   * Model SQL that ignores an explicit sort direction is rejected and sent back for repair.
   * If neither engine fully understands the question, it is **not executed**. The user sees what
     wasn't understood and can rephrase, or explicitly choose *Run this interpretation anyway*.
   * Contradictory instructions (for example "ascending … descending") always produce a
     clarification with explicit options.

   The rule engine understands:
   * sort direction: ascending/descending, lowest→highest, A→Z/Z→A, alphabetical, chronological,
     earliest/latest/newest/oldest first, and "sorted by X"
   * top-N and bottom-N
   * "which X has the highest/lowest …"
   * negation: not, excluding, other than
   * date ranges: between Y1 and Y2, from D1 to D2, before/after/since, last N days, this year
   * numeric comparisons
   * rates and percentages
   * OR within a single field

   Sorting phrases are removed before aggregate detection, so "lowest to highest" is never read as
   MIN/MAX. An OR across different fields is reported as unsupported rather than silently ANDed.
   * `auto`: model first, rules as fallback.
   * `llm`: model only.
   * `rules`: no model.
6. **Validation** (`sql/validator.py`) uses sqlglot, not keyword filters, and checks:
   * exactly one statement, and it must be a SELECT, compound SELECT or WITH
   * no DDL, DML, PRAGMA, ATTACH, transactions or commands
   * tables must exist and be permitted
   * no `sqlite_*` tables and no table-valued pragmas
   * functions must be on an allow-list
   * `*` expands to permitted columns only, and restricted columns are rejected
   * equality joins on key columns must match a known relationship (this catches model
     hallucinations such as `patient_id = admission_id`); the error is fed back to the model for
     one repair attempt
   * a LIMIT is added if missing
7. **Execution** (`sql/executor.py`) uses a read-only connection with `query_only`. A **SQLite
   authorizer** re-checks every column read and function call, so a validator bug alone can't
   leak restricted data. It also enforces a progress-handler timeout and a row cap with a
   truncation flag.
8. **Answer.** A deterministic natural-language answer is built from the *returned rows* and the
   validated SQL (entity, filters, sort direction). It is never generated by the model. Examples:
   * "There are 1,200 patients."
   * "Ward 06 has the highest average length of stay days (12.74) among 18 ward name groups."
   * "Across 4 status groups, Maintenance has the lowest …"

   Single values are shown as a **KPI card**. Other results get a chart, the full table and the
   SQL behind *Show SQL*.
9. **Visualisation.** The frontend analyses the actual result structure (`frontend/src/lib/viz.ts`)
   and offers only compatible chart types:
   * bar or horizontal bar for categories
   * line, area or bar for time
   * grouped or stacked bars for several measures or two categories
   * pie or donut for small part-to-whole counts
   * scatter for two numeric columns
   * histogram or box plot for record listings
   * heatmap for category×category matrices

   *Auto* picks one and says why; the selector switches type without re-running SQL. Histogram
   bins and quartiles are computed from the same rows. The colours are the validated 8-slot
   palette (light and dark), and every chart has a table view.
10. **History.** Every question is saved. History search is **typo-tolerant**: it uses
    normalisation, singular/plural handling, prefix matching and Damerau–Levenshtein distance
    scaled by word length. Results are ranked exact question › exact words › partial words ›
    spelling variants. Search is user-scoped in SQL before matching, so another user's history
    can't appear.

Every answer is labelled with its engine: *Local AI model*, *Rule engine* or *Your SQL*.
Model-generated SQL also carries a verification notice. Note that a 3B model can produce SQL that is valid but
semantically wrong, so the SQL is always shown for review.

**Diagnosing the model:** run `python -m app.cli status`, or open Query Studio → *Query engine*.
If Ollama isn't running or the model isn't installed, the reason is shown and the rule engine
is used. Install it with `ollama pull qwen2.5:3b`. Do not use the `qwen2.5:3b-redteam-*` variants
found on the build machine.

## 9. Imports (ADMIN → Data Imports)

1. **Upload** a `.csv`, `.xlsx` or `.sqlite/.db` file (up to 20 MB and 50,000 rows). The content
   is checked against the extension, and binary data disguised as CSV is rejected. CSV is decoded
   as UTF-8, with a fallback to Windows-1252 that is reported. SQLite uploads are opened
   read-only and immutable, with `trusted_schema=OFF`, in an isolated folder. Only plain tables
   are read, and the active database is never replaced.
2. **Map** columns. Suggestions are exact or case-insensitive name matches only, each shown
   with its reason. No fuzzy guessing is done, and the destination schema is never altered.
3. **Preview.** This performs no write. Each row is checked for:
   * correct types (integer, real, 0/1 booleans, dates)
   * required columns: the primary key, plus any column that has no NULLs in the existing data
   * that foreign-key values exist in the parent table
   * spreadsheet formulas, which are rejected
   * duplicates and conflicts within the file
   * existing primary keys: skipped under *insert only*, or updated under *upsert*
   * new category values and off-format IDs, which produce warnings

   The report lists inserted, updated, skipped and rejected rows, with reasons.
4. **Confirm.** This requires the preview token. Validation is run again, a backup of the working
   copy is taken, and the changes are applied in one `BEGIN IMMEDIATE` transaction with row-count
   and integrity checks. Any error rolls everything back. The job state machine prevents double
   submission. Every step is audited.

## 10. Known limitations

* **Model accuracy.** `qwen2.5:3b` is small and runs on CPU (about 2–10 s per question). It
  sometimes declines or produces semantically wrong SQL. For example, "Which 5 doctors have the
  most encounters?" was not answered during testing. Mitigations: the hybrid mode, join
  validation, visible SQL and the verification notice. A larger local model improves results;
  set `MEDNEXUS_OLLAMA_MODEL`.
* **Rule engine scope.** It covers counts, group-bys, aggregates, top/bottom-N,
  "which X has the highest…", rates, trends, sorting, negation, date ranges, numeric filters and
  listings. Other question shapes go to the model, and anything only partly understood asks first.
  OR conditions across different fields are not supported by the rule engine.
* **No per-patient assignment.** The data has no nurse/doctor-to-patient assignments and app
  accounts aren't linked to staff records. Access is therefore per table, per column and per
  row-type (nursing note types), but not "my patients only". The Nurse workspace shows current
  inpatients instead of assigned patients.
* **No self-service password reset.** Invitations handle onboarding. For forgotten passwords,
  admins issue temporary passwords, and administrators are reset with the CLI.
* **Email.** Real delivery needs SMTP settings. It was tested in development mode (outbox) and
  against a refused SMTP connection (reported as *failed*), but not against a live mail server.
* Invitation and login rate limits are in memory, per process.
* **Voice input** depends on the browser's Web Speech API (Chromium-based browsers). Other
  browsers show an "unsupported" note, and text input always works.
* **Snapshot data.** `beds.status` is a snapshot, so bed occupancy reflects the dataset, not live
  data. `dataset_manifest` row counts are not updated by imports.
* Login lockout counters are held in memory and reset when the server restarts.
* Analyst de-identification removes direct identifiers but does not apply k-anonymity or small-cell suppression.

## 11. Troubleshooting

| Symptom | Fix |
|---|---|
| "Hospital database unavailable" | Check the path shown on the status page, or set `MEDNEXUS_ORIGINAL_DB` |
| `[WinError 10048]` on start | The port is in use; choose another `--port` and set `MEDNEXUS_BACKEND_URL` for the dev server |
| Query Studio says the model is unavailable | Start Ollama, then run `ollama pull qwen2.5:3b` |
| Sign-in fails with 403 | The account is inactive, or registration is in approval mode; an admin must activate it |
| 403 "CSRF token" | The session expired; sign in again |
| `npm` not found | Add Node to `PATH` (see Prerequisites) |
| Pytest cache warnings on OneDrive | Harmless; `pytest.ini` disables the cache provider |
