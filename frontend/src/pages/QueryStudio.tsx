import {
  AlertTriangle, ArrowUpDown, CheckCircle2, ChevronDown, ChevronLeft, ChevronRight, CircleDashed, Clock, Copy, Cpu,
  CornerDownRight, Database, Download, Eraser, Filter, HelpCircle, Layers, Lightbulb, ListTree, Mic, MicOff,
  MinusCircle, Play, Rows3, Send, Sparkles, Table2, Wand2, XCircle,
} from "lucide-react";
import { useCallback, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { useLocation } from "react-router-dom";
import { ApiError, api, download } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { ResultViz } from "../components/charts";
import { Alert, Badge, Button, Card, DataTable, EmptyState, PageHeader, cx } from "../components/ui";
import { KpiCard } from "../components/viz";
import { useApi, useDocumentTitle } from "../lib/hooks";
import { pageLabel } from "../lib/pages";
import { sqlLines, type SqlTokenKind } from "../lib/sql";

export interface Stage { key: string; label: string; status: "passed" | "failed" | "partial" | "skipped" | "not_run"; detail: string }
export interface VerificationCheck { name: string; status: "pass" | "fail" | "skip"; detail: string }
export interface QueryPlan {
  intent?: string; intents?: string[]; tables?: string[]; columns?: string[]; filters?: string[]; aggregations?: string[];
  group_by?: string[]; order_by?: { column: string; direction: "ASC" | "DESC" }[]; limit?: number | null; offset?: number | null;
  joins?: string[]; assumptions?: string[]; ambiguities?: string[];
}

export interface QueryResult {
  status: "success" | "error" | "needs_clarification" | "cannot_answer";
  question: string;
  interpretation: string | null;
  interpretation_steps: string[];
  sql: string | null;
  columns: string[];
  rows: unknown[][];
  row_count: number;
  truncated: boolean;
  duration_ms: number;
  execution_ms: number;
  summary: string | null;
  answer?: string | null;
  kpi?: { label: string; value: number; display: string; caption?: string | null } | null;
  chart: { type: "bar" | "line"; x: string; y: string[] } | null;
  error: string | null;
  error_code: string | null;
  clarification: {
    kind?: "ambiguity" | "partial" | "conflict"; term: string | null; message: string;
    options: { label: string; description: string; question: string; accept?: boolean }[]; sql_preview?: string;
  } | null;
  warnings: string[];
  history_id?: number;
  query_id?: number;
  can_export?: boolean;
  // interpretation & statuses
  normalized_question?: string | null;
  corrections?: string[];
  intent?: string | null;
  plan?: QueryPlan | null;
  follow_up?: boolean;
  stages?: Stage[];
  validation_status?: string;
  permission_status?: string;
  execution_status?: string;
  verification?: { status: string; detail?: string; checks: VerificationCheck[] } | null;
  error_category?: string | null;
  hint?: string | null;
  mode?: "llm" | "rules" | "user_sql" | null;
  model?: string | null;
  model_available?: boolean | null;
  fallback_used?: boolean;
  fallback_reason?: string | null;
  dialect?: string;
}

interface Capabilities {
  engine: { mode: "hybrid" | "rules" | "rules_fallback"; model: string | null; model_available: boolean; description: string };
  limits: { max_rows: number; timeout_seconds: number; timezone: string };
  dialect: string;
  supported: Record<string, string[]>;
}

const CATEGORY_LABEL: Record<string, string> = {
  nlp_interpretation: "Question not fully understood", ambiguous_request: "Ambiguous question",
  schema_mapping: "No matching data", sql_generation: "Query could not be generated",
  sql_validation: "Query failed validation", permission_denied: "Restricted data",
  execution_failure: "Database error", timeout: "Time limit exceeded", unsupported_operation: "Not supported",
};

const VERIFY_BADGE: Record<string, { label: string; tone: "good" | "warn" | "bad" | "neutral" }> = {
  // A model-written query that passed the automatic checks is still not verified against a plan:
  // the local 3B model was measured returning wrong answers that pass these checks.
  verified: { label: "Verified", tone: "good" }, checks_passed: { label: "AI answer — review the SQL", tone: "warn" },
  unverified: { label: "Unverified", tone: "warn" }, failed: { label: "Verification failed", tone: "bad" },
  not_applicable: { label: "Executed", tone: "neutral" }, nothing_to_verify: { label: "Executed", tone: "neutral" },
};

type SpeechRec = { lang: string; interimResults: boolean; continuous: boolean; start: () => void; stop: () => void;
  onresult: ((e: any) => void) | null; onerror: ((e: any) => void) | null; onend: (() => void) | null };

function useSpeech(onText: (t: string, final: boolean) => void) {
  const Ctor = (window as any).SpeechRecognition ?? (window as any).webkitSpeechRecognition;
  const [listening, setListening] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const rec = useRef<SpeechRec | null>(null);
  const start = useCallback(() => {
    if (!Ctor) return;
    setError(null);
    const r: SpeechRec = new Ctor();
    r.lang = "en-IN";
    r.interimResults = true;
    r.continuous = false;
    r.onresult = (e: any) => {
      const res = e.results[e.results.length - 1];
      onText(Array.from(e.results).map((x: any) => x[0].transcript).join(" "), res.isFinal);
    };
    r.onerror = (e: any) => {
      setError(e.error === "not-allowed" || e.error === "service-not-allowed"
        ? "Microphone permission was denied. Allow microphone access in your browser to dictate."
        : e.error === "no-speech" ? "No speech was detected. Try again." : `Voice input error: ${e.error}`);
    };
    r.onend = () => setListening(false);
    rec.current = r;
    try {
      r.start();
      setListening(true);
    } catch {
      setError("Voice input could not start.");
    }
  }, [Ctor, onText]);
  const stop = useCallback(() => rec.current?.stop(), []);
  return { supported: !!Ctor, listening, error, start, stop };
}

/** Collapsible "Try asking" list (collapsed by default). Choosing a suggestion fills the question box only. */
export function TryAsking({ examples, onPick }: { examples: string[]; onPick: (q: string) => void }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  if (!examples.length) return null;
  return (
    <div className="rounded-lg border border-line">
      <button type="button" aria-expanded={open} aria-controls={id} onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center justify-between gap-2 rounded-lg px-3 py-2 text-left text-sm font-medium text-ink-soft hover:bg-raised focus-ring">
        <span className="flex items-center gap-2"><Lightbulb className="h-4 w-4 text-brand" aria-hidden />Try asking
          <Badge>{examples.length}</Badge></span>
        <ChevronDown className={cx("h-4 w-4 transition-transform duration-200", open && "rotate-180")} aria-hidden />
      </button>
      <div id={id} aria-hidden={!open} data-state={open ? "open" : "closed"}
        className={cx("grid transition-[grid-template-rows] duration-200 ease-out", open ? "grid-rows-[1fr]" : "grid-rows-[0fr]")}>
        <div className="overflow-hidden">
          <ul className="grid gap-1 border-t border-line px-2 py-2 sm:grid-cols-2">
            {examples.map((q) => (
              <li key={q}>
                <button type="button" tabIndex={open ? 0 : -1} onClick={() => { onPick(q); setOpen(false); }}
                  className="w-full rounded-md px-2 py-1.5 text-left text-sm text-ink-soft hover:bg-raised hover:text-ink focus-ring">
                  {q}
                </button>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------------- SQL panel
const TOKEN_CLASS: Record<SqlTokenKind, string> = {
  keyword: "text-brand font-semibold", function: "text-info", string: "text-good", number: "text-warn",
  identifier: "text-ink", operator: "text-ink-muted", comment: "italic text-ink-muted", plain: "text-ink",
};

export function SqlCode({ sql }: { sql: string }) {
  const lines = useMemo(() => sqlLines(sql), [sql]);
  return (
    <pre className="overflow-x-auto py-2 font-mono text-xs leading-5" data-testid="sql-code">
      <code>
        {lines.map((line, i) => (
          <div key={i} className="flex">
            <span className="w-10 shrink-0 select-none pr-3 text-right text-ink-muted/70" aria-hidden>{i + 1}</span>
            <span className="whitespace-pre pr-4">
              {line.map((t, j) => <span key={j} className={TOKEN_CLASS[t.kind]}>{t.text}</span>)}
            </span>
          </div>
        ))}
      </code>
    </pre>
  );
}

function SqlPanel({ result, canEditSql, onRunSql }: { result: QueryResult; canEditSql: boolean; onRunSql: (sql: string) => void }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(result.sql ?? "");
  const [copied, setCopied] = useState(false);
  useEffect(() => { setDraft(result.sql ?? ""); setEditing(false); }, [result]);
  const sql = result.sql ?? result.clarification?.sql_preview ?? null;
  const preview = !result.sql && !!sql;
  const valid = result.validation_status === "passed";
  return (
    <section className="rounded-lg border border-line bg-raised/60" aria-label="Generated SQL">
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-3 py-1.5">
        <span className="flex flex-wrap items-center gap-2 text-xs font-medium text-ink-muted">
          <Database className="h-3.5 w-3.5" aria-hidden />
          {preview ? "Closest interpretation (not executed)" : "Generated SQL"}
          <Badge>{result.dialect === "sqlite" || !result.dialect ? "SQLite · read-only" : result.dialect}</Badge>
          {sql && !preview && (valid ? <Badge tone="good">Validated</Badge>
            : result.validation_status === "failed" ? <Badge tone="bad">Rejected</Badge> : null)}
        </span>
        {sql && (
          <div className="flex gap-1">
            <Button variant="ghost" size="sm" icon={Copy} onClick={() => { navigator.clipboard?.writeText(sql); setCopied(true); setTimeout(() => setCopied(false), 1500); }}>
              {copied ? "Copied" : "Copy"}
            </Button>
            {canEditSql && !preview && <Button variant="ghost" size="sm" icon={Wand2} onClick={() => setEditing((e) => !e)}>{editing ? "Cancel edit" : "Edit"}</Button>}
          </div>
        )}
      </header>
      {!sql ? (
        <p className="px-3 py-3 text-xs text-ink-muted" data-testid="no-sql">No SQL was produced — {result.error_code === "restricted"
          ? "the request was refused before any query was built." : "the question was not turned into a query."}</p>
      ) : editing ? (
        <div className="p-3">
          <label htmlFor="sql-edit" className="sr-only">Edit SQL</label>
          <textarea id="sql-edit" value={draft} onChange={(e) => setDraft(e.target.value)} rows={8} spellCheck={false} className="input font-mono text-xs" />
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <Button size="sm" icon={Play} onClick={() => onRunSql(draft)}>Run edited SQL</Button>
            <span className="text-xs text-ink-muted">Re-validated on the server; only read-only queries on data your role may access will run.</span>
          </div>
        </div>
      ) : <SqlCode sql={sql} />}
    </section>
  );
}

// ---------------------------------------------------------------------------------- interpretation
const STAGE_ICON = { passed: CheckCircle2, partial: CheckCircle2, failed: XCircle, skipped: MinusCircle, not_run: CircleDashed };
const STAGE_TONE = { passed: "text-good", partial: "text-warn", failed: "text-bad", skipped: "text-ink-muted", not_run: "text-ink-muted/60" };

export function StageStrip({ stages }: { stages: Stage[] }) {
  return (
    <ol className="flex flex-wrap gap-x-3 gap-y-1 text-xs" aria-label="Processing stages">
      {stages.map((s) => {
        const Icon = STAGE_ICON[s.status] ?? CircleDashed;
        return (
          <li key={s.key} className={cx("flex items-center gap-1", STAGE_TONE[s.status])} title={s.detail || undefined}
            data-stage={s.key} data-status={s.status}>
            <Icon className="h-3.5 w-3.5" aria-hidden /><span>{s.label}</span>
            <span className="sr-only">: {s.status}</span>
          </li>
        );
      })}
    </ol>
  );
}

function Field({ icon: Icon, label, children }: { icon: typeof Filter; label: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="flex items-center gap-1 text-[11px] font-medium uppercase tracking-wide text-ink-muted"><Icon className="h-3 w-3" aria-hidden />{label}</dt>
      <dd className="mt-0.5 break-words text-sm text-ink">{children}</dd>
    </div>
  );
}

export function Interpretation({ result }: { result: QueryResult }) {
  const p = result.plan;
  const [open, setOpen] = useState(false);
  const list = (xs?: string[] | null) => (xs && xs.length ? xs.join(", ") : "—");
  if (!p && !result.interpretation_steps.length) return null;
  return (
    <section className="rounded-lg border border-line" aria-label="Query interpretation">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-3 py-2">
        <p className="flex items-center gap-2 text-xs font-medium text-ink-muted"><ListTree className="h-3.5 w-3.5" aria-hidden />How the question was understood</p>
        {result.intent && <span data-testid="intent"><Badge tone="info">Intent: {result.intent.replace("_", " ")}</Badge></span>}
      </div>
      <div className="space-y-3 p-3">
        {result.normalized_question && result.normalized_question !== result.question && (
          <p className="flex items-start gap-1.5 text-xs text-ink-soft"><CornerDownRight className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
            Read as: <span className="font-medium text-ink">“{result.normalized_question}”</span></p>
        )}
        {p && (
          <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <Field icon={Database} label="Tables">{list(p.tables)}</Field>
            <Field icon={Table2} label="Columns">{list(p.columns?.slice(0, 8))}{(p.columns?.length ?? 0) > 8 && ` +${p.columns!.length - 8}`}</Field>
            <Field icon={Filter} label="Filters">{list(p.filters)}</Field>
            <Field icon={Layers} label="Aggregation / grouping">{[list(p.aggregations), p.group_by?.length ? `by ${p.group_by.join(", ")}` : ""].filter((x) => x && x !== "—").join(" ") || "—"}</Field>
            <Field icon={ArrowUpDown} label="Sort">
              {p.order_by?.length ? p.order_by.map((o, i) => (
                <span key={i} className="mr-2 inline-flex items-center gap-1" data-testid="sort-term">{o.column}
                  <Badge tone={o.direction === "ASC" ? "info" : "neutral"}>{o.direction === "ASC" ? "ascending" : "descending"}</Badge></span>
              )) : "—"}
            </Field>
            <Field icon={Rows3} label="Limit">{p.limit ? `${p.limit} rows` : "—"}{p.offset ? `, skipping ${p.offset}` : ""}</Field>
          </dl>
        )}
        {(p?.assumptions?.length ?? 0) > 0 && (
          <ul className="space-y-0.5 text-xs text-ink-soft">{p!.assumptions!.map((a, i) => <li key={i}>Assumption: {a}</li>)}</ul>
        )}
        {(result.corrections?.length ?? 0) > 0 && <p className="text-xs text-ink-muted">Spelling: {result.corrections!.join(" ")}</p>}
        {result.interpretation_steps.length > 0 && (
          <div>
            <button type="button" className="flex items-center gap-1 text-xs text-ink-muted hover:text-ink focus-ring" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
              <ChevronRight className={cx("h-3.5 w-3.5 transition-transform", open && "rotate-90")} aria-hidden />Processing steps
            </button>
            {open && <ul className="mt-1 list-disc space-y-0.5 pl-6 text-xs text-ink-soft">{result.interpretation_steps.map((s, i) => <li key={i}>{s}</li>)}</ul>}
          </div>
        )}
      </div>
    </section>
  );
}

function EngineInfo({ result }: { result: QueryResult }) {
  const engine = result.mode === "llm" ? `AI model${result.model ? ` (${result.model})` : ""}`
    : result.mode === "user_sql" ? "Your SQL" : result.mode === "rules" ? "Rule engine" : "—";
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-ink-muted" data-testid="exec-info">
      <span className="flex items-center gap-1"><Clock className="h-3.5 w-3.5" aria-hidden />{result.duration_ms.toLocaleString()} ms total
        {result.execution_status === "executed" && ` · ${result.execution_ms} ms in database`}</span>
      {result.execution_status === "executed" && (
        <span className="flex items-center gap-1"><Rows3 className="h-3.5 w-3.5" aria-hidden />{result.row_count.toLocaleString()} row{result.row_count === 1 ? "" : "s"}{result.truncated && " (truncated)"}</span>
      )}
      <span className="flex items-center gap-1"><Cpu className="h-3.5 w-3.5" aria-hidden />Engine: {engine}
        {result.fallback_used && <Badge tone="warn" className="ml-1">Fallback</Badge>}</span>
      {result.fallback_used && result.fallback_reason && <span>Fallback because {result.fallback_reason}.</span>}
    </div>
  );
}

// ---------------------------------------------------------------------------------- results
const PAGE_SIZE = 50;

export function PagedTable({ columns, rows }: { columns: string[]; rows: unknown[][] }) {
  const [page, setPage] = useState(0);
  useEffect(() => setPage(0), [rows]);
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const slice = rows.slice(page * PAGE_SIZE, page * PAGE_SIZE + PAGE_SIZE);
  return (
    <div className="space-y-2">
      <DataTable columns={columns} rows={slice} />
      {pages > 1 && (
        <div className="flex items-center justify-end gap-2 text-xs">
          <Button variant="secondary" size="sm" icon={ChevronLeft} disabled={page === 0} onClick={() => setPage(page - 1)}>Prev</Button>
          <span className="tabular-nums text-ink-soft">Rows {page * PAGE_SIZE + 1}–{Math.min(rows.length, (page + 1) * PAGE_SIZE)} of {rows.length.toLocaleString()}</span>
          <Button variant="secondary" size="sm" disabled={page >= pages - 1} onClick={() => setPage(page + 1)}>Next<ChevronRight className="h-4 w-4" /></Button>
        </div>
      )}
    </div>
  );
}

function Clarification({ result, onClarify }: { result: QueryResult; onClarify: (q: string, accept?: boolean) => void }) {
  const c = result.clarification!;
  const partial = c.kind === "partial";
  return (
    <Card title={partial ? "I only partly understood this question" : "Which did you mean?"} subtitle={`“${result.question}”`}>
      <div className="space-y-3">
        <p className="flex items-start gap-2 text-sm text-ink-soft"><HelpCircle className="mt-0.5 h-4 w-4 shrink-0 text-info" />{c.message}</p>
        {result.fallback_used && (
          <Alert tone="info">The AI model is not available{result.fallback_reason ? ` (${result.fallback_reason})` : ""}, so the built-in rules were used and they could not cover the whole question.</Alert>
        )}
        {(partial || c.sql_preview) && <SqlPanel result={result} canEditSql={false} onRunSql={() => undefined} />}
        <div className="grid gap-2 md:grid-cols-3">
          {c.options.map((o) => (
            <button key={o.label} onClick={() => onClarify(o.question, o.accept)}
              className={cx("rounded-lg border p-3 text-left focus-ring", o.accept ? "border-warn/40 hover:bg-warn/10" : "border-line hover:border-brand hover:bg-brand-soft/40")}>
              <p className="font-medium text-ink">{o.label}</p>
              <p className="mt-1 text-xs text-ink-muted">{o.description}</p>
              {!o.accept && <p className="mt-2 text-xs italic text-brand">“{o.question}”</p>}
            </button>
          ))}
        </div>
        {partial && <p className="text-xs text-ink-muted">Or rephrase the question in the box above.</p>}
      </div>
    </Card>
  );
}

export function ResultView({ result, canEditSql, onRunSql, onClarify }: {
  result: QueryResult; canEditSql: boolean; showSqlDefault?: boolean;
  onRunSql: (sql: string) => void; onClarify: (q: string, accept?: boolean) => void;
}) {
  const [exportMsg, setExportMsg] = useState<string | null>(null);
  useEffect(() => setExportMsg(null), [result]);
  // One key for chart + table so both always render the same executed rows.
  const vizKey = useMemo(() => `${result.history_id ?? ""}-${result.sql ?? ""}`, [result]);

  if (result.status === "needs_clarification" && result.clarification) return <Clarification result={result} onClarify={onClarify} />;

  const ok = result.status === "success";
  const v = result.verification?.status ? VERIFY_BADGE[result.verification.status] : null;
  const failedChecks = result.verification?.checks.filter((c) => c.status === "fail") ?? [];
  const category = result.error_code === "restricted" ? CATEGORY_LABEL.permission_denied
    : result.error_category ? CATEGORY_LABEL[result.error_category] ?? "Could not answer" : "Could not answer";
  return (
    <Card
      title={<span className="flex items-center gap-2">“{result.question}”{result.follow_up && <Badge tone="info">Follow-up</Badge>}</span>}
      subtitle={result.interpretation ?? undefined}
      actions={
        <div className="flex flex-wrap gap-1.5" data-testid="status-badges">
          <Badge tone={ok ? "good" : result.status === "cannot_answer" ? "warn" : "bad"}>
            {ok ? "Executed" : result.status === "cannot_answer" ? "Not answered" : "Failed"}
          </Badge>
          {ok && v && <Badge tone={v.tone}>{v.label}</Badge>}
        </div>
      }
    >
      <div className="space-y-4">
        {result.stages && result.stages.length > 0 && <StageStrip stages={result.stages} />}
        <EngineInfo result={result} />

        {!ok && result.error && (
          <Alert tone={result.error_code === "restricted" ? "warn" : "bad"} title={category}>
            <p>{result.error}</p>
            {failedChecks.length > 0 && <ul className="mt-1 list-disc pl-5 text-xs">{failedChecks.map((c, i) => <li key={i}>{c.detail}</li>)}</ul>}
            {result.hint && <p className="mt-1 text-xs"><span className="font-medium">What you can do:</span> {result.hint}</p>}
          </Alert>
        )}

        {ok && (result.answer || result.summary) && (
          <div className="rounded-lg border border-brand/20 bg-brand-soft/30 px-4 py-3" aria-live="polite">
            <p className="flex items-start gap-2 text-[15px] leading-relaxed text-ink">
              <Sparkles className="mt-1 h-4 w-4 shrink-0 text-brand" aria-hidden />
              <span data-testid="answer">{result.answer ?? result.summary}</span>
            </p>
          </div>
        )}
        {ok && result.kpi && <div className="max-w-sm"><KpiCard label={result.kpi.label} display={result.kpi.display} caption={result.kpi.caption} /></div>}
        {result.warnings.length > 0 && (
          <ul className="space-y-1">
            {result.warnings.map((w, i) => <li key={i} className="flex gap-1.5 text-xs text-warn"><AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />{w}</li>)}
          </ul>
        )}

        <Interpretation result={result} />
        {/* SQL is always shown with the result — never hidden behind a toggle. */}
        <SqlPanel result={result} canEditSql={canEditSql} onRunSql={onRunSql} />

        {ok && result.rows.length === 0 && <EmptyState title="No matching rows">The query ran successfully but returned no records.</EmptyState>}
        {ok && !result.kpi && result.rows.length > 0 && (
          <section aria-label="Result">
            <ResultViz key={vizKey} columns={result.columns} rows={result.rows} label="Result" height={300} />
          </section>
        )}
        {ok && result.kpi && result.rows.length > 0 && (
          <details className="rounded-lg border border-line">
            <summary className="cursor-pointer px-3 py-2 text-xs font-medium text-ink-muted">Result table</summary>
            <div className="p-3"><DataTable columns={result.columns} rows={result.rows} /></div>
          </details>
        )}
        {ok && !result.kpi && result.rows.length > PAGE_SIZE && (
          <details className="rounded-lg border border-line">
            <summary className="cursor-pointer px-3 py-2 text-xs font-medium text-ink-muted">All {result.row_count.toLocaleString()} rows (paged)</summary>
            <div className="p-3"><PagedTable key={vizKey} columns={result.columns} rows={result.rows} /></div>
          </details>
        )}

        {ok && result.verification && result.verification.checks.length > 0 && (
          <details className="rounded-lg border border-line text-xs">
            <summary className="cursor-pointer px-3 py-2 font-medium text-ink-muted">Verification checks ({result.verification.checks.filter((c) => c.status === "pass").length} passed)</summary>
            <ul className="space-y-1 px-3 pb-3">
              {result.verification.detail && <li className="text-ink-soft">{result.verification.detail}</li>}
              {result.verification.checks.map((c, i) => (
                <li key={i} className="flex gap-1.5">
                  {c.status === "pass" ? <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-good" /> : c.status === "fail"
                    ? <XCircle className="h-3.5 w-3.5 shrink-0 text-bad" /> : <MinusCircle className="h-3.5 w-3.5 shrink-0 text-ink-muted" />}
                  <span><span className="font-medium">{c.name}:</span> {c.detail}</span>
                </li>
              ))}
            </ul>
          </details>
        )}

        {ok && result.can_export && result.history_id && (
          <div className="flex justify-end">
            <Button variant="secondary" size="sm" icon={Download} onClick={async () => {
              try {
                const r = await download("/api/query/export", { history_id: result.history_id, filename: "mednexus_query" });
                setExportMsg(`Exported ${r.rows} rows to ${r.name}${r.truncated ? " (truncated)" : ""}.`);
              } catch (e) {
                setExportMsg(e instanceof ApiError ? e.message : "Export failed.");
              }
            }}>Export CSV</Button>
          </div>
        )}
        {exportMsg && <p className="text-xs text-ink-muted" role="status">{exportMsg}</p>}
      </div>
    </Card>
  );
}

export function EngineBanner({ cap }: { cap: Capabilities | null }) {
  if (!cap) return null;
  const { mode, model } = cap.engine;
  return (
    <p className="flex flex-wrap items-center gap-2 text-xs text-ink-muted" data-testid="engine-banner">
      <Cpu className="h-3.5 w-3.5" aria-hidden />
      {mode === "hybrid" ? <><Badge tone="good">AI mode</Badge> Rule engine + local AI model{model ? ` (${model})` : ""}</>
        : mode === "rules_fallback" ? <><Badge tone="warn">Fallback mode</Badge> The AI model is not available — the built-in rules are answering; unsupported questions are reported, never guessed.</>
          : <><Badge>Rules mode</Badge> Rule engine only.</>}
    </p>
  );
}

export default function QueryStudio() {
  const { can, user } = useAuth();
  useDocumentTitle("Query Studio");
  const location = useLocation() as { state?: { question?: string } };
  const [question, setQuestion] = useState(location.state?.question ?? "");
  const [result, setResult] = useState<QueryResult | null>(null);
  const [followUp, setFollowUp] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [voiceNote, setVoiceNote] = useState<string | null>(null);
  const examples = useApi<{ examples: string[] }>("/api/query/examples");
  const settings = useApi<any>("/api/settings");
  const caps = useApi<Capabilities>("/api/query/capabilities");
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const speech = useSpeech(useCallback((t: string, final: boolean) => {
    setQuestion(t);
    if (final) setVoiceNote("Recognised text inserted — review or edit it, then press Ask.");
  }, []));
  const canFollowUp = !!result?.history_id && result.mode !== "user_sql" && result.status !== "needs_clarification";

  async function run(q: string, opts: { clarified?: boolean; accept?: boolean } = {}) {
    const text = q.trim();
    if (text.length < 3) return setError("Type a question of at least 3 characters.");
    setBusy(true);
    setError(null);
    setVoiceNote(null);
    try {
      const body: Record<string, unknown> = { question: text, clarified: !!opts.clarified, accept_interpretation: !!opts.accept };
      if (followUp && canFollowUp) body.follow_up_of = result!.history_id;
      setResult(await api.post<QueryResult>("/api/query/ask", body));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "The query failed.");
    } finally {
      setBusy(false);
    }
  }
  async function runSql(sql: string) {
    setBusy(true);
    setError(null);
    try {
      setResult(await api.post<QueryResult>("/api/query/sql", { sql }));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "The query failed.");
    } finally {
      setBusy(false);
    }
  }
  function onKey(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      run(question);
    }
  }

  const voiceEnabled = settings.data?.settings.voice_input !== false;
  return (
    <>
      <PageHeader icon={Sparkles} title={user ? pageLabel(user.role, "query") : "Query Studio"}
        description="Ask a question about the hospital data in plain English. You see how it was understood, the exact SQL that ran, and the result — all from one validated, read-only query restricted to your role's data." />
      <div className="grid gap-6">
        <div className="min-w-0 space-y-6">
          <Card>
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
              <label htmlFor="question" className="label mb-0">Your question</label>
              <EngineBanner cap={caps.data ?? null} />
            </div>
            <div className="relative">
              <textarea ref={inputRef} id="question" value={question} rows={4} maxLength={500}
                onChange={(e) => setQuestion(e.target.value)} onKeyDown={onKey}
                placeholder={followUp && canFollowUp ? "e.g. only those above 50 · sort them by age descending" :
                  "e.g. Which ward has the highest average length of stay?  ·  Patients older than 60 sorted by age descending"}
                className="input resize-y pr-12 text-[15px]" aria-describedby="question-help" />
              {voiceEnabled && speech.supported && (
                <button type="button" onClick={speech.listening ? speech.stop : speech.start}
                  aria-label={speech.listening ? "Stop dictation" : "Dictate question"} aria-pressed={speech.listening}
                  className={`absolute right-2 top-2 rounded-md p-2 focus-ring ${speech.listening ? "bg-bad/10 text-bad" : "text-ink-muted hover:bg-raised hover:text-ink"}`}>
                  {speech.listening ? <MicOff className="h-4 w-4" /> : <Mic className="h-4 w-4" />}
                </button>
              )}
            </div>
            <div id="question-help" className="mt-2 flex flex-wrap items-center justify-between gap-2 text-xs text-ink-muted">
              <span className="flex flex-wrap items-center gap-3">
                <span>Ctrl + Enter to ask · {question.length}/500
                  {voiceEnabled && !speech.supported && " · Voice input isn't supported in this browser"}
                  {speech.listening && <span className="ml-1 font-medium text-bad"> · Listening…</span>}</span>
                {canFollowUp && (
                  <label className="flex items-center gap-1.5 text-ink-soft">
                    <input type="checkbox" checked={followUp} onChange={(e) => setFollowUp(e.target.checked)} />
                    Follow up on “{result!.question.length > 40 ? `${result!.question.slice(0, 39)}…` : result!.question}”
                  </label>
                )}
              </span>
              <span className="flex gap-2">
                <Button variant="ghost" icon={Eraser} onClick={() => { setQuestion(""); setResult(null); setFollowUp(false); setError(null); inputRef.current?.focus(); }}
                  disabled={busy || (!question && !result)}>Clear</Button>
                <Button onClick={() => run(question)} loading={busy} icon={Send}>Ask</Button>
              </span>
            </div>
            <div className="mt-3">
              <TryAsking examples={examples.data?.examples ?? []} onPick={(q) => { setQuestion(q); setError(null); inputRef.current?.focus(); }} />
            </div>
            {speech.error && <Alert tone="warn" className="mt-3">{speech.error}</Alert>}
            {voiceNote && <Alert tone="info" className="mt-3">{voiceNote}</Alert>}
            {error && <Alert tone="bad" className="mt-3">{error}</Alert>}
          </Card>
          {busy && !result && <Card><p className="text-sm text-ink-muted" role="status">Working on your question… this can take a few seconds (longer when the AI model is used).</p></Card>}
          {result ? (
            <div className={busy ? "opacity-60 transition-opacity" : ""}>
              <ResultView result={result} canEditSql={can("query.edit_sql")} onRunSql={runSql}
                onClarify={(q, accept) => { setQuestion(q); run(q, accept ? { accept: true } : { clarified: true }); }} />
            </div>
          ) : !busy && (
            <Card><EmptyState icon={ListTree} title="Ask a question to get started">Pick a suggestion from “Try asking” or type your own. Results come straight from the hospital database.</EmptyState></Card>
          )}
          {caps.data && (
            <details className="rounded-lg border border-line bg-surface text-xs">
              <summary className="cursor-pointer px-4 py-2 font-medium text-ink-muted">What can I ask? Supported operations and limits</summary>
              <div className="grid gap-4 px-4 pb-4 md:grid-cols-2">
                {Object.entries(caps.data.supported).map(([k, items]) => (
                  <div key={k}>
                    <p className="mb-1 font-semibold capitalize text-ink">{k.replace(/_/g, " ")}</p>
                    <ul className="list-disc space-y-0.5 pl-4 text-ink-soft">{items.map((x) => <li key={x}>{x}</li>)}</ul>
                  </div>
                ))}
                <p className="text-ink-muted md:col-span-2">Up to {caps.data.limits.max_rows.toLocaleString()} rows per answer · {caps.data.limits.timeout_seconds}s time limit · dates relative to {caps.data.limits.timezone}.</p>
              </div>
            </details>
          )}
        </div>
      </div>
    </>
  );
}
