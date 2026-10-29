// Charts follow the validated categorical palette (CSS vars --series-1..3, stepped separately for
// dark mode), thin marks with 4px rounded data-ends anchored to the baseline, a recessive grid,
// a single y-axis, a hover tooltip on every chart, a legend only when there are 2+ series, and a
// table view on every chart card (relief for the light-mode aqua contrast warning).
import { BarChart3, Table2 } from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";
import {
  Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import { compact, humanize } from "../lib/format";
import { Card, DataTable, EmptyState, Restricted, Spinner, Tabs, formatCell } from "./ui";

const SERIES = ["var(--series-1)", "var(--series-2)", "var(--series-3)"];
const AXIS = { stroke: "var(--chart-axis)", fontSize: 11, tickLine: false, axisLine: false } as const;

export type ChartKind = "bar" | "hbar" | "line" | "table" | "pie";

interface ChartProps {
  kind: ChartKind;
  columns: string[];
  rows: unknown[][];
  x: string;
  y: string[];
  yLabel?: string;
  height?: number;
}

function ChartTooltip({ active, payload, label }: any) {
  if (!active || !payload?.length) return null;
  return (
    <div className="rounded-lg border border-line bg-surface px-3 py-2 text-xs shadow-lg">
      <p className="mb-1 font-semibold text-ink">{String(label)}</p>
      {payload.map((p: any) => (
        <p key={p.dataKey} className="flex items-center gap-2 text-ink-soft">
          <span className="inline-block h-2 w-2 rounded-sm" style={{ background: p.color }} aria-hidden />
          <span>{humanize(String(p.dataKey))}:</span>
          <span className="font-medium tabular-nums text-ink">{formatCell(p.value)}</span>
        </p>
      ))}
    </div>
  );
}

function truncate(s: unknown, n = 16) {
  const t = String(s ?? "—");
  return t.length > n ? `${t.slice(0, n - 1)}…` : t;
}

export function Chart({ kind, columns, rows, x, y, yLabel, height = 260 }: ChartProps) {
  const data = useMemo(
    () => rows.map((r) => Object.fromEntries(columns.map((c, i) => [c, r[i] ?? (c === x ? "(blank)" : null)]))),
    [rows, columns, x],
  );
  const series = y.filter((s) => columns.includes(s)).slice(0, 3);
  if (!rows.length) return <EmptyState title="No data">The query returned no rows for this chart.</EmptyState>;
  if (kind === "table" || !series.length) return <DataTable columns={columns} rows={rows} maxHeight={`${height + 40}px`} />;
  const legend = series.length > 1 ? (
    <Legend iconType="square" iconSize={8} wrapperStyle={{ fontSize: 12, color: "var(--chart-axis)" }}
      formatter={(v) => <span style={{ color: "rgb(var(--ink-soft))" }}>{humanize(String(v))}</span>} />
  ) : null;
  const yAxisLabel = yLabel ? { value: yLabel, angle: -90, position: "insideLeft", fill: "var(--chart-axis)", fontSize: 11, offset: 10 } : undefined;

  if (kind === "line") {
    return (
      <ResponsiveContainer width="100%" height={height}>
        <LineChart data={data} margin={{ top: 8, right: 12, bottom: 0, left: 4 }}>
          <CartesianGrid vertical={false} stroke="var(--chart-grid)" />
          <XAxis dataKey={x} {...AXIS} minTickGap={24} />
          <YAxis {...AXIS} tickFormatter={compact} width={56} label={yAxisLabel as any} />
          <Tooltip content={<ChartTooltip />} cursor={{ stroke: "var(--chart-axis)", strokeDasharray: "3 3" }} />
          {legend}
          {series.map((s, i) => (
            <Line key={s} type="monotone" dataKey={s} stroke={SERIES[i]} strokeWidth={2} dot={false}
              activeDot={{ r: 4, strokeWidth: 2, stroke: "var(--chart-surface)" }} isAnimationActive={false} />
          ))}
        </LineChart>
      </ResponsiveContainer>
    );
  }
  if (kind === "hbar") {
    const h = Math.max(height, data.length * 26 + 40);
    return (
      <ResponsiveContainer width="100%" height={h}>
        <BarChart data={data} layout="vertical" margin={{ top: 4, right: 16, bottom: 0, left: 4 }} barCategoryGap={4} barGap={2}>
          <CartesianGrid horizontal={false} stroke="var(--chart-grid)" />
          <XAxis type="number" {...AXIS} tickFormatter={compact} />
          <YAxis type="category" dataKey={x} {...AXIS} width={140} tickFormatter={(v) => truncate(v, 22)} />
          <Tooltip content={<ChartTooltip />} cursor={{ fill: "rgb(var(--raised))" }} />
          {legend}
          {series.map((s, i) => (
            <Bar key={s} dataKey={s} fill={SERIES[i]} radius={[0, 4, 4, 0]} maxBarSize={18} isAnimationActive={false} />
          ))}
        </BarChart>
      </ResponsiveContainer>
    );
  }
  return (
    <ResponsiveContainer width="100%" height={height}>
      <BarChart data={data} margin={{ top: 8, right: 12, bottom: 0, left: 4 }} barCategoryGap="20%" barGap={2}>
        <CartesianGrid vertical={false} stroke="var(--chart-grid)" />
        <XAxis dataKey={x} {...AXIS} interval={0} tickFormatter={(v) => truncate(v, data.length > 6 ? 9 : 16)} />
        <YAxis {...AXIS} tickFormatter={compact} width={56} label={yAxisLabel as any} />
        <Tooltip content={<ChartTooltip />} cursor={{ fill: "rgb(var(--raised))" }} />
        {legend}
        {series.map((s, i) => (
          <Bar key={s} dataKey={s} fill={SERIES[i]} radius={[4, 4, 0, 0]} maxBarSize={44} isAnimationActive={false} />
        ))}
      </BarChart>
    </ResponsiveContainer>
  );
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

export function ChartCard({ result, loading, actions, height }: {
  result: AnalysisResult | null; loading?: boolean; actions?: ReactNode; height?: number;
}) {
  const [view, setView] = useState<"chart" | "table">(result?.chart === "table" ? "table" : "chart");
  if (loading || !result) {
    return <Card title="Loading…"><Spinner label="Running query…" /></Card>;
  }
  const canChart = result.chart !== "table";
  return (
    <Card
      title={result.title}
      subtitle={result.description}
      actions={
        <>
          {result.status === "ok" && canChart && (
            <Tabs label={`${result.title} view`} value={view} onChange={setView}
              options={[{ value: "chart", label: "Chart" }, { value: "table", label: "Table" }]} />
          )}
          {actions}
        </>
      }
    >
      {result.status === "restricted" ? (
        <Restricted message={result.message} />
      ) : result.status === "unavailable" ? (
        <EmptyState icon={BarChart3} title="Unavailable">{result.message ?? "This analysis could not be computed."}</EmptyState>
      ) : result.status === "empty" ? (
        <EmptyState icon={Table2} title="No data">No matching records in the database.</EmptyState>
      ) : (
        <Chart kind={view === "table" ? "table" : result.chart} columns={result.columns} rows={result.rows}
          x={result.x} y={result.y} yLabel={result.y_label} height={height} />
      )}
    </Card>
  );
}
