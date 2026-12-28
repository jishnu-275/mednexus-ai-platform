import { CalendarDays } from "lucide-react";
import { useEffect, useState } from "react";
import { request } from "../../api/client";
import { useAuth } from "../../auth/AuthContext";
import { Button, Card, Field, PageHeader, Select, Spinner } from "../../components/ui";
import { useApi, useDocumentTitle } from "../../lib/hooks";
import { AppointmentList } from "./Appointments";
import { Grid, SimpleTable, post, useAction } from "./common";

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
type Row = { weekday: number; on: boolean; start_time: string; end_time: string; slot_minutes: number; break_start: string; break_end: string };

export default function Schedule() {
  useDocumentTitle("My Schedule");
  const { user } = useAuth();
  const id = user!.id;
  const av = useApi<{ weekly: any[]; unavailable: any[] }>(`/api/doctors/${id}/availability`);
  const [rows, setRows] = useState<Row[]>([]);
  const [leave, setLeave] = useState<Record<string, string>>({ kind: "leave" });
  const a = useAction();
  useEffect(() => {
    if (!av.data) return;
    setRows(DAYS.map((_, i) => {
      const w = av.data!.weekly.find((x) => x.weekday === i);
      return { weekday: i, on: !!w, start_time: w?.start_time ?? "09:00", end_time: w?.end_time ?? "17:00", slot_minutes: w?.slot_minutes ?? 15, break_start: w?.break_start ?? "13:00", break_end: w?.break_end ?? "14:00" };
    }));
  }, [av.data]);
  const upd = (i: number, k: keyof Row, v: string | boolean | number) => setRows(rows.map((r, j) => (j === i ? { ...r, [k]: v } : r)));
  if (!av.data) return <Spinner />;
  return (
    <>
      <PageHeader icon={CalendarDays} title="My Schedule" description="Working days, consultation hours, appointment length, breaks and leave. Bookings are only possible inside these hours." />
      <Card title="Weekly consultation hours">
        <div className="space-y-2">{rows.map((r, i) => (
          <div key={i} className="flex flex-wrap items-end gap-2">
            <label className="flex w-20 items-center gap-1.5 text-sm"><input type="checkbox" checked={r.on} onChange={(e) => upd(i, "on", e.target.checked)} />{DAYS[i]}</label>
            {r.on && <>
              <Field label="From" type="time" value={r.start_time} onChange={(e) => upd(i, "start_time", e.target.value)} />
              <Field label="To" type="time" value={r.end_time} onChange={(e) => upd(i, "end_time", e.target.value)} />
              <Select label="Slot" value={String(r.slot_minutes)} onChange={(e) => upd(i, "slot_minutes", Number(e.target.value))}>{[10, 15, 20, 30, 45, 60].map((m) => <option key={m} value={m}>{m} min</option>)}</Select>
              <Field label="Break from" type="time" value={r.break_start} onChange={(e) => upd(i, "break_start", e.target.value)} />
              <Field label="Break to" type="time" value={r.break_end} onChange={(e) => upd(i, "break_end", e.target.value)} />
            </>}
          </div>))}</div>
        <div className="mt-3"><Button loading={a.busy} onClick={() => a.run(() => request(`/api/doctors/${id}/availability`, { method: "PUT", body: { weekly: rows.filter((r) => r.on).map((r) => ({ weekday: r.weekday, start_time: r.start_time, end_time: r.end_time, slot_minutes: r.slot_minutes, break_start: r.break_start, break_end: r.break_end })) } }), "Consultation hours saved.").then(av.reload)}>Save hours</Button></div>
        {a.feedback}
      </Card>
      <Card title="Leave and unavailability" className="mt-4">
        <Grid cols={4}>
          <Field label="From" placeholder="YYYY-MM-DD HH:MM" value={leave.start_at ?? ""} onChange={(e) => setLeave({ ...leave, start_at: e.target.value })} />
          <Field label="To" placeholder="YYYY-MM-DD HH:MM" value={leave.end_at ?? ""} onChange={(e) => setLeave({ ...leave, end_at: e.target.value })} />
          <Select label="Kind" value={leave.kind} onChange={(e) => setLeave({ ...leave, kind: e.target.value })}>{["leave", "absence", "break", "other"].map((k) => <option key={k}>{k}</option>)}</Select>
          <Field label="Reason" value={leave.reason ?? ""} onChange={(e) => setLeave({ ...leave, reason: e.target.value })} />
        </Grid>
        <div className="mt-3"><Button variant="secondary" onClick={() => a.run(() => post(`/api/doctors/${id}/unavailability`, leave), (r: any) => r.affected_appointments.length ? `Saved. ${r.affected_appointments.length} appointment(s) need rescheduling; reception was notified.` : "Saved.").then(av.reload)}>Add</Button></div>
        <div className="mt-3"><SimpleTable rows={av.data.unavailable} cols={[{ label: "From", render: (u: any) => u.start_at }, { label: "To", render: (u: any) => u.end_at }, { label: "Kind", render: (u: any) => u.kind }, { label: "Reason", render: (u: any) => u.reason ?? "—" }]} empty="No upcoming leave." /></div>
      </Card>
      <div className="mt-4"><AppointmentList doctorOnly /></div>
    </>
  );
}
