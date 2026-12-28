import { CalendarClock } from "lucide-react";
import { useState } from "react";
import { qs } from "../../api/client";
import { useAuth } from "../../auth/AuthContext";
import { Button, Card, Field, PageHeader, Select, Spinner } from "../../components/ui";
import { useApi, useDocumentTitle } from "../../lib/hooks";
import { Grid, PatientPicker, SimpleTable, StatusBadge, post, useAction, useReference, type PatientHit } from "./common";
import { OperatorGate } from "./Reception";

const today = () => new Date().toISOString().slice(0, 10);
const NEXT: Record<string, string[]> = { Scheduled: ["Confirmed", "Checked in", "No-show"], Confirmed: ["Checked in", "No-show"], "Checked in": ["In consultation"], "In consultation": ["Completed"] };

export function BookAppointment({ onDone, presetDoctor }: { onDone: (day: string) => void; presetDoctor?: number }) {
  const ref = useReference();
  const [patient, setPatient] = useState<PatientHit | null>(null);
  const [f, setF] = useState<Record<string, string>>({ appointment_type: "routine", date: today(), doctor: presetDoctor ? String(presetDoctor) : "" });
  const docs = useApi<{ doctors: any[] }>(`/api/directory/doctors${qs({ department_id: f.department_id, specialization: f.specialization })}`);
  const slots = useApi<{ slots: { start_at: string }[] }>(f.doctor && f.date ? `/api/doctors/${f.doctor}/slots?date=${f.date}` : null);
  const a = useAction();
  return (
    <Card title="Book an appointment" subtitle="Only free slots inside the doctor's consultation hours are offered; overlapping bookings are refused.">
      <div className="grid gap-4 lg:grid-cols-2">
        <div>{patient ? <p className="text-sm">Patient: <b>{patient.full_name}</b> ({patient.patient_id}) <Button size="sm" variant="ghost" onClick={() => setPatient(null)}>Change</Button></p> : <PatientPicker onPick={setPatient} />}</div>
        <Grid cols={2}>
          <Select label="Department" value={f.department_id ?? ""} onChange={(e) => setF({ ...f, department_id: e.target.value, doctor: "" })}>
            <option value="">Any</option>{ref.data?.departments.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
          </Select>
          <Field label="Specialization" value={f.specialization ?? ""} onChange={(e) => setF({ ...f, specialization: e.target.value })} />
          <Select label="Doctor" value={f.doctor} onChange={(e) => setF({ ...f, doctor: e.target.value })}>
            <option value="">Choose…</option>{(docs.data?.doctors ?? []).map((d) => <option key={d.id} value={d.id} disabled={!d.has_hours}>{d.full_name} — {d.specialization} ({d.department_name}){d.has_hours ? "" : " · no hours set"}</option>)}
          </Select>
          <Field label="Date" type="date" value={f.date} onChange={(e) => setF({ ...f, date: e.target.value })} />
          <Select label="Type" value={f.appointment_type} onChange={(e) => setF({ ...f, appointment_type: e.target.value })}>{["routine", "follow_up", "specialist", "referral"].map((t) => <option key={t} value={t}>{t.replace("_", "-")}</option>)}</Select>
          {f.appointment_type === "referral" && <Field label="Referral ID" value={f.referral_id ?? ""} onChange={(e) => setF({ ...f, referral_id: e.target.value })} />}
          <Field label="Consultation reason" value={f.reason ?? ""} onChange={(e) => setF({ ...f, reason: e.target.value })} />
        </Grid>
      </div>
      {f.doctor && <div className="mt-3"><p className="label">Free slots</p>
        {slots.error ? <p className="text-sm text-bad">{slots.error.message}</p> : !slots.data ? <Spinner /> : slots.data.slots.length === 0 ? <p className="text-sm text-ink-muted">No free slots on this day.</p> :
          <div className="flex flex-wrap gap-1.5">{slots.data.slots.map((s) => (
            <button key={s.start_at} type="button" onClick={() => setF({ ...f, start_at: s.start_at })}
              className={`rounded-md border px-2 py-1 text-xs ${f.start_at === s.start_at ? "border-brand bg-brand text-brand-ink" : "border-line hover:bg-raised"}`}>{s.start_at.slice(11)}</button>))}</div>}
      </div>}
      <div className="mt-3"><Button loading={a.busy} disabled={!patient || !f.start_at} onClick={async () => {
        const r = await a.run(() => post("/api/appointments", { patient_id: patient?.patient_id, doctor_user_id: Number(f.doctor), start_at: f.start_at, appointment_type: f.appointment_type, reason: f.reason, referral_id: f.referral_id || undefined }),
          (x: any) => `Booked ${x.appointment_id} at ${x.start_at}.`);
        if (r) { setF({ ...f, start_at: "" }); slots.reload(); onDone(f.date); }
      }}>Book</Button></div>
      {a.feedback}
    </Card>
  );
}

export function AppointmentList({ doctorOnly, initialDay }: { doctorOnly?: boolean; initialDay?: string }) {
  const [day, setDay] = useState(initialDay || today());
  const [move, setMove] = useState<Record<string, string>>({});
  const list = useApi<{ appointments: any[] }>(`/api/appointments${qs({ day })}`);
  const a = useAction();
  const done = () => list.reload();
  return (
    <Card title="Appointments" actions={<Field label="" aria-label="Day" type="date" value={day} onChange={(e) => setDay(e.target.value)} />}>
      {a.feedback}
      {!list.data ? <Spinner /> : <SimpleTable rows={list.data.appointments} cols={[
        { label: "Time", render: (x: any) => `${x.start_at.slice(11)}–${x.end_at.slice(11)}` },
        { label: "Patient", render: (x: any) => `${x.patient_name ?? ""} (${x.patient_id})` },
        ...(doctorOnly ? [] : [{ label: "Doctor", render: (x: any) => `${x.doctor_name} · ${x.department_name}` }]),
        { label: "Type / reason", render: (x: any) => `${x.appointment_type.replace("_", "-")}${x.reason ? " · " + x.reason : ""}` },
        { label: "Status", render: (x: any) => <><StatusBadge status={x.status} />{x.cancel_reason ? <span className="block text-xs text-ink-muted">{x.cancel_reason}</span> : null}</> },
        { label: "Actions", render: (x: any) => (
          <div className="flex flex-wrap gap-1">
            {(NEXT[x.status] ?? []).map((s) => <Button key={s} size="sm" variant="secondary" onClick={() => a.run(() => post(`/api/appointments/${x.appointment_id}/status`, { status: s }), `${s}.`).then(done)}>{s}</Button>)}
            {["Scheduled", "Confirmed"].includes(x.status) && <>
              <input aria-label="New time" className="input w-40 py-1 text-xs" placeholder="YYYY-MM-DD HH:MM" value={move[x.appointment_id] ?? ""} onChange={(e) => setMove({ ...move, [x.appointment_id]: e.target.value })} />
              <Button size="sm" variant="ghost" onClick={() => a.run(() => post(`/api/appointments/${x.appointment_id}/reschedule`, { start_at: move[x.appointment_id], reason: move[`r${x.appointment_id}`] || "Rescheduled" }), (r: any) => `Rescheduled to ${r.start_at} (${r.appointment_id}).`).then(done)}>Reschedule</Button>
              <input aria-label="Cancellation reason" className="input w-36 py-1 text-xs" placeholder="Reason" value={move[`r${x.appointment_id}`] ?? ""} onChange={(e) => setMove({ ...move, [`r${x.appointment_id}`]: e.target.value })} />
              <Button size="sm" variant="ghost" onClick={() => a.run(() => post(`/api/appointments/${x.appointment_id}/status`, { status: "Cancelled", reason: move[`r${x.appointment_id}`] }), "Cancelled.").then(done)}>Cancel</Button>
            </>}
          </div>) },
      ]} empty="No appointments on this day." />}
    </Card>
  );
}

export default function Appointments() {
  useDocumentTitle("Appointments");
  const { user } = useAuth();
  // After a booking the list re-mounts on the booked day, so the new appointment is visible at once.
  const [last, setLast] = useState({ tick: 0, day: today() });
  return (
    <>
      <PageHeader icon={CalendarClock} title="Appointments" description="Search doctors by department or specialization, book free slots, confirm, check in, reschedule or cancel with a reason." />
      <OperatorGate>
        <div className="space-y-4">
          <BookAppointment onDone={(day) => setLast((p) => ({ tick: p.tick + 1, day }))} presetDoctor={user?.role === "DOCTOR" ? user.id : undefined} />
          <AppointmentList key={last.tick} initialDay={last.day} doctorOnly={user?.role === "DOCTOR"} />
        </div>
      </OperatorGate>
    </>
  );
}
