import { KeyRound, UserPlus, Users } from "lucide-react";
import { useState, type FormEvent } from "react";
import { ApiError, api } from "../api/client";
import { ROLE_LABEL, useAuth, type Role } from "../auth/AuthContext";
import { Alert, Badge, Button, Card, Field, PageHeader, Select, Spinner } from "../components/ui";
import { formatDateTime } from "../lib/format";
import { useApi, useDocumentTitle } from "../lib/hooks";

interface U { id: number; email: string; full_name: string; role: Role; is_active: number; must_change_password: number;
  registration_source: string; created_at: string; last_login_at: string | null }
interface Policy { role: Role; description: string; capabilities: string[]; table_groups: string[]; restricted_columns: Record<string, string[]>; can_export: boolean }

function Secret({ label, value, onClose }: { label: string; value: string; onClose: () => void }) {
  return (
    <Alert tone="warn" title={label}>
      <p>Share this once, through a secure channel. It will not be shown again; the user must change it at first sign-in.</p>
      <code className="mt-2 inline-block select-all rounded bg-surface px-2 py-1 font-mono text-sm text-ink">{value}</code>
      <div className="mt-2"><Button variant="secondary" size="sm" onClick={onClose}>I've stored it</Button></div>
    </Alert>
  );
}

export default function AdminUsers() {
  useDocumentTitle("Users & roles");
  const { user: me } = useAuth();
  const { data, loading, error, reload } = useApi<{ users: U[]; roles: Role[]; policies: Policy[] }>("/api/admin/users");
  const [form, setForm] = useState({ full_name: "", email: "", role: "NURSE" as Role });
  const [formErr, setFormErr] = useState<{ field?: string | null; msg: string } | null>(null);
  const [secret, setSecret] = useState<{ label: string; value: string } | null>(null);
  const [rowMsg, setRowMsg] = useState<{ tone: "good" | "bad"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  async function create(e: FormEvent) {
    e.preventDefault();
    setFormErr(null);
    setBusy(true);
    try {
      const r = await api.post("/api/admin/users", form);
      setSecret({ label: `Temporary password for ${r.user.email}`, value: r.temporary_password });
      setForm({ full_name: "", email: "", role: form.role });
      reload();
    } catch (err) {
      setFormErr(err instanceof ApiError ? { field: err.field, msg: err.message } : { msg: "Failed." });
    } finally { setBusy(false); }
  }

  async function update(u: U, patch: Partial<{ role: Role; is_active: boolean }>, what: string) {
    setRowMsg(null);
    try {
      await api.patch(`/api/admin/users/${u.id}`, patch);
      setRowMsg({ tone: "good", text: `${u.email}: ${what}. Their existing sessions were signed out where required.` });
      reload();
    } catch (err) {
      setRowMsg({ tone: "bad", text: err instanceof ApiError ? err.message : "Update failed." });
    }
  }

  async function reset(u: U) {
    try {
      const r = await api.post(`/api/admin/users/${u.id}/reset-password`);
      setSecret({ label: `Temporary password for ${u.email}`, value: r.temporary_password });
    } catch (err) {
      setRowMsg({ tone: "bad", text: err instanceof ApiError ? err.message : "Reset failed." });
    }
  }

  return (
    <>
      <PageHeader icon={Users} title="Users & roles"
        description="Create staff accounts, assign roles and manage access. Self-registered accounts start as Analyst; only administrators can grant clinical or operational roles." />
      {secret && <div className="mb-5"><Secret {...secret} onClose={() => setSecret(null)} /></div>}
      <div className="grid gap-6 xl:grid-cols-[1fr_22rem]">
        <Card title="Accounts" subtitle={data ? `${data.users.length} accounts` : undefined}>
          {rowMsg && <Alert tone={rowMsg.tone} className="mb-3">{rowMsg.text}</Alert>}
          {error && <Alert tone="bad">{error.message}</Alert>}
          {loading && !data ? <Spinner /> : (
            <div className="overflow-x-auto rounded-lg border border-line">
              <table className="min-w-full text-sm">
                <thead><tr>{["User", "Role", "Status", "Last sign-in", "Actions"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
                <tbody>
                  {data?.users.map((u) => {
                    const self = u.id === me?.id;
                    return (
                      <tr key={u.id}>
                        <td className="td">
                          <p className="font-medium text-ink">{u.full_name}{self && <span className="ml-1 text-xs text-ink-muted">(you)</span>}</p>
                          <p className="text-xs text-ink-muted">{u.email} · {u.registration_source}</p>
                        </td>
                        <td className="td">
                          <label className="sr-only" htmlFor={`role-${u.id}`}>Role for {u.email}</label>
                          <select id={`role-${u.id}`} className="input w-40 py-1 text-xs" value={u.role} disabled={self}
                            onChange={(e) => update(u, { role: e.target.value as Role }, `role changed to ${ROLE_LABEL[e.target.value as Role]}`)}>
                            {data.roles.map((r) => <option key={r} value={r}>{ROLE_LABEL[r]}</option>)}
                          </select>
                        </td>
                        <td className="td">
                          <Badge tone={u.is_active ? "good" : "neutral"}>{u.is_active ? "Active" : "Inactive"}</Badge>
                          {u.must_change_password ? <Badge tone="warn" className="ml-1">Temp password</Badge> : null}
                        </td>
                        <td className="td text-xs">{formatDateTime(u.last_login_at)}</td>
                        <td className="td">
                          <div className="flex gap-1">
                            <Button variant="secondary" size="sm" disabled={self}
                              onClick={() => update(u, { is_active: !u.is_active }, u.is_active ? "deactivated" : "activated")}>
                              {u.is_active ? "Deactivate" : "Activate"}
                            </Button>
                            <Button variant="ghost" size="sm" icon={KeyRound} onClick={() => reset(u)} aria-label={`Reset password for ${u.email}`}>Reset</Button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </Card>
        <div className="space-y-6">
          <Card title="Create account" subtitle="A temporary password is generated and shown once.">
            <form onSubmit={create} className="space-y-3" noValidate>
              {formErr && !formErr.field && <Alert tone="bad">{formErr.msg}</Alert>}
              <Field label="Full name" value={form.full_name} onChange={(e) => setForm({ ...form, full_name: e.target.value })}
                error={formErr?.field === "full_name" ? formErr.msg : null} />
              <Field label="Email address" type="email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })}
                error={formErr?.field === "email" ? formErr.msg : null} />
              <Select label="Role" value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value as Role })}>
                {(data?.roles ?? []).map((r) => <option key={r} value={r}>{ROLE_LABEL[r]}</option>)}
              </Select>
              <Button type="submit" icon={UserPlus} loading={busy} className="w-full">Create account</Button>
            </form>
          </Card>
          <Card title="Role permissions">
            <ul className="space-y-3 text-xs">
              {data?.policies.map((p) => (
                <li key={p.role}>
                  <p className="font-semibold text-ink">{ROLE_LABEL[p.role]} {p.can_export ? <Badge tone="good">export</Badge> : <Badge>no export</Badge>}</p>
                  <p className="mt-0.5 text-ink-soft">{p.description}</p>
                  <p className="mt-0.5 text-ink-muted">Data: {p.table_groups.join(", ")}</p>
                </li>
              ))}
            </ul>
          </Card>
        </div>
      </div>
    </>
  );
}
