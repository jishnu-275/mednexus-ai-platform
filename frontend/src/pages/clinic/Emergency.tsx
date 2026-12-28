import { Siren } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { qs } from "../../api/client";
import { useAuth } from "../../auth/AuthContext";
import { Alert, Badge, Button, Card, Field, PageHeader, Select, Spinner } from "../../components/ui";
import { useApi, useDocumentTitle } from "../../lib/hooks";
import { Grid, KeyValues, PatientPicker, PriorityBadge, SimpleTable, StatusBadge, TextArea, post, useAction, useReference, when, type PatientHit } from "./common";
import { OperatorGate } from "./Reception";

function Register({ onDone }: { onDone: () => void }) {
  const ref = useReference();
  const [patient, setPatient] = useState<PatientHit | null>(null);
  const [unknown, setUnknown] = useState(false);
  const [f, setF] = useState<Record<string, string>>({});
  const a = useAction();
  return (
    <Card title="Emergency registration" subtitle="Treatment never waits for paperwork: register an unidentified patient now and link the permanent record later.">
      <div className="grid gap-3 lg:grid-cols-2">
        <div>
          {!unknown && !patient && <PatientPicker label="Existing patient (search to avoid duplicates)" onPick={setPatient} />}
          {patient && <p className="text-sm">Patient: <b>{patient.full_name}</b> ({patient.patient_id}) <Button size="sm" variant="ghost" onClick={() => setPatient(null)}>Change</Button></p>}
          <label className="mt-2 flex items-center gap-2 text-sm"><input type="checkbox" checked={unknown} onChange={(e) => { setUnknown(e.target.checked); setPatient(null); }} /> Unidentified / unconscious patient (temporary record)</label>
          {unknown && <Grid cols={2}>
            <Field label="Description" value={f.description ?? ""} placeholder="e.g. adult male, red jacket" onChange={(e) => setF({ ...f, description: e.target.value })} />
            <Field label="Approx. age" inputMode="numeric" value={f.approx_age ?? ""} onChange={(e) => setF({ ...f, approx_age: e.target.value })} />
          </Grid>}
        </div>
        <div className="space-y-3">
          <Field label="Emergency reason" value={f.reason ?? ""} onChange={(e) => setF({ ...f, reason: e.target.value })} />
          <Grid cols={2}>
            <Select label="Receiving department" value={f.receiving_department_id ?? ""} onChange={(e) => setF({ ...f, receiving_department_id: e.target.value })}>
              <option value="">Emergency (default)</option>{ref.data?.departments.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
            </Select>
            <Field label="Arrival mode" value={f.arrival_mode ?? ""} placeholder="Ambulance, walk-in…" onChange={(e) => setF({ ...f, arrival_mode: e.target.value })} />
          </Grid>
        </div>
      </div>
      <div className="mt-3"><Button variant="danger" icon={Siren} loading={a.busy} disabled={!patient && !unknown} onClick={async () => {
        const r = await a.run(() => post("/api/emergency/cases", { ...f, patient_id: patient?.patient_id, approx_age: f.approx_age ? Number(f.approx_age) : null }),
          (x: any) => `Case ${x.case_id} registered for ${x.patient_id}. ${x.nurses_notified} nurse(s) notified.`);
        if (r) { setF({}); setPatient(null); setUnknown(false); onDone(); }
      }}>Register emergency</Button></div>
      {a.feedback}
    </Card>
  );
}

function CaseDetail({ caseId, onChange }: { caseId: string; onChange: () => void }) {
  const { user } = useAuth();
  const ref = useReference();
  const d = useApi<any>(`/api/emergency/cases/${caseId}`);
  const [t, setT] = useState<Record<string, string>>({});
  const [close, setClose] = useState<Record<string, string>>({ status: "Closed" });
  const [link, setLink] = useState<PatientHit | null>(null);
  const [method, setMethod] = useState("");
  const a = useAction();
  const done = () => { d.reload(); onChange(); };
  if (d.error) return <Alert tone="warn">{d.error.message}</Alert>;
  if (!d.data) return <Spinner />;
  const c = d.data.case;
  const clinical = user?.role === "DOCTOR" || user?.role === "NURSE";
  return (
    <Card title={`${c.case_id} — ${d.data.patient?.full_name ?? c.patient_id}`} subtitle={`${c.reason} · arrived ${when(c.arrival_at)} · ${d.data.department_name}`}
      actions={<><StatusBadge status={c.status} /><PriorityBadge priority={c.priority} /></>}>
      <KeyValues items={[["Patient", <>{c.patient_id}{d.data.patient?.is_temporary ? <Badge tone="warn" className="ml-1">temporary</Badge> : null}</>],
        ["Doctor", d.data.doctor?.full_name], ["Nurse", d.data.nurse?.full_name], ["Disposition", c.disposition]]} />
      {clinical && <p className="mt-2 text-sm"><Link className="text-brand underline" to={`/patient-record?id=${c.patient_id}`}>Open full patient record</Link></p>}
      {user?.role === "NURSE" && c.status !== "Closed" && ref.data && (
        <div className="mt-4 rounded-lg border border-line p-3">
          <p className="mb-2 text-sm font-semibold">Triage assessment</p>
          <Grid cols={4}>
            {[["systolic", "Systolic"], ["diastolic", "Diastolic"], ["heart_rate", "Heart rate"], ["resp_rate", "Resp. rate"], ["spo2", "SpO2 %"], ["temperature", "Temp °C"]].map(([k, l]) =>
              <Field key={k} label={l} inputMode="decimal" value={t[k] ?? ""} onChange={(e) => setT({ ...t, [k]: e.target.value })} />)}
            <Select label="Consciousness" value={t.consciousness ?? ""} onChange={(e) => setT({ ...t, consciousness: e.target.value })}>
              <option value="">—</option>{["Alert", "Confused", "Voice", "Pain", "Unresponsive"].map((x) => <option key={x}>{x}</option>)}
            </Select>
            <Select label="Triage category (hospital protocol)" value={t.priority ?? ""} onChange={(e) => setT({ ...t, priority: e.target.value })}>
              <option value="">Choose…</option>{Object.entries(ref.data.triage_protocol).map(([k, v]) => <option key={k} value={k}>{k} — {v.name}</option>)}
            </Select>
          </Grid>
          <Grid cols={2}>
            <TextArea label="Presenting symptoms" value={t.symptoms ?? ""} onChange={(e) => setT({ ...t, symptoms: e.target.value })} />
            <TextArea label="Allergies / existing conditions" value={t.allergies ?? ""} onChange={(e) => setT({ ...t, allergies: e.target.value })} />
          </Grid>
          <TextArea label="Initial observations" value={t.observations ?? ""} onChange={(e) => setT({ ...t, observations: e.target.value })} />
          <p className="mt-2 text-xs text-ink-muted">Abnormal values are highlighted as decision support only; the category is your clinical decision.</p>
          <div className="mt-2 flex gap-2">
            <Button loading={a.busy} onClick={() => a.run(() => post(`/api/emergency/cases/${caseId}/triage`, t), (r: any) => `Triage ${r.priority} recorded${r.critical ? " — CRITICAL, doctors alerted" : ""}${r.red_flags.length ? ": " + r.red_flags.join(", ") : ""}.`).then((r) => { if (r) { setT({}); done(); } })}>Save triage</Button>
            {!c.assigned_nurse_id && <Button variant="secondary" onClick={() => a.run(() => post(`/api/emergency/cases/${caseId}/assign`, { nurse_id: "me" }), "You are the assigned nurse.").then(done)}>Take case</Button>}
          </div>
        </div>
      )}
      {user?.role === "DOCTOR" && c.status !== "Closed" && (
        <div className="mt-4 space-y-3 rounded-lg border border-line p-3">
          {c.assigned_doctor_id !== user.id && <Button onClick={() => a.run(() => post(`/api/emergency/cases/${caseId}/assign`, { doctor_id: "me" }), "You are now the treating doctor.").then(done)}>Take case</Button>}
          <Grid>
            <Select label="Close / transfer" value={close.status} onChange={(e) => setClose({ ...close, status: e.target.value })}><option>Closed</option><option>Transferred</option><option>Observation</option></Select>
            {close.status === "Closed" && <Select label="Disposition" value={close.disposition ?? ""} onChange={(e) => setClose({ ...close, disposition: e.target.value })}>
              <option value="">Choose…</option>{ref.data?.dispositions.map((x) => <option key={x}>{x}</option>)}</Select>}
            {close.status === "Transferred" && <Field label="Transfer to" value={close.transfer_to ?? ""} onChange={(e) => setClose({ ...close, transfer_to: e.target.value })} />}
          </Grid>
          <TextArea label="Documentation" value={close.closure_notes ?? ""} onChange={(e) => setClose({ ...close, closure_notes: e.target.value })} />
          <Button variant="secondary" loading={a.busy} onClick={() => a.run(() => post(`/api/emergency/cases/${caseId}/status`, close), "Case updated.").then(done)}>Update case</Button>
        </div>
      )}
      {d.data.patient?.is_temporary && (user?.role === "RECEPTIONIST") && (
        <div className="mt-4 rounded-lg border border-line p-3">
          <p className="mb-2 text-sm font-semibold">Link to the patient's permanent record</p>
          {link ? <p className="text-sm">Link to <b>{link.full_name}</b> ({link.patient_id})</p> : <PatientPicker onPick={setLink} />}
          <Field label="How was identity verified?" value={method} onChange={(e) => setMethod(e.target.value)} />
          <div className="mt-2"><Button disabled={!link} onClick={() => a.run(() => post(`/api/patients/${c.patient_id}/link`, { patient_id: link?.patient_id, verification_method: method }), "Linked to the permanent record.").then(done)}>Link records</Button></div>
        </div>
      )}
      {a.feedback}
      {clinical && <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <div><p className="mb-1 text-sm font-semibold">Triage history</p><SimpleTable rows={d.data.triage ?? []} cols={[{ label: "When", render: (x: any) => when(x.assessed_at) }, { label: "Cat.", render: (x: any) => x.priority }, { label: "Vitals", render: (x: any) => `BP ${x.systolic ?? "–"}/${x.diastolic ?? "–"} HR ${x.heart_rate ?? "–"} SpO2 ${x.spo2 ?? "–"}` }, { label: "Flags", render: (x: any) => x.red_flags ?? "—" }, { label: "Nurse", render: (x: any) => x.nurse_name }]} empty="Not triaged yet." /></div>
        <div><p className="mb-1 text-sm font-semibold">Orders</p><SimpleTable rows={d.data.orders ?? []} cols={[{ label: "Order", render: (o: any) => `${o.order_id} ${o.description}` }, { label: "Priority", render: (o: any) => o.priority }, { label: "Status", render: (o: any) => <StatusBadge status={o.status} /> }]} empty="No orders." /></div>
      </div>}
    </Card>
  );
}

export default function Emergency() {
  useDocumentTitle("Emergency");
  const { user, can } = useAuth();
  const ref = useReference();
  const [filters, setFilters] = useState<Record<string, string>>({});
  const [selected, setSelected] = useState<string | null>(null);
  const q = useApi<{ cases: any[] }>(`/api/emergency/cases${qs(filters)}`);
  const content = (
    <>
      {can("emergency.register") && <Register onDone={q.reload} />}
      <Card title="Emergency queue" className="mt-4" actions={
        <div className="flex flex-wrap gap-2">
          <Select aria-label="Priority" value={filters.priority ?? ""} onChange={(e) => setFilters({ ...filters, priority: e.target.value })}><option value="">All priorities</option>{[1, 2, 3, 4, 5].map((p) => <option key={p}>{p}</option>)}</Select>
          <Select aria-label="Department" value={filters.department_id ?? ""} onChange={(e) => setFilters({ ...filters, department_id: e.target.value })}><option value="">All departments</option>{ref.data?.departments.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}</Select>
          <Select aria-label="Status" value={filters.status ?? ""} onChange={(e) => setFilters({ ...filters, status: e.target.value })}><option value="">Open cases</option>{["Awaiting triage", "Triaged", "Under treatment", "Observation", "Transferred", "Closed"].map((s) => <option key={s}>{s}</option>)}</Select>
          {user?.role === "DOCTOR" && <Select aria-label="Doctor" value={filters.doctor_id ?? ""} onChange={(e) => setFilters({ ...filters, doctor_id: e.target.value })}><option value="">Any doctor</option><option value={String(user.id)}>Assigned to me</option></Select>}
        </div>}>
        {!q.data ? <Spinner /> : <SimpleTable rows={q.data.cases} cols={[
          { label: "Case", render: (c: any) => <button className="text-left text-brand hover:underline" onClick={() => setSelected(c.case_id)}>{c.case_id}<span className="block text-xs text-ink-muted">{c.patient_name ?? c.patient_id}{c.temporary ? " · temporary" : ""}</span></button> },
          { label: "Priority", render: (c: any) => <>{c.critical ? <Badge tone="bad" className="mr-1">CRITICAL</Badge> : null}<PriorityBadge priority={c.priority} name={c.priority_name} /></> },
          { label: "Arrived", render: (c: any) => <>{when(c.arrival_at)}<span className="block text-xs text-ink-muted">{Math.max(0, Math.round((Date.now() - Date.parse(c.arrival_at)) / 60000))} min ago</span></> },
          { label: "Reason", render: (c: any) => c.reason }, { label: "Department", render: (c: any) => c.department_name },
          { label: "Doctor / nurse", render: (c: any) => `${c.doctor_name ?? "—"} / ${c.nurse_name ?? "—"}` },
          { label: "Status", render: (c: any) => <StatusBadge status={c.status} /> },
          ...(user?.role !== "RECEPTIONIST" ? [{ label: "Pending", render: (c: any) => `${c.pending_orders ?? 0} orders · ${c.pending_investigations ?? 0} inv.` },
            { label: "Last update", render: (c: any) => c.last_update ? `${c.last_update.doc_type.replace(/_/g, " ")} ${when(c.last_update.created_at)}` : "—" }] : []),
        ]} empty="No emergency cases." />}
      </Card>
      {selected && <div className="mt-4"><CaseDetail key={selected} caseId={selected} onChange={q.reload} /></div>}
    </>
  );
  return (
    <>
      <PageHeader icon={Siren} title="Emergency" description="Registration, triage and the live emergency queue. Critical cases are highlighted; the system never decides whether a patient can wait." />
      {user?.role === "RECEPTIONIST" ? <OperatorGate>{content}</OperatorGate> : content}
    </>
  );
}
