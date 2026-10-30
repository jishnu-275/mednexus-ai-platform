// Chart compatibility and automatic recommendation, derived from the *actual* result structure.
// Every chart type works on the same rows that feed the table and the answer; nothing is
// fabricated — histogram bins and box-plot quartiles are computed from the returned values.

export type ChartType =
  | "kpi" | "bar" | "hbar" | "grouped" | "stacked" | "line" | "area" | "pie" | "donut"
  | "scatter" | "histogram" | "box" | "heatmap";

export const CHART_LABELS: Record<ChartType, string> = {
  kpi: "KPI card", bar: "Bar", hbar: "Horizontal bar", grouped: "Grouped bar", stacked: "Stacked bar",
  line: "Line", area: "Area", pie: "Pie", donut: "Donut", scatter: "Scatter", histogram: "Histogram",
  box: "Box plot", heatmap: "Heatmap",
};

export const MAX_SERIES = 8; // validated categorical palette size
const MAX_SLICES = 6;

export interface VizSpec {
  label?: string;        // categorical / time column
  label2?: string;       // second categorical column (matrix data)
  measures: string[];    // numeric columns (in result order)
  isTime: boolean;
}

export interface VizAnalysis {
  spec: VizSpec;
  compatible: ChartType[];
  auto: ChartType | null;
  reason: string;
}

const DATE_LIKE = /^\d{4}(-\d{2})?(-\d{2})?([ T]\d{2}:\d{2}(:\d{2})?)?$/;
const isNum = (v: unknown) => typeof v === "number" && Number.isFinite(v);

export function analyze(columns: string[], rows: unknown[][]): VizAnalysis {
  const n = rows.length;
  const numeric = columns.filter((_, i) => rows.some((r) => isNum(r[i])) && rows.every((r) => r[i] == null || isNum(r[i])));
  const categorical = columns.filter((c) => !numeric.includes(c));
  const idx = (c: string) => columns.indexOf(c);
  const label = categorical[0];
  const label2 = categorical[1];
  const isTime = !!label && rows.every((r) => r[idx(label)] == null || DATE_LIKE.test(String(r[idx(label)])));
  const spec: VizSpec = { label, label2, measures: numeric, isTime };
  const compatible: ChartType[] = [];

  if (n === 0) return { spec, compatible, auto: null, reason: "No rows to chart." };
  if (n === 1 && columns.length <= 2 && numeric.length >= 1) {
    return { spec, compatible: ["kpi"], auto: "kpi", reason: "A single value is shown as a KPI card." };
  }

  const distinct = (c: string) => new Set(rows.map((r) => String(r[idx(c)]))).size;
  const uniqueLabels = label ? distinct(label) === n : false;

  const pairsUnique = !!(label && label2) &&
    new Set(rows.map((r) => `${r[idx(label!)]}\u0000${r[idx(label2!)]}`)).size === n;
  const isMatrix = !!(label && label2) && columns.length === 3 && numeric.length === 1 && pairsUnique &&
    distinct(label!) < n;
  if (isMatrix && label && label2) {
    // Matrix: two categories and a measure (e.g. ward type x status -> count).
    const series = distinct(label2);
    compatible.push("heatmap");
    if (series <= MAX_SERIES) compatible.push("grouped", "stacked");
    if (isTime && series <= MAX_SERIES) compatible.push("line", "area");
    return { spec, compatible, auto: "heatmap" as ChartType, reason: `Two categories (${label}, ${label2}) and a measure form a matrix.` };
  }

  if (label && numeric.length >= 1 && uniqueLabels && categorical.length === 1) {
    if (isTime) {
      compatible.push("line", "area", "bar");
      if (numeric.length > 1 && numeric.length <= MAX_SERIES) compatible.push("grouped", "stacked");
    } else {
      compatible.push("bar", "hbar");
      if (numeric.length > 1 && numeric.length <= MAX_SERIES) compatible.push("grouped", "stacked");
      const first = numeric[0];
      const allPositive = rows.every((r) => isNum(r[idx(first)]) && (r[idx(first)] as number) >= 0);
      const isShare = !/avg|average|mean|pct|rate|percent|min|max/i.test(first);
      if (n <= MAX_SLICES && n >= 2 && allPositive && isShare) compatible.push("pie", "donut");
    }
    if (numeric.length >= 2 && n >= 3) compatible.push("scatter");
    if (n >= 5) compatible.push("box");
    let auto: ChartType;
    let reason: string;
    if (isTime) {
      auto = "line";
      reason = "Time periods on the x-axis: a line shows the trend.";
    } else if (numeric.length > 1 && numeric.length <= 3) {
      auto = "grouped";
      reason = `Comparing ${numeric.length} measures across ${label}.`;
    } else {
      const longLabels = rows.some((r) => String(r[idx(label)] ?? "").length > 14);
      auto = n > 8 || longLabels ? "hbar" : "bar";
      reason = `Comparing ${numeric[0]} across ${n} ${label} categories.`;
    }
    return { spec, compatible, auto, reason };
  }

  // Record listings / repeated labels: distributions and relationships only.
  if (numeric.length >= 1 && n >= 5) compatible.push("histogram", "box");
  if (numeric.length >= 2 && n >= 3) compatible.push("scatter");
  return {
    spec, compatible, auto: null,
    reason: compatible.length ? "Individual records: choose a distribution or relationship chart if useful." : "No chartable structure; showing the table.",
  };
}

export function isCompatible(a: VizAnalysis, t: ChartType) {
  return a.compatible.includes(t);
}

// ----------------------------------------------------------------- derived data (same rows)
export function toObjects(columns: string[], rows: unknown[][]) {
  return rows.map((r) => Object.fromEntries(columns.map((c, i) => [c, r[i]])));
}

/** Pivot (label, label2, measure) rows into one object per label with a key per label2 value. */
export function pivot(columns: string[], rows: unknown[][], label: string, label2: string, measure: string) {
  const li = columns.indexOf(label), l2 = columns.indexOf(label2), mi = columns.indexOf(measure);
  const keys: string[] = [];
  const map = new Map<string, Record<string, unknown>>();
  rows.forEach((r) => {
    const k = String(r[li] ?? "(blank)"), s = String(r[l2] ?? "(blank)");
    if (!keys.includes(s)) keys.push(s);
    if (!map.has(k)) map.set(k, { [label]: k });
    map.get(k)![s] = r[mi];
  });
  return { data: [...map.values()], series: keys };
}

export function histogram(values: number[]) {
  const v = values.filter(Number.isFinite);
  if (!v.length) return [];
  const min = Math.min(...v), max = Math.max(...v);
  if (min === max) return [{ bin: String(min), count: v.length, from: min, to: max }];
  const k = Math.min(30, Math.max(5, Math.ceil(Math.log2(v.length) + 1)));
  const width = (max - min) / k;
  const bins = Array.from({ length: k }, (_, i) => ({ from: min + i * width, to: min + (i + 1) * width, count: 0 }));
  v.forEach((x) => { bins[Math.min(k - 1, Math.floor((x - min) / width))].count += 1; });
  const fmt = (x: number) => (Math.abs(x) >= 100 ? x.toFixed(0) : x.toFixed(1));
  return bins.map((b) => ({ bin: `${fmt(b.from)}–${fmt(b.to)}`, count: b.count, from: b.from, to: b.to }));
}

function quantile(sorted: number[], q: number) {
  const pos = (sorted.length - 1) * q;
  const lo = Math.floor(pos), hi = Math.ceil(pos);
  return sorted[lo] + (sorted[hi] - sorted[lo]) * (pos - lo);
}

export interface BoxStats { group: string; n: number; min: number; q1: number; median: number; q3: number; max: number }

export function boxStats(columns: string[], rows: unknown[][], measure: string, groupBy?: string): BoxStats[] {
  const mi = columns.indexOf(measure);
  const gi = groupBy ? columns.indexOf(groupBy) : -1;
  const groups = new Map<string, number[]>();
  rows.forEach((r) => {
    if (!isNum(r[mi])) return;
    const g = gi >= 0 ? String(r[gi] ?? "(blank)") : measure;
    if (!groups.has(g)) groups.set(g, []);
    groups.get(g)!.push(r[mi] as number);
  });
  return [...groups.entries()].slice(0, 12).map(([group, vals]) => {
    const s = [...vals].sort((a, b) => a - b);
    return { group, n: s.length, min: s[0], q1: quantile(s, 0.25), median: quantile(s, 0.5), q3: quantile(s, 0.75), max: s[s.length - 1] };
  });
}
