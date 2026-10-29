import { ChevronLeft, ChevronRight, FileClock, RotateCw } from "lucide-react";
import { useState } from "react";
import { ApiError, api, qs } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { Alert, Badge, Button, Card, EmptyState, PageHeader, Select, Spinner, Tabs } from "../components/ui";
import { formatDateTime } from "../lib/format";
import { useApi, useDebounced, useDocumentTitle } from "../lib/hooks";
import { ResultView, type QueryResult } from "./QueryStudio";

interface Item { id: number; user_id: number; user_email: string; question: string; interpretation: string | null; sql: string | null;
  engine: string | null; status: string; error: string | null; duration_ms: number | null; row_count: number | null; origin: string; created_at: string }

const STATUS_TONE: Record<string, "good" | "warn" | "bad"> = { success: "good", cannot_answer: "warn", error: "bad" };
const PAGE = 20;

export default function History() {
  useDocumentTitle("History");
  const { can } = useAuth();
  const [scope, setScope] = useState<"mine" | "all">("mine");
  const [status, setStatus] = useState("");
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState<number | null>(null);
  const [rerun, setRerun] = useState<QueryResult | null>(null);
  const [rerunErr, setRerunErr] = useState<string | null>(null);
  const [busy, setBusy] = useState<number | null>(null);
  const q = useDebounced(search);
  const { data, loading, error } = useApi<{ total: number; items: Item[]; stats: any }>(
    `/api/history${qs({ scope, status, search: q, limit: PAGE, offset })}`);

  async function doRerun(id: number) {
    setBusy(id); setRerunErr(null);
    try { setRerun(await api.post<QueryResult>(`/api/history/${id}/rerun`)); }
    catch (e) { setRerunErr(e instanceof ApiError ? e.message : "Rerun failed."); }
    finally { setBusy(null); }
  }

  return (
    <>
      <PageHeader icon={FileClock} title="Query history"
        description="Previous questions and the SQL they produced. Reruns are re-validated against your current permissions." />
      {data?.stats && (
        <div className="mb-5 grid gap-4 sm:grid-cols-4">
          {[["Total", Object.values(data.stats.by_status as Record<string, number>).reduce((a, b) => a + b, 0)],
            ["Successful", data.stats.by_status.success ?? 0], ["Not answered", (data.stats.by_status.cannot_answer ?? 0) + (data.stats.by_status.error ?? 0)],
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
            <input id="h-search" className="input" value={search} onChange={(e) => { setSearch(e.target.value); setOffset(0); }} />
          </div>
          <Select label="Status" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }} className="w-44">
            <option value="">All</option><option value="success">Success</option><option value="cannot_answer">Not answered</option><option value="error">Error</option>
          </Select>
        </div>
        {error && <Alert tone="bad">{error.message}</Alert>}
        {loading && !data ? <Spinner /> : data && data.items.length === 0 ? (
          <EmptyState icon={FileClock} title="No queries found">Questions you ask in Query Studio appear here.</EmptyState>
        ) : (
          <ul className="divide-y divide-line">
            {data?.items.map((i) => (
              <li key={i.id} className="py-3">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <button className="min-w-0 flex-1 text-left focus-ring rounded" onClick={() => setOpen(open === i.id ? null : i.id)} aria-expanded={open === i.id}>
                    <p className="font-medium text-ink">{i.question}</p>
                    <p className="mt-0.5 text-xs text-ink-muted">
                      {formatDateTime(i.created_at)}{scope === "all" && ` · ${i.user_email}`} · {i.engine ?? "no engine"}
                      {i.duration_ms != null && ` · ${i.duration_ms} ms`}{i.row_count != null && ` · ${i.row_count} rows`}{i.origin !== "query_studio" && ` · ${i.origin.replace("_", " ")}`}
                    </p>
                  </button>
                  <div className="flex items-center gap-2">
                    <Badge tone={STATUS_TONE[i.status] ?? "warn"}>{i.status.replace("_", " ")}</Badge>
                    <Button variant="secondary" size="sm" icon={RotateCw} loading={busy === i.id} onClick={() => doRerun(i.id)}>Rerun</Button>
                  </div>
                </div>
                {open === i.id && (
                  <div className="mt-2 space-y-2 text-xs">
                    {i.interpretation && <p className="text-ink-soft">{i.interpretation}</p>}
                    {i.error && <p className="text-bad">{i.error}</p>}
                    {i.sql && <pre className="overflow-x-auto whitespace-pre-wrap rounded-lg bg-raised p-3 font-mono text-ink">{i.sql}</pre>}
                  </div>
                )}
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
      {rerun && <div className="mt-6"><ResultView result={rerun} showSqlDefault canEditSql={false} onRunSql={() => undefined} onClarify={() => undefined} /></div>}
    </>
  );
}
