import { HeartHandshake } from "lucide-react";
import { Link } from "react-router-dom";
import { Badge, Card, PageHeader, Spinner } from "../../components/ui";
import { useApi, useDocumentTitle } from "../../lib/hooks";
import { PatientCards } from "./MyPatients";
import { KeyValues, PriorityBadge, SimpleTable, StatusBadge, when } from "./common";

export default function NurseHome() {
  useDocumentTitle("Nursing Station");
  const d = useApi<any>("/api/nurse/dashboard");
  if (d.error) return <p className="text-bad">{d.error.message}</p>;
  if (!d.data) return <Spinner />;
  const x = d.data;
  const rec = (pid: string) => <Link className="text-brand hover:underline" to={`/patient-record?id=${pid}`}>{pid}</Link>;
  return (
    <>
      <PageHeader icon={HeartHandshake} title={x.profile.full_name} description={`Nurse ${x.profile.profile?.professional_id ?? ""} · ${x.profile.department_name ?? ""} · ${x.profile.profile?.shift ?? ""} shift`} />
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Patients awaiting triage"><SimpleTable rows={x.awaiting_assessment} cols={[{ label: "Case", render: (c: any) => <Link className="text-brand hover:underline" to="/emergency">{c.case_id}</Link> }, { label: "Patient", render: (c: any) => c.patient_id }, { label: "Arrived", render: (c: any) => when(c.arrival_at) }, { label: "Reason", render: (c: any) => c.reason }]} empty="Nobody waiting." /></Card>
        <Card title="Emergency cases"><SimpleTable rows={x.emergency_cases} cols={[{ label: "Case", render: (c: any) => c.case_id }, { label: "Patient", render: (c: any) => c.patient_name ?? c.patient_id }, { label: "Priority", render: (c: any) => <>{c.critical ? <Badge tone="bad" className="mr-1">CRITICAL</Badge> : null}<PriorityBadge priority={c.priority} /></> }, { label: "Status", render: (c: any) => <StatusBadge status={c.status} /> }]} empty="No open cases." /></Card>
        <Card title="Assigned patients &amp; current status"><PatientCards patients={x.assigned_patients} /></Card>
        <Card title="Pending doctor orders"><SimpleTable rows={x.pending_orders} cols={[{ label: "Patient", render: (o: any) => rec(o.patient_id) }, { label: "Order", render: (o: any) => `${o.order_type}: ${o.description}` }, { label: "Priority", render: (o: any) => o.priority }, { label: "Status", render: (o: any) => <StatusBadge status={o.status} /> }, { label: "Doctor", render: (o: any) => o.doctor_name }]} empty="No pending orders." /></Card>
        <Card title="Medication administration schedule"><SimpleTable rows={x.medication_schedule} cols={[{ label: "Patient", render: (o: any) => rec(o.patient_id) }, { label: "Medication", render: (o: any) => `${o.medication} ${o.dose} ${o.route}` }, { label: "Frequency", render: (o: any) => o.frequency ?? "—" }, { label: "Last", render: (o: any) => o.last_administration ? `${o.last_administration.status} ${when(o.last_administration.last_at)}` : "not yet" }]} empty="No active medication orders." /></Card>
        <Card title="Nursing tasks"><SimpleTable rows={x.nursing_tasks} cols={[{ label: "Patient", render: (o: any) => rec(o.patient_id) }, { label: "Task", render: (o: any) => o.description }, { label: "Priority", render: (o: any) => o.priority }]} empty="No tasks." /></Card>
        <Card title="Pending handovers"><SimpleTable rows={x.pending_handovers} cols={[{ label: "From", render: (m: any) => m.from_name }, { label: "Patient", render: (m: any) => rec(m.patient_id) }, { label: "Handover", render: (m: any) => m.body }]} empty="No handovers." /></Card>
        <Card title="Patient transfers"><SimpleTable rows={x.transfers} cols={[{ label: "Case", render: (c: any) => c.case_id }, { label: "Patient", render: (c: any) => c.patient_id }, { label: "To", render: (c: any) => c.transfer_to }, { label: "When", render: (c: any) => when(c.closed_at) }]} empty="No transfers." /></Card>
        <Card title="Notifications"><ul className="space-y-1 text-sm">{x.notifications.slice(0, 12).map((n: any) => <li key={n.id}>{n.priority === "high" ? <Badge tone="bad" className="mr-1">!</Badge> : null}{n.title} <span className="text-xs text-ink-muted">{when(n.created_at)}</span></li>)}{!x.notifications.length && <li className="text-ink-muted">None.</li>}</ul></Card>
        <Card title="Profile"><KeyValues items={[["Nurse ID", x.profile.profile?.professional_id], ["Department", x.profile.department_name], ["Shift", x.profile.profile?.shift], ["Employment", x.profile.profile?.employment_status]]} /></Card>
      </div>
    </>
  );
}
