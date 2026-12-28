// Shared pieces for the clinical workflow pages. Every action goes to the backend, which enforces
// roles, patient-level access and the clinical rules; the UI only reflects what the server decided.
import { Search } from "lucide-react";
import { useCallback, useId, useState, type ReactNode, type TextareaHTMLAttributes } from "react";
import { ApiError, api, qs } from "../../api/client";
import { Alert, Badge, Button, cx } from "../../components/ui";
import { formatDateTime } from "../../lib/format";
import { useApi, useDebounced } from "../../lib/hooks";

export interface Reference {
  departments: { id: string; name: string }[];
  categories: { id: string; label: string }[];
  triage_protocol: Record<string, { name: string; colour: string; target_minutes: number }>;
  dispositions: string[];
  doctor_doc_types: string[];
  nurse_doc_types: string[];
  nurse_procedures: string[];
  analyst_subroles: Record<string, string>;
  roles: { value: string; label: string }[];
  shifts: string[];
  employment_statuses: string[];
}

export function useReference() {
  return useApi<Reference>("/api/clinic/reference");
}

/** Run a mutation, keep its message/error, and call onDone on success. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const run = useCallback(async <T,>(fn: () => Promise<T>, ok?: string | ((r: T) => string)): Promise<T | null> => {
    setBusy(true); setError(null); setMessage(null);
    try {
      const r = await fn();
      if (ok) setMessage(typeof ok === "function" ? ok(r) : ok);
      return r;
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "The request failed.");
      return null;
    } finally {
      setBusy(false);
    }
  }, []);
  const feedback = (error || message) ? (
    <Alert tone={error ? (error.includes("permission") || error.includes("access") ? "warn" : "bad") : "good"} className="mt-3">
      {error ?? message}
    </Alert>
  ) : null;
  return { busy, error, message, run, feedback, setError };
}

export const post = <T = any,>(url: string, body?: unknown) => api.post<T>(url, body ?? {});

export function TextArea({ label, className, ...rest }: TextareaHTMLAttributes<HTMLTextAreaElement> & { label: string }) {
  const id = useId();
  return (
    <div className={className}>
      <label htmlFor={id} className="label">{label}</label>
      <textarea id={id} className="input min-h-[4.5rem]" {...rest} />
    </div>
  );
}

export function Grid({ children, cols = 3 }: { children: ReactNode; cols?: 2 | 3 | 4 }) {
  return <div className={cx("grid gap-3", cols === 2 ? "sm:grid-cols-2" : cols === 4 ? "sm:grid-cols-2 lg:grid-cols-4" : "sm:grid-cols-2 lg:grid-cols-3")}>{children}</div>;
}

const STATUS_TONE: Record<string, "good" | "warn" | "bad" | "info" | "neutral"> = {
  Completed: "good", Accepted: "good", Given: "good", Confirmed: "good", Closed: "neutral", Active: "info",
  "Checked in": "info", "In consultation": "info", Scheduled: "neutral", Acknowledged: "info", Triaged: "info",
  "Under treatment": "info", Observation: "info", Pending: "warn", "Awaiting triage": "bad", "Clarification requested": "warn",
  "Information requested": "warn", Cancelled: "neutral", Rejected: "bad", Rescheduled: "neutral", "No-show": "bad",
  Missed: "bad", Refused: "warn", Delayed: "warn", Withheld: "warn", Transferred: "neutral",
};
export function StatusBadge({ status }: { status: string | null | undefined }) {
  if (!status) return null;
  return <Badge tone={STATUS_TONE[status] ?? "neutral"}>{status}</Badge>;
}

const PRIORITY_CLASS: Record<number, string> = {
  1: "bg-red-600 text-white", 2: "bg-orange-500 text-white", 3: "bg-yellow-400 text-black", 4: "bg-green-600 text-white",
  5: "bg-sky-600 text-white",
};
export function PriorityBadge({ priority, name }: { priority: number | null | undefined; name?: string | null }) {
  if (!priority) return <Badge tone="warn">Not triaged</Badge>;
  return <span className={cx("inline-flex rounded-md px-1.5 py-0.5 text-xs font-semibold", PRIORITY_CLASS[priority])}>{priority} {name ?? ""}</span>;
}

export const when = (v: string | null | undefined) => (v ? (v.includes("T") ? formatDateTime(v) : v) : "—");

export interface PatientHit { patient_id: string; full_name: string; date_of_birth: string | null; phone?: string | null; is_temporary?: number; source?: string }

/** Search the central patient registry (administrative fields only). */
export function PatientPicker({ onPick, label = "Find patient" }: { onPick: (p: PatientHit) => void; label?: string }) {
  const [q, setQ] = useState("");
  const dq = useDebounced(q, 350);
  const res = useApi<{ patients: PatientHit[] }>(dq.trim().length >= 2 ? `/api/clinic/patients/search${qs({ q: dq.trim() })}` : null);
  return (
    <div>
      <label className="label" htmlFor="pp-q">{label}</label>
      <div className="relative">
        <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-ink-muted" aria-hidden />
        <input id="pp-q" className="input pl-9" placeholder="Name or patient ID" value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      {res.error && <p className="mt-1 text-xs text-bad">{res.error.message}</p>}
      {res.data && dq.trim().length >= 2 && (
        <ul className="mt-2 max-h-56 divide-y divide-line overflow-auto rounded-lg border border-line">
          {res.data.patients.length === 0 && <li className="px-3 py-2 text-sm text-ink-muted">No matching patient.</li>}
          {res.data.patients.map((p) => (
            <li key={p.patient_id}>
              <button type="button" className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-sm hover:bg-raised"
                onClick={() => { onPick(p); setQ(""); }}>
                <span><span className="font-medium text-ink">{p.full_name}</span> <span className="text-ink-muted">· {p.patient_id}</span></span>
                <span className="text-xs text-ink-muted">{p.date_of_birth ?? ""}{p.is_temporary ? " · temporary" : ""}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function KeyValues({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="grid gap-x-4 gap-y-2 text-sm sm:grid-cols-2">
      {items.map(([k, v]) => (
        <div key={k} className="min-w-0"><dt className="text-xs text-ink-muted">{k}</dt><dd className="break-words text-ink">{v ?? "—"}</dd></div>
      ))}
    </dl>
  );
}

export function SimpleTable<T>({ rows, cols, empty = "Nothing here." }: {
  rows: T[]; cols: { label: string; render: (r: T) => ReactNode; className?: string }[]; empty?: string;
}) {
  if (!rows.length) return <p className="py-3 text-sm text-ink-muted">{empty}</p>;
  return (
    <div className="overflow-auto rounded-lg border border-line">
      <table className="min-w-full border-collapse text-sm">
        <thead><tr>{cols.map((c) => <th key={c.label} scope="col" className="th">{c.label}</th>)}</tr></thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="align-top hover:bg-raised/60">
              {cols.map((c) => <td key={c.label} className={cx("td", c.className)}>{c.render(r)}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function SubmitRow({ busy, label, onClick, disabled }: { busy: boolean; label: string; onClick: () => void; disabled?: boolean }) {
  return <div className="mt-3"><Button loading={busy} onClick={onClick} disabled={disabled}>{label}</Button></div>;
}
