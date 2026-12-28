import { HeartPulse } from "lucide-react";
import { Alert, Badge, Button, Card, PageHeader, Spinner } from "../../components/ui";
import { useApi, useDocumentTitle } from "../../lib/hooks";
import { KeyValues, SimpleTable, StatusBadge, post, useAction, when } from "./common";

export default function Portal() {
  useDocumentTitle("My Health Record");
  const d = useApi<any>("/api/portal");
  const a = useAction();
  if (d.error) return <><PageHeader icon={HeartPulse} title="My Health Record" /><Alert tone="info">{d.error.message}</Alert></>;
  if (!d.data) return <Spinner />;
  const x = d.data;
  const now = new Date().toISOString().slice(0, 16).replace("T", " ");
  return (
    <>
      <PageHeader icon={HeartPulse} title="My Health Record" description="Your appointments and the results and summaries your care team has released to you." />
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="My details"><KeyValues items={[["Patient ID", x.patient.patient_id], ["Name", x.patient.full_name], ["Date of birth", x.patient.date_of_birth], ["Blood group", x.patient.blood_group]]} /></Card>
        <Card title="My doctors"><ul className="text-sm">{x.doctors.map((dr: any, i: number) => <li key={i}>{dr.name} — {dr.department}</li>)}{!x.doctors.length && <li className="text-ink-muted">None yet.</li>}</ul></Card>
        <Card title="Upcoming appointments"><SimpleTable rows={x.appointments.filter((ap: any) => ap.start_at >= now && !["Cancelled", "Rescheduled"].includes(ap.status))} cols={[{ label: "When", render: (ap: any) => ap.start_at }, { label: "Doctor", render: (ap: any) => `${ap.doctor_name} (${ap.department_name})` }, { label: "Status", render: (ap: any) => <StatusBadge status={ap.status} /> }]} empty="No upcoming appointments." /></Card>
        <Card title="Referrals"><SimpleTable rows={x.referrals} cols={[{ label: "Referral", render: (r: any) => r.referral_id }, { label: "To", render: (r: any) => r.to_department_name }, { label: "Status", render: (r: any) => <StatusBadge status={r.status} /> }]} empty="No referrals." /></Card>
        <Card title="Released reports and summaries"><SimpleTable rows={x.released_documents} cols={[{ label: "Released", render: (r: any) => when(r.released_at) }, { label: "Type", render: (r: any) => r.doc_type.replace(/_/g, " ") }, { label: "Doctor", render: (r: any) => r.author_name }, { label: "Content", render: (r: any) => r.body }]} empty="Nothing released yet." /></Card>
        <Card title="Completed consultations"><SimpleTable rows={x.consultations.slice(0, 20)} cols={[{ label: "When", render: (c: any) => c.arrival_datetime }, { label: "Type", render: (c: any) => c.encounter_type }, { label: "Department", render: (c: any) => c.department_name }, { label: "Doctor", render: (c: any) => c.doctor ?? "—" }]} empty="None." /></Card>
        <Card title="Diagnoses"><SimpleTable rows={x.diagnoses.slice(0, 20)} cols={[{ label: "Diagnosis", render: (r: any) => r.diagnosis_name }, { label: "Status", render: (r: any) => r.status }, { label: "When", render: (r: any) => r.arrival_datetime }]} empty="None." /></Card>
        <Card title="Laboratory results"><SimpleTable rows={x.lab_results.slice(0, 30)} cols={[{ label: "Test", render: (r: any) => r.test_name }, { label: "Result", render: (r: any) => `${r.result_value ?? r.result_text ?? ""} ${r.unit ?? ""}` }, { label: "Flag", render: (r: any) => r.flag ?? "—" }, { label: "Date", render: (r: any) => r.resulted_at }]} empty="None." /></Card>
        <Card title="Radiology reports"><SimpleTable rows={x.radiology} cols={[{ label: "Study", render: (r: any) => `${r.modality} ${r.body_region}` }, { label: "Date", render: (r: any) => r.performed_at }, { label: "Report", render: (r: any) => r.report_text ?? "—" }]} empty="None." /></Card>
        <Card title="Prescriptions and medications"><SimpleTable rows={[...x.medications.map((m: any) => ({ when: m.created_at, name: m.medication, dose: `${m.dose} ${m.route} ${m.frequency ?? ""}` })), ...x.prescriptions.slice(0, 30).map((p: any) => ({ when: p.prescribed_at, name: p.medicine_name, dose: `${p.dose} ${p.route} ${p.frequency}` }))]} cols={[{ label: "When", render: (r: any) => when(r.when) }, { label: "Medicine", render: (r: any) => r.name }, { label: "Dose", render: (r: any) => r.dose }]} empty="None." /></Card>
        <Card title="Discharge summaries &amp; follow-up"><SimpleTable rows={x.discharge_summaries} cols={[{ label: "Discharged", render: (r: any) => r.discharge_date }, { label: "Summary", render: (r: any) => r.final_diagnosis_summary }, { label: "Follow up in", render: (r: any) => r.follow_up_days ? `${r.follow_up_days} days` : "—" }]} empty="None." /></Card>
        <Card title="Emergency visits"><SimpleTable rows={[...x.emergency_cases.map((c: any) => ({ at: c.arrival_at, what: c.reason, out: c.disposition ?? c.status })), ...x.emergency_visits.map((v: any) => ({ at: v.arrival_datetime, what: v.presenting_problem, out: v.disposition }))]} cols={[{ label: "When", render: (r: any) => when(r.at) }, { label: "Reason", render: (r: any) => r.what }, { label: "Outcome", render: (r: any) => r.out ?? "—" }]} empty="None." /></Card>
        <Card title="Consent to share my records">
          {a.feedback}
          <SimpleTable rows={x.consents} cols={[{ label: "Shared with", render: (c: any) => c.department_name ?? "—" }, { label: "Purpose", render: (c: any) => c.purpose }, { label: "Records", render: (c: any) => c.categories.join(", ") }, { label: "Until", render: (c: any) => when(c.expires_at) },
            { label: "", render: (c: any) => c.withdrawn_at ? <Badge>Withdrawn</Badge> : c.method === "legal_basis" ? <Badge>Legal basis</Badge> : <Button size="sm" variant="ghost" onClick={() => a.run(() => post(`/api/consents/${c.id}/withdraw`), "Consent withdrawn; access ended.").then(d.reload)}>Withdraw</Button> }]} empty="No sharing consents." />
        </Card>
      </div>
    </>
  );
}
