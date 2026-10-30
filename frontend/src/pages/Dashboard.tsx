import { Activity, ArrowRight, Cpu, Database, Lock, Mail, ShieldCheck, Upload, Users } from "lucide-react";
import { Link, useLocation } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { ChartCard, type AnalysisResult } from "../components/charts";
import { Alert, Badge, Card, PageHeader, Skeleton, cx } from "../components/ui";
import { VizChart } from "../components/viz";
import { formatDateTime, formatNumber } from "../lib/format";
import { useApi, useDocumentTitle } from "../lib/hooks";
import { PAGE_DEFS, pageLabel } from "../lib/pages";

interface MetricResult { id: string; title: string; unit: string; description: string; status: string; value: number | null; message?: string }
interface ActivityItem { id: number; ts: string; actor_email: string | null; action: string; outcome: string; target: string | null }
interface DashboardData {
  role: string; title: string; metrics: MetricResult[]; charts: AnalysisResult[]; table: AnalysisResult | null;
  data_period: { from: string; to: string; source: string } | null;
  my_activity: { by_status: Record<string, number>; avg_duration_ms: number | null; by_engine: Record<string, number> };
  recent_queries: { id: number; question: string; status: string; created_at: string; row_count: number | null }[];
  dataset?: { tables: number; rows: number; total_tables: number };
  system?: any; recent_audit?: ActivityItem[]; recent_admin_activity?: ActivityItem[];
  invitations?: Record<string, number>; imports?: Record<string, number>;
}

export function StatTile({ m }: { m: MetricResult }) {
  return (
    <div className="card min-w-0 p-4">
      <p className="truncate text-xs font-medium uppercase tracking-wide text-ink-muted" title={m.title}>{m.title}</p>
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

function ActivityList({ items }: { items: ActivityItem[] }) {
  if (!items.length) return <p className="text-sm text-ink-muted">No activity yet.</p>;
  return (
    <ul className="divide-y divide-line text-sm">
      {items.map((a) => (
        <li key={a.id} className="flex items-center justify-between gap-2 py-2">
          <span className="min-w-0 truncate"><span className="font-medium text-ink">{a.action.replace(/_/g, " ").toLowerCase()}</span>{" "}
            <span className="text-ink-muted">{a.actor_email ?? "system"}{a.target ? ` → ${a.target}` : ""}</span></span>
          <Badge tone={a.outcome === "success" ? "good" : ["denied", "failed", "rejected"].includes(a.outcome) ? "bad" : "neutral"}>{a.outcome}</Badge>
        </li>
      ))}
    </ul>
  );
}

function AdminPanels({ data }: { data: DashboardData }) {
  const s = data.system;
  const ok = s.database.available && s.database.connectivity === "ok";
  const roleRows = Object.entries(s.accounts as Record<string, number>).sort((a, b) => b[1] - a[1]);
  const active = roleRows.reduce((n, [, c]) => n + c, 0);
  const inv = data.invitations ?? {};
  const imp = data.imports ?? {};
  return (
    <>
      <div className="grid grid-cols-2 gap-3 sm:gap-4 lg:grid-cols-4">
        <div className="card p-4"><p className="text-xs font-medium uppercase tracking-wide text-ink-muted">Active employee accounts</p>
          <p className="mt-2 text-2xl font-semibold tabular-nums">{active}</p></div>
        <div className="card p-4"><p className="text-xs font-medium uppercase tracking-wide text-ink-muted">Pending invitations</p>
          <p className="mt-2 text-2xl font-semibold tabular-nums">{inv.pending ?? 0}</p>
          <p className="mt-1 text-xs text-ink-muted">{inv.accepted ?? 0} accepted · {inv.expired ?? 0} expired</p></div>
        <div className="card p-4"><p className="text-xs font-medium uppercase tracking-wide text-ink-muted">Failed sign-ins (24h)</p>
          <p className={cx("mt-2 text-2xl font-semibold tabular-nums", s.failed_logins_24h > 0 && "text-warn")}>{s.failed_logins_24h}</p></div>
        <div className="card p-4"><p className="text-xs font-medium uppercase tracking-wide text-ink-muted">Imports committed</p>
          <p className="mt-2 text-2xl font-semibold tabular-nums">{imp.committed ?? 0}</p>
          <p className="mt-1 text-xs text-ink-muted">{imp.failed ?? 0} failed · {(imp.uploaded ?? 0) + (imp.previewed ?? 0)} in progress</p></div>
      </div>
      <div className="grid gap-6 lg:grid-cols-3">
        <Card title="System status" subtitle="Live checks from the backend">
          <ul className="space-y-3 text-sm">
            <li className="flex items-start justify-between gap-3"><span className="flex items-center gap-2 text-ink-soft"><Database className="h-4 w-4" />Hospital database</span>
              <Badge tone={ok ? "good" : "bad"}>{ok ? "Connected" : "Unavailable"}</Badge></li>
            <li className="flex items-start justify-between gap-3"><span className="flex items-center gap-2 text-ink-soft"><ShieldCheck className="h-4 w-4" />Original database integrity</span>
              <Badge tone={s.database.original_unchanged ? "good" : "bad"}>{s.database.original_unchanged ? "Unchanged" : "Changed!"}</Badge></li>
            <li className="flex items-start justify-between gap-3"><span className="flex items-center gap-2 text-ink-soft"><Cpu className="h-4 w-4" />Language model</span>
              <Badge tone={s.model.available ? "good" : "warn"}>{s.model.available ? s.model.model : "Rule engine only"}</Badge></li>
            <li className="flex items-start justify-between gap-3"><span className="flex items-center gap-2 text-ink-soft"><Upload className="h-4 w-4" />Imports</span>
              <span className="tabular-nums">{s.imports} committed</span></li>
          </ul>
          <p className="mt-4 text-xs text-ink-muted">{s.database.tables} tables · engine mode “{s.nl_engine}”</p>
        </Card>
        <Card title="Role distribution" subtitle="Active accounts by role">
          {roleRows.length ? <VizChart columns={["role", "accounts"]} rows={roleRows} type="hbar" height={180} /> : <p className="text-sm text-ink-muted">No accounts.</p>}
        </Card>
        <Card title="Recent administrative activity" actions={<Link to="/audit" className="text-xs font-medium text-brand hover:underline">Audit trail</Link>}>
          <ActivityList items={data.recent_admin_activity ?? []} />
        </Card>
      </div>
      <Card title="Recent audit events" actions={<Link to="/audit" className="text-xs font-medium text-brand hover:underline">View all</Link>}>
        <ActivityList items={data.recent_audit ?? []} />
      </Card>
    </>
  );
}

export default function Dashboard() {
  const { user, pages } = useAuth();
  const location = useLocation() as { state?: { passwordChanged?: boolean } };
  const { data, error, loading } = useApi<DashboardData>("/api/dashboard");
  useDocumentTitle(user ? pageLabel(user.role, "dashboard") : "Dashboard");
  if (!user) return null;
  const firstName = user.full_name.split(" ")[0];
  const shortcuts = pages.filter((p) => !["dashboard", "settings", "history"].includes(p)).slice(0, 6);

  return (
    <>
      <PageHeader
        title={data?.title ?? pageLabel(user.role, "dashboard")}
        description={
          <>Welcome back, {firstName}. Signed in as <strong>{user.role_label}</strong>.
            {data?.data_period && <> Data covers {data.data_period.from} to {data.data_period.to}.</>}</>
        }
      />
      {location.state?.passwordChanged && <Alert tone="good" className="mb-4">Your password was changed. Your workspace is unlocked.</Alert>}
      {error && <Alert tone="bad" title="Dashboard unavailable">{error.message}</Alert>}
      {loading && !data && (
        <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-24" />)}</div>
      )}
      {data && (
        <div className="space-y-6">
          {data.dataset && (
            <Alert tone="info" title="De-identified analytical access">
              You can read {data.dataset.tables} of {data.dataset.total_tables} tables ({data.dataset.rows.toLocaleString()} rows).
              Names, dates of birth and free-text fields are removed from every result by the server.
            </Alert>
          )}
          {data.system && <AdminPanels data={data} />}
          <div className="grid grid-cols-2 gap-3 sm:gap-4 lg:grid-cols-4">
            {data.metrics.map((m) => <StatTile key={m.id} m={m} />)}
          </div>
          <div className="grid gap-6 md:grid-cols-2">
            {data.charts.map((c) => <ChartCard key={c.id} result={c} />)}
          </div>
          {data.table && <ChartCard result={data.table} />}
          <div className="grid gap-6 lg:grid-cols-2">
            <Card title="Your workspace">
              <div className="grid gap-2 sm:grid-cols-2">
                {shortcuts.map((p) => {
                  const Icon = PAGE_DEFS[p]?.icon ?? Activity;
                  return (
                    <Link key={p} to={PAGE_DEFS[p].path} className="group flex items-center justify-between gap-2 rounded-lg border border-line px-3 py-3 text-sm font-medium text-ink hover:border-brand hover:bg-brand-soft/40 focus-ring">
                      <span className="flex min-w-0 items-center gap-2"><Icon className="h-4 w-4 shrink-0 text-brand" /><span className="truncate">{pageLabel(user.role, p)}</span></span>
                      <ArrowRight className="h-4 w-4 shrink-0 text-ink-muted group-hover:text-brand" />
                    </Link>
                  );
                })}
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
                        <span className="hidden sm:inline">{formatDateTime(q.created_at)}</span>
                        <Badge tone={q.status === "success" ? "good" : "warn"}>{q.status === "success" ? `${q.row_count ?? 0} rows` : q.status.replace("_", " ")}</Badge>
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          </div>
          {user.role === "ADMIN" && <p className="flex items-center gap-1.5 text-xs text-ink-muted"><Mail className="h-3.5 w-3.5" /><Users className="h-3.5 w-3.5" />New employees are onboarded from Users & Roles → Employee invitations.</p>}
        </div>
      )}
    </>
  );
}
