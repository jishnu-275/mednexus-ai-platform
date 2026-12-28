import { describe, expect, it } from "vitest";
import { categoryAxis } from "../components/viz";
import { sortOptions, sortValues } from "../lib/options";
import { sqlLines, tokenizeSql } from "../lib/sql";
import { analyze, boxStats, histogram, pivot } from "../lib/viz";
import { availableMetrics, measureColumns } from "../pages/Analytics";

describe("SQL panel", () => {
  it("highlights keywords, strings and numbers and keeps line structure", () => {
    const toks = tokenizeSql("SELECT name FROM t WHERE x = 'a''b' AND n >= 10");
    expect(toks.filter((t) => t.kind === "keyword").map((t) => t.text)).toEqual(["SELECT", "FROM", "WHERE", "AND"]);
    expect(toks.find((t) => t.kind === "string")?.text).toBe("'a''b'");
    expect(toks.find((t) => t.kind === "number")?.text).toBe("10");
    expect(sqlLines("SELECT 1\nFROM t\nLIMIT 5")).toHaveLength(3);
    expect(tokenizeSql('SELECT "order" FROM x').map((t) => t.text).join("")).toBe('SELECT "order" FROM x');
  });
});

describe("chart labels (Bug 7)", () => {
  it("keeps short labels horizontal and angles long or numerous ones with reserved space", () => {
    expect(categoryAxis(["A", "B", "C"]).angle).toBe(0);
    const long = categoryAxis(Array.from({ length: 12 }, (_, i) => `General Medicine ${i}`));
    expect(long.angle).toBeLessThan(0);
    expect(long.height).toBeGreaterThan(30);
    expect(long.anchor).toBe("end");
  });
});

describe("custom chart builder (Bug 6)", () => {
  const col = (name: string, type: string, is_date = false) => ({ name, type, is_date, references: null, values: null });
  it("offers only metrics that have a valid measure", () => {
    const noNumbers = { name: "encounters", columns: [col("encounter_id", "TEXT"), col("arrival_datetime", "TEXT", true), col("status", "TEXT")] };
    expect(availableMetrics(noNumbers).map((m) => m.value)).toEqual(["count", "count_distinct", "min", "max"]);
    expect(measureColumns("max", noNumbers.columns).map((c) => c.name)).toEqual(["arrival_datetime"]);
    const withNumbers = { name: "admissions", columns: [col("admission_id", "TEXT"), col("length_of_stay_days", "INTEGER")] };
    expect(availableMetrics(withNumbers).map((m) => m.value)).toEqual(["count", "count_distinct", "avg", "sum", "min", "max"]);
    expect(measureColumns("avg", withNumbers.columns).map((c) => c.name)).toEqual(["length_of_stay_days"]);
  });
  it("uses the server's per-table metric list when present", () => {
    const t = { name: "beds", columns: [col("status", "TEXT")], metrics: ["count", "count_distinct"] };
    expect(availableMetrics(t).map((m) => m.value)).toEqual(["count", "count_distinct"]);
  });
});

describe("dropdown ordering", () => {
  it("sorts text A-Z, case-insensitively, trimmed and de-duplicated", () => {
    expect(sortValues(["beds", "Appointments", " admissions", "BEDS"])).toEqual([" admissions", "Appointments", "beds"]);
  });
  it("keeps ordinal, numeric and date orders", () => {
    expect(sortValues(["Severe", "Mild", "Moderate"])).toEqual(["Mild", "Moderate", "Severe"]);
    expect(sortValues(["High", "Low", "Medium", "Critical"])).toEqual(["Low", "Medium", "High", "Critical"]);
    expect(sortValues(["STAT", "Routine", "Urgent"])).toEqual(["Routine", "Urgent", "STAT"]);
    expect(sortValues(["Blue", "Red", "Green"])).toEqual(["Red", "Green", "Blue"]);
    expect(sortValues([100, 25, 10, 50])).toEqual([10, 25, 50, 100]);
    expect(sortValues(["2025-02", "2024-11"])).toEqual(["2024-11", "2025-02"]);
  });
  it("sorts option objects by label and keeps values", () => {
    const opts = sortOptions([{ value: "STAFF", label: "Operations Staff" }, { value: "ANALYST", label: "Analyst" }, { value: "DOCTOR", label: "Doctor" }, { value: "NURSE", label: "Nurse" }]);
    expect(opts.map((o) => o.value)).toEqual(["ANALYST", "DOCTOR", "NURSE", "STAFF"]);
  });
});

describe("chart compatibility", () => {
  it("single value -> KPI only", () => {
    expect(analyze(["count"], [[1200]])).toMatchObject({ auto: "kpi", compatible: ["kpi"] });
  });
  it("categories -> bar family, proportions -> pie only when small", () => {
    const a = analyze(["status", "count"], [["A", 1], ["B", 2], ["C", 3]]);
    expect(a.auto).toBe("bar");
    expect(a.compatible).toEqual(expect.arrayContaining(["bar", "hbar", "pie", "donut"]));
    const many = analyze(["k", "n"], Array.from({ length: 12 }, (_, i) => [`k${i}`, i]));
    expect(many.compatible).not.toContain("pie");
    expect(many.auto).toBe("hbar");
    const avg = analyze(["k", "avg_los"], [["a", 1.2], ["b", 3.4]]);
    expect(avg.compatible).not.toContain("pie"); // averages are not parts of a whole
  });
  it("listings -> distributions; no fabricated charts for text-only data", () => {
    const rows = Array.from({ length: 20 }, (_, i) => [`ADM${i}`, `W${i % 3}`, i % 7, i * 2]);
    const a = analyze(["id", "ward", "los", "cost"], rows);
    expect(a.compatible).toEqual(expect.arrayContaining(["histogram", "box", "scatter"]));
    expect(analyze(["a", "b"], [["x", "y"], ["z", "w"]]).compatible).toEqual([]);
  });
  it("derived data comes from the same rows", () => {
    const h = histogram([1, 2, 2, 3, 3, 3, 10]);
    expect(h.reduce((s, b) => s + b.count, 0)).toBe(7);
    const [b] = boxStats(["v"], [[1], [2], [3], [4], [5]], "v");
    expect([b.min, b.median, b.max]).toEqual([1, 3, 5]);
    const p = pivot(["w", "s", "n"], [["A", "x", 1], ["A", "y", 2], ["B", "x", 3]], "w", "s", "n");
    expect(p.series).toEqual(["x", "y"]);
    expect(p.data).toEqual([{ w: "A", x: 1, y: 2 }, { w: "B", x: 3 }]);
  });
});
