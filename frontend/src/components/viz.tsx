// Renders any compatible chart type from one result set (see lib/viz.ts). Colours come from the
// validated categorical palette (CSS vars --series-1..8, stepped for dark mode); sequential
// heatmaps use one blue ramp. One y-axis only; legend only for 2+ series; tooltip on every mark.
import { useMemo, useState } from "react";
import {
  Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, Legend, Line, LineChart, Pie, PieChart, ResponsiveContainer,
  Scatter, ScatterChart, Tooltip, XAxis, YAxis, ZAxis,
} from "recharts";
import { compact, humanize } from "../lib/format";
import {
  CHART_LABELS, MAX_SERIES, analyze, boxStats, histogram, pivot, toObjects, type ChartType, type VizAnalysis,
} from "../lib/viz";
import { EmptyState, formatCell } from "./ui";

export const SERIES = Array.from({ length: MAX_SERIES }, (_, i) => `var(--series-${i + 1})`);
const RAMP = ["#cde2fb", "#9ec5f4", "#6da7ec", "#3987e5", "#256abf", "#184f95", "#0d366b"];
const AXIS = { stroke: "var(--chart-axis)", fontSize: 11, tickLine: false, axisLine: false } as const;

function trunc(s: unknown, n = 16) {
  const t = String(s ?? "—");
  return t.length > n ? `${t.slice(0, n - 1)}…` : t;
}

/** Category-axis layout that never overlaps or clips: labels are angled, with space reserved below the plot,
 * whenever horizontal labels would not fit side by side (~6.5px per character at 11px). */
export function categoryAxis(labels: unknown[], approxWidth = 560) {
  const n = labels.length;
  const longest = Math.min(24, Math.max(1, ...labels.map((l) => String(l ?? "—").length)));
  const fits = n * (longest * 6.5 + 10) <= approxWidth;
  if (fits) return { angle: 0, height: 30, maxChars: 24, interval: 0 as const, anchor: "middle" as const };
  const maxChars = Math.min(longest, 18);
  return {
    angle: -35, height: Math.round(12 + maxChars * 6.5 * 0.6), maxChars,
    interval: (n > 30 ? "preserveStartEnd" : 0) as 0 | "preserveStartEnd", anchor: "end" as const,
  };
}

function Tip({ active, payload, label }: any) {
  if (!active || !payload?.length) return null;
  const title = label ?? payload[0]?.payload?.__label ?? payload[0]?.name;
  return (
    <div className="rounded-lg border border-line bg-surface px-3 py-2 text-xs shadow-lg">
      {title !== undefined && <p className="mb-1 font-semibold text-ink">{String(title)}</p>}
      {payload.map((p: any, i: number) => (
        <p key={`${p.dataKey}-${i}`} className="flex items-center gap-2 text-ink-soft">
          <span className="inline-block h-2 w-2 rounded-sm" style={{ background: p.color ?? p.payload?.fill }} aria-hidden />
          <span>{humanize(String(p.name ?? p.dataKey))}:</span>
          <span className="font-medium tabular-nums text-ink">{formatCell(p.value)}</span>
        </p>
      ))}
    </div>
  );
}

const legendFor = (n: number) => n > 1 ? (
  <Legend iconType="square" iconSize={8} wrapperStyle={{ fontSize: 12 }}
    formatter={(v) => <span style={{ color: "rgb(var(--ink-soft))" }}>{humanize(String(v))}</span>} />
) : null;

export function KpiCard({ label, display, caption }: { label: string; display: string; caption?: string | null }) {
  return (
    <div className="rounded-xl border border-brand/20 bg-brand-soft/40 px-5 py-4" role="group" aria-label={label}>
      <p className="text-xs font-medium uppercase tracking-wide text-ink-muted">{label}</p>
      <p className="mt-1 text-3xl font-semibold tabular-nums text-ink">{display}</p>
      {caption && <p className="mt-1 text-xs text-ink-muted">{caption}</p>}
    </div>
  );
}

function BoxPlot({ stats, height }: { stats: ReturnType<typeof boxStats>; height: number }) {
  const [hover, setHover] = useState<number | null>(null);
  if (!stats.length) return <EmptyState title="No numeric values" />;
  const lo = Math.min(...stats.map((s) => s.min)), hi = Math.max(...stats.map((s) => s.max));
  const W = 640, H = height, padL = 56, padB = 36, padT = 10, plotH = H - padB - padT;
  const y = (v: number) => padT + plotH - ((v - lo) / (hi - lo || 1)) * plotH;
  const band = (W - padL - 10) / stats.length;
  const ticks = Array.from({ length: 5 }, (_, i) => lo + ((hi - lo) * i) / 4);
  return (
    <div className="relative">
      <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full" role="img" aria-label="Box plot">
        {ticks.map((t) => (
          <g key={t}>
            <line x1={padL} x2={W - 10} y1={y(t)} y2={y(t)} stroke="var(--chart-grid)" />
            <text x={padL - 6} y={y(t) + 4} textAnchor="end" fontSize="11" fill="var(--chart-axis)">{compact(t)}</text>
          </g>
        ))}
        {stats.map((s, i) => {
          const cx = padL + band * i + band / 2, bw = Math.min(40, band * 0.5);
          return (
            <g key={s.group} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)} style={{ cursor: "default" }}>
              <rect x={cx - band / 2} y={padT} width={band} height={plotH} fill="transparent" />
              <line x1={cx} x2={cx} y1={y(s.max)} y2={y(s.min)} stroke="var(--series-1)" strokeWidth={1.5} />
              <rect x={cx - bw / 2} y={y(s.q3)} width={bw} height={Math.max(1, y(s.q1) - y(s.q3))} rx={4}
                fill="var(--series-1)" fillOpacity={0.25} stroke="var(--series-1)" strokeWidth={2} />
              <line x1={cx - bw / 2} x2={cx + bw / 2} y1={y(s.median)} y2={y(s.median)} stroke="var(--series-1)" strokeWidth={2.5} />
              <text x={cx} y={H - 14} textAnchor="middle" fontSize="11" fill="var(--chart-axis)">{trunc(s.group, 12)}</text>
            </g>
          );
        })}
      </svg>
      {hover !== null && (
        <div className="pointer-events-none absolute right-2 top-2 rounded-lg border border-line bg-surface px-3 py-2 text-xs shadow-lg">
          <p className="font-semibold text-ink">{stats[hover].group} (n={stats[hover].n})</p>
          {(["min", "q1", "median", "q3", "max"] as const).map((k) => (
            <p key={k} className="text-ink-soft">{k}: <span className="tabular-nums text-ink">{formatCell(Number(stats[hover][k].toFixed(2)))}</span></p>
          ))}
        </div>
      )}
    </div>
  );
}

function Heatmap({ columns, rows, a, height }: { columns: string[]; rows: unknown[][]; a: VizAnalysis; height: number }) {
  const [hover, setHover] = useState<{ r: string; c: string; v: unknown } | null>(null);
  const { label, label2, measures } = a.spec;
  const li = columns.indexOf(label!), ci = columns.indexOf(label2!), mi = columns.indexOf(measures[0]);
  const rowKeys = [...new Set(rows.map((r) => String(r[li])))];
  const colKeys = [...new Set(rows.map((r) => String(r[ci])))];
  const cell = new Map(rows.map((r) => [`${r[li]}\u0000${r[ci]}`, r[mi] as number]));
  const vals = [...cell.values()].filter((v) => typeof v === "number");
  const lo = Math.min(...vals), hi = Math.max(...vals);
  const color = (v: number) => RAMP[Math.min(RAMP.length - 1, Math.floor(((v - lo) / (hi - lo || 1)) * (RAMP.length - 1)))];
  const dark = (c: string) => RAMP.indexOf(c) >= 3;
  const padL = 130, padT = 34, cw = Math.max(44, Math.min(90, 560 / colKeys.length)), ch = Math.max(24, Math.min(40, (height - padT) / rowKeys.length));
  const W = padL + cw * colKeys.length + 8, H = padT + ch * rowKeys.length + 8;
  return (
    <div className="relative overflow-x-auto">
      <svg viewBox={`0 0 ${W} ${H}`} style={{ minWidth: Math.min(W, 520) }} className="h-auto w-full" role="img" aria-label={`Heatmap of ${measures[0]} by ${label} and ${label2}`}>
        {colKeys.map((c, j) => (
          <text key={c} x={padL + cw * j + cw / 2} y={padT - 10} textAnchor="middle" fontSize="11" fill="var(--chart-axis)">{trunc(c, 10)}</text>
        ))}
        {rowKeys.map((r, i) => (
          <g key={r}>
            <text x={padL - 8} y={padT + ch * i + ch / 2 + 4} textAnchor="end" fontSize="11" fill="var(--chart-axis)">{trunc(r, 18)}</text>
            {colKeys.map((c, j) => {
              const v = cell.get(`${r}\u0000${c}`);
              const fill = typeof v === "number" ? color(v) : "rgb(var(--raised))";
              return (
                <g key={c} onMouseEnter={() => setHover({ r, c, v })} onMouseLeave={() => setHover(null)}>
                  <rect x={padL + cw * j + 1} y={padT + ch * i + 1} width={cw - 2} height={ch - 2} rx={4} fill={fill} />
                  {cw >= 40 && <text x={padL + cw * j + cw / 2} y={padT + ch * i + ch / 2 + 4} textAnchor="middle" fontSize="11"
                    fill={typeof v === "number" && dark(fill) ? "#ffffff" : "#0b0b0b"}>{typeof v === "number" ? compact(v) : "—"}</text>}
                </g>
              );
            })}
          </g>
        ))}
      </svg>
      {hover && (
        <div className="pointer-events-none absolute right-2 top-2 rounded-lg border border-line bg-surface px-3 py-2 text-xs shadow-lg">
          <p className="font-semibold text-ink">{hover.r} · {hover.c}</p>
          <p className="text-ink-soft">{humanize(measures[0])}: <span className="tabular-nums text-ink">{formatCell(hover.v)}</span></p>
        </div>
      )}
      <div className="mt-2 flex items-center gap-2 text-[11px] text-ink-muted" aria-hidden>
        <span>{compact(lo)}</span>
        <span className="h-2 w-32 rounded" style={{ background: `linear-gradient(to right, ${RAMP.join(",")})` }} />
        <span>{compact(hi)}</span>
      </div>
    </div>
  );
}

export function VizChart({ columns, rows, type, analysis, height = 280 }: {
  columns: string[]; rows: unknown[][]; type: ChartType; analysis?: VizAnalysis; height?: number;
}) {
  const a = useMemo(() => analysis ?? analyze(columns, rows), [analysis, columns, rows]);
  const { label, label2, measures } = a.spec;
  const data = useMemo(() => toObjects(columns, rows), [columns, rows]);
  if (!rows.length) return <EmptyState title="No data">The query returned no rows.</EmptyState>;

  if (type === "histogram" || type === "box") {
    const m = measures[0];
    if (type === "histogram") {
      const bins = histogram(rows.map((r) => r[columns.indexOf(m)] as number));
      return (
        <ResponsiveContainer width="100%" height={height}>
          <BarChart data={bins} margin={{ top: 8, right: 12, bottom: 0, left: 4 }} barCategoryGap={2}>
            <CartesianGrid vertical={false} stroke="var(--chart-grid)" />
            <XAxis dataKey="bin" {...AXIS} interval="preserveStartEnd" minTickGap={16} />
            <YAxis {...AXIS} tickFormatter={compact} width={48} label={{ value: "Rows", angle: -90, position: "insideLeft", fill: "var(--chart-axis)", fontSize: 11 }} />
            <Tooltip content={<Tip />} cursor={{ fill: "rgb(var(--raised))" }} />
            <Bar dataKey="count" name={`Rows by ${humanize(m)}`} fill={SERIES[0]} radius={[4, 4, 0, 0]} isAnimationActive={false} />
          </BarChart>
        </ResponsiveContainer>
      );
    }
    const groupBy = label && rows.length > new Set(rows.map((r) => r[columns.indexOf(label)])).size ? label : undefined;
    return <BoxPlot stats={boxStats(columns, rows, m, groupBy)} height={height} />;
  }

  if (type === "heatmap") return <Heatmap columns={columns} rows={rows} a={a} height={height} />;

  if (type === "scatter") {
    const [mx, my] = measures;
    return (
      <ResponsiveContainer width="100%" height={height}>
        <ScatterChart margin={{ top: 8, right: 16, bottom: 8, left: 4 }}>
          <CartesianGrid stroke="var(--chart-grid)" />
          <XAxis type="number" dataKey={mx} name={humanize(mx)} {...AXIS} tickFormatter={compact}
            label={{ value: humanize(mx), position: "insideBottom", offset: -4, fill: "var(--chart-axis)", fontSize: 11 }} />
          <YAxis type="number" dataKey={my} name={humanize(my)} {...AXIS} tickFormatter={compact} width={52} />
          <ZAxis range={[60, 60]} />
          <Tooltip content={<Tip />} cursor={{ strokeDasharray: "3 3" }} />
          <Scatter data={data.map((d) => ({ ...d, __label: label ? d[label] : undefined }))} fill={SERIES[0]}
            stroke="var(--chart-surface)" strokeWidth={2} isAnimationActive={false} />
        </ScatterChart>
      </ResponsiveContainer>
    );
  }

  if (type === "pie" || type === "donut") {
    const m = measures[0];
    return (
      <ResponsiveContainer width="100%" height={height}>
        <PieChart>
          <Tooltip content={<Tip />} />
          {legendFor(2)}
          <Pie data={data} dataKey={m} nameKey={label} innerRadius={type === "donut" ? "55%" : 0} outerRadius="80%"
            paddingAngle={1} stroke="var(--chart-surface)" strokeWidth={2} isAnimationActive={false}
            label={({ percent }) => (percent >= 0.05 ? `${(percent * 100).toFixed(0)}%` : "")} labelLine={false}>
            {data.map((_, i) => <Cell key={i} fill={SERIES[i % MAX_SERIES]} />)}
          </Pie>
        </PieChart>
      </ResponsiveContainer>
    );
  }

  // Bar / line / area families. Matrix data is pivoted so each label2 value is a series.
  let chartData: Record<string, unknown>[] = data;
  let series = measures.slice(0, MAX_SERIES);
  let x = label ?? columns[0];
  if (label && label2) {
    const p = pivot(columns, rows, label, label2, measures[0]);
    chartData = p.data;
    series = p.series.slice(0, MAX_SERIES);
    x = label;
  } else if (type === "bar" || type === "hbar" || type === "line" || type === "area") {
    series = measures.slice(0, type === "bar" || type === "hbar" ? 1 : 3);
  }
  const stacked = type === "stacked";
  const axis = categoryAxis(chartData.map((d) => d[x]));

  if (type === "line" || type === "area") {
    const C = type === "line" ? LineChart : AreaChart;
    return (
      <ResponsiveContainer width="100%" height={height}>
        <C data={chartData} margin={{ top: 8, right: 12, bottom: 0, left: 4 }}>
          <CartesianGrid vertical={false} stroke="var(--chart-grid)" />
          <XAxis dataKey={x} {...AXIS} minTickGap={24} />
          <YAxis {...AXIS} tickFormatter={compact} width={56} />
          <Tooltip content={<Tip />} cursor={{ stroke: "var(--chart-axis)", strokeDasharray: "3 3" }} />
          {legendFor(series.length)}
          {series.map((s, i) => type === "line" ? (
            <Line key={s} type="monotone" dataKey={s} stroke={SERIES[i]} strokeWidth={2} dot={false}
              activeDot={{ r: 4, strokeWidth: 2, stroke: "var(--chart-surface)" }} isAnimationActive={false} />
          ) : (
            <Area key={s} type="monotone" dataKey={s} stroke={SERIES[i]} fill={SERIES[i]} fillOpacity={0.18}
              strokeWidth={2} stackId={series.length > 1 ? "a" : undefined} isAnimationActive={false} />
          ))}
        </C>
      </ResponsiveContainer>
    );
  }

  const horizontal = type === "hbar";
  const h = horizontal ? Math.max(height, chartData.length * 26 + 40) : height + (axis.height - 30);
  return (
    <ResponsiveContainer width="100%" height={h}>
      <BarChart data={chartData} layout={horizontal ? "vertical" : "horizontal"} barGap={2}
        margin={{ top: 8, right: 16, bottom: 0, left: horizontal ? 4 : axis.angle ? 16 : 4 }}
        barCategoryGap={horizontal ? 4 : "20%"}>
        <CartesianGrid vertical={horizontal} horizontal={!horizontal} stroke="var(--chart-grid)" />
        {horizontal ? (
          <>
            <XAxis type="number" {...AXIS} tickFormatter={compact} />
            <YAxis type="category" dataKey={x} {...AXIS} width={140} tickFormatter={(v) => trunc(v, 22)} />
          </>
        ) : (
          <>
            <XAxis dataKey={x} {...AXIS} interval={axis.interval} angle={axis.angle} textAnchor={axis.anchor}
              height={axis.height} tickFormatter={(v) => trunc(v, axis.maxChars)} minTickGap={4} />
            <YAxis {...AXIS} tickFormatter={compact} width={56} />
          </>
        )}
        <Tooltip content={<Tip />} cursor={{ fill: "rgb(var(--raised))" }} />
        {legendFor(series.length)}
        {series.map((s, i) => (
          <Bar key={s} dataKey={s} fill={SERIES[i]} stackId={stacked ? "s" : undefined} maxBarSize={horizontal ? 18 : 44}
            stroke={stacked ? "var(--chart-surface)" : undefined} strokeWidth={stacked ? 1 : 0}
            radius={stacked ? (i === series.length - 1 ? (horizontal ? [0, 4, 4, 0] : [4, 4, 0, 0]) : 0)
              : horizontal ? [0, 4, 4, 0] : [4, 4, 0, 0]} isAnimationActive={false} />
        ))}
      </BarChart>
    </ResponsiveContainer>
  );
}

/** Auto/manual chart-type picker. Only compatible types are offered. */
export function ChartPicker({ analysis, value, auto, onChange }: {
  analysis: VizAnalysis; value: ChartType | null; auto: boolean; onChange: (auto: boolean, t: ChartType | null) => void;
}) {
  const options = analysis.compatible.filter((t) => t !== "kpi");
  if (!options.length) return null;
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <label htmlFor="chart-type" className="text-ink-muted">Chart</label>
      <select id="chart-type" className="input w-44 py-1 text-xs" value={auto ? "auto" : value ?? ""}
        onChange={(e) => e.target.value === "auto" ? onChange(true, analysis.auto) : onChange(false, e.target.value as ChartType)}>
        <option value="auto">Auto{analysis.auto && analysis.auto !== "kpi" ? ` (${CHART_LABELS[analysis.auto]})` : ""}</option>
        {options.map((t) => <option key={t} value={t}>{CHART_LABELS[t]}</option>)}
      </select>
    </div>
  );
}
