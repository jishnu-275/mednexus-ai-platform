import {
  AlertTriangle, Bot, ChevronDown, ChevronRight, Clock, Code2, Copy, Cpu, Download, HelpCircle, ListTree, Mic, MicOff,
  Play, Rows3, Send, Sparkles, Wand2,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from "react";
import { useLocation } from "react-router-dom";
import { ApiError, api, download } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { Chart } from "../components/charts";
import { Alert, Badge, Button, Card, DataTable, EmptyState, PageHeader, Tabs } from "../components/ui";
import { useApi, useDocumentTitle } from "../lib/hooks";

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
  chart: { type: "bar" | "line"; x: string; y: string[] } | null;
  error: string | null;
  error_code: string | null;
  clarification: { term: string; message: string; options: { label: string; description: string; question: string }[] } | null;
  warnings: string[];
  history_id?: number;
  can_export?: boolean;
}

const ENGINE_LABEL: Record<string, { label: string; tone: "brand" | "info" | "neutral" }> = {
  "local-model": { label: "Local AI model", tone: "brand" },
  "rule-based-fallback": { label: "Rule engine", tone: "info" },
  "user-sql": { label: "Your SQL", tone: "neutral" },
};

// Minimal typing for the Web Speech API (not in lib.dom for all browsers).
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

export function ResultView({ result, showSqlDefault, canEditSql, onRunSql, onClarify }: {
  result: QueryResult; showSqlDefault: boolean; canEditSql: boolean;
  onRunSql: (sql: string) => void; onClarify: (q: string) => void;
}) {
  const [showSql, setShowSql] = useState(showSqlDefault);
  const [editing, setEditing] = useState(false);
  const [sqlDraft, setSqlDraft] = useState(result.sql ?? "");
  const [showSteps, setShowSteps] = useState(false);
  const [view, setView] = useState<"table" | "chart">(result.chart ? "chart" : "table");
  const [exportMsg, setExportMsg] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    setSqlDraft(result.sql ?? "");
    setEditing(false);
    setView(result.chart ? "chart" : "table");
    setExportMsg(null);
  }, [result]);

  if (result.status === "needs_clarification" && result.clarification) {
    return (
      <Card title="Which did you mean?" subtitle={`“${result.question}”`}>
        <p className="mb-3 flex items-center gap-2 text-sm text-ink-soft"><HelpCircle className="h-4 w-4 text-info" />{result.clarification.message}</p>
        <div className="grid gap-2 md:grid-cols-3">
          {result.clarification.options.map((o) => (
            <button key={o.label} onClick={() => onClarify(o.question)}
              className="rounded-lg border border-line p-3 text-left hover:border-brand hover:bg-brand-soft/40 focus-ring">
              <p className="font-medium text-ink">{o.label}</p>
              <p className="mt-1 text-xs text-ink-muted">{o.description}</p>
              <p className="mt-2 text-xs italic text-brand">“{o.question}”</p>
            </button>
          ))}
        </div>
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
      {ok && result.summary && (
        <p className="mb-3 rounded-lg bg-raised px-3 py-2 text-sm text-ink"><Sparkles className="mr-1.5 inline h-4 w-4 text-brand" />{result.summary}</p>
      )}
      {result.engine === "local-model" && ok && (
        <p className="mb-3 flex items-start gap-1.5 text-xs text-ink-muted">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warn" />
          SQL generated by a small local language model. It has passed safety and schema validation, but check the SQL matches your intent before relying on the result.
        </p>
      )}
      {result.warnings.length > 0 && (
        <ul className="mb-3 space-y-1">
          {result.warnings.map((w, i) => <li key={i} className="flex gap-1.5 text-xs text-warn"><AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />{w}</li>)}
        </ul>
      )}

      <div className="mb-3 flex flex-wrap items-center gap-2">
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
        <div className="ml-auto flex flex-wrap items-center gap-2">
          {ok && result.chart && result.rows.length > 1 && (
            <Tabs label="Result view" value={view} onChange={setView} options={[{ value: "chart", label: "Chart" }, { value: "table", label: "Table" }]} />
          )}
          {ok && result.can_export && result.history_id && (
            <Button variant="secondary" size="sm" icon={Download} onClick={async () => {
              try {
                const r = await download("/api/query/export", { history_id: result.history_id, filename: "mednexus_query" });
                setExportMsg(`Exported ${r.rows} rows to ${r.name}${r.truncated ? " (truncated)" : ""}.`);
              } catch (e) {
                setExportMsg(e instanceof ApiError ? e.message : "Export failed.");
              }
            }}>Export CSV</Button>
          )}
        </div>
      </div>
      {exportMsg && <p className="mb-3 text-xs text-ink-muted" role="status">{exportMsg}</p>}
      {showSteps && (
        <ul className="mb-3 list-disc space-y-0.5 rounded-lg bg-raised py-2 pl-8 pr-3 text-xs text-ink-soft">
          {result.interpretation_steps.map((s, i) => <li key={i}>{s}</li>)}
        </ul>
      )}
      {showSql && result.sql && (
        <div className="mb-4 rounded-lg border border-line bg-raised">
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
              <textarea id="sql-edit" value={sqlDraft} onChange={(e) => setSqlDraft(e.target.value)} rows={6} spellCheck={false}
                className="input font-mono text-xs" />
              <div className="mt-2 flex items-center gap-2">
                <Button size="sm" icon={Play} onClick={() => onRunSql(sqlDraft)}>Run edited SQL</Button>
                <span className="text-xs text-ink-muted">Re-validated on the server; only read-only queries on tables your role may access will run.</span>
              </div>
            </div>
          ) : (
            <pre className="overflow-x-auto whitespace-pre-wrap break-words p-3 font-mono text-xs text-ink">{result.sql}</pre>
          )}
        </div>
      )}
      {ok && (result.rows.length === 0 ? (
        <EmptyState title="No matching rows">The query ran successfully but returned no records.</EmptyState>
      ) : view === "chart" && result.chart ? (
        <Chart kind={result.chart.type} columns={result.columns} rows={result.rows} x={result.chart.x} y={result.chart.y} height={300} />
      ) : (
        <DataTable columns={result.columns} rows={result.rows} />
      ))}
    </Card>
  );
}

export default function QueryStudio() {
  useDocumentTitle("Query Studio");
  const { can } = useAuth();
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

  async function run(q: string, clarified = false) {
    const text = q.trim();
    if (text.length < 3) return setError("Type a question of at least 3 characters.");
    setBusy(true);
    setError(null);
    setVoiceNote(null);
    try {
      setResult(await api.post<QueryResult>("/api/query/ask", { question: text, clarified }));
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
      <PageHeader icon={Sparkles} title="Query Studio"
        description="Ask a question about the hospital data in plain English. Every query is converted to read-only SQL, validated against your role's permissions and shown for review." />
      <div className="grid gap-6 xl:grid-cols-[1fr_18rem]">
        <div className="min-w-0 space-y-6">
          <Card>
            <label htmlFor="question" className="label">Your question</label>
            <div className="relative">
              <textarea ref={inputRef} id="question" value={question} rows={3} maxLength={500}
                onChange={(e) => setQuestion(e.target.value)} onKeyDown={onKey}
                placeholder="e.g. Average length of stay for emergency admissions by ward type"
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
            {speech.error && <Alert tone="warn" className="mt-3">{speech.error}</Alert>}
            {voiceNote && <Alert tone="info" className="mt-3">{voiceNote}</Alert>}
            {error && <Alert tone="bad" className="mt-3">{error}</Alert>}
          </Card>
          {busy && !result && <Card><p className="text-sm text-ink-muted">Interpreting your question and running a validated query… a local model can take several seconds.</p></Card>}
          {result ? (
            <div className={busy ? "opacity-60 transition-opacity" : ""}>
              <ResultView result={result} showSqlDefault={!!settings.data?.settings.show_sql_by_default}
                canEditSql={can("query.edit_sql")} onRunSql={runSql}
                onClarify={(q) => { setQuestion(q); run(q, true); }} />
            </div>
          ) : !busy && (
            <Card><EmptyState icon={ListTree} title="Ask a question to get started">Pick an example or type your own. Results come straight from the hospital database.</EmptyState></Card>
          )}
        </div>
        <aside className="space-y-6">
          <Card title="Try asking">
            <ul className="space-y-1.5">
              {(examples.data?.examples ?? []).map((q) => (
                <li key={q}>
                  <button className="w-full rounded-md px-2 py-1.5 text-left text-sm text-ink-soft hover:bg-raised hover:text-ink focus-ring"
                    onClick={() => { setQuestion(q); run(q); }}>{q}</button>
                </li>
              ))}
            </ul>
          </Card>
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
                  {!model.data.available && engineMode !== "rules" && `${model.data.detail} The rule engine is used instead.`}
                  {" "}Change this in Settings.
                </p>
              </div>
            ) : <p className="text-sm text-ink-muted">Status unavailable.</p>}
          </Card>
        </aside>
      </div>
    </>
  );
}
