// Lab results by test and flag. Two dropdowns narrow the same server-side summary
// (GET /api/labs/flag-summary): every test by flag, one flag across tests ("how many are High
// for each test"), one test's flag distribution, or a single count.
import { FlaskConical } from "lucide-react";
import { useEffect, useState } from "react";
import { qs } from "../api/client";
import { formatNumber } from "../lib/format";
import { useApi } from "../lib/hooks";
import { ResultViz } from "./charts";
import { Alert, Card, Select, Spinner } from "./ui";
import { KpiCard } from "./viz";

interface Summary {
  tests: string[]; flags: string[]; test: string | null; flag: string | null; title: string;
  columns: string[]; rows: (string | number)[][]; total: number;
}

function sentence(d: Summary): string {
  const n = (v: number) => formatNumber(v);
  if (d.test && d.flag) return `${n(d.total)} ${d.test} result${d.total === 1 ? " was" : "s were"} flagged ${d.flag}.`;
  if (d.test) return `${d.test}: ${n(d.total)} results — ${d.rows.map(([f, c]) => `${n(c as number)} ${f}`).join(", ")}.`;
  if (d.flag) {
    const top = d.rows[0];
    return `${n(d.total)} results were flagged ${d.flag} across ${d.rows.length} tests` +
      (top && (top[1] as number) > 0 ? `; ${top[0]} has the most (${n(top[1] as number)}).` : ".");
  }
  return `${n(d.total)} results across ${d.tests.length} tests. Choose a test or a flag to focus the chart.`;
}

export function LabResultsPanel() {
  const [test, setTest] = useState("");
  const [flag, setFlag] = useState("");
  const { data, error, loading } = useApi<Summary>(`/api/labs/flag-summary${qs({ test, flag })}`);
  // Keep the dropdown choices while a new selection loads.
  const [options, setOptions] = useState<{ tests: string[]; flags: string[] }>({ tests: [], flags: [] });
  useEffect(() => { if (data) setOptions({ tests: data.tests, flags: data.flags }); }, [data]);

  return (
    <Card title={<span className="flex items-center gap-2"><FlaskConical className="h-4 w-4 text-brand" />Lab results by test and flag</span>}
      subtitle="Choose a test to see how its results are flagged, or a flag to compare tests.">
      <div className="mb-4 grid gap-3 sm:grid-cols-2 sm:max-w-xl">
        <Select label="Test" value={test} onChange={(e) => setTest(e.target.value)} disabled={!options.tests.length}>
          <option value="">All tests</option>
          {options.tests.map((t) => <option key={t} value={t}>{t}</option>)}
        </Select>
        <Select label="Flag" value={flag} onChange={(e) => setFlag(e.target.value)} disabled={!options.flags.length}>
          <option value="">All flags</option>
          {options.flags.map((f) => <option key={f} value={f}>{f}</option>)}
        </Select>
      </div>
      {error && <Alert tone={error.status === 403 ? "warn" : "bad"}>{error.message}</Alert>}
      {loading && !data && <Spinner label="Loading lab results…" />}
      {data && (
        <div className={loading ? "opacity-60 transition-opacity" : ""}>
          <p className="mb-3 text-sm text-ink" data-testid="lab-summary">{sentence(data)}</p>
          {data.test && data.flag ? (
            <div className="max-w-sm"><KpiCard label={data.title} display={formatNumber(data.total)} /></div>
          ) : (
            <ResultViz key={`${data.test ?? ""}|${data.flag ?? ""}`} columns={data.columns} rows={data.rows} label={data.title}
              preferred={!data.test && !data.flag ? "stacked" : null} height={data.flag && !data.test ? 420 : 320} />
          )}
        </div>
      )}
    </Card>
  );
}
