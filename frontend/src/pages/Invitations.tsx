import { Copy, MailPlus, RefreshCw, Search, Send, XCircle } from "lucide-react";
import { useState, type FormEvent } from "react";
import { ApiError, api, qs } from "../api/client";
import { Alert, Badge, Button, Card, ConfirmDialog, Field, PageHeader, Select, Spinner } from "../components/ui";
import { formatDateTime } from "../lib/format";
import { useApi, useDebounced, useDocumentTitle } from "../lib/hooks";
import { sortOptions } from "../lib/options";

interface Invitation {
  id: number; email: string; full_name: string; employee_id: string; department: string | null; designation: string | null;
  role: string; status: "pending" | "accepted" | "revoked" | "expired"; created_at: string; expires_at: string;
  accepted_at: string | null; created_by_email: string | null; send_count: number; last_sent_at: string | null;
  delivery_status: string | null; delivery_detail: string | null;
}
interface Delivery { status: "sent" | "failed" | "not_sent_dev"; detail: string; delivered: boolean }

const STATUS_TONE = { pending: "info", accepted: "good", revoked: "neutral", expired: "warn" } as const;
const STATUS_ORDER = ["pending", "accepted", "expired", "revoked"];
const ROLE_LABEL: Record<string, string> = { DOCTOR: "Doctor", NURSE: "Nurse", STAFF: "Operations Staff", ANALYST: "Analyst" };

function DeliveryNotice({ delivery, link, onDone }: { delivery: Delivery; link?: string; onDone: () => void }) {
  const [copied, setCopied] = useState(false);
  if (delivery.status === "sent") return <Alert tone="good" title="Invitation email sent">{delivery.detail}</Alert>;
  if (delivery.status === "failed") {
    return <Alert tone="bad" title="Invitation created, but the email was NOT delivered">{delivery.detail} Use Resend to try again.</Alert>;
  }
  return (
    <Alert tone="warn" title="No email was sent">
      <p>{delivery.detail} Share this single-use link with the employee through a secure channel. It is shown only now.</p>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <code className="max-w-full break-all rounded bg-surface px-2 py-1 font-mono text-xs text-ink">{link}</code>
        <Button size="sm" variant="secondary" icon={Copy} onClick={() => { navigator.clipboard?.writeText(link ?? ""); setCopied(true); }}>
          {copied ? "Copied" : "Copy link"}
        </Button>
        <Button size="sm" variant="ghost" onClick={onDone}>Done</Button>
      </div>
    </Alert>
  );
}

export function InvitationsPanel() {
  const [status, setStatus] = useState("");
  const [role, setRole] = useState("");
  const [search, setSearch] = useState("");
  const q = useDebounced(search, 300);
  const list = useApi<{ invitations: Invitation[]; roles: { value: string; label: string }[] }>(`/api/admin/invitations${qs({ status, role, search: q })}`);
  const depts = useApi<{ columns: string[]; rows: unknown[][] }>("/api/explorer/tables/departments/rows?page_size=50");
  const [form, setForm] = useState({ full_name: "", email: "", employee_id: "", department: "", designation: "", role: "NURSE" });
  const [err, setErr] = useState<{ field?: string | null; msg: string } | null>(null);
  const [notice, setNotice] = useState<{ delivery: Delivery; link?: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState<{ inv: Invitation; action: "revoke" | "resend" } | null>(null);
  const [rowMsg, setRowMsg] = useState<string | null>(null);
  const roleOptions = sortOptions(list.data?.roles ?? []);
  const deptOptions = sortOptions((depts.data?.rows ?? []).map((r) => ({ value: String(r[1]), label: String(r[1]) })));

  async function submit(e: FormEvent) {
    e.preventDefault();
    setErr(null); setNotice(null);
    setBusy(true);
    try {
      const r = await api.post("/api/admin/invitations", form);
      setNotice({ delivery: r.delivery, link: r.dev_link });
      setForm({ full_name: "", email: "", employee_id: "", department: "", designation: "", role: form.role });
      list.reload();
    } catch (x) {
      setErr(x instanceof ApiError ? { field: x.field, msg: x.message } : { msg: "Failed." });
    } finally { setBusy(false); }
  }

  async function act() {
    if (!confirm) return;
    const { inv, action } = confirm;
    setBusy(true); setRowMsg(null);
    try {
      const r = await api.post(`/api/admin/invitations/${inv.id}/${action}`);
      if (action === "resend") setNotice({ delivery: r.delivery, link: r.dev_link });
      else setRowMsg(r.message);
      list.reload();
    } catch (x) {
      setRowMsg(x instanceof ApiError ? x.message : "Failed.");
    } finally { setBusy(false); setConfirm(null); }
  }
  const fe = (f: string) => (err?.field === f ? err.msg : null);

  return (
    <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_22rem]">
      <Card title="Invitations" subtitle="Single-use links bound to the employee's email, employee ID and role.">
        <div className="mb-3 flex flex-wrap items-end gap-2">
          <div className="relative min-w-[12rem] flex-1">
            <label htmlFor="inv-search" className="label">Search</label>
            <Search className="pointer-events-none absolute bottom-2.5 left-3 h-4 w-4 text-ink-muted" aria-hidden />
            <input id="inv-search" className="input pl-9" placeholder="Name, email or employee ID" value={search} onChange={(e) => setSearch(e.target.value)} />
          </div>
          <Select label="Status" value={status} onChange={(e) => setStatus(e.target.value)} className="w-full sm:w-36">
            <option value="">All</option>{STATUS_ORDER.map((s) => <option key={s} value={s}>{s}</option>)}
          </Select>
          <Select label="Role" value={role} onChange={(e) => setRole(e.target.value)} className="w-full sm:w-44">
            <option value="">All roles</option>{roleOptions.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
          </Select>
        </div>
        {notice && <div className="mb-3"><DeliveryNotice {...notice} onDone={() => setNotice(null)} /></div>}
        {rowMsg && <Alert tone="info" className="mb-3">{rowMsg}</Alert>}
        {list.error && <Alert tone="bad">{list.error.message}</Alert>}
        {list.loading && !list.data ? <Spinner /> : (
          <div className="overflow-x-auto rounded-lg border border-line">
            <table className="min-w-full text-sm">
              <thead><tr>{["Employee", "Role", "Status", "Created", "Expires", "Email delivery", "Actions"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
              <tbody>
                {list.data?.invitations.map((i) => (
                  <tr key={i.id} className="align-top">
                    <td className="td">
                      <p className="font-medium text-ink">{i.full_name}</p>
                      <p className="text-xs text-ink-muted">{i.email} · {i.employee_id}{i.department ? ` · ${i.department}` : ""}</p>
                    </td>
                    <td className="td text-xs">{ROLE_LABEL[i.role] ?? i.role}</td>
                    <td className="td"><Badge tone={STATUS_TONE[i.status]}>{i.status}</Badge></td>
                    <td className="td text-xs">{formatDateTime(i.created_at)}<span className="block text-ink-muted">{i.created_by_email}</span></td>
                    <td className="td text-xs">{i.status === "accepted" ? `Accepted ${formatDateTime(i.accepted_at)}` : formatDateTime(i.expires_at)}</td>
                    <td className="td text-xs">
                      <Badge tone={i.delivery_status === "sent" ? "good" : i.delivery_status === "failed" ? "bad" : "warn"}>
                        {i.delivery_status === "not_sent_dev" ? "link shared manually" : i.delivery_status === "sent" ? "emailed" : i.delivery_status === "failed" ? "email failed" : "—"}
                      </Badge>
                      <span className="block text-ink-muted">{i.send_count}× sent</span>
                    </td>
                    <td className="td">
                      <div className="flex gap-1">
                        {(i.status === "pending" || i.status === "expired") && (
                          <Button size="sm" variant="secondary" icon={RefreshCw} onClick={() => setConfirm({ inv: i, action: "resend" })}>Resend</Button>
                        )}
                        {i.status === "pending" && (
                          <Button size="sm" variant="ghost" icon={XCircle} onClick={() => setConfirm({ inv: i, action: "revoke" })}>Revoke</Button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {list.data?.invitations.length === 0 && <p className="py-6 text-center text-sm text-ink-muted">No invitations match.</p>}
          </div>
        )}
      </Card>
      <Card title={<span className="flex items-center gap-2"><MailPlus className="h-4 w-4 text-brand" />Invite employee</span>}
        subtitle="The employee creates their own password. Administrator accounts cannot be invited.">
        <form onSubmit={submit} className="space-y-3" noValidate>
          {err && !err.field && <Alert tone="bad">{err.msg}</Alert>}
          <Field label="Employee full name" value={form.full_name} onChange={(e) => setForm({ ...form, full_name: e.target.value })} error={fe("full_name")} required />
          <Field label="Hospital email address" type="email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} error={fe("email")} required />
          <Field label="Employee ID" value={form.employee_id} onChange={(e) => setForm({ ...form, employee_id: e.target.value })} error={fe("employee_id")}
            hint="Letters, digits, '-', '_' or '/'. Stored in upper case." required />
          <Select label="Department" value={form.department} onChange={(e) => setForm({ ...form, department: e.target.value })}>
            <option value="">Not applicable</option>
            {deptOptions.map((d) => <option key={d.value} value={d.value}>{d.label}</option>)}
          </Select>
          <Field label="Designation (optional)" value={form.designation} onChange={(e) => setForm({ ...form, designation: e.target.value })} error={fe("designation")} />
          <Select label="Assigned role" value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })}>
            {roleOptions.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
          </Select>
          <Button type="submit" icon={Send} loading={busy} className="w-full">Create invitation</Button>
        </form>
      </Card>
      <ConfirmDialog open={!!confirm} busy={busy} onCancel={() => setConfirm(null)} onConfirm={act}
        tone={confirm?.action === "revoke" ? "danger" : "primary"}
        title={confirm?.action === "revoke" ? "Revoke invitation?" : "Resend invitation?"}
        confirmLabel={confirm?.action === "revoke" ? "Revoke" : "Resend"}>
        {confirm?.action === "revoke"
          ? <>The link sent to <strong>{confirm?.inv.email}</strong> will stop working immediately.</>
          : <>A new link is generated for <strong>{confirm?.inv.email}</strong> and the old link stops working. The expiry restarts.</>}
      </ConfirmDialog>
    </div>
  );
}

export default function InvitationsPage() {
  useDocumentTitle("Employee Invitations");
  return (
    <>
      <PageHeader icon={MailPlus} title="Employee Invitations"
        description="Invite doctors, nurses, operations staff and analysts. Each invitation is single-use, expires, and fixes the employee's role — employees cannot change it." />
      <InvitationsPanel />
    </>
  );
}
