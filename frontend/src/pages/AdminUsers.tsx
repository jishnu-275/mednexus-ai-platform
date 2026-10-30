import { KeyRound, Lock, ShieldCheck, Users } from "lucide-react";
import { useState } from "react";
import { ApiError, api } from "../api/client";
import { useAuth, type Role } from "../auth/AuthContext";
import { Alert, Badge, Button, Card, ConfirmDialog, PageHeader, Spinner, Tabs } from "../components/ui";
import { formatDateTime } from "../lib/format";
import { useApi, useDocumentTitle } from "../lib/hooks";
import { sortOptions } from "../lib/options";
import { InvitationsPanel } from "./Invitations";

interface U {
  id: number; email: string; full_name: string; role: Role; role_label: string; is_active: number; must_change_password: number;
  registration_source: string; created_at: string; last_login_at: string | null; employee_id: string | null;
  department: string | null; protected: boolean;
}
interface Policy { role: Role; label: string; description: string; pages: string[]; table_groups: string[]; can_export: boolean }
interface Data { users: U[]; assignable_roles: { value: Role; label: string }[]; policies: Policy[] }

type Pending =
  | { kind: "role"; user: U; to: Role; toLabel: string }
  | { kind: "active"; user: U }
  | { kind: "reset"; user: U };

export default function AdminUsers() {
  useDocumentTitle("Users & Roles");
  const { user: me } = useAuth();
  const { data, loading, error, reload } = useApi<Data>("/api/admin/users");
  const [tab, setTab] = useState<"accounts" | "invitations" | "permissions">("accounts");
  const [pending, setPending] = useState<Pending | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ tone: "good" | "bad" | "warn"; text: string } | null>(null);
  const [secret, setSecret] = useState<{ email: string; value: string } | null>(null);
  const roles = sortOptions(data?.assignable_roles ?? []);

  async function confirmAction() {
    if (!pending) return;
    setBusy(true); setMsg(null);
    try {
      if (pending.kind === "role") {
        await api.patch(`/api/admin/users/${pending.user.id}`, { role: pending.to });
        setMsg({ tone: "good", text: `${pending.user.email} is now ${pending.toLabel}. Their sessions were signed out so the new permissions apply immediately.` });
      } else if (pending.kind === "active") {
        await api.patch(`/api/admin/users/${pending.user.id}`, { is_active: !pending.user.is_active });
        setMsg({ tone: "good", text: `${pending.user.email} was ${pending.user.is_active ? "deactivated" : "activated"}.` });
      } else {
        const r = await api.post(`/api/admin/users/${pending.user.id}/reset-password`);
        setSecret({ email: pending.user.email, value: r.temporary_password });
      }
      reload();
    } catch (e) {
      setMsg({ tone: "bad", text: e instanceof ApiError ? e.message : "The change failed." });
      reload(); // restores the displayed role if the server rejected the change
    } finally {
      setBusy(false); setPending(null);
    }
  }

  return (
    <>
      <PageHeader icon={Users} title="Users & Roles"
        description="Manage employee accounts and roles. New employees join by invitation; administrator accounts are provisioned only with the command-line tool and are protected here." />
      <div className="mb-5 overflow-x-auto">
        <Tabs label="Users and roles sections" value={tab} onChange={setTab} options={[
          { value: "accounts", label: "Accounts" }, { value: "invitations", label: "Employee invitations" },
          { value: "permissions", label: "Role permissions" }]} />
      </div>
      {secret && (
        <Alert tone="warn" title={`Temporary password for ${secret.email}`} className="mb-5">
          <p>Share it once, through a secure channel. It is not shown again; the employee must change it at next sign-in.</p>
          <code className="mt-2 inline-block select-all break-all rounded bg-surface px-2 py-1 font-mono text-sm text-ink">{secret.value}</code>
          <div className="mt-2"><Button variant="secondary" size="sm" onClick={() => setSecret(null)}>I've stored it</Button></div>
        </Alert>
      )}
      {msg && <Alert tone={msg.tone} className="mb-4">{msg.text}</Alert>}
      {error && <Alert tone="bad">{error.message}</Alert>}

      {tab === "accounts" && (
        <Card title="Accounts" subtitle={data ? `${data.users.length} accounts` : undefined}>
          {loading && !data ? <Spinner /> : (
            <div className="overflow-x-auto rounded-lg border border-line">
              <table className="min-w-full text-sm">
                <thead><tr>{["User", "Role", "Status", "Last sign-in", "Actions"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
                <tbody>
                  {data?.users.map((u) => {
                    const self = u.id === me?.id;
                    return (
                      <tr key={u.id} className="align-top">
                        <td className="td">
                          <p className="font-medium text-ink">{u.full_name}{self && <span className="ml-1 text-xs text-ink-muted">(you)</span>}</p>
                          <p className="text-xs text-ink-muted">{u.email}{u.employee_id ? ` · ${u.employee_id}` : ""} · {u.registration_source}</p>
                        </td>
                        <td className="td">
                          {u.protected ? (
                            <span className="inline-flex items-center gap-1.5"><Badge tone="brand"><ShieldCheck className="h-3 w-3" />Administrator</Badge>
                              <span className="sr-only">Protected role</span><Lock className="h-3.5 w-3.5 text-ink-muted" aria-label="Protected: managed with the CLI" /></span>
                          ) : (
                            <>
                              <label className="sr-only" htmlFor={`role-${u.id}`}>Role for {u.email}</label>
                              <select id={`role-${u.id}`} className="input w-44 py-1 text-xs" value={u.role} disabled={self || busy}
                                onChange={(e) => {
                                  const to = e.target.value as Role;
                                  const opt = roles.find((r) => r.value === to);
                                  if (to !== u.role) setPending({ kind: "role", user: u, to, toLabel: opt?.label ?? to });
                                }}>
                                {roles.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
                              </select>
                            </>
                          )}
                        </td>
                        <td className="td">
                          <Badge tone={u.is_active ? "good" : "neutral"}>{u.is_active ? "Active" : "Inactive"}</Badge>
                          {u.must_change_password ? <Badge tone="warn" className="ml-1">Temp password</Badge> : null}
                        </td>
                        <td className="td text-xs">{formatDateTime(u.last_login_at)}</td>
                        <td className="td">
                          {u.protected ? <span className="text-xs text-ink-muted">Managed with the CLI</span> : (
                            <div className="flex flex-wrap gap-1">
                              <Button variant="secondary" size="sm" disabled={self} onClick={() => setPending({ kind: "active", user: u })}>
                                {u.is_active ? "Deactivate" : "Activate"}
                              </Button>
                              <Button variant="ghost" size="sm" icon={KeyRound} disabled={self} onClick={() => setPending({ kind: "reset", user: u })}
                                aria-label={`Issue temporary password for ${u.email}`}>Reset</Button>
                            </div>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      )}

      {tab === "invitations" && <InvitationsPanel />}

      {tab === "permissions" && data && (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {data.policies.map((p) => (
            <Card key={p.role} title={p.label} actions={p.can_export ? <Badge tone="good">export</Badge> : <Badge>no export</Badge>}>
              <p className="text-sm text-ink-soft">{p.description}</p>
              <p className="mt-2 text-xs text-ink-muted">Data: {p.table_groups.join(", ")}</p>
              <p className="mt-1 text-xs text-ink-muted">{p.pages.length} workspace pages</p>
            </Card>
          ))}
        </div>
      )}

      <ConfirmDialog open={!!pending} busy={busy} onCancel={() => setPending(null)} onConfirm={confirmAction}
        tone={pending?.kind === "active" && pending.user.is_active ? "danger" : "primary"}
        title={pending?.kind === "role" ? "Change role?" : pending?.kind === "active" ? (pending.user.is_active ? "Deactivate account?" : "Activate account?") : "Issue temporary password?"}
        confirmLabel={pending?.kind === "role" ? "Change role" : pending?.kind === "active" ? (pending.user.is_active ? "Deactivate" : "Activate") : "Issue password"}>
        {pending?.kind === "role" && (
          <dl className="grid grid-cols-[7rem_1fr] gap-y-1">
            <dt className="text-ink-muted">Employee</dt><dd className="text-ink">{pending.user.full_name} ({pending.user.email})</dd>
            <dt className="text-ink-muted">Current role</dt><dd className="text-ink">{pending.user.role_label}</dd>
            <dt className="text-ink-muted">New role</dt><dd className="font-semibold text-ink">{pending.toLabel}</dd>
            <dd className="col-span-2 mt-2">Their pages, data access and exports will change to the new role's permissions, and they will be signed out.</dd>
          </dl>
        )}
        {pending?.kind === "active" && (pending.user.is_active
          ? <>{pending.user.email} will be signed out and unable to sign in until reactivated.</>
          : <>{pending.user.email} will be able to sign in again.</>)}
        {pending?.kind === "reset" && <>A temporary password is generated for {pending.user.email}. They must change it at next sign-in, and their sessions end now.</>}
      </ConfirmDialog>
    </>
  );
}
