import { ArrowDown, ArrowUp, ChevronLeft, ChevronRight, Database, KeyRound, Link2, Lock, Search, TriangleAlert } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { qs } from "../api/client";
import { Alert, Badge, Button, Card, EmptyState, PageHeader, Select, Spinner, Tabs, cx, formatCell } from "../components/ui";
import { useApi, useDebounced, useDocumentTitle } from "../lib/hooks";

interface TableSummary { name: string; group: string; row_count: number; column_count: number; restricted_columns: string[]; has_quality_notes: boolean }
interface Column { name: string; type: string; nullable: boolean; key_hint: string | null; references: { table: string; column: string } | null;
  is_date: boolean; restricted: boolean; null_count: number | null; values: string[] | null }
interface TableDetail { name: string; group: string; row_count: number; primary_key: string | null; columns: Column[];
  referenced_by: { from_table: string; from_column: string; to_column: string }[]; quality_notes: string[] }

const OPS = [
  { value: "eq", label: "equals" }, { value: "contains", label: "contains" }, { value: "neq", label: "not equal" },
  { value: "gt", label: ">" }, { value: "lt", label: "<" }, { value: "is_null", label: "is empty" }, { value: "not_null", label: "is not empty" },
];

function Records({ detail, pageSize }: { detail: TableDetail; pageSize: number }) {
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState<{ col: string; dir: "asc" | "desc" } | null>(null);
  const [filter, setFilter] = useState({ column: "", op: "eq", value: "" });
  const [applied, setApplied] = useState(filter);
  const q = useDebounced(search, 350);
  useEffect(() => setPage(1), [q, applied, sort, detail.name]);
  const needsValue = !["is_null", "not_null"].includes(applied.op);
  const url = `/api/explorer/tables/${detail.name}/rows${qs({
    page, page_size: pageSize, search: q, sort: sort?.col, direction: sort?.dir,
    filter_column: applied.column && (!needsValue || applied.value) ? applied.column : undefined,
    filter_op: applied.column ? applied.op : undefined, filter_value: applied.column && needsValue ? applied.value : undefined,
  })}`;
  const { data, loading, error } = useApi<{ columns: string[]; rows: unknown[][]; total: number; restricted_columns: string[] }>(url);
  const visible = detail.columns.filter((c) => !c.restricted);
  const pages = data ? Math.max(1, Math.ceil(data.total / pageSize)) : 1;
  const filterCol = visible.find((c) => c.name === filter.column);

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-2">
        <div className="relative min-w-[12rem] flex-1">
          <label htmlFor="rec-search" className="label">Search text columns</label>
          <Search className="pointer-events-none absolute bottom-2.5 left-3 h-4 w-4 text-ink-muted" aria-hidden />
          <input id="rec-search" className="input pl-9" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search…" />
        </div>
        <Select label="Filter column" value={filter.column} onChange={(e) => setFilter({ ...filter, column: e.target.value, value: "" })} className="w-44">
          <option value="">No filter</option>
          {visible.map((c) => <option key={c.name} value={c.name}>{c.name}</option>)}
        </Select>
        {filter.column && (
          <>
            <Select label="Condition" value={filter.op} onChange={(e) => setFilter({ ...filter, op: e.target.value })} className="w-36">
              {OPS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </Select>
            {!["is_null", "not_null"].includes(filter.op) && (filterCol?.values ? (
              <Select label="Value" value={filter.value} onChange={(e) => setFilter({ ...filter, value: e.target.value })} className="w-44">
                <option value="">Choose…</option>
                {filterCol.values.map((v) => <option key={v} value={v}>{v}</option>)}
              </Select>
            ) : (
              <div className="w-44">
                <label htmlFor="filter-value" className="label">Value</label>
                <input id="filter-value" className="input" value={filter.value} onChange={(e) => setFilter({ ...filter, value: e.target.value })} />
              </div>
            ))}
          </>
        )}
        <Button variant="secondary" onClick={() => setApplied(filter)}>Apply</Button>
        {applied.column && <Button variant="ghost" onClick={() => { const f = { column: "", op: "eq", value: "" }; setFilter(f); setApplied(f); }}>Clear</Button>}
      </div>
      {data?.restricted_columns.length ? (
        <p className="flex items-center gap-1.5 text-xs text-ink-muted"><Lock className="h-3.5 w-3.5" />Hidden for your role: {data.restricted_columns.join(", ")}</p>
      ) : null}
      {error && <Alert tone="bad">{error.message}</Alert>}
      <div className="relative overflow-auto rounded-lg border border-line" style={{ maxHeight: "32rem" }}>
        {loading && <div className="absolute inset-x-0 top-0 h-0.5 animate-pulse bg-brand" aria-hidden />}
        <table className="min-w-full border-collapse text-sm">
          <thead className="sticky top-0 z-10">
            <tr>
              {(data?.columns ?? visible.map((c) => c.name)).map((c) => (
                <th key={c} scope="col" className="th p-0" aria-sort={sort?.col === c ? (sort.dir === "asc" ? "ascending" : "descending") : "none"}>
                  <button className="flex w-full items-center gap-1 px-3 py-2 uppercase hover:text-ink focus-ring"
                    onClick={() => setSort(sort?.col === c && sort.dir === "asc" ? { col: c, dir: "desc" } : { col: c, dir: "asc" })}>
                    {c}
                    {sort?.col === c && (sort.dir === "asc" ? <ArrowUp className="h-3 w-3" /> : <ArrowDown className="h-3 w-3" />)}
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data?.rows.map((r, i) => (
              <tr key={i} className="hover:bg-raised/60">
                {r.map((v, j) => <td key={j} className={cx("td", typeof v === "number" && "text-right tabular-nums")}>{v === null ? <span className="text-ink-muted">—</span> : formatCell(v)}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
        {data && data.rows.length === 0 && <p className="py-8 text-center text-sm text-ink-muted">No records match.</p>}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-ink-soft">
        <span>{data ? `${data.total.toLocaleString()} matching record${data.total === 1 ? "" : "s"}` : "…"}</span>
        <div className="flex items-center gap-2">
          <Button variant="secondary" size="sm" icon={ChevronLeft} disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>Prev</Button>
          <span className="tabular-nums">Page {page} of {pages}</span>
          <Button variant="secondary" size="sm" disabled={page >= pages} onClick={() => setPage((p) => p + 1)}>Next<ChevronRight className="h-4 w-4" /></Button>
        </div>
      </div>
    </div>
  );
}

function Schema({ detail, onOpen }: { detail: TableDetail; onOpen: (t: string) => void }) {
  return (
    <div className="space-y-4">
      <div className="overflow-x-auto rounded-lg border border-line">
        <table className="min-w-full text-sm">
          <thead><tr>{["Column", "Type", "Key", "Nulls", "Values / relationship"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
          <tbody>
            {detail.columns.map((c) => (
              <tr key={c.name}>
                <td className="td font-mono text-xs">{c.name}{c.restricted && <Badge tone="warn" className="ml-2"><Lock className="h-3 w-3" />restricted</Badge>}</td>
                <td className="td text-xs">{c.type}{c.is_date && <span className="text-ink-muted"> · date text</span>}</td>
                <td className="td text-xs">{c.key_hint === "Primary key" ? <Badge tone="brand"><KeyRound className="h-3 w-3" />PK</Badge> : c.key_hint ? <Badge>FK candidate</Badge> : ""}</td>
                <td className="td text-xs tabular-nums">{c.null_count === null ? "—" : c.null_count.toLocaleString()}</td>
                <td className="td whitespace-normal text-xs">
                  {c.references ? (
                    <button className="inline-flex items-center gap-1 text-brand hover:underline focus-ring rounded" onClick={() => onOpen(c.references!.table)}>
                      <Link2 className="h-3 w-3" />{c.references.table}.{c.references.column}
                    </button>
                  ) : c.values ? <span className="text-ink-soft">{c.values.join(" · ")}</span> : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {detail.referenced_by.length > 0 && (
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
  useDocumentTitle("Data Explorer");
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
      <PageHeader icon={Database} title="Data Explorer"
        description={<>Browse the hospital database. {tables.data && <>You can access {tables.data.tables.length} tables{tables.data.hidden_table_count > 0 && ` (${tables.data.hidden_table_count} hidden for your role)`}. Source: {tables.data.source}.</>}</>} />
      {tables.error && <Alert tone="bad">{tables.error.message}</Alert>}
      <div className="grid gap-6 lg:grid-cols-[16rem_1fr]">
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
                      {t.restricted_columns.length > 0 && <Lock className="h-3 w-3" aria-label="Some columns restricted" />}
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
              {tab === "records" ? <Records detail={detail.data} pageSize={settings.data?.settings.page_size ?? 25} /> : <Schema detail={detail.data} onOpen={open} />}
            </Card>
          )}
        </div>
      </div>
    </>
  );
}
