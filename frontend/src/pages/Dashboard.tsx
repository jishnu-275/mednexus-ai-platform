import { Activity, ArrowRight, BarChart3, Cpu, Database, Lock, MessageSquareText, ShieldCheck, Upload, Users } from "lucide-react";
import { Link } from "react-router-dom";
import { ROLE_LABEL, useAuth } from "../auth/AuthContext";
import { ChartCard, type AnalysisResult } from "../components/charts";
import { Alert, Badge, Card, PageHeader, Skeleton, cx } from "../components/ui";
import { formatDateTime, formatNumber } from "../lib/format";
import { useApi, useDocumentTitle } from "../lib/hooks";

interface MetricResult { id: string; title: string; unit: string; description: string; status: string; value: number | null; message?: string }
interface DashboardData {
  role: string; title: string; metrics: MetricResult[]; charts: AnalysisResult[]; table: AnalysisResult | null;
  data_period: { from: string; to: string; source: string } | null;
  my_activity: { by_status: Record<string, number>; avg_duration_ms: number | null; by_engine: Record<string, number> };
  recent_queries: { id: number; question: string; status: string; created_at: string; row_count: number | null }[];
  dataset?: { tables: number; rows: number; total_tables: number };
  system?: any; recent_audit?: any[];
}

export function StatTile({ m }: { m: MetricResult }) {
  return (
    <div className="card p-4">
      <p className="text-xs font-medium uppercase tracking-wide text-ink-muted">{m.title}</p>
      {m.status === "ok" ? (
        <p className="mt-2 text-2xl font-semibold tabular-nums text-ink">{formatNumber(m.value, m.unit)}</p>
      ) : (
        <p className="mt-2 flex items-center gap-1.5 text-sm text-ink-muted">
          {m.status === "restricted" && <Lock className="h-3.5 w-3.5" aria-hidden />}
          {m.status === "restricted" ? "Restricted" : m.status === "empty" ? "No data" : "Unavailable"}
        </p>
      )}
      {m.description && <p className="mt-1 text-xs text-ink-muted">{m.description}</p>}
    </div>
  );
}

const SHORTCUTS: Record<string, { to: string; label: string; icon: any }[]> = {
  ADMIN: [{ to: "/admin/users", label: "Manage users", icon: Users }, { to: "/admin/uploads", label: "Import data", icon: Upload },
    { to: "/audit", label: "Review audit trail", icon: ShieldCheck }],
  DOCTOR: [{ to: "/query-studio", label: "Ask a clinical question", icon: MessageSquareText },
    { to: "/data-explorer", label: "Browse clinical tables", icon: Database }, { to: "/analytics", label: "Clinical analytics", icon: BarChart3 }],
  NURSE: [{ to: "/query-studio", label: "Ask about ward care", icon: MessageSquareText },
    { to: "/data-explorer", label: "Look up care records", icon: Database }, { to: "/analytics", label: "Inpatient analytics", icon: BarChart3 }],
  STAFF: [{ to: "/query-studio", label: "Ask an operations question", icon: MessageSquareText },
    { to: "/analytics", label: "Operations & finance reports", icon: BarChart3 }, { to: "/data-explorer", label: "Inventory & equipment", icon: Database }],
  ANALYST: [{ to: "/analytics", label: "Build a custom chart", icon: BarChart3 },
    { to: "/data-explorer", label: "Explore the dataset catalog", icon: Database }, { to: "/query-studio", label: "Write an analytical query", icon: MessageSquareText }],
};

function SystemPanel({ s }: { s: any }) {
  const ok = s.database.available && s.database.connectivity === "ok";
  return (
    <Card title="System status" subtitle="Live checks from the backend">
      <ul className="space-y-3 text-sm">
        <li className="flex items-start justify-between gap-3">
          <span className="flex items-center gap-2 text-ink-soft"><Database className="h-4 w-4" />Hospital database</span>
          <Badge tone={ok ? "good" : "bad"}>{ok ? "Connected" : "Unavailable"}</Badge>
        </li>
        <li className="flex items-start justify-between gap-3">
          <span className="flex items-center gap-2 text-ink-soft"><ShieldCheck className="h-4 w-4" />Original file integrity</span>
          <Badge tone={s.database.original_unchanged ? "good" : "bad"}>{s.database.original_unchanged ? "Unchanged" : "Changed!"}</Badge>
        </li>
        <li className="flex items-start justify-between gap-3">
          <span className="flex items-center gap-2 text-ink-soft"><Cpu className="h-4 w-4" />Language model</span>
          <Badge tone={s.model.available ? "good" : "warn"}>{s.model.available ? s.model.model : "Fallback only"}</Badge>
        </li>
        <li className="flex items-start justify-between gap-3">
          <span className="flex items-center gap-2 text-ink-soft"><Activity className="h-4 w-4" />Failed sign-ins (24h)</span>
          <span className="tabular-nums text-ink">{s.failed_logins_24h}</span>
        </li>
        <li className="flex items-start justify-between gap-3">
          <span className="flex items-center gap-2 text-ink-soft"><Users className="h-4 w-4" />Active accounts</span>
          <span className="text-right text-xs text-ink">
            {Object.entries(s.accounts).map(([r, n]) => `${r} ${n}`).join(" · ") || "—"}
          </span>
        </li>
      </ul>
      <p className="mt-4 break-all text-xs text-ink-muted">{s.database.tables} tables · engine mode “{s.nl_engine}” · {s.imports} committed import(s)</p>
    </Card>
  );
}

export default function Dashboard() {
  useDocumentTitle("Dashboard");
  const { user } = useAuth();
  const { data, error, loading } = useApi<DashboardData>("/api/dashboard");
  if (!user) return null;
  const firstName = user.full_name.split(" ")[0];

  return (
    <>
      <PageHeader
        title={data?.title ?? "Dashboard"}
        description={
          <>Welcome back, {firstName}. Signed in as <strong>{ROLE_LABEL[user.role]}</strong>.
            {data?.data_period && <> Data covers {data.data_period.from} to {data.data_period.to}.</>}</>
        }
      />
      {error && <Alert tone="bad" title="Dashboard unavailable">{error.message}</Alert>}
      {loading && !data && (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-24" />)}</div>
      )}
      {data && (
        <div className="space-y-6">
          {data.dataset && (
            <Alert tone="info" title="De-identified analytical access">
              You can read {data.dataset.tables} of {data.dataset.total_tables} tables ({data.dataset.rows.toLocaleString()} rows).
              Names, dates of birth and free-text fields are removed from every result.
            </Alert>
          )}
          <div className="grid grid-cols-2 gap-3 sm:gap-4 lg:grid-cols-4">
            {data.metrics.map((m) => <StatTile key={m.id} m={m} />)}
          </div>
          <div className="grid gap-6 xl:grid-cols-3">
            <div className={cx("grid gap-6 md:grid-cols-2", data.system ? "xl:col-span-2" : "xl:col-span-3 xl:grid-cols-2")}>
              {data.charts.map((c) => <ChartCard key={c.id} result={c} />)}
            </div>
            {data.system && (
              <div className="space-y-6">
                <SystemPanel s={data.system} />
                <Card title="Recent audit events" actions={<Link to="/audit" className="text-xs font-medium text-brand hover:underline">View all</Link>}>
                  <ul className="divide-y divide-line text-sm">
                    {data.recent_audit?.map((a) => (
                      <li key={a.id} className="flex items-center justify-between gap-2 py-2">
                        <span className="min-w-0 truncate"><span className="font-medium text-ink">{a.action}</span> <span className="text-ink-muted">{a.actor_email ?? "system"}</span></span>
                        <Badge tone={a.outcome === "success" ? "good" : a.outcome === "denied" || a.outcome === "failed" ? "bad" : "neutral"}>{a.outcome}</Badge>
                      </li>
                    ))}
                  </ul>
                </Card>
              </div>
            )}
          </div>
          {data.table && <ChartCard result={data.table} />}
          <div className="grid gap-6 lg:grid-cols-2">
            <Card title="Quick actions">
              <div className="grid gap-2 sm:grid-cols-3 lg:grid-cols-1 xl:grid-cols-3">
                {SHORTCUTS[user.role].map(({ to, label, icon: Icon }) => (
                  <Link key={to} to={to} className="group flex items-center justify-between gap-2 rounded-lg border border-line px-3 py-3 text-sm font-medium text-ink hover:border-brand hover:bg-brand-soft/40 focus-ring">
                    <span className="flex items-center gap-2"><Icon className="h-4 w-4 text-brand" />{label}</span>
                    <ArrowRight className="h-4 w-4 text-ink-muted group-hover:text-brand" />
                  </Link>
                ))}
              </div>
            </Card>
            <Card title="Your recent questions" actions={<Link to="/history" className="text-xs font-medium text-brand hover:underline">History</Link>}>
              {data.recent_queries.length === 0 ? (
                <p className="text-sm text-ink-muted">No questions yet. <Link to="/query-studio" className="text-brand hover:underline">Ask your first one</Link>.</p>
              ) : (
                <ul className="divide-y divide-line text-sm">
                  {data.recent_queries.map((q) => (
                    <li key={q.id} className="flex items-center justify-between gap-3 py-2">
                      <span className="min-w-0 truncate text-ink">{q.question}</span>
                      <span className="flex shrink-0 items-center gap-2 text-xs text-ink-muted">
                        {formatDateTime(q.created_at)}
                        <Badge tone={q.status === "success" ? "good" : "warn"}>{q.status === "success" ? `${q.row_count ?? 0} rows` : q.status.replace("_", " ")}</Badge>
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          </div>
        </div>
      )}
    </>
  );
}
