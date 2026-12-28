import { Stethoscope } from "lucide-react";
import { Link } from "react-router-dom";
import { Badge, Card, PageHeader, Spinner } from "../../components/ui";
import { useApi, useDocumentTitle } from "../../lib/hooks";
import { PatientCards } from "./MyPatients";
import { KeyValues, PriorityBadge, SimpleTable, StatusBadge, when } from "./common";

export default function DoctorHome() {
  useDocumentTitle("Clinical Dashboard");
  const d = useApi<any>("/api/doctor/dashboard");
  if (d.error) return <p className="text-bad">{d.error.message}</p>;
  if (!d.data) return <Spinner />;
  const x = d.data;
  const ref = (r: any) => <><Link className="text-brand hover:underline" to="/referrals">{r.referral_id}</Link> · {r.patient_name ?? r.patient_id} <StatusBadge status={r.status} /></>;
  return (
    <>
      <PageHeader icon={Stethoscope} title={`Dr ${x.profile.full_name}`} description={`${x.profile.profile?.specialization ?? ""} · ${x.department_name ?? x.profile.profile?.department_name ?? ""} · ${x.profile.profile?.professional_id ?? ""}`} />
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title={`Today's appointments (${x.today.length})`}><SimpleTable rows={x.today} cols={[
          { label: "Time", render: (a: any) => a.start_at.slice(11) }, { label: "Patient", render: (a: any) => <Link className="text-brand hover:underline" to={`/patient-record?id=${a.patient_id}`}>{a.patient_name ?? a.patient_id}</Link> },
          { label: "Type", render: (a: any) => a.appointment_type }, { label: "Status", render: (a: any) => <StatusBadge status={a.status} /> }]} empty="No appointments today." /></Card>
        <Card title="Emergency cases">
          <SimpleTable rows={[...x.emergency_cases, ...x.department_emergencies.filter((c: any) => !x.emergency_cases.some((m: any) => m.case_id === c.case_id))]} cols={[
            { label: "Case", render: (c: any) => <Link className="text-brand hover:underline" to="/emergency">{c.case_id}</Link> }, { label: "Patient", render: (c: any) => c.patient_name ?? c.patient_id },
            { label: "Priority", render: (c: any) => <>{c.critical ? <Badge tone="bad" className="mr-1">CRITICAL</Badge> : null}<PriorityBadge priority={c.priority} /></> },
            { label: "Assigned", render: (c: any) => c.doctor_name ?? "unassigned" }]} empty="No emergency cases." /></Card>
        <Card title="Assigned patients"><PatientCards patients={x.assigned_patients} /></Card>
        <Card title="Pending reviews (escalations, clarifications, replies)">
          <SimpleTable rows={x.pending_reviews} cols={[{ label: "When", render: (m: any) => when(m.created_at) }, { label: "From", render: (m: any) => m.from_name },
            { label: "Message", render: (m: any) => <><b>{m.subject}</b> {m.body} <Link className="text-brand hover:underline" to={`/patient-record?id=${m.patient_id}`}>record</Link></> }]} empty="Nothing waiting." />
          {x.clarifications.length > 0 && <p className="mt-2 text-sm text-warn">{x.clarifications.length} order(s) await your clarification.</p>}
        </Card>
        <Card title="Incoming referrals"><ul className="space-y-1 text-sm">{x.incoming_referrals.map((r: any) => <li key={r.referral_id}>{ref(r)}</li>)}{!x.incoming_referrals.length && <li className="text-ink-muted">None.</li>}</ul></Card>
        <Card title="Outgoing referrals"><ul className="space-y-1 text-sm">{x.outgoing_referrals.map((r: any) => <li key={r.referral_id}>{ref(r)}</li>)}{!x.outgoing_referrals.length && <li className="text-ink-muted">None.</li>}</ul></Card>
        <Card title="Investigation results awaiting review"><SimpleTable rows={x.results_to_review} cols={[{ label: "Order", render: (o: any) => o.order_id }, { label: "Patient", render: (o: any) => o.patient_id }, { label: "Description", render: (o: any) => o.description }, { label: "Completed", render: (o: any) => when(o.completed_at) }]} empty="Nothing to review." /></Card>
        <Card title="Recent updates on your patients"><SimpleTable rows={x.recent_updates} cols={[{ label: "When", render: (u: any) => when(u.created_at) }, { label: "Patient", render: (u: any) => u.patient_id }, { label: "Entry", render: (u: any) => `${u.doc_type.replace(/_/g, " ")} by ${u.author}` }]} empty="No recent updates." /></Card>
        <Card title="Upcoming appointments"><SimpleTable rows={x.upcoming.slice(0, 15)} cols={[{ label: "When", render: (a: any) => a.start_at }, { label: "Patient", render: (a: any) => a.patient_name ?? a.patient_id }, { label: "Type", render: (a: any) => a.appointment_type }]} empty="None." /></Card>
        <Card title="Pending documentation (drafts)"><SimpleTable rows={x.pending_documentation} cols={[{ label: "Patient", render: (r: any) => r.patient_id }, { label: "Type", render: (r: any) => r.doc_type }, { label: "Started", render: (r: any) => when(r.created_at) }]} empty="No drafts." /></Card>
      </div>
      <Card className="mt-4" title="Profile"><KeyValues items={[["Doctor ID", x.profile.profile?.professional_id], ["Department", x.profile.profile?.department_name], ["Specialization", x.profile.profile?.specialization], ["Qualifications", x.profile.profile?.qualifications], ["Employment", x.profile.profile?.employment_status]]} /></Card>
    </>
  );
}
