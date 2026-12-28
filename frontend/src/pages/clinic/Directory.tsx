import { BookUser } from "lucide-react";
import { useState } from "react";
import { qs } from "../../api/client";
import { Badge, Card, Field, PageHeader, Select, Spinner } from "../../components/ui";
import { useApi, useDocumentTitle } from "../../lib/hooks";
import { SimpleTable, useReference } from "./common";

export default function Directory() {
  useDocumentTitle("Doctor Directory");
  const ref = useReference();
  const [f, setF] = useState<Record<string, string>>({});
  const d = useApi<{ doctors: any[] }>(`/api/directory/doctors${qs(f)}`);
  return (
    <>
      <PageHeader icon={BookUser} title="Doctor Directory" description="Doctors by department and specialization." />
      <Card actions={<div className="flex flex-wrap gap-2">
        <Select aria-label="Department" value={f.department_id ?? ""} onChange={(e) => setF({ ...f, department_id: e.target.value })}><option value="">All departments</option>{ref.data?.departments.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}</Select>
        <Field label="" aria-label="Specialization" placeholder="Specialization" value={f.specialization ?? ""} onChange={(e) => setF({ ...f, specialization: e.target.value })} />
        <Field label="" aria-label="Name" placeholder="Name" value={f.q ?? ""} onChange={(e) => setF({ ...f, q: e.target.value })} />
      </div>}>
        {!d.data ? <Spinner /> : <SimpleTable rows={d.data.doctors} cols={[
          { label: "Doctor", render: (x: any) => x.full_name }, { label: "Department", render: (x: any) => x.department_name },
          { label: "Specialization", render: (x: any) => x.specialization }, { label: "Qualifications", render: (x: any) => x.qualifications ?? "—" },
          { label: "Bookable", render: (x: any) => x.has_hours ? <Badge tone="good">Hours set</Badge> : <Badge>No hours</Badge> }]} empty="No doctors found." />}
      </Card>
    </>
  );
}
