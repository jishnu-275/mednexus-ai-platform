import { ChevronDown, ChevronLeft, ChevronRight, Copy, Search, ShieldAlert, ShieldCheck } from "lucide-react";
import { Fragment, useState } from "react";
import { qs } from "../api/client";
import { Alert, Badge, Button, Card, PageHeader, Select, Spinner, cx } from "../components/ui";
import { formatDateTime, humanize } from "../lib/format";
import { useApi, useDebounced, useDocumentTitle } from "../lib/hooks";
import { sortValues } from "../lib/options";

interface Event { id: number; ts: string; actor_email: string | null; actor_role: string | null; action: string; target: string | null;
  outcome: string; ip: string | null; details: Record<string, unknown>; description: string }
const PAGE = 50;
const tone = (o: string) => (o === "success" ? "good" : ["failed", "denied", "rejected", "locked", "blocked"].includes(o) ? "bad"
  : ["not_answered", "clarification"].includes(o) ? "warn" : "neutral");

function DetailValue({ v }: { v: unknown }) {
  if (v === null || v === undefined || v === "") return <span className="text-ink-muted">—</span>;
  if (Array.isArray(v)) return <>{v.map(String).join(", ") || "—"}</>;
  if (typeof v === "object") {
    return (
      <dl className="grid grid-cols-[auto_1fr] gap-x-3">
        {Object.entries(v as Record<string, unknown>).map(([k, x]) => (
          <Fragment key={k}><dt className="text-ink-muted">{humanize(k)}</dt><dd className="break-all"><DetailValue v={x} /></dd></Fragment>
        ))}
      </dl>
    );
  }
  return <>{String(v)}</>;
}

export default function Audit() {
  useDocumentTitle("Audit trail");
  const [action, setAction] = useState("");
  const [outcome, setOutcome] = useState("");
  const [role, setRole] = useState("");
  const [actor, setActor] = useState("");
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState<number | null>(null);
  const [copied, setCopied] = useState<number | null>(null);
  const a = useDebounced(actor);
  const q = useDebounced(search);
  const { data, loading, error } = useApi<{ total: number; items: Event[]; actions: string[]; outcomes: string[]; integrity: { valid: boolean; records: number; broken_at_id: number | null } }>(
    `/api/audit${qs({ action, outcome, role, actor: a, q, limit: PAGE, offset })}`);
  const reset = () => setOffset(0);

  return (
    <>
      <PageHeader icon={ShieldCheck} title="Audit trail"
        description="Append-only, hash-chained record of sign-ins, queries, exports, role changes, invitations, imports and denied access attempts." />
      {data?.integrity && (data.integrity.valid ? (
        <Alert tone="good" title="Integrity verified" className="mb-4">All {data.integrity.records.toLocaleString()} records match their hash chain; none have been altered or removed.</Alert>
      ) : (
        <Alert tone="bad" title="Integrity check failed" className="mb-4">The hash chain breaks at record #{data.integrity.broken_at_id}. Investigate immediately.</Alert>
      ))}
      <Card>
        <div className="mb-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          <div className="relative">
            <label htmlFor="audit-q" className="label">Search</label>
            <Search className="pointer-events-none absolute bottom-2.5 left-3 h-4 w-4 text-ink-muted" aria-hidden />
            <input id="audit-q" className="input pl-9" placeholder="Action, target, details" value={search} onChange={(e) => { setSearch(e.target.value); reset(); }} />
          </div>
          <Select label="Action" value={action} onChange={(e) => { setAction(e.target.value); reset(); }}>
            <option value="">All actions</option>{sortValues(data?.actions ?? []).map((x) => <option key={x} value={x}>{humanize(x.toLowerCase())}</option>)}
          </Select>
          <Select label="Outcome" value={outcome} onChange={(e) => { setOutcome(e.target.value); reset(); }}>
            <option value="">Any</option>{sortValues(data?.outcomes ?? []).map((x) => <option key={x} value={x}>{x}</option>)}
          </Select>
          <Select label="Actor role" value={role} onChange={(e) => { setRole(e.target.value); reset(); }}>
            <option value="">Any</option>{["ADMIN", "ANALYST", "DOCTOR", "NURSE", "STAFF"].map((x) => <option key={x} value={x}>{x}</option>)}
          </Select>
          <div><label htmlFor="actor" className="label">Actor email</label>
            <input id="actor" className="input" value={actor} onChange={(e) => { setActor(e.target.value); reset(); }} /></div>
        </div>
        {error && <Alert tone="bad">{error.message}</Alert>}
        {loading && !data ? <Spinner /> : (
          <div className="overflow-x-auto rounded-lg border border-line">
            <table className="min-w-full text-sm">
              <thead><tr>{["", "Time", "Event", "Actor", "Outcome"].map((h, i) => <th key={i} className="th">{h}</th>)}</tr></thead>
              <tbody>
                {data?.items.map((e) => (
                  <Fragment key={e.id}>
                    <tr className={cx("cursor-pointer align-top hover:bg-raised/60", open === e.id && "bg-raised/60")}
                      onClick={() => setOpen(open === e.id ? null : e.id)}>
                      <td className="td w-8">
                        <button aria-expanded={open === e.id} aria-label={`Details for event ${e.id}`} className="rounded focus-ring"
                          onClick={(ev) => { ev.stopPropagation(); setOpen(open === e.id ? null : e.id); }}>
                          {open === e.id ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
                        </button>
                      </td>
                      <td className="td text-xs">{formatDateTime(e.ts)}</td>
                      <td className="td whitespace-normal">
                        <p className="text-ink">{e.description}</p>
                        <p className="font-mono text-[11px] text-ink-muted">{e.action}</p>
                      </td>
                      <td className="td text-xs">{e.actor_email ?? "—"}{e.actor_role && <span className="block text-ink-muted">{e.actor_role}</span>}</td>
                      <td className="td"><Badge tone={tone(e.outcome)}>{e.outcome === "denied" && <ShieldAlert className="h-3 w-3" />}{e.outcome}</Badge></td>
                    </tr>
                    {open === e.id && (
                      <tr>
                        <td />
                        <td colSpan={4} className="border-b border-line px-3 pb-3 pt-1 text-xs">
                          <div className="grid gap-3 rounded-lg bg-raised p-3 md:grid-cols-[1fr_auto]">
                            <DetailValue v={{ event_id: e.id, timestamp: e.ts, target: e.target, ip_address: e.ip, ...e.details }} />
                            <Button size="sm" variant="ghost" icon={Copy} onClick={() => {
                              navigator.clipboard?.writeText(JSON.stringify({ ...e, description: undefined }, null, 2));
                              setCopied(e.id);
                            }}>{copied === e.id ? "Copied" : "Copy JSON"}</Button>
                          </div>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                ))}
              </tbody>
            </table>
            {data?.items.length === 0 && <p className="py-8 text-center text-sm text-ink-muted">No events match.</p>}
          </div>
        )}
        {data && data.total > PAGE && (
          <div className="mt-3 flex items-center justify-end gap-2 text-sm">
            <Button variant="secondary" size="sm" icon={ChevronLeft} disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Prev</Button>
            <span className="tabular-nums text-ink-soft">{offset + 1}–{Math.min(offset + PAGE, data.total)} of {data.total.toLocaleString()}</span>
            <Button variant="secondary" size="sm" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>Next<ChevronRight className="h-4 w-4" /></Button>
          </div>
        )}
      </Card>
    </>
  );
}
