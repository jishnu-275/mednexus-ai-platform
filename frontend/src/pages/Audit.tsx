import { ChevronLeft, ChevronRight, ShieldAlert, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { qs } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { Alert, Badge, Button, Card, PageHeader, Select, Spinner, Tabs } from "../components/ui";
import { formatDateTime } from "../lib/format";
import { useApi, useDebounced, useDocumentTitle } from "../lib/hooks";

interface Event { id: number; ts: string; actor_email: string | null; actor_role: string | null; action: string; target: string | null;
  outcome: string; ip: string | null; details: Record<string, unknown> }
const PAGE = 50;
const tone = (o: string) => (o === "success" ? "good" : ["failed", "denied", "rejected", "locked"].includes(o) ? "bad" : "neutral");

export default function Audit() {
  useDocumentTitle("Audit trail");
  const { can } = useAuth();
  const [scope, setScope] = useState<"mine" | "all">(can("audit.view_all") ? "all" : "mine");
  const [action, setAction] = useState("");
  const [outcome, setOutcome] = useState("");
  const [actor, setActor] = useState("");
  const [offset, setOffset] = useState(0);
  const a = useDebounced(actor);
  const { data, loading, error } = useApi<{ total: number; items: Event[]; actions: string[]; integrity?: { valid: boolean; records: number; broken_at_id: number | null } }>(
    `/api/audit${qs({ scope, action, outcome, actor: a, limit: PAGE, offset })}`);

  return (
    <>
      <PageHeader icon={ShieldCheck} title="Audit trail"
        description={can("audit.view_all")
          ? "Append-only record of authentication, administration, query, export and import events across all users."
          : "Your own security-relevant activity. Administrators can review the full audit trail."} />
      {data?.integrity && (
        data.integrity.valid ? (
          <Alert tone="good" title="Integrity verified" className="mb-4">
            All {data.integrity.records.toLocaleString()} records match their hash chain; none have been altered or removed.
          </Alert>
        ) : (
          <Alert tone="bad" title="Integrity check failed" className="mb-4">The hash chain breaks at record #{data.integrity.broken_at_id}. Investigate immediately.</Alert>
        )
      )}
      <Card>
        <div className="mb-4 flex flex-wrap items-end gap-3">
          {can("audit.view_all") && (
            <Tabs label="Scope" value={scope} onChange={(v) => { setScope(v); setOffset(0); }} options={[{ value: "all", label: "All users" }, { value: "mine", label: "My activity" }]} />
          )}
          <Select label="Action" value={action} onChange={(e) => { setAction(e.target.value); setOffset(0); }} className="w-48">
            <option value="">All actions</option>{data?.actions.map((x) => <option key={x}>{x}</option>)}
          </Select>
          <Select label="Outcome" value={outcome} onChange={(e) => { setOutcome(e.target.value); setOffset(0); }} className="w-36">
            <option value="">Any</option>{["success", "failed", "denied", "rejected", "locked", "cannot_answer", "error"].map((x) => <option key={x}>{x}</option>)}
          </Select>
          {scope === "all" && (
            <div className="w-56"><label htmlFor="actor" className="label">Actor email</label>
              <input id="actor" className="input" value={actor} onChange={(e) => { setActor(e.target.value); setOffset(0); }} /></div>
          )}
        </div>
        {error && <Alert tone="bad">{error.message}</Alert>}
        {loading && !data ? <Spinner /> : (
          <div className="overflow-x-auto rounded-lg border border-line">
            <table className="min-w-full text-sm">
              <thead><tr>{["Time", "Actor", "Action", "Target", "Outcome", "Details"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
              <tbody>
                {data?.items.map((e) => (
                  <tr key={e.id} className="align-top">
                    <td className="td text-xs">{formatDateTime(e.ts)}</td>
                    <td className="td text-xs">{e.actor_email ?? "—"}{e.actor_role && <span className="block text-ink-muted">{e.actor_role}</span>}</td>
                    <td className="td font-mono text-xs">{e.action}</td>
                    <td className="td text-xs text-ink-soft">{e.target ?? "—"}</td>
                    <td className="td"><Badge tone={tone(e.outcome)}>{e.outcome === "denied" && <ShieldAlert className="h-3 w-3" />}{e.outcome}</Badge></td>
                    <td className="td max-w-md whitespace-normal break-words font-mono text-[11px] text-ink-muted">
                      {Object.keys(e.details).length ? JSON.stringify(e.details) : "—"}
                    </td>
                  </tr>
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
