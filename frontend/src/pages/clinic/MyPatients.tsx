import { UserRound } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { Badge, Card, PageHeader, Spinner } from "../../components/ui";
import { useApi, useDocumentTitle } from "../../lib/hooks";
import { PatientPicker, PriorityBadge, SimpleTable } from "./common";

export function PatientCards({ patients }: { patients: any[] }) {
  const navigate = useNavigate();
  return (
    <SimpleTable rows={patients} cols={[
      { label: "Patient", render: (p: any) => <button className="text-left text-brand hover:underline" onClick={() => navigate(`/patient-record?id=${p.patient_id}`)}>{p.full_name ?? p.patient_id}<span className="block text-xs text-ink-muted">{p.patient_id}{p.temporary ? " · temporary" : ""}</span></button> },
      { label: "Latest vitals", render: (p: any) => p.latest_vitals ? `BP ${p.latest_vitals.systolic ?? "–"}/${p.latest_vitals.diastolic ?? "–"} · HR ${p.latest_vitals.heart_rate ?? "–"} · SpO2 ${p.latest_vitals.spo2 ?? "–"}` : "—" },
      { label: "Alerts", render: (p: any) => p.flags?.length ? <Badge tone="bad">{p.flags.join(", ")}</Badge> : "—" },
      { label: "Emergency", render: (p: any) => p.emergency_case ? <PriorityBadge priority={p.emergency_case.priority} name={p.emergency_case.case_id} /> : "—" },
    ]} empty="No patients assigned to you." />
  );
}

export default function MyPatients() {
  useDocumentTitle("My Patients");
  const navigate = useNavigate();
  const data = useApi<{ patients: any[] }>("/api/clinical/my-patients");
  return (
    <>
      <PageHeader icon={UserRound} title="My Patients" description="Patients in your care. Records open only for your care relationship, an authorised referral, or audited emergency access." />
      <Card className="mb-4"><PatientPicker label="Open a patient record" onPick={(p) => navigate(`/patient-record?id=${p.patient_id}`)} /></Card>
      <Card title="In my care">{data.data ? <PatientCards patients={data.data.patients} /> : <Spinner />}</Card>
    </>
  );
}
