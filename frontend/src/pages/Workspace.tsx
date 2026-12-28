// Role workspace pages. The server decides which pages a role may open and what each contains
// (GET /api/workspace/pages/:id); every table, metric and analysis is executed under the
// caller's data policy. This file renders that definition, reusing shared components.
import { Link } from "react-router-dom";
import { BedDouble, Search, Stethoscope, X } from "lucide-react";
import { useEffect, useState } from "react";
import { api, ApiError } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { LabResultsPanel } from "../components/LabResults";
import { AccessDenied } from "../components/Layout";
import { RecordsTable, type TableDetail } from "../components/RecordsTable";
import { Alert, Badge, Button, Card, DataTable, EmptyState, PageHeader, Spinner, Tabs, cx } from "../components/ui";
import { formatDateTime } from "../lib/format";
import { useApi, useDebounced, useDocumentTitle } from "../lib/hooks";
import { PAGE_DEFS, pageLabel } from "../lib/pages";
import { AnalysisCard } from "./Analytics";
import { StatTile } from "./Dashboard";
import { SchemaView } from "./DataExplorer";

interface PageData {
  id: string; title: string; description: string; kind: string;
  tables: { name: string; accessible: boolean; row_count?: number; row_filtered?: boolean }[];
  metrics: any[]; analyses: { id: string; title: string; available: boolean }[]; can_export: boolean;
}

const LAB_FLAGS = "lab_flags";

function usePage(page: string) {
  return useApi<PageData>(`/api/workspace/pages/${page}`);
}

function TableTabs({ tables }: { tables: PageData["tables"] }) {
  const accessible = tables.filter((t) => t.accessible);
  const [active, setActive] = useState(accessible[0]?.name ?? "");
  const [view, setView] = useState<"records" | "schema">("records");
  const detail = useApi<TableDetail>(active ? `/api/explorer/tables/${active}` : null);
  const settings = useApi<any>("/api/settings");
  if (!accessible.length) return null;
  return (
    <Card title="Records" subtitle="Browse, search, sort and filter the underlying data."
      actions={<Tabs label="Records view" value={view} onChange={setView} options={[{ value: "records", label: "Records" }, { value: "schema", label: "Columns" }]} />}>
      {accessible.length > 1 && (
        <div className="mb-4 flex flex-wrap gap-1.5" role="tablist" aria-label="Tables">
          {accessible.map((t) => (
            <button key={t.name} role="tab" aria-selected={active === t.name} onClick={() => setActive(t.name)}
              className={cx("rounded-md border px-2.5 py-1 font-mono text-xs focus-ring",
                active === t.name ? "border-brand bg-brand-soft text-brand-strong" : "border-line text-ink-soft hover:border-brand/60")}>
              {t.name} <span className="ml-1 tabular-nums text-ink-muted">{t.row_count?.toLocaleString()}</span>
            </button>
          ))}
        </div>
      )}
      {detail.error ? <Alert tone="bad">{detail.error.message}</Alert> : !detail.data ? <Spinner /> : (
        <>
          {view === "records"
            ? <RecordsTable detail={detail.data} pageSize={settings.data?.settings.page_size ?? 25} />
            : <SchemaView detail={detail.data} />}
        </>
      )}
    </Card>
  );
}

function PageShell({ page, children }: { page: string; children?: React.ReactNode }) {
  const { user } = useAuth();
  const title = user ? pageLabel(user.role, page) : "";
  useDocumentTitle(title);
  const { data, error, loading } = usePage(page);
  if (error?.status === 403) return <AccessDenied message={error.message} />;
  const cards = (data?.analyses ?? []).filter((a) => a.available && a.id !== LAB_FLAGS);
  return (
    <>
      <PageHeader icon={PAGE_DEFS[page]?.icon} title={title} description={data?.description} />
      {error && <Alert tone="bad">{error.message}</Alert>}
      {loading && !data && <Spinner />}
      {data && (
        <div className="space-y-6">
          {data.metrics.length > 0 && (
            <div className="grid grid-cols-2 gap-3 sm:gap-4 lg:grid-cols-4">{data.metrics.map((m) => <StatTile key={m.id} m={m} />)}</div>
          )}
          {children}
          {/* The interactive test/flag view replaces the static "lab results by flag" chart. */}
          {data.analyses.some((a) => a.id === LAB_FLAGS && a.available) && <LabResultsPanel />}
          {cards.length > 0 && (
            <div className="grid gap-6 lg:grid-cols-2">
              {cards.map((a) => <AnalysisCard key={a.id} id={a.id} canExport={data.can_export} />)}
            </div>
          )}
          {page !== "clinical.patients" && page !== "care.inpatients" && <TableTabs tables={data.tables} />}
        </div>
      )}
    </>
  );
}

export default function WorkspacePage({ page }: { page: string }) {
  return <PageShell page={page} />;
}

// ----------------------------------------------------------------------------- patient chart
interface ChartData { patient: Record<string, unknown>; sections: { title: string; status: string; message?: string; columns: string[]; rows: unknown[][] }[] }

export function PatientChart({ patientId, onClose }: { patientId: string; onClose: () => void }) {
  const { data, error, loading } = useApi<ChartData>(`/api/patients/${patientId}/chart`);
  const p = data?.patient;
  const name = p && (p.first_name || p.last_name) ? `${p.first_name ?? ""} ${p.last_name ?? ""}`.trim() : patientId;
  return (
    <Card title={<span className="flex items-center gap-2"><Stethoscope className="h-4 w-4 text-brand" />{name}</span>}
      subtitle={p ? Object.entries(p).filter(([k]) => !["first_name", "last_name", "synthetic_record"].includes(k))
        .map(([k, v]) => `${k.replace(/_/g, " ")}: ${v ?? "—"}`).join(" · ") : undefined}
      actions={<>
        <Link to={`/patient-record?id=${patientId}`} className="text-sm text-brand hover:underline">Full record &amp; timeline</Link>
        <Button variant="ghost" size="sm" icon={X} onClick={onClose} aria-label="Close patient chart">Close</Button></>}>
      {loading && <Spinner label="Loading patient chart…" />}
      {error && <Alert tone="bad">{error.message}</Alert>}
      {data && (
        <div className="grid gap-5 xl:grid-cols-2">
          {data.sections.map((s) => (
            <section key={s.title} className="min-w-0">
              <h3 className="mb-2 flex items-center gap-2 text-sm font-semibold text-ink">
                {s.title}
                {s.status === "ok" && <Badge>{s.rows.length}</Badge>}
                {s.status === "restricted" && <Badge tone="warn">restricted</Badge>}
              </h3>
              {s.status === "ok" ? <DataTable columns={s.columns} rows={s.rows} maxHeight="16rem" /> :
                <p className="text-xs text-ink-muted">{s.status === "empty" ? "No records." : s.message ?? "Not available."}</p>}
            </section>
          ))}
        </div>
      )}
    </Card>
  );
}

export function PatientRecordsPage() {
  const [q, setQ] = useState("");
  const term = useDebounced(q, 300);
  const [selected, setSelected] = useState<string | null>(null);
  const results = useApi<{ columns: string[]; rows: unknown[][] }>(`/api/patients/search?q=${encodeURIComponent(term)}`);
  return (
    <PageShell page="clinical.patients">
      <Card title="Find one of my patients" subtitle="Search by patient ID or name, then open the consolidated chart. Only patients in your care are listed (assignments, appointments, emergency cases, authorised referrals).">
        <div className="relative mb-3 max-w-md">
          <label htmlFor="patient-search" className="sr-only">Search patients</label>
          <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-ink-muted" aria-hidden />
          <input id="patient-search" className="input pl-9" placeholder="e.g. PAT00012 or Patel" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
        {results.error && <Alert tone="bad">{results.error.message}</Alert>}
        {results.data && (results.data.rows.length === 0 ? <p className="text-sm text-ink-muted">No patients in your care match.</p> : (
          <div className="overflow-x-auto rounded-lg border border-line">
            <table className="min-w-full text-sm">
              <thead><tr>{results.data.columns.map((c) => <th key={c} className="th">{c}</th>)}<th className="th" /></tr></thead>
              <tbody>
                {results.data.rows.map((r) => (
                  <tr key={String(r[0])} className={cx("hover:bg-raised/60", selected === r[0] && "bg-brand-soft/40")}>
                    {r.map((v, i) => <td key={i} className="td">{v == null ? "—" : String(v)}</td>)}
                    <td className="td text-right"><Button size="sm" variant="secondary" onClick={() => setSelected(String(r[0]))}>Open chart</Button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}
      </Card>
      {selected && <PatientChart patientId={selected} onClose={() => setSelected(null)} />}
    </PageShell>
  );
}

export function InpatientsPage() {
  const [selected, setSelected] = useState<string | null>(null);
  const [data, setData] = useState<{ columns: string[]; rows: unknown[][]; as_of: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.get("/api/patients/inpatients").then(setData).catch((e) => setError(e instanceof ApiError ? e.message : "Failed."));
  }, []);
  return (
    <PageShell page="care.inpatients">
      <Card title={<span className="flex items-center gap-2"><BedDouble className="h-4 w-4 text-brand" />Current inpatients</span>}
        subtitle={data ? `As of ${formatDateTime(data.as_of)} — your patients who are admitted and not yet discharged` : undefined}>
        {error && <Alert tone="bad">{error}</Alert>}
        {!data && !error && <Spinner />}
        {data && (data.rows.length === 0 ? <EmptyState title="No current inpatients" /> : (
          <div className="overflow-x-auto rounded-lg border border-line">
            <table className="min-w-full text-sm">
              <thead><tr>{data.columns.map((c) => <th key={c} className="th">{c.replace(/_/g, " ")}</th>)}<th className="th" /></tr></thead>
              <tbody>
                {data.rows.map((r) => (
                  <tr key={String(r[0])} className={cx("hover:bg-raised/60", selected === r[1] && "bg-brand-soft/40")}>
                    {r.map((v, i) => <td key={i} className="td">{v == null ? "—" : String(v)}</td>)}
                    <td className="td text-right"><Button size="sm" variant="secondary" onClick={() => setSelected(String(r[1]))}>Patient chart</Button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}
      </Card>
      {selected && <PatientChart patientId={selected} onClose={() => setSelected(null)} />}
    </PageShell>
  );
}
