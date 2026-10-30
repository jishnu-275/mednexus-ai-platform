import { Database, EyeOff, KeyRound, Link2, TriangleAlert } from "lucide-react";
import { useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { RecordsTable, type TableDetail } from "../components/RecordsTable";
import { Alert, Badge, Card, EmptyState, PageHeader, Spinner, Tabs, cx } from "../components/ui";
import { useApi, useDocumentTitle } from "../lib/hooks";
import { pageLabel } from "../lib/pages";

interface TableSummary { name: string; group: string; row_count: number; column_count: number; hidden_column_count: number; has_quality_notes: boolean }

export function SchemaView({ detail, onOpen }: { detail: TableDetail; onOpen?: (t: string) => void }) {
  return (
    <div className="min-w-0 space-y-4">
      <div className="overflow-x-auto rounded-lg border border-line">
        <table className="min-w-full text-sm">
          <thead><tr>{["Column", "Type", "Key", "Nulls", "Values / relationship"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
          <tbody>
            {detail.columns.map((c) => (
              <tr key={c.name}>
                <td className="td font-mono text-xs">{c.name}</td>
                <td className="td text-xs">{c.type}{c.is_date && <span className="text-ink-muted"> · date text</span>}</td>
                <td className="td text-xs">{c.key_hint === "Primary key" ? <Badge tone="brand"><KeyRound className="h-3 w-3" />PK</Badge> : c.key_hint ? <Badge>FK candidate</Badge> : ""}</td>
                <td className="td text-xs tabular-nums">{c.null_count === null ? "—" : c.null_count.toLocaleString()}</td>
                <td className="td whitespace-normal text-xs">
                  {c.references ? (
                    onOpen ? (
                      <button className="inline-flex items-center gap-1 rounded text-brand hover:underline focus-ring" onClick={() => onOpen(c.references!.table)}>
                        <Link2 className="h-3 w-3" />{c.references.table}.{c.references.column}
                      </button>
                    ) : <span className="inline-flex items-center gap-1 text-ink-soft"><Link2 className="h-3 w-3" />{c.references.table}.{c.references.column}</span>
                  ) : c.values ? <span className="text-ink-soft">{c.values.join(" · ")}</span> : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {detail.hidden_column_count > 0 && (
        <p className="flex items-center gap-1.5 text-xs text-ink-muted"><EyeOff className="h-3.5 w-3.5" />
          {detail.hidden_column_count} restricted column{detail.hidden_column_count === 1 ? " is" : "s are"} not shown for your role.</p>
      )}
      {onOpen && detail.referenced_by.length > 0 && (
        <div>
          <h3 className="mb-2 text-sm font-semibold text-ink">Referenced by</h3>
          <div className="flex flex-wrap gap-2">
            {detail.referenced_by.map((r) => (
              <button key={`${r.from_table}.${r.from_column}`} onClick={() => onOpen(r.from_table)}
                className="rounded-md border border-line px-2 py-1 font-mono text-xs text-ink-soft hover:border-brand hover:text-brand focus-ring">
                {r.from_table}.{r.from_column}
              </button>
            ))}
          </div>
        </div>
      )}
      <p className="text-xs text-ink-muted">The supplied database declares no foreign-key constraints; relationships come from its schema dictionary and are verified against the data.</p>
    </div>
  );
}

export default function DataExplorer() {
  const { user } = useAuth();
  const title = user ? pageLabel(user.role, "explorer") : "Data Explorer";
  useDocumentTitle(title);
  const [params, setParams] = useSearchParams();
  const selected = params.get("table");
  const [filter, setFilter] = useState("");
  const [tab, setTab] = useState<"records" | "schema">("records");
  const tables = useApi<{ tables: TableSummary[]; hidden_table_count: number; source: string }>("/api/explorer/tables");
  const detail = useApi<TableDetail>(selected ? `/api/explorer/tables/${selected}` : null);
  const settings = useApi<any>("/api/settings");
  const open = (t: string) => setParams({ table: t });

  const groups = useMemo(() => {
    const m = new Map<string, TableSummary[]>();
    (tables.data?.tables ?? []).filter((t) => t.name.includes(filter.toLowerCase())).forEach((t) => {
      m.set(t.group, [...(m.get(t.group) ?? []), t]);
    });
    return [...m.entries()];
  }, [tables.data, filter]);

  return (
    <>
      <PageHeader icon={Database} title={title}
        description={<>Browse the hospital database. {tables.data && <>You can access {tables.data.tables.length} tables{tables.data.hidden_table_count > 0 && ` (${tables.data.hidden_table_count} not available to your role)`}. Source: {tables.data.source}.</>}</>} />
      {user?.role === "ANALYST" && (
        <Alert tone="info" className="mb-4" title="De-identified view">Names, dates of birth, free-text fields and example values are removed by the server before any data reaches you.</Alert>
      )}
      {tables.error && <Alert tone="bad">{tables.error.message}</Alert>}
      <div className="grid gap-6 lg:grid-cols-[16rem_minmax(0,1fr)]">
        <Card className="lg:sticky lg:top-0 lg:self-start">
          <label htmlFor="table-filter" className="sr-only">Filter tables</label>
          <input id="table-filter" className="input mb-3" placeholder="Filter tables…" value={filter} onChange={(e) => setFilter(e.target.value)} />
          {tables.loading && <Spinner />}
          <nav aria-label="Tables" className="max-h-[65vh] space-y-3 overflow-y-auto pr-1">
            {groups.map(([g, list]) => (
              <div key={g}>
                <p className="px-2 pb-1 text-[11px] font-semibold uppercase tracking-wider text-ink-muted">{g}</p>
                {list.map((t) => (
                  <button key={t.name} onClick={() => open(t.name)} aria-current={selected === t.name}
                    className={cx("flex w-full items-center justify-between gap-2 rounded-md px-2 py-1.5 text-left text-sm focus-ring",
                      selected === t.name ? "bg-brand-soft font-medium text-brand-strong" : "text-ink-soft hover:bg-raised hover:text-ink")}>
                    <span className="truncate font-mono text-xs">{t.name}</span>
                    <span className="flex shrink-0 items-center gap-1 text-[11px] tabular-nums text-ink-muted">
                      {t.has_quality_notes && <TriangleAlert className="h-3 w-3 text-warn" aria-label="Data-quality note" />}
                      {t.hidden_column_count > 0 && <EyeOff className="h-3 w-3" aria-label="Some columns hidden" />}
                      {t.row_count.toLocaleString()}
                    </span>
                  </button>
                ))}
              </div>
            ))}
          </nav>
        </Card>
        <div className="min-w-0">
          {!selected ? (
            <Card><EmptyState icon={Database} title="Select a table">Choose a table to view its records, columns and relationships.</EmptyState></Card>
          ) : detail.error ? (
            <Alert tone="bad">{detail.error.message}</Alert>
          ) : !detail.data ? (
            <Card><Spinner /></Card>
          ) : (
            <Card
              title={<span className="font-mono">{detail.data.name}</span>}
              subtitle={`${detail.data.group} · ${detail.data.row_count.toLocaleString()} rows · ${detail.data.columns.length} columns${detail.data.primary_key ? ` · key ${detail.data.primary_key}` : ""}`}
              actions={<Tabs label="Table view" value={tab} onChange={setTab} options={[{ value: "records", label: "Records" }, { value: "schema", label: "Schema & relationships" }]} />}
            >
              {detail.data.quality_notes.map((n) => <Alert key={n} tone="warn" title="Data-quality note" className="mb-3">{n}</Alert>)}
              {tab === "records" ? <RecordsTable detail={detail.data} pageSize={settings.data?.settings.page_size ?? 25} /> : <SchemaView detail={detail.data} onOpen={open} />}
            </Card>
          )}
        </div>
      </div>
    </>
  );
}
