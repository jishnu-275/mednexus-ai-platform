import {
  AlertTriangle, Bot, ChevronDown, ChevronRight, Clock, Code2, Copy, Cpu, Download, HelpCircle, Lightbulb, ListTree,
  Mic, MicOff, Play, Rows3, Send, Sparkles, Wand2,
} from "lucide-react";
import { useCallback, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { useLocation } from "react-router-dom";
import { ApiError, api, download } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { ResultViz } from "../components/charts";
import { Alert, Badge, Button, Card, DataTable, EmptyState, PageHeader, cx } from "../components/ui";
import { KpiCard } from "../components/viz";
import { useApi, useDocumentTitle } from "../lib/hooks";
import { pageLabel } from "../lib/pages";

export interface QueryResult {
  status: "success" | "error" | "needs_clarification" | "cannot_answer";
  question: string;
  interpretation: string | null;
  interpretation_steps: string[];
  sql: string | null;
  engine: string | null;
  engine_detail: string | null;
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
    options: { label: string; description: string; question: string; accept?: boolean }[];
  } | null;
  warnings: string[];
  history_id?: number;
  can_export?: boolean;
}

const ENGINE_LABEL: Record<string, { label: string; tone: "brand" | "info" | "neutral" }> = {
  "local-model": { label: "Local AI model", tone: "brand" },
  "rule-based-fallback": { label: "Rule engine", tone: "info" },
  "user-sql": { label: "Your SQL", tone: "neutral" },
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

/** Collapsible "Try asking" list. Choosing a suggestion fills the question box only. */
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

export function ResultView({ result, showSqlDefault, canEditSql, onRunSql, onClarify }: {
  result: QueryResult; showSqlDefault: boolean; canEditSql: boolean;
  onRunSql: (sql: string) => void; onClarify: (q: string, accept?: boolean) => void;
}) {
  const [showSql, setShowSql] = useState(showSqlDefault);
  const [editing, setEditing] = useState(false);
  const [sqlDraft, setSqlDraft] = useState(result.sql ?? "");
  const [showSteps, setShowSteps] = useState(false);
  const [exportMsg, setExportMsg] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    setSqlDraft(result.sql ?? "");
    setEditing(false);
    setExportMsg(null);
  }, [result]);
  const vizKey = useMemo(() => `${result.history_id ?? ""}-${result.sql ?? ""}`, [result]);

  if (result.status === "needs_clarification" && result.clarification) {
    const c = result.clarification;
    const partial = c.kind === "partial";
    return (
      <Card title={partial ? "I only partly understood this question" : "Which did you mean?"} subtitle={`“${result.question}”`}>
        <p className="mb-3 flex items-start gap-2 text-sm text-ink-soft"><HelpCircle className="mt-0.5 h-4 w-4 shrink-0 text-info" />{c.message}</p>
        {result.sql && partial && (
          <pre className="mb-3 overflow-x-auto whitespace-pre-wrap rounded-lg bg-raised p-3 font-mono text-xs text-ink">{result.sql}</pre>
        )}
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
        {partial && <p className="mt-3 text-xs text-ink-muted">Or rephrase the question in the box above.</p>}
      </Card>
    );
  }

  const engine = result.engine ? ENGINE_LABEL[result.engine] : null;
  const ok = result.status === "success";
  return (
    <Card
      title={<span className="flex items-center gap-2">“{result.question}”</span>}
      subtitle={result.interpretation ?? undefined}
      actions={
        <>
          <Badge tone={ok ? "good" : result.status === "cannot_answer" ? "warn" : "bad"}>
            {ok ? "Success" : result.status === "cannot_answer" ? "Not answered" : "Failed"}
          </Badge>
          {engine && <Badge tone={engine.tone}>{result.engine === "local-model" ? <Bot className="h-3 w-3" /> : <Cpu className="h-3 w-3" />}{engine.label}</Badge>}
        </>
      }
    >
      <div className="mb-3 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-ink-muted">
        <span className="flex items-center gap-1"><Clock className="h-3.5 w-3.5" />{result.duration_ms.toLocaleString()} ms total
          {ok && ` · ${result.execution_ms} ms in database`}</span>
        {ok && <span className="flex items-center gap-1"><Rows3 className="h-3.5 w-3.5" />{result.row_count.toLocaleString()} row{result.row_count === 1 ? "" : "s"}{result.truncated && " (truncated)"}</span>}
        {result.engine_detail && <span>{result.engine_detail}</span>}
      </div>

      {!ok && result.error && (
        <Alert tone={result.error_code === "restricted" ? "warn" : "bad"} title={result.error_code === "restricted" ? "Restricted data" : "Could not answer"} className="mb-3">
          {result.error}
        </Alert>
      )}
      {ok && (result.answer || result.summary) && (
        <div className="mb-4 rounded-lg border border-brand/20 bg-brand-soft/30 px-4 py-3" aria-live="polite">
          <p className="flex items-start gap-2 text-[15px] leading-relaxed text-ink">
            <Sparkles className="mt-1 h-4 w-4 shrink-0 text-brand" aria-hidden />
            <span data-testid="answer">{result.answer ?? result.summary}</span>
          </p>
        </div>
      )}
      {ok && result.kpi && (
        <div className="mb-4 max-w-sm"><KpiCard label={result.kpi.label} display={result.kpi.display} caption={result.kpi.caption} /></div>
      )}
      {result.engine === "local-model" && ok && (
        <p className="mb-3 flex items-start gap-1.5 text-xs text-ink-muted">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warn" />
          SQL generated by a small local language model. It has passed safety, schema, join and sort checks, but check the SQL matches your intent before relying on the result.
        </p>
      )}
      {result.warnings.length > 0 && (
        <ul className="mb-3 space-y-1">
          {result.warnings.map((w, i) => <li key={i} className="flex gap-1.5 text-xs text-warn"><AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />{w}</li>)}
        </ul>
      )}

      {ok && !result.kpi && result.rows.length > 0 && (
        <div className="mb-4"><ResultViz key={vizKey} columns={result.columns} rows={result.rows} label="Result" height={300} /></div>
      )}
      {ok && result.rows.length === 0 && (
        <EmptyState title="No matching rows">The query ran successfully but returned no records.</EmptyState>
      )}
      {ok && result.kpi && result.rows.length > 0 && (
        <details className="mb-3 rounded-lg border border-line">
          <summary className="cursor-pointer px-3 py-2 text-xs font-medium text-ink-muted">Result table</summary>
          <div className="p-3"><DataTable columns={result.columns} rows={result.rows} /></div>
        </details>
      )}

      <div className="flex flex-wrap items-center gap-2">
        {result.sql && (
          <Button variant="secondary" size="sm" icon={Code2} onClick={() => setShowSql((s) => !s)} aria-expanded={showSql}>
            {showSql ? "Hide SQL" : "Show SQL"}
          </Button>
        )}
        {result.interpretation_steps.length > 0 && (
          <Button variant="ghost" size="sm" icon={showSteps ? ChevronDown : ChevronRight} onClick={() => setShowSteps((s) => !s)} aria-expanded={showSteps}>
            How it was interpreted
          </Button>
        )}
        {ok && result.can_export && result.history_id && (
          <Button variant="secondary" size="sm" icon={Download} className="ml-auto" onClick={async () => {
            try {
              const r = await download("/api/query/export", { history_id: result.history_id, filename: "mednexus_query" });
              setExportMsg(`Exported ${r.rows} rows to ${r.name}${r.truncated ? " (truncated)" : ""}.`);
            } catch (e) {
              setExportMsg(e instanceof ApiError ? e.message : "Export failed.");
            }
          }}>Export CSV</Button>
        )}
      </div>
      {exportMsg && <p className="mt-2 text-xs text-ink-muted" role="status">{exportMsg}</p>}
      {showSteps && (
        <ul className="mt-3 list-disc space-y-0.5 rounded-lg bg-raised py-2 pl-8 pr-3 text-xs text-ink-soft">
          {result.interpretation_steps.map((s, i) => <li key={i}>{s}</li>)}
        </ul>
      )}
      {showSql && result.sql && (
        <div className="mt-3 rounded-lg border border-line bg-raised">
          <div className="flex items-center justify-between border-b border-line px-3 py-1.5">
            <span className="text-xs font-medium text-ink-muted">Validated SQL (executed read-only)</span>
            <div className="flex gap-1">
              <Button variant="ghost" size="sm" icon={Copy} onClick={() => { navigator.clipboard?.writeText(result.sql ?? ""); setCopied(true); setTimeout(() => setCopied(false), 1500); }}>
                {copied ? "Copied" : "Copy"}
              </Button>
              {canEditSql && <Button variant="ghost" size="sm" icon={Wand2} onClick={() => setEditing((e) => !e)}>{editing ? "Cancel edit" : "Edit"}</Button>}
            </div>
          </div>
          {editing ? (
            <div className="p-3">
              <label htmlFor="sql-edit" className="sr-only">Edit SQL</label>
              <textarea id="sql-edit" value={sqlDraft} onChange={(e) => setSqlDraft(e.target.value)} rows={8} spellCheck={false}
                className="input font-mono text-xs" />
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <Button size="sm" icon={Play} onClick={() => onRunSql(sqlDraft)}>Run edited SQL</Button>
                <span className="text-xs text-ink-muted">Re-validated on the server; only read-only queries on data your role may access will run.</span>
              </div>
            </div>
          ) : (
            <pre className="overflow-x-auto whitespace-pre p-3 font-mono text-xs text-ink">{result.sql}</pre>
          )}
        </div>
      )}
    </Card>
  );
}

export default function QueryStudio() {
  const { can, user } = useAuth();
  useDocumentTitle("Query Studio");
  const location = useLocation() as { state?: { question?: string } };
  const [question, setQuestion] = useState(location.state?.question ?? "");
  const [result, setResult] = useState<QueryResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [voiceNote, setVoiceNote] = useState<string | null>(null);
  const examples = useApi<{ examples: string[] }>("/api/query/examples");
  const model = useApi<any>("/api/query/model-status");
  const settings = useApi<any>("/api/settings");
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const speech = useSpeech(useCallback((t: string, final: boolean) => {
    setQuestion(t);
    if (final) setVoiceNote("Recognised text inserted — review or edit it, then press Ask.");
  }, []));

  async function run(q: string, opts: { clarified?: boolean; accept?: boolean } = {}) {
    const text = q.trim();
    if (text.length < 3) return setError("Type a question of at least 3 characters.");
    setBusy(true);
    setError(null);
    setVoiceNote(null);
    try {
      setResult(await api.post<QueryResult>("/api/query/ask", { question: text, clarified: !!opts.clarified, accept_interpretation: !!opts.accept }));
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

  const engineMode = model.data?.user_engine;
  const voiceEnabled = settings.data?.settings.voice_input !== false;
  return (
    <>
      <PageHeader icon={Sparkles} title={user ? pageLabel(user.role, "query") : "Query Studio"}
        description="Ask a question about the hospital data in plain English. You get a direct answer, a chart and the full result — all from one validated, read-only query restricted to your role's data." />
      <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_18rem]">
        <div className="min-w-0 space-y-6">
          <Card>
            <label htmlFor="question" className="label">Your question</label>
            <div className="relative">
              <textarea ref={inputRef} id="question" value={question} rows={3} maxLength={500}
                onChange={(e) => setQuestion(e.target.value)} onKeyDown={onKey}
                placeholder="e.g. Which ward has the highest average length of stay?"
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
              <span>Ctrl + Enter to ask · {question.length}/500
                {voiceEnabled && !speech.supported && " · Voice input isn't supported in this browser"}
                {speech.listening && <span className="ml-1 font-medium text-bad"> · Listening…</span>}</span>
              <Button onClick={() => run(question)} loading={busy} icon={Send}>Ask</Button>
            </div>
            <div className="mt-3">
              <TryAsking examples={examples.data?.examples ?? []} onPick={(q) => { setQuestion(q); setError(null); inputRef.current?.focus(); }} />
            </div>
            {speech.error && <Alert tone="warn" className="mt-3">{speech.error}</Alert>}
            {voiceNote && <Alert tone="info" className="mt-3">{voiceNote}</Alert>}
            {error && <Alert tone="bad" className="mt-3">{error}</Alert>}
          </Card>
          {busy && !result && <Card><p className="text-sm text-ink-muted">Interpreting your question and running a validated query… a local model can take several seconds.</p></Card>}
          {result ? (
            <div className={busy ? "opacity-60 transition-opacity" : ""}>
              <ResultView result={result} showSqlDefault={!!settings.data?.settings.show_sql_by_default}
                canEditSql={can("query.edit_sql")} onRunSql={runSql}
                onClarify={(q, accept) => { setQuestion(q); run(q, accept ? { accept: true } : { clarified: true }); }} />
            </div>
          ) : !busy && (
            <Card><EmptyState icon={ListTree} title="Ask a question to get started">Pick a suggestion from “Try asking” or type your own. Results come straight from the hospital database.</EmptyState></Card>
          )}
        </div>
        <aside className="min-w-0 space-y-6">
          <Card title="Query engine">
            {model.loading ? <p className="text-sm text-ink-muted">Checking…</p> : model.data ? (
              <div className="space-y-2 text-sm">
                <p className="flex items-center justify-between gap-2"><span className="text-ink-soft">Mode</span><Badge tone="brand">{engineMode}</Badge></p>
                <p className="flex items-center justify-between gap-2"><span className="text-ink-soft">Local model</span>
                  <Badge tone={model.data.available ? "good" : "warn"}>{model.data.available ? model.data.model : "unavailable"}</Badge></p>
                <p className="text-xs leading-relaxed text-ink-muted">
                  {engineMode === "hybrid" && "The deterministic rule engine answers questions it fully understands; others go to the local model. "}
                  {engineMode === "auto" && "The local model answers first; the rule engine is the fallback. "}
                  {engineMode === "llm" && "Only the local model is used. "}
                  {engineMode === "rules" && "Only the rule engine is used — no AI model. "}
                  {!model.data.available && engineMode !== "rules" && `${model.data.detail} Supported questions still work with the rule engine.`}
                  {" "}Partly understood questions are never run silently — you choose. Change the mode in Settings.
                </p>
              </div>
            ) : <p className="text-sm text-ink-muted">Status unavailable.</p>}
          </Card>
        </aside>
      </div>
    </>
  );
}
