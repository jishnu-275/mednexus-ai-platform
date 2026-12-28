import { ConciergeBell, KeyRound, LogOut } from "lucide-react";
import { useState, type ReactNode } from "react";
import { api } from "../../api/client";
import { useAuth } from "../../auth/AuthContext";
import { Alert, Badge, Button, Card, Field, PageHeader, Select, Spinner } from "../../components/ui";
import { useApi, useDocumentTitle } from "../../lib/hooks";
import { Grid, PatientPicker, PriorityBadge, SimpleTable, StatusBadge, post, useAction, when, type PatientHit } from "./common";

/** The shared reception account: the person at the desk identifies with their staff ID and PIN before
 * any action; actions are attributed to them in the audit trail. */
export function OperatorGate({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  const op = useApi<{ operator: { staff_identifier: string; full_name: string } | null }>("/api/reception/operator");
  const [f, setF] = useState({ staff_identifier: "", pin: "" });
  const a = useAction();
  if (user?.role !== "RECEPTIONIST") return <>{children}</>;
  if (!op.data) return <Spinner />;
  if (!op.data.operator) return (
    <Card title="Identify yourself" subtitle="This is the hospital's shared reception account. Enter your own staff identifier and PIN; your actions are recorded under your name.">
      <form onSubmit={async (e) => { e.preventDefault(); if (await a.run(() => post("/api/reception/operator", f))) { setF({ staff_identifier: "", pin: "" }); op.reload(); } }}>
        <Grid cols={2}>
          <Field label="Staff identifier" autoComplete="off" value={f.staff_identifier} onChange={(e) => setF({ ...f, staff_identifier: e.target.value })} />
          <Field label="PIN" type="password" inputMode="numeric" autoComplete="off" value={f.pin} onChange={(e) => setF({ ...f, pin: e.target.value })} />
        </Grid>
        <div className="mt-3"><Button type="submit" icon={KeyRound} loading={a.busy}>Start working</Button></div>
      </form>
      {a.feedback}
    </Card>
  );
  return (
    <>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-raised px-3 py-2 text-sm">
        <span>Working as <b>{op.data.operator.full_name}</b> ({op.data.operator.staff_identifier}) on the shared reception account</span>
        <Button size="sm" variant="ghost" icon={LogOut} onClick={() => api.del("/api/reception/operator").then(op.reload)}>Switch operator</Button>
      </div>
      {children}
    </>
  );
}

function RegisterPatient({ onDone }: { onDone: (pid: string) => void }) {
  const [f, setF] = useState<Record<string, any>>({ verification_method: "" });
  const a = useAction();
  const set = (k: string) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value });
  return (
    <Card title="Register a new patient" subtitle="Search first: an existing patient keeps their permanent ID. Duplicate identities are refused.">
      <Grid>
        <Field label="First name" value={f.first_name ?? ""} onChange={set("first_name")} />
        <Field label="Last name" value={f.last_name ?? ""} onChange={set("last_name")} />
        <Field label="Date of birth" type="date" value={f.date_of_birth ?? ""} onChange={set("date_of_birth")} />
        <Select label="Sex" value={f.sex ?? ""} onChange={set("sex")}><option value="">—</option>{["Female", "Male", "Other", "Prefer not to say"].map((s) => <option key={s}>{s}</option>)}</Select>
        <Field label="Phone" value={f.phone ?? ""} onChange={set("phone")} />
        <Field label="Email" type="email" value={f.email ?? ""} onChange={set("email")} />
        <Field label="Address" value={f.address ?? ""} onChange={set("address")} />
        <Field label="City" value={f.city ?? ""} onChange={set("city")} />
        <Field label="Attendant name" value={f.attendant_name ?? ""} onChange={set("attendant_name")} />
        <Field label="Attendant phone" value={f.attendant_phone ?? ""} onChange={set("attendant_phone")} />
        <Field label="Identity verified with" placeholder="e.g. Aadhaar card checked" value={f.verification_method} onChange={set("verification_method")} />
      </Grid>
      <label className="mt-2 flex items-center gap-2 text-sm"><input type="checkbox" checked={!!f.request_portal_account} onChange={(e) => setF({ ...f, request_portal_account: e.target.checked })} /> Request a patient portal account (activated by the Super Admin)</label>
      <div className="mt-3"><Button loading={a.busy} onClick={async () => {
        const r = await a.run(() => post<any>("/api/patients", f), (x: any) => `Registered ${x.patient.patient_id}.`);
        if (r) { setF({ verification_method: "" }); onDone(r.patient.patient_id); }
      }}>Register patient</Button></div>
      {a.feedback}
    </Card>
  );
}

function PatientAdmin({ patient }: { patient: PatientHit }) {
  const [f, setF] = useState<Record<string, string>>({});
  const a = useAction();
  return (
    <Card title={`${patient.full_name} · ${patient.patient_id}`} subtitle="Administrative details only — reception has no access to clinical information.">
      <Grid>
        {["phone", "email", "address", "city", "attendant_name", "attendant_phone"].map((k) =>
          <Field key={k} label={k.replace("_", " ")} value={f[k] ?? ""} placeholder="unchanged" onChange={(e) => setF({ ...f, [k]: e.target.value })} />)}
      </Grid>
      <div className="mt-3 flex gap-2">
        <Button size="sm" loading={a.busy} onClick={() => a.run(() => api.patch(`/api/patients/${patient.patient_id}/admin`, f), "Details updated.")}>Update details</Button>
        <Button size="sm" variant="secondary" onClick={() => a.run(() => post(`/api/patients/${patient.patient_id}/portal-request`, { email: f.email }), "Portal account requested; the Super Admin will verify and activate it.")}>Request portal account</Button>
      </div>
      {a.feedback}
    </Card>
  );
}

export default function ReceptionHome() {
  useDocumentTitle("Reception Desk");
  const [patient, setPatient] = useState<PatientHit | null>(null);
  return (
    <>
      <PageHeader icon={ConciergeBell} title="Reception Desk" description="Patient search and registration, check-in, emergency administrative registration and referral scheduling." />
      <OperatorGate><Desk patient={patient} setPatient={setPatient} /></OperatorGate>
    </>
  );
}

function Desk({ patient, setPatient }: { patient: PatientHit | null; setPatient: (p: PatientHit | null) => void }) {
  const d = useApi<any>("/api/reception/dashboard");
  const a = useAction();
  const status = (aid: string, s: string) => a.run(() => post(`/api/appointments/${aid}/status`, { status: s }), `Appointment ${s.toLowerCase()}.`).then(d.reload);
  return (
    <div className="space-y-4">
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Find a patient"><PatientPicker onPick={setPatient} />{patient && <div className="mt-3"><PatientAdmin patient={patient} /></div>}</Card>
        <RegisterPatient onDone={() => d.reload()} />
      </div>
      {a.feedback}
      <Card title={`Today's appointments${d.data ? ` (${d.data.today})` : ""}`}>
        {!d.data ? <Spinner /> : <SimpleTable rows={d.data.appointments} cols={[
          { label: "Time", render: (x: any) => x.start_at.slice(11) }, { label: "Patient", render: (x: any) => `${x.patient_name ?? ""} (${x.patient_id})` },
          { label: "Doctor", render: (x: any) => `${x.doctor_name} · ${x.department_name}` }, { label: "Type", render: (x: any) => x.appointment_type },
          { label: "Status", render: (x: any) => <StatusBadge status={x.status} /> },
          { label: "", render: (x: any) => ["Scheduled", "Confirmed"].includes(x.status) ? <div className="flex gap-1">
            <Button size="sm" onClick={() => status(x.appointment_id, "Checked in")}>Check in</Button>
            <Button size="sm" variant="ghost" onClick={() => status(x.appointment_id, "No-show")}>No-show</Button></div> : null },
        ]} empty="No appointments today." />}
      </Card>
      <Card title="Accepted referrals waiting for an appointment">
        {d.data && <SimpleTable rows={d.data.pending_referrals} cols={[
          { label: "Referral", render: (r: any) => r.referral_id }, { label: "Patient", render: (r: any) => `${r.patient_name ?? ""} (${r.patient_id})` },
          { label: "Department", render: (r: any) => r.to_department_name }, { label: "Urgency", render: (r: any) => r.urgency !== "routine" ? <Badge tone="bad">{r.urgency}</Badge> : "routine" },
        ]} empty="Nothing to schedule. Book referral consultations from Appointments (type: referral)." />}
      </Card>
      <Card title="Emergency queue (administrative view)">
        {d.data && <SimpleTable rows={d.data.emergency_queue} cols={[
          { label: "Case", render: (c: any) => c.case_id }, { label: "Patient", render: (c: any) => `${c.patient_name ?? c.patient_id}${c.temporary ? " (temporary)" : ""}` },
          { label: "Arrived", render: (c: any) => when(c.arrival_at) }, { label: "Priority", render: (c: any) => <PriorityBadge priority={c.priority} /> },
          { label: "Status", render: (c: any) => <StatusBadge status={c.status} /> }]} empty="No open emergency cases." />}
      </Card>
      <Alert tone="info">Reception cannot view or change clinical information. Emergency registration is on the Emergency page.</Alert>
    </div>
  );
}
