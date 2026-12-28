import { ChevronLeft, ChevronRight, FileClock, RotateCw, Trash2 } from "lucide-react";
import { useState } from "react";
import { ApiError, api, qs } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { Alert, Badge, Button, Card, EmptyState, PageHeader, Select, Spinner, Tabs } from "../components/ui";
import { formatDateTime } from "../lib/format";
import { useApi, useDebounced, useDocumentTitle } from "../lib/hooks";
import { ResultView, SqlCode, StageStrip, type QueryResult, type Stage } from "./QueryStudio";

interface Item { id: number; user_id: number; user_email: string; question: string; normalized_question: string | null;
  interpretation: string | null; sql: string | null; status: string; error: string | null; duration_ms: number | null;
  row_count: number | null; origin: string; created_at: string; intent: string | null; semantic_status: string | null;
  mode: string | null; fallback_used: boolean; match_score?: number }
interface Detail extends Item { result_meta: { stages?: Stage[]; plan?: any; verification?: { status?: string; detail?: string };
  kpi?: { label: string; display: string } | null; answer?: string | null; warnings?: string[] }; result_available: boolean;
  result_note: string; can_delete: boolean; validation_status: string | null; execution_status: string | null; execution_ms: number | null }

const STATUS_TONE: Record<string, "good" | "warn" | "bad"> = { success: "good", cannot_answer: "warn", error: "bad" };
const STATUS_LABEL: Record<string, string> = { success: "Executed", cannot_answer: "Not answered", error: "Failed" };
const PAGE = 20;

function EntryDetail({ id, onDeleted }: { id: number; onDeleted: () => void }) {
  const { data, loading, error } = useApi<Detail>(`/api/history/${id}`);
  const [msg, setMsg] = useState<string | null>(null);
  if (loading) return <Spinner />;
  if (error || !data) return <Alert tone="bad">{error?.message ?? "Could not load this entry."}</Alert>;
  const meta = data.result_meta ?? {};
  return (
    <div className="mt-3 space-y-3 text-xs">
      {data.normalized_question && data.normalized_question !== data.question && <p className="text-ink-soft">Read as: “{data.normalized_question}”</p>}
      {meta.stages && meta.stages.length > 0 && <StageStrip stages={meta.stages} />}
      <dl className="grid gap-2 sm:grid-cols-4">
        <div><dt className="text-ink-muted">Intent</dt><dd className="text-ink">{data.intent ?? "—"}</dd></div>
        <div><dt className="text-ink-muted">Engine</dt><dd className="text-ink">{data.mode === "llm" ? "AI model" : data.mode === "rules" ? "Rule engine" : data.mode === "user_sql" ? "Your SQL" : "—"}{data.fallback_used ? " (fallback)" : ""}</dd></div>
        <div><dt className="text-ink-muted">Verification</dt><dd className="text-ink">{meta.verification?.status ?? data.semantic_status ?? "—"}</dd></div>
        <div><dt className="text-ink-muted">Database time</dt><dd className="text-ink">{data.execution_ms != null ? `${data.execution_ms} ms` : "—"}</dd></div>
      </dl>
      {data.interpretation && <p className="text-ink-soft">{data.interpretation}</p>}
      {data.error && <Alert tone={data.status === "error" ? "bad" : "warn"}>{data.error}</Alert>}
      {data.sql && <div className="rounded-lg border border-line bg-raised/60"><SqlCode sql={data.sql} /></div>}
      {meta.kpi && <p className="text-ink"><span className="text-ink-muted">{meta.kpi.label}:</span> <span className="font-semibold">{meta.kpi.display}</span></p>}
      <p className="text-ink-muted">{data.result_note}</p>
      {data.can_delete && (
        <Button variant="ghost" size="sm" icon={Trash2} onClick={async () => {
          try { await api.del(`/api/history/${id}`); onDeleted(); } catch (e) { setMsg(e instanceof ApiError ? e.message : "Delete failed."); }
        }}>Remove from my history</Button>
      )}
      {msg && <p className="text-bad">{msg}</p>}
    </div>
  );
}

export default function History() {
  useDocumentTitle("History");
  const { can } = useAuth();
  const [scope, setScope] = useState<"mine" | "all">("mine");
  const [status, setStatus] = useState("");
  const [search, setSearch] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState<number | null>(null);
  const [rerun, setRerun] = useState<QueryResult | null>(null);
  const [rerunErr, setRerunErr] = useState<string | null>(null);
  const [busy, setBusy] = useState<number | null>(null);
  const [version, setVersion] = useState(0);
  const q = useDebounced(search);
  const { data, loading, error } = useApi<{ total: number; items: Item[]; stats: any; search?: string }>(
    `/api/history${qs({ scope, status, search: q, date_from: from, date_to: to, limit: PAGE, offset, v: version })}`);

  async function doRerun(id: number) {
    setBusy(id); setRerunErr(null);
    try { setRerun(await api.post<QueryResult>(`/api/history/${id}/rerun`)); setVersion((v) => v + 1); }
    catch (e) { setRerunErr(e instanceof ApiError ? e.message : "Rerun failed."); }
    finally { setBusy(null); }
  }

  return (
    <>
      <PageHeader icon={FileClock} title="Query history"
        description="Every question you asked, how it was understood, and the SQL it ran. Result rows are not stored: a rerun executes the query again against current data, under your current permissions." />
      {data?.stats && (
        <div className="mb-5 grid gap-4 sm:grid-cols-4">
          {[["Total", Object.values(data.stats.by_status as Record<string, number>).reduce((a, b) => a + b, 0)],
            ["Executed", data.stats.by_status.success ?? 0], ["Not answered / failed", (data.stats.by_status.cannot_answer ?? 0) + (data.stats.by_status.error ?? 0)],
            ["Avg duration", data.stats.avg_duration_ms != null ? `${Math.round(data.stats.avg_duration_ms).toLocaleString()} ms` : "—"]].map(([k, v]) => (
            <div key={k as string} className="card p-4"><p className="text-xs uppercase tracking-wide text-ink-muted">{k}</p><p className="mt-1 text-xl font-semibold tabular-nums">{typeof v === "number" ? v.toLocaleString() : v}</p></div>
          ))}
        </div>
      )}
      <Card>
        <div className="mb-4 flex flex-wrap items-end gap-3">
          {can("history.view_all") && (
            <Tabs label="Scope" value={scope} onChange={(v) => { setScope(v); setOffset(0); }} options={[{ value: "mine", label: "My queries" }, { value: "all", label: "All users" }]} />
          )}
          <div className="min-w-[12rem] flex-1">
            <label htmlFor="h-search" className="label">Search questions</label>
            <input id="h-search" className="input" value={search} placeholder="Typos are fine, e.g. “pateints by citi”" onChange={(e) => { setSearch(e.target.value); setOffset(0); }} />
          </div>
          <div><label htmlFor="h-from" className="label">From</label><input id="h-from" type="date" className="input" value={from} onChange={(e) => { setFrom(e.target.value); setOffset(0); }} /></div>
          <div><label htmlFor="h-to" className="label">To</label><input id="h-to" type="date" className="input" value={to} onChange={(e) => { setTo(e.target.value); setOffset(0); }} /></div>
          <Select label="Status" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }} className="w-44">
            <option value="">All</option><option value="success">Executed</option><option value="error">Failed</option><option value="cannot_answer">Not answered</option>
          </Select>
        </div>
        {error && <Alert tone="bad">{error.message}</Alert>}
        {loading && !data ? <Spinner /> : data && data.items.length === 0 ? (
          <EmptyState icon={FileClock} title="No queries found">{q ? "No question matches that search, even allowing for spelling mistakes." : "Questions you ask in Query Studio appear here."}</EmptyState>
        ) : (
          <ul className="divide-y divide-line">
            {data?.items.map((i) => (
              <li key={i.id} className="py-3">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <button className="min-w-0 flex-1 rounded text-left focus-ring" onClick={() => setOpen(open === i.id ? null : i.id)} aria-expanded={open === i.id}>
                    <p className="font-medium text-ink">{i.question}</p>
                    <p className="mt-0.5 text-xs text-ink-muted">
                      {formatDateTime(i.created_at)}{scope === "all" && ` · ${i.user_email}`}
                      {i.intent && ` · ${i.intent}`}{i.duration_ms != null && ` · ${i.duration_ms} ms`}{i.row_count != null && i.status === "success" && ` · ${i.row_count} rows`}
                      {i.origin !== "query_studio" && ` · ${i.origin.replace("_", " ")}`}
                    </p>
                  </button>
                  <div className="flex items-center gap-2">
                    <Badge tone={STATUS_TONE[i.status] ?? "warn"}>{STATUS_LABEL[i.status] ?? i.status.replace("_", " ")}</Badge>
                    {i.status === "success" && i.semantic_status && <Badge tone={i.semantic_status === "verified" || i.semantic_status === "checks_passed" ? "good" : "warn"}>{i.semantic_status.replace("_", " ")}</Badge>}
                    <Button variant="secondary" size="sm" icon={RotateCw} loading={busy === i.id} onClick={() => doRerun(i.id)}>Rerun</Button>
                  </div>
                </div>
                {open === i.id && <EntryDetail id={i.id} onDeleted={() => { setOpen(null); setVersion((v) => v + 1); }} />}
              </li>
            ))}
          </ul>
        )}
        {data && data.total > PAGE && (
          <div className="mt-3 flex items-center justify-end gap-2 text-sm">
            <Button variant="secondary" size="sm" icon={ChevronLeft} disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Prev</Button>
            <span className="tabular-nums text-ink-soft">{offset + 1}–{Math.min(offset + PAGE, data.total)} of {data.total}</span>
            <Button variant="secondary" size="sm" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>Next<ChevronRight className="h-4 w-4" /></Button>
          </div>
        )}
      </Card>
      {rerunErr && <Alert tone="bad" className="mt-4">{rerunErr}</Alert>}
      {rerun && <div className="mt-6"><ResultView result={rerun} canEditSql={false} onRunSql={() => undefined} onClarify={() => undefined} /></div>}
    </>
  );
}
