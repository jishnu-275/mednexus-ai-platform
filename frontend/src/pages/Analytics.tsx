import { BarChart3, Download, Hammer, Lock, Play } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { ApiError, api, download } from "../api/client";
import { Chart, ChartCard, type AnalysisResult } from "../components/charts";
import { Alert, Button, Card, PageHeader, Select, Tabs } from "../components/ui";
import { useApi, useDocumentTitle } from "../lib/hooks";

interface CatalogItem { id: string; title: string; category: string; description: string; available: boolean }
interface Catalog { analyses: CatalogItem[]; can_build: boolean; can_export: boolean; data_period: { from: string; to: string } | null }

function AnalysisCard({ item, canExport }: { item: CatalogItem; canExport: boolean }) {
  const { data, loading, error } = useApi<AnalysisResult>(`/api/analytics/${item.id}`);
  const [msg, setMsg] = useState<string | null>(null);
  if (error) return <Card title={item.title}><Alert tone="bad">{error.message}</Alert></Card>;
  return (
    <div>
      <ChartCard result={data} loading={loading} actions={canExport && data?.status === "ok" ? (
        <Button variant="ghost" size="sm" icon={Download} aria-label={`Export ${item.title} as CSV`} onClick={async () => {
          try { const r = await download(`/api/analytics/${item.id}/export`, {}); setMsg(`Saved ${r.name}`); }
          catch (e) { setMsg(e instanceof ApiError ? e.message : "Export failed."); }
        }}>CSV</Button>
      ) : undefined} />
      {msg && <p className="mt-1 text-xs text-ink-muted" role="status">{msg}</p>}
    </div>
  );
}

interface Col { name: string; type: string; restricted: boolean; is_date: boolean; references: unknown; values: string[] | null }

function Builder({ canExport }: { canExport: boolean }) {
  const tables = useApi<{ tables: { name: string; group: string }[] }>("/api/explorer/tables");
  const [form, setForm] = useState({ table: "encounters", metric: "count", measure: "", group_by: "", time_bucket: "none",
    date_column: "", filter_column: "", filter_value: "", limit: 25 });
  const detail = useApi<{ columns: Col[] }>(form.table ? `/api/explorer/tables/${form.table}` : null);
  const [result, setResult] = useState<any>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const cols = useMemo(() => (detail.data?.columns ?? []).filter((c) => !c.restricted), [detail.data]);
  const numeric = cols.filter((c) => ["INTEGER", "REAL"].includes(c.type) && !c.name.endsWith("_id"));
  const groupable = cols.filter((c) => c.type === "TEXT" && !c.is_date && (c.values || c.references));
  const dates = cols.filter((c) => c.is_date);
  const filterCol = cols.find((c) => c.name === form.filter_column);
  useEffect(() => { setResult(null); setError(null); }, [form.table]);
  const set = (k: string, v: string | number) => setForm((f) => ({ ...f, [k]: v }));
  const body = {
    ...form, measure: form.measure || null, group_by: form.time_bucket === "none" ? form.group_by || null : null,
    date_column: form.date_column || null, filter_column: form.filter_column || null, filter_value: form.filter_value || null,
  };

  async function run() {
    setBusy(true); setError(null);
    try { setResult(await api.post("/api/analytics/custom/run", body)); }
    catch (e) { setError(e instanceof ApiError ? e.message : "Failed."); setResult(null); }
    finally { setBusy(false); }
  }

  return (
    <Card title="Custom chart builder" subtitle="Build an aggregate from any table you can access. SQL is generated from validated column names only.">
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Select label="Table" value={form.table} onChange={(e) => setForm({ ...form, table: e.target.value, measure: "", group_by: "", date_column: "", filter_column: "", filter_value: "" })}>
          {(tables.data?.tables ?? []).map((t) => <option key={t.name} value={t.name}>{t.name}</option>)}
        </Select>
        <Select label="Metric" value={form.metric} onChange={(e) => set("metric", e.target.value)}>
          <option value="count">Count of rows</option><option value="count_distinct">Count distinct</option>
          <option value="avg">Average</option><option value="sum">Sum</option><option value="min">Minimum</option><option value="max">Maximum</option>
        </Select>
        {form.metric !== "count" && (
          <Select label="Measure" value={form.measure} onChange={(e) => set("measure", e.target.value)}>
            <option value="">Choose a column…</option>
            {(form.metric === "count_distinct" ? cols : numeric).map((c) => <option key={c.name} value={c.name}>{c.name}</option>)}
          </Select>
        )}
        <Select label="Break down by" value={form.time_bucket === "none" ? `col:${form.group_by}` : `time:${form.time_bucket}`}
          onChange={(e) => {
            const [kind, v] = e.target.value.split(":");
            setForm((f) => ({ ...f, time_bucket: kind === "time" ? v : "none", group_by: kind === "col" ? v : "", date_column: kind === "time" ? (f.date_column || dates[0]?.name || "") : f.date_column }));
          }}>
          <option value="col:">Nothing (single value)</option>
          {groupable.map((c) => <option key={c.name} value={`col:${c.name}`}>{c.name}</option>)}
          {dates.length > 0 && <><option value="time:month">Month</option><option value="time:year">Year</option></>}
        </Select>
        {form.time_bucket !== "none" && dates.length > 1 && (
          <Select label="Date column" value={form.date_column} onChange={(e) => set("date_column", e.target.value)}>
            {dates.map((c) => <option key={c.name} value={c.name}>{c.name}</option>)}
          </Select>
        )}
        <Select label="Filter (optional)" value={form.filter_column} onChange={(e) => setForm({ ...form, filter_column: e.target.value, filter_value: "" })}>
          <option value="">No filter</option>
          {cols.filter((c) => c.values).map((c) => <option key={c.name} value={c.name}>{c.name}</option>)}
        </Select>
        {filterCol?.values && (
          <Select label="Equals" value={form.filter_value} onChange={(e) => set("filter_value", e.target.value)}>
            <option value="">Choose…</option>
            {filterCol.values.map((v) => <option key={v} value={v}>{v}</option>)}
          </Select>
        )}
        <Select label="Max groups" value={String(form.limit)} onChange={(e) => set("limit", Number(e.target.value))}>
          {[10, 25, 50, 100, 200].map((n) => <option key={n} value={n}>{n}</option>)}
        </Select>
      </div>
      <div className="mt-4 flex flex-wrap gap-2">
        <Button icon={Play} loading={busy} onClick={run}>Run</Button>
        {canExport && result?.status === "ok" && (
          <Button variant="secondary" icon={Download} onClick={() => download("/api/analytics/custom/export", body).catch((e) => setError(e.message))}>Export CSV</Button>
        )}
      </div>
      {error && <Alert tone="bad" className="mt-4">{error}</Alert>}
      {result && (
        <div className="mt-5 space-y-3">
          {result.status === "empty" ? <p className="text-sm text-ink-muted">No rows match.</p> : (
            <Chart kind={result.chart} columns={result.columns} rows={result.rows} x={result.x} y={result.y} height={300} />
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

export default function Analytics() {
  useDocumentTitle("Analytics");
  const { data, error } = useApi<Catalog>("/api/analytics");
  const categories = useMemo(() => [...new Set((data?.analyses ?? []).map((a) => a.category))], [data]);
  const [cat, setCat] = useState<string>("");
  const active = cat || categories.find((c) => data?.analyses.some((a) => a.category === c && a.available)) || categories[0];
  const items = (data?.analyses ?? []).filter((a) => a.category === active);
  const available = items.filter((a) => a.available);
  const restricted = items.filter((a) => !a.available);

  return (
    <>
      <PageHeader icon={BarChart3} title="Analytics"
        description={<>Charts computed live from the hospital database under your role's permissions.
          {data?.data_period && <> Records span {data.data_period.from} – {data.data_period.to}.</>}</>} />
      {error && <Alert tone="bad">{error.message}</Alert>}
      {data && (
        <div className="space-y-6">
          <Tabs label="Analysis category" value={active} onChange={setCat} options={categories.map((c) => ({ value: c, label: c }))} />
          {available.length > 0 ? (
            <div className="grid gap-6 lg:grid-cols-2">
              {available.map((a) => <AnalysisCard key={a.id} item={a} canExport={data.can_export} />)}
            </div>
          ) : (
            <Alert tone="warn" title="Not available for your role">The analyses in this category use data your role cannot access.</Alert>
          )}
          {restricted.length > 0 && (
            <p className="flex flex-wrap items-center gap-1.5 text-xs text-ink-muted">
              <Lock className="h-3.5 w-3.5" />Restricted for your role: {restricted.map((r) => r.title).join(" · ")}
            </p>
          )}
          {data.can_build ? <Builder canExport={data.can_export} /> : (
            <p className="flex items-center gap-1.5 text-xs text-ink-muted"><Hammer className="h-3.5 w-3.5" />The custom chart builder is available to analyst, doctor and administrator roles.</p>
          )}
        </div>
      )}
    </>
  );
}
