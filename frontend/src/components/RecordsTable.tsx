// Paginated, searchable, sortable, filterable record browser for one table. Used by the Data
// Explorer and by every role workspace page. The backend enforces table/column/row access;
// restricted columns are never sent, so they cannot be shown, sorted, filtered or searched.
import { ArrowDown, ArrowUp, ChevronLeft, ChevronRight, EyeOff, Search } from "lucide-react";
import { useEffect, useState } from "react";
import { qs } from "../api/client";
import { useApi, useDebounced } from "../lib/hooks";
import { sortOptions, sortValues } from "../lib/options";
import { Alert, Button, Select, cx, formatCell } from "./ui";

export interface Column {
  name: string; type: string; nullable: boolean; key_hint: string | null;
  references: { table: string; column: string } | null; is_date: boolean; null_count: number | null; values: string[] | null;
}
export interface TableDetail {
  name: string; group: string; row_count: number; primary_key: string | null; columns: Column[]; hidden_column_count: number;
  row_filtered: boolean; patient_scoped?: boolean; referenced_by: { from_table: string; from_column: string; to_column: string }[];
}

const OPS = [
  { value: "eq", label: "equals" }, { value: "contains", label: "contains" }, { value: "neq", label: "not equal" },
  { value: "gt", label: ">" }, { value: "lt", label: "<" }, { value: "is_null", label: "is empty" }, { value: "not_null", label: "is not empty" },
];

export function RecordsTable({ detail, pageSize }: { detail: TableDetail; pageSize: number }) {
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState<{ col: string; dir: "asc" | "desc" } | null>(null);
  const [filter, setFilter] = useState({ column: "", op: "eq", value: "" });
  const [applied, setApplied] = useState(filter);
  const q = useDebounced(search, 350);
  useEffect(() => setPage(1), [q, applied, sort, detail.name]);
  useEffect(() => { setSort(null); setSearch(""); const f = { column: "", op: "eq", value: "" }; setFilter(f); setApplied(f); }, [detail.name]);
  const needsValue = !["is_null", "not_null"].includes(applied.op);
  const url = `/api/explorer/tables/${detail.name}/rows${qs({
    page, page_size: pageSize, search: q, sort: sort?.col, direction: sort?.dir,
    filter_column: applied.column && (!needsValue || applied.value) ? applied.column : undefined,
    filter_op: applied.column ? applied.op : undefined, filter_value: applied.column && needsValue ? applied.value : undefined,
  })}`;
  const { data, loading, error } = useApi<{ columns: string[]; rows: unknown[][]; total: number; hidden_column_count: number }>(url);
  const pages = data ? Math.max(1, Math.ceil(data.total / pageSize)) : 1;
  const filterCol = detail.columns.find((c) => c.name === filter.column);
  const columnOptions = sortOptions(detail.columns.map((c) => ({ value: c.name, label: c.name })));

  return (
    <div className="min-w-0 space-y-3">
      <div className="flex flex-wrap items-end gap-2">
        <div className="relative min-w-[12rem] flex-1">
          <label htmlFor={`rec-search-${detail.name}`} className="label">Search text columns</label>
          <Search className="pointer-events-none absolute bottom-2.5 left-3 h-4 w-4 text-ink-muted" aria-hidden />
          <input id={`rec-search-${detail.name}`} className="input pl-9" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search…" />
        </div>
        <Select label="Filter column" value={filter.column} onChange={(e) => setFilter({ ...filter, column: e.target.value, value: "" })} className="w-full sm:w-44">
          <option value="">No filter</option>
          {columnOptions.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
        </Select>
        {filter.column && (
          <>
            <Select label="Condition" value={filter.op} onChange={(e) => setFilter({ ...filter, op: e.target.value })} className="w-full sm:w-36">
              {OPS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </Select>
            {!["is_null", "not_null"].includes(filter.op) && (filterCol?.values ? (
              <Select label="Value" value={filter.value} onChange={(e) => setFilter({ ...filter, value: e.target.value })} className="w-full sm:w-44">
                <option value="">Choose…</option>
                {sortValues(filterCol.values).map((v) => <option key={v} value={v}>{v}</option>)}
              </Select>
            ) : (
              <div className="w-full sm:w-44">
                <label htmlFor={`filter-value-${detail.name}`} className="label">Value</label>
                <input id={`filter-value-${detail.name}`} className="input" value={filter.value} onChange={(e) => setFilter({ ...filter, value: e.target.value })} />
              </div>
            ))}
          </>
        )}
        <Button variant="secondary" onClick={() => setApplied(filter)}>Apply</Button>
        {applied.column && <Button variant="ghost" onClick={() => { const f = { column: "", op: "eq", value: "" }; setFilter(f); setApplied(f); }}>Clear</Button>}
      </div>
      {(detail.hidden_column_count > 0 || detail.row_filtered) && (
        <p className="flex items-center gap-1.5 text-xs text-ink-muted">
          <EyeOff className="h-3.5 w-3.5" aria-hidden />
          {detail.hidden_column_count > 0 && `${detail.hidden_column_count} column${detail.hidden_column_count === 1 ? " is" : "s are"} hidden for your role. `}
          {detail.patient_scoped ? "Only patients in your care are included (assignments, appointments, emergency cases and authorised referrals). "
            : detail.row_filtered && "Only the rows your role may see are included."}
        </p>
      )}
      {error && <Alert tone="bad">{error.message}</Alert>}
      <div className="relative overflow-auto rounded-lg border border-line" style={{ maxHeight: "32rem" }}>
        {loading && <div className="absolute inset-x-0 top-0 h-0.5 animate-pulse bg-brand" aria-hidden />}
        <table className="min-w-full border-collapse text-sm">
          <thead className="sticky top-0 z-10">
            <tr>
              {(data?.columns ?? detail.columns.map((c) => c.name)).map((c) => (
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
                {r.map((v, j) => <td key={j} className={cx("td max-w-[22rem] truncate", typeof v === "number" && "text-right tabular-nums")} title={v == null ? "" : String(v)}>{v === null ? <span className="text-ink-muted">—</span> : formatCell(v)}</td>)}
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
