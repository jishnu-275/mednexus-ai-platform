import { KeyRound, UserCog, UserPlus } from "lucide-react";
import { useState } from "react";
import { api } from "../../api/client";
import { Alert, Badge, Button, Card, Field, PageHeader, Select, Spinner, Tabs } from "../../components/ui";
import { formatDateTime } from "../../lib/format";
import { useApi, useDocumentTitle } from "../../lib/hooks";
import { Grid, KeyValues, SimpleTable, post, useAction, useReference } from "./common";

interface Account {
  id: number; email: string; full_name: string; role: string; role_label: string; is_active: number; suspended: number;
  suspended_reason: string | null; analyst_subrole: string | null; analyst_subrole_label: string | null; username: string | null;
  phone: string | null; patient_id: string | null; last_login_at: string | null; must_change_password: number; protected: boolean;
  profile: { professional_id: string; department_name: string; specialization: string | null; shift: string | null; employment_status: string } | null;
}
interface Operator { id: number; staff_identifier: string; full_name: string; is_active: number; locked_until: string | null }

function CreateAccount({ onCreated }: { onCreated: () => void }) {
  const ref = useReference();
  const [f, setF] = useState<Record<string, string>>({ role: "DOCTOR" });
  const [temp, setTemp] = useState<{ email: string; pw: string } | null>(null);
  const a = useAction();
  const set = (k: string) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value });
  const role = f.role;
  const clinical = role === "DOCTOR" || role === "NURSE";
  async function submit() {
    setTemp(null); // never leave an earlier account's temporary password on screen next to a new result
    const r = await a.run(() => post<{ account: Account; temporary_password: string }>("/api/admin/accounts", f));
    if (r) { setTemp({ email: r.account.email, pw: r.temporary_password }); setF({ role }); onCreated(); }
  }
  if (!ref.data) return <Spinner />;
  return (
    <Card title="Create an account" subtitle="Only the Super Admin creates accounts. A random temporary password is generated and must be changed at first sign-in.">
      <Grid>
        <Select label="Role" value={role} onChange={(e) => setF({
          // keep what applies to every role; drop role-specific fields
          ...Object.fromEntries(Object.entries(f).filter(([k, v]) => ["full_name", "email", "phone"].includes(k) && v)),
          role: e.target.value,
        })}>
          {ref.data.roles.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
        </Select>
        <Field label="Full name" value={f.full_name ?? ""} onChange={set("full_name")} />
        <Field label="Email" type="email" value={f.email ?? ""} onChange={set("email")} />
        {role !== "RECEPTIONIST" && <Field label="Username (optional)" value={f.username ?? ""} onChange={set("username")} />}
        <Field label="Contact phone" value={f.phone ?? ""} onChange={set("phone")} />
        {clinical && <Field label={role === "DOCTOR" ? "Doctor ID" : "Nurse ID"} value={f.professional_id ?? ""} onChange={set("professional_id")} />}
        {clinical && (
          <Select label="Department" value={f.department_id ?? ""} onChange={set("department_id")}>
            <option value="">Choose…</option>
            {ref.data.departments.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
          </Select>
        )}
        {role === "DOCTOR" && <Field label="Specialization" value={f.specialization ?? ""} onChange={set("specialization")} />}
        {role === "DOCTOR" && <Field label="Qualifications" value={f.qualifications ?? ""} onChange={set("qualifications")} />}
        {role === "NURSE" && (
          <Select label="Shift" value={f.shift ?? ""} onChange={set("shift")}>
            <option value="">Choose…</option>{ref.data.shifts.map((s) => <option key={s}>{s}</option>)}
          </Select>
        )}
        {clinical && (
          <Select label="Employment status" value={f.employment_status ?? "Active"} onChange={set("employment_status")}>
            {ref.data.employment_statuses.map((s) => <option key={s}>{s}</option>)}
          </Select>
        )}
        {role === "ANALYST" && (
          <Select label="Analyst subrole" value={f.analyst_subrole ?? ""} onChange={set("analyst_subrole")}>
            <option value="">Choose…</option>
            {Object.entries(ref.data.analyst_subroles).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </Select>
        )}
        {role === "PATIENT" && <Field label="Verified patient ID" value={f.patient_id ?? ""} onChange={set("patient_id")} hint="The portal account is linked to this one permanent identity." />}
      </Grid>
      {role === "RECEPTIONIST" && <Alert tone="info" className="mt-3">Only one shared reception account exists for the whole hospital. Reception staff identify themselves on it with their staff identifier and PIN (see Reception operators).</Alert>}
      <div className="mt-3"><Button icon={UserPlus} loading={a.busy} onClick={submit}>Create account</Button></div>
      {a.feedback}
      {temp && <Alert tone="good" title="Account created" className="mt-3">Temporary password for {temp.email}: <code className="font-mono">{temp.pw}</code> — shown once; share it securely.</Alert>}
    </Card>
  );
}

function AccountRow({ acct, onChange }: { acct: Account; onChange: () => void }) {
  const a = useAction();
  const ref = useReference();
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [sub, setSub] = useState(acct.analyst_subrole ?? "");
  const detail = useApi<any>(open ? `/api/admin/accounts/${acct.id}` : null);
  const act = (fn: () => Promise<unknown>, ok: string) => a.run(fn, ok).then((r) => { if (r) { onChange(); detail.reload(); } });
  return (
    <li className="py-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <button className="text-left" onClick={() => setOpen(!open)} aria-expanded={open}>
          <p className="font-medium text-ink">{acct.full_name} <span className="text-xs text-ink-muted">· {acct.email}</span></p>
          <p className="text-xs text-ink-muted">
            {acct.analyst_subrole_label ?? acct.role_label}
            {acct.profile && ` · ${acct.profile.professional_id} · ${acct.profile.department_name}${acct.profile.specialization ? " · " + acct.profile.specialization : ""}${acct.profile.shift ? " · " + acct.profile.shift + " shift" : ""}`}
            {acct.patient_id && ` · ${acct.patient_id}`}
          </p>
        </button>
        <div className="flex flex-wrap gap-1.5">
          {acct.protected && <Badge tone="info">Super Admin</Badge>}
          {acct.suspended ? <Badge tone="bad">Suspended</Badge> : acct.is_active ? <Badge tone="good">Active</Badge> : <Badge tone="warn">Inactive</Badge>}
          {acct.must_change_password ? <Badge tone="warn">Temporary password</Badge> : null}
        </div>
      </div>
      {open && (
        <div className="mt-3 space-y-3 rounded-lg border border-line p-3">
          {!acct.protected && (
            <div className="flex flex-wrap gap-2">
              {acct.is_active
                ? <Button size="sm" variant="secondary" onClick={() => act(() => api.patch(`/api/admin/users/${acct.id}`, { is_active: false }), "Account deactivated; history is kept.")}>Deactivate</Button>
                : <Button size="sm" variant="secondary" onClick={() => act(() => api.patch(`/api/admin/users/${acct.id}`, { is_active: true }), "Account activated.")}>Activate</Button>}
              <Button size="sm" variant="secondary" icon={KeyRound} onClick={() => a.run(() => post(`/api/admin/users/${acct.id}/reset-password`), (r: any) => `Temporary password: ${r.temporary_password}`)}>Reset password</Button>
              <Button size="sm" variant="secondary" onClick={() => act(() => post(`/api/admin/accounts/${acct.id}/revoke-sessions`), "Sessions revoked.")}>Revoke sessions</Button>
            </div>
          )}
          {!acct.protected && (
            <Grid cols={2}>
              <Field label="Reason (suspension / subrole change)" value={reason} onChange={(e) => setReason(e.target.value)} />
              <div className="flex items-end gap-2">
                {acct.suspended
                  ? <Button size="sm" onClick={() => act(() => post(`/api/admin/accounts/${acct.id}/suspend`, { suspended: false }), "Account reactivated.")}>Reactivate</Button>
                  : <Button size="sm" variant="danger" onClick={() => act(() => post(`/api/admin/accounts/${acct.id}/suspend`, { suspended: true, reason }), "Account suspended.")}>Suspend</Button>}
              </div>
            </Grid>
          )}
          {acct.role === "ANALYST" && ref.data && (
            <div className="flex flex-wrap items-end gap-2">
              <Select label="Analyst subrole" value={sub} onChange={(e) => setSub(e.target.value)}>
                {Object.entries(ref.data.analyst_subroles).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </Select>
              <Button size="sm" onClick={() => act(() => post(`/api/admin/accounts/${acct.id}/subrole`, { analyst_subrole: sub, reason }), "Subrole changed (audited).")}>Change subrole</Button>
            </div>
          )}
          {a.feedback}
          {detail.data && (
            <>
              <KeyValues items={[["Username", detail.data.username], ["Phone", detail.data.phone], ["Last sign-in", formatDateTime(detail.data.last_login_at)],
                ["Active sessions", detail.data.sessions.length], ["Suspension reason", detail.data.suspended_reason]]} />
              <p className="text-xs font-medium text-ink-muted">Recent activity</p>
              <SimpleTable rows={detail.data.activity.slice(0, 10)} cols={[
                { label: "When", render: (e: any) => formatDateTime(e.ts) }, { label: "Action", render: (e: any) => e.action },
                { label: "Outcome", render: (e: any) => e.outcome }, { label: "Target", render: (e: any) => e.target ?? "—" }]} empty="No activity yet." />
            </>
          )}
        </div>
      )}
    </li>
  );
}

function Operators({ ops, onChange }: { ops: Operator[]; onChange: () => void }) {
  const [f, setF] = useState({ staff_identifier: "", full_name: "", pin: "" });
  const a = useAction();
  return (
    <Card title="Reception operators" subtitle="People who use the one shared reception account. Each identifies with a staff identifier and PIN; their actions are attributed to them.">
      <Grid>
        <Field label="Staff identifier" value={f.staff_identifier} onChange={(e) => setF({ ...f, staff_identifier: e.target.value })} />
        <Field label="Full name" value={f.full_name} onChange={(e) => setF({ ...f, full_name: e.target.value })} />
        <Field label="PIN (4–8 digits)" type="password" inputMode="numeric" value={f.pin} onChange={(e) => setF({ ...f, pin: e.target.value })} />
      </Grid>
      <div className="mt-3"><Button loading={a.busy} onClick={async () => { if (await a.run(() => post("/api/admin/operators", f), "Operator added.")) { setF({ staff_identifier: "", full_name: "", pin: "" }); onChange(); } }}>Add operator</Button></div>
      {a.feedback}
      <div className="mt-4">
        <SimpleTable rows={ops} cols={[
          { label: "Staff ID", render: (o) => o.staff_identifier }, { label: "Name", render: (o) => o.full_name },
          { label: "Status", render: (o) => o.is_active ? <Badge tone="good">Active</Badge> : <Badge>Inactive</Badge> },
          { label: "", render: (o) => <Button size="sm" variant="ghost" onClick={() => a.run(() => api.patch(`/api/admin/operators/${o.id}`, { is_active: !o.is_active }), "Updated.").then(onChange)}>{o.is_active ? "Deactivate" : "Activate"}</Button> },
        ]} empty="No operators yet." />
      </div>
    </Card>
  );
}

function PatientRequests({ onChange }: { onChange: () => void }) {
  const reqs0 = useApi<{ requests: any[] }>("/api/admin/patient-requests");
  // Reload the list and the parent's pending count (the tab badge) together.
  const reqs = { ...reqs0, reload: () => { reqs0.reload(); onChange(); } };
  const a = useAction();
  const [form, setForm] = useState<Record<number, { patient_id: string; verification: string }>>({});
  if (!reqs.data) return <Spinner />;
  return (
    <Card title="Patient portal requests" subtitle="Self-registrations and reception requests. Verify identity, then link the account to the patient's one permanent ID.">
      {a.feedback}
      {reqs.data.requests.length === 0 ? <p className="text-sm text-ink-muted">No pending requests.</p> : (
        <ul className="divide-y divide-line">
          {reqs.data.requests.map((r) => {
            const v = form[r.id] ?? { patient_id: r.patient_id ?? r.claimed_patient_id ?? r.candidates[0]?.patient_id ?? "", verification: "" };
            const upd = (k: string, val: string) => setForm({ ...form, [r.id]: { ...v, [k]: val } });
            return (
              <li key={r.id} className="space-y-2 py-3">
                <p className="text-sm"><span className="font-medium">{r.first_name} {r.last_name}</span> · born {r.date_of_birth} · {r.email} · {r.source}</p>
                <p className="text-xs text-ink-muted">Matching records: {r.candidates.map((c: any) => c.patient_id).join(", ") || "none"}</p>
                <Grid cols={2}>
                  <Field label="Patient ID to link" value={v.patient_id} onChange={(e) => upd("patient_id", e.target.value)} />
                  <Field label="Identity verification" value={v.verification} placeholder="e.g. ID card checked in person" onChange={(e) => upd("verification", e.target.value)} />
                </Grid>
                <div className="flex gap-2">
                  <Button size="sm" loading={a.busy} onClick={() => a.run(() => post(`/api/admin/patient-requests/${r.id}`, { approve: true, ...v }),
                    (x: any) => `Linked to ${x.patient_id}.${x.temporary_password ? " Temporary password: " + x.temporary_password : ""}`).then(reqs.reload)}>Verify &amp; link</Button>
                  <Button size="sm" variant="ghost" onClick={() => a.run(() => post(`/api/admin/patient-requests/${r.id}`, { approve: false, note: "Identity not verified" }), "Rejected.").then(reqs.reload)}>Reject</Button>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </Card>
  );
}

export default function AdminAccounts() {
  useDocumentTitle("Account Management");
  const data = useApi<{ accounts: Account[]; operators: Operator[]; pending_patient_requests: number }>("/api/admin/accounts");
  const [tab, setTab] = useState<"accounts" | "create" | "operators" | "patients">("accounts");
  const [role, setRole] = useState("");
  const accounts = (data.data?.accounts ?? []).filter((a) => !role || a.role === role);
  return (
    <>
      <PageHeader icon={UserCog} title="Account Management" description="The Super Admin creates and manages every account: doctors, nurses, analysts, patients and the one shared reception account." />
      <div className="mb-4 overflow-x-auto">
        <Tabs label="Account management" value={tab} onChange={setTab} options={[
          { value: "accounts", label: "Accounts" }, { value: "create", label: "Create account" },
          { value: "operators", label: "Reception operators" },
          { value: "patients", label: `Patient requests${data.data?.pending_patient_requests ? ` (${data.data.pending_patient_requests})` : ""}` }]} />
      </div>
      {data.error && <Alert tone="bad">{data.error.message}</Alert>}
      {tab === "create" && <CreateAccount onCreated={data.reload} />}
      {tab === "operators" && data.data && <Operators ops={data.data.operators} onChange={data.reload} />}
      {tab === "patients" && <PatientRequests onChange={data.reload} />}
      {tab === "accounts" && (
        <Card title="Accounts" actions={
          <Select aria-label="Filter by role" value={role} onChange={(e) => setRole(e.target.value)}>
            <option value="">All roles</option>{["ADMIN", "DOCTOR", "NURSE", "ANALYST", "STAFF", "RECEPTIONIST", "PATIENT"].map((r) => <option key={r}>{r}</option>)}
          </Select>}>
          {!data.data ? <Spinner /> : <ul className="divide-y divide-line">{accounts.map((a) => <AccountRow key={a.id} acct={a} onChange={data.reload} />)}</ul>}
        </Card>
      )}
    </>
  );
}
