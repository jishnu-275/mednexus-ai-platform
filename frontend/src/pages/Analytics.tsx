import { Download, Hammer, Lock, Play } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { ApiError, api, download } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { ChartCard, ResultViz, type AnalysisResult } from "../components/charts";
import { LabResultsPanel } from "../components/LabResults";
import { Alert, Button, Card, PageHeader, Select, Spinner, Tabs } from "../components/ui";
import { useApi, useDocumentTitle } from "../lib/hooks";
import { sortOptions } from "../lib/options";
import { PAGE_DEFS, pageLabel } from "../lib/pages";

interface CatalogItem { id: string; title: string; category: string; description: string; available: boolean }
interface Catalog { title: string; description: string; analyses: CatalogItem[]; can_build: boolean; can_export: boolean; data_period: { from: string; to: string } | null }

export function AnalysisCard({ id, canExport }: { id: string; canExport: boolean }) {
  const { data, loading, error } = useApi<AnalysisResult>(`/api/analytics/${id}`);
  const [msg, setMsg] = useState<string | null>(null);
  if (error) return <Card title={id}><Alert tone={error.status === 403 ? "warn" : "bad"}>{error.message}</Alert></Card>;
  return (
    <div className="min-w-0">
      <ChartCard result={data} loading={loading} actions={canExport && data?.status === "ok" ? (
        <Button variant="ghost" size="sm" icon={Download} aria-label={`Export ${data.title} as CSV`} onClick={async () => {
          try { const r = await download(`/api/analytics/${id}/export`, {}); setMsg(`Saved ${r.name}`); }
          catch (e) { setMsg(e instanceof ApiError ? e.message : "Export failed."); }
        }}>CSV</Button>
      ) : undefined} />
      {msg && <p className="mt-1 text-xs text-ink-muted" role="status">{msg}</p>}
    </div>
  );
}

interface BCol { name: string; type: string; is_date: boolean; is_measure?: boolean; references: string | null; values: string[] | null }
interface BTable { name: string; columns: BCol[]; metrics?: string[] }

export const METRICS = [
  { value: "count", label: "Count of rows" }, { value: "count_distinct", label: "Count distinct" },
  { value: "avg", label: "Average" }, { value: "sum", label: "Sum" },
  { value: "min", label: "Minimum / earliest" }, { value: "max", label: "Maximum / latest" },
];

const isMeasure = (c: BCol) => c.is_measure ?? (["INTEGER", "REAL", "NUMERIC", "FLOAT", "DOUBLE"].includes(c.type) && !c.name.endsWith("_id"));

/** Measure columns valid for a metric: numbers for average/sum, numbers or dates for min/max, any column for distinct. */
export function measureColumns(metric: string, cols: BCol[]): BCol[] {
  if (metric === "count") return [];
  if (metric === "count_distinct") return cols;
  if (metric === "min" || metric === "max") return cols.filter((c) => isMeasure(c) || c.is_date);
  return cols.filter(isMeasure);
}

/** Metrics this table can actually compute (a metric with no valid measure column is not offered). */
export function availableMetrics(table: BTable | undefined) {
  if (!table) return METRICS.filter((m) => m.value === "count");
  const allowed = table.metrics ?? METRICS.map((m) => m.value).filter((m) => m === "count" || measureColumns(m, table.columns).length);
  return METRICS.filter((m) => allowed.includes(m.value));
}

export function Builder({ canExport }: { canExport: boolean }) {
  const tables = useApi<{ tables: BTable[] }>("/api/analytics/builder/tables");
  const [form, setForm] = useState({ table: "", metric: "count", measure: "", group_by: "", split_by: "", time_bucket: "none",
    date_column: "", filter_column: "", filter_value: "", limit: 25 });
  const [result, setResult] = useState<any>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!form.table && tables.data?.tables.length) setForm((f) => ({ ...f, table: tables.data!.tables[0].name }));
  }, [tables.data, form.table]);
  const table = tables.data?.tables.find((t) => t.name === form.table);
  const cols = useMemo(() => table?.columns ?? [], [table]);
  const groupable = cols.filter((c) => c.type === "TEXT" && !c.is_date && (c.values || c.references));
  const dates = cols.filter((c) => c.is_date);
  const filterCol = cols.find((c) => c.name === form.filter_column);
  const metrics = availableMetrics(table);
  const needsMeasure = form.metric !== "count";
  const measureChoices = measureColumns(form.metric, cols);
  const hiddenMetrics = METRICS.length - metrics.length;
  useEffect(() => { setResult(null); setError(null); }, [form.table]);
  useEffect(() => {  // a metric this table cannot compute falls back to a count
    if (table && !metrics.some((m) => m.value === form.metric)) setForm((f) => ({ ...f, metric: "count", measure: "" }));
  }, [table, metrics, form.metric]);
  const set = (patch: Partial<typeof form>) => setForm((f) => ({ ...f, ...patch }));
  const body = {
    ...form, measure: needsMeasure ? form.measure || null : null,
    group_by: form.time_bucket === "none" ? form.group_by || null : null, split_by: form.split_by || null,
    date_column: form.date_column || null, filter_column: form.filter_column || null, filter_value: form.filter_value || null,
  };
  const opts = (list: BCol[]) => sortOptions(list.map((c) => ({ value: c.name, label: c.name })));

  async function run() {
    if (needsMeasure && !form.measure) return setError("Choose a measure column for this metric.");
    setBusy(true); setError(null);
    try { setResult(await api.post("/api/analytics/custom/run", body)); }
    catch (e) { setError(e instanceof ApiError ? e.message : "Failed."); setResult(null); }
    finally { setBusy(false); }
  }

  if (tables.loading) return <Card title="Custom chart builder"><Spinner /></Card>;
  return (
    <Card title="Custom chart builder" subtitle="Aggregate any table in your role's analytics scope. SQL is generated from validated column names only.">
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Select label="Table" value={form.table}
          onChange={(e) => set({ table: e.target.value, measure: "", group_by: "", split_by: "", date_column: "", filter_column: "", filter_value: "", time_bucket: "none" })}>
          {(tables.data?.tables ?? []).map((t) => <option key={t.name} value={t.name}>{t.name}</option>)}
        </Select>
        <Select label="Metric" value={form.metric} onChange={(e) => set({ metric: e.target.value, measure: "" })}>
          {metrics.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
        </Select>
        {needsMeasure && (
          <Select label="Measure" value={form.measure} onChange={(e) => set({ measure: e.target.value })}>
            <option value="">Choose a column…</option>
            {opts(measureChoices).map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
          </Select>
        )}
        <Select label="Break down by" value={form.time_bucket === "none" ? `col:${form.group_by}` : `time:${form.time_bucket}`}
          onChange={(e) => {
            const [kind, v] = e.target.value.split(":");
            set({ time_bucket: kind === "time" ? v : "none", group_by: kind === "col" ? v : "", split_by: "",
              date_column: kind === "time" ? (form.date_column || dates[0]?.name || "") : form.date_column });
          }}>
          <option value="col:">Nothing (single value)</option>
          {opts(groupable).map((c) => <option key={c.value} value={`col:${c.value}`}>{c.label}</option>)}
          {dates.length > 0 && <><option value="time:month">Month</option><option value="time:year">Year</option></>}
        </Select>
        {(form.group_by || form.time_bucket !== "none") && (
          <Select label="Split by (optional)" value={form.split_by} onChange={(e) => set({ split_by: e.target.value })}>
            <option value="">No split</option>
            {opts(groupable.filter((c) => c.name !== form.group_by && !c.references)).map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
          </Select>
        )}
        {form.time_bucket !== "none" && dates.length > 1 && (
          <Select label="Date column" value={form.date_column} onChange={(e) => set({ date_column: e.target.value })}>
            {opts(dates).map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
          </Select>
        )}
        <Select label="Filter (optional)" value={form.filter_column} onChange={(e) => set({ filter_column: e.target.value, filter_value: "" })}>
          <option value="">No filter</option>
          {opts(cols.filter((c) => c.values)).map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
        </Select>
        {filterCol?.values && (
          <Select label="Equals" value={form.filter_value} onChange={(e) => set({ filter_value: e.target.value })}>
            <option value="">Choose…</option>
            {filterCol.values.map((v) => <option key={v} value={v}>{v}</option>)}
          </Select>
        )}
        <Select label="Max groups" value={String(form.limit)} onChange={(e) => set({ limit: Number(e.target.value) })}>
          {[10, 25, 50, 100, 200].map((n) => <option key={n} value={n}>{n}</option>)}
        </Select>
      </div>
      {hiddenMetrics > 0 && table && (
        <p className="mt-2 text-xs text-ink-muted" data-testid="metric-note">
          {table.name} has no numeric{metrics.some((m) => m.value === "min") ? "" : " or date"} column, so
          {metrics.some((m) => m.value === "min") ? " average and sum are" : " average, sum, minimum and maximum are"} not offered.
        </p>
      )}
      <div className="mt-4 flex flex-wrap gap-2">
        <Button icon={Play} loading={busy} onClick={run} disabled={!form.table}>Run</Button>
        {canExport && result?.status === "ok" && (
          <Button variant="secondary" icon={Download} onClick={() => download("/api/analytics/custom/export", body).catch((e) => setError(e.message))}>Export CSV</Button>
        )}
      </div>
      {error && <Alert tone="bad" className="mt-4">{error}</Alert>}
      {result && (
        <div className="mt-5 space-y-3">
          {result.status === "empty" ? <p className="text-sm text-ink-muted">No rows match.</p> : (
            <ResultViz key={result.sql} columns={result.columns} rows={result.rows} label="Custom chart" height={300} />
          )}
          <details className="rounded-lg border border-line bg-raised">
            <summary className="cursor-pointer px-3 py-2 text-xs font-medium text-ink-muted">Generated SQL</summary>
            <pre className="overflow-x-auto whitespace-pre-wrap px-3 pb-3 font-mono text-xs text-ink">{result.sql}{result.params.length ? `\n-- parameters: ${JSON.stringify(result.params)}` : ""}</pre>
          </details>
        </div>
      )}
    </Card>
  );
}

export default function AnalyticsPage({ page }: { page: string }) {
  const { user } = useAuth();
  const title = user ? pageLabel(user.role, page) : "Analytics";
  useDocumentTitle(title);
  const { data, error } = useApi<Catalog>(`/api/analytics?page=${page}`);
  const categories = useMemo(() => [...new Set((data?.analyses ?? []).map((a) => a.category))], [data]);
  const [cat, setCat] = useState("");
  const active = cat || categories[0];
  const items = (data?.analyses ?? []).filter((a) => categories.length <= 1 || a.category === active);
  const available = items.filter((a) => a.available && a.id !== "lab_flags");
  const showLabs = items.some((a) => a.id === "lab_flags" && a.available);
  const restricted = items.filter((a) => !a.available);
  const Icon = PAGE_DEFS[page]?.icon;

  return (
    <>
      <PageHeader icon={Icon} title={title}
        description={<>{data?.description} Charts are computed live under your role's permissions.
          {data?.data_period && <> Records span {data.data_period.from} – {data.data_period.to}.</>}</>} />
      {error && <Alert tone="bad">{error.message}</Alert>}
      {data && (
        <div className="space-y-6">
          {categories.length > 1 && (
            <div className="overflow-x-auto"><Tabs label="Analysis category" value={active} onChange={setCat} options={categories.map((c) => ({ value: c, label: c }))} /></div>
          )}
          {showLabs && <LabResultsPanel />}
          {available.length > 0 || showLabs ? (
            <div className="grid gap-6 lg:grid-cols-2">
              {available.map((a) => <AnalysisCard key={a.id} id={a.id} canExport={data.can_export} />)}
            </div>
          ) : (
            <Alert tone="warn" title="Not available for your role">These analyses use data your role cannot access.</Alert>
          )}
          {restricted.length > 0 && (
            <p className="flex flex-wrap items-center gap-1.5 text-xs text-ink-muted">
              <Lock className="h-3.5 w-3.5" />Restricted for your role: {restricted.map((r) => r.title).join(" · ")}
            </p>
          )}
          {data.can_build && page !== "analytics.builder" && <Builder canExport={data.can_export} />}
        </div>
      )}
    </>
  );
}

export function BuilderPage() {
  const { user, dataAccess } = useAuth();
  useDocumentTitle("Custom Chart Builder");
  return (
    <>
      <PageHeader icon={Hammer} title={user ? pageLabel(user.role, "analytics.builder") : "Custom Chart Builder"}
        description="Choose a table, metric and breakdown. The chart, table and SQL all come from the same query result." />
      <Builder canExport={!!dataAccess?.can_export} />
    </>
  );
}
