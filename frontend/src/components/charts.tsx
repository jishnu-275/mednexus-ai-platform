// Chart cards for analyses and dashboards. Rendering lives in viz.tsx; this file adds the card
// chrome: Auto/manual chart-type picker (compatible types only), Chart/Table toggle (table view
// is always available), restricted/empty/unavailable states.
import { BarChart3, Table2 } from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";
import { analyze, type ChartType } from "../lib/viz";
import { Card, DataTable, EmptyState, Restricted, Spinner, Tabs } from "./ui";
import { ChartPicker, VizChart } from "./viz";

export type ChartKind = "bar" | "hbar" | "line" | "table" | "pie";

/** Backwards-compatible wrapper: render a given kind (falls back to the table). */
export function Chart({ kind, columns, rows, height = 260 }: {
  kind: ChartKind | ChartType; columns: string[]; rows: unknown[][]; x?: string; y?: string[]; yLabel?: string; height?: number;
}) {
  const a = useMemo(() => analyze(columns, rows), [columns, rows]);
  if (!rows.length) return <EmptyState title="No data">The query returned no rows for this chart.</EmptyState>;
  if (kind === "table" || !a.compatible.includes(kind as ChartType)) {
    if (kind !== "table" && a.auto && a.auto !== "kpi") return <VizChart columns={columns} rows={rows} type={a.auto} analysis={a} height={height} />;
    return <DataTable columns={columns} rows={rows} maxHeight={`${height + 40}px`} />;
  }
  return <VizChart columns={columns} rows={rows} type={kind as ChartType} analysis={a} height={height} />;
}

export interface AnalysisResult {
  id: string;
  title: string;
  category?: string;
  chart: ChartKind;
  x: string;
  y: string[];
  y_label?: string;
  description?: string;
  status: "ok" | "empty" | "restricted" | "unavailable";
  message?: string;
  columns: string[];
  rows: unknown[][];
  sql?: string;
}

/** Visualisation of one result set with Auto/manual chart choice and a table view. */
export function ResultViz({ columns, rows, preferred, height = 280, label }: {
  columns: string[]; rows: unknown[][]; preferred?: ChartType | null; height?: number; label: string;
}) {
  const a = useMemo(() => analyze(columns, rows), [columns, rows]);
  const initial = preferred && a.compatible.includes(preferred) ? preferred : a.auto;
  const [auto, setAuto] = useState(!(preferred && a.compatible.includes(preferred) && preferred !== a.auto));
  const [type, setType] = useState<ChartType | null>(initial);
  const [view, setView] = useState<"chart" | "table">(initial && initial !== "kpi" ? "chart" : "table");
  const effective = auto ? a.auto : type;
  const chartable = a.compatible.some((t) => t !== "kpi");
  return (
    <div className="min-w-0 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        {chartable && view === "chart" ? (
          <ChartPicker analysis={a} value={type} auto={auto} onChange={(au, t) => { setAuto(au); setType(t); }} />
        ) : <span />}
        {chartable && (
          <Tabs label={`${label} view`} value={view} onChange={setView}
            options={[{ value: "chart", label: "Chart" }, { value: "table", label: "Table" }]} />
        )}
      </div>
      {view === "chart" && effective && effective !== "kpi" ? (
        <>
          <VizChart columns={columns} rows={rows} type={effective} analysis={a} height={height} />
          {auto && <p className="text-xs text-ink-muted">Auto: {a.reason}</p>}
        </>
      ) : (
        <DataTable columns={columns} rows={rows} maxHeight={`${height + 60}px`} />
      )}
    </div>
  );
}

const SERVER_HINT: Record<string, ChartType | null> = { bar: "bar", hbar: "hbar", line: "line", pie: "pie", table: null };

export function ChartCard({ result, loading, actions, height }: {
  result: AnalysisResult | null; loading?: boolean; actions?: ReactNode; height?: number;
}) {
  if (loading || !result) {
    return <Card title="Loading…"><Spinner label="Running query…" /></Card>;
  }
  return (
    <Card title={result.title} subtitle={result.description} actions={actions}>
      {result.status === "restricted" ? (
        <Restricted message={result.message} />
      ) : result.status === "unavailable" ? (
        <EmptyState icon={BarChart3} title="Unavailable">{result.message ?? "This analysis could not be computed."}</EmptyState>
      ) : result.status === "empty" ? (
        <EmptyState icon={Table2} title="No data">No matching records in the database.</EmptyState>
      ) : result.chart === "table" ? (
        <DataTable columns={result.columns} rows={result.rows} maxHeight={`${(height ?? 260) + 40}px`} />
      ) : (
        <ResultViz columns={result.columns} rows={result.rows} preferred={SERVER_HINT[result.chart] ?? null}
          height={height} label={result.title} />
      )}
    </Card>
  );
}
