import { Bell } from "lucide-react";
import { Link } from "react-router-dom";
import { useAuth } from "../../auth/AuthContext";
import { Badge, Button, Card, PageHeader, Spinner } from "../../components/ui";
import { useApi, useDocumentTitle } from "../../lib/hooks";
import { SimpleTable, post, when } from "./common";

export default function Notifications() {
  useDocumentTitle("Notifications");
  const { can } = useAuth();
  const n = useApi<{ notifications: any[]; unread: number }>("/api/notifications");
  const m = useApi<{ messages: any[] }>(can("messages.clinical") ? "/api/messages" : null);
  return (
    <>
      <PageHeader icon={Bell} title="Notifications" description="Emergencies, orders, referrals, appointments and messages addressed to you."
        actions={<Button variant="secondary" onClick={() => post("/api/notifications/read").then(() => { n.reload(); m.reload(); })}>Mark all read</Button>} />
      <Card title={`Notifications${n.data?.unread ? ` (${n.data.unread} unread)` : ""}`}>
        {!n.data ? <Spinner /> : (
          <ul className="divide-y divide-line">
            {n.data.notifications.map((x) => (
              <li key={x.id} className="flex items-start justify-between gap-3 py-2">
                <div>
                  <p className={x.read_at ? "text-sm text-ink-soft" : "text-sm font-semibold text-ink"}>{x.priority === "high" && <Badge tone="bad" className="mr-1">!</Badge>}{x.title}</p>
                  {x.body && <p className="text-sm text-ink-soft">{x.body}</p>}
                  <p className="text-xs text-ink-muted">{when(x.created_at)}{x.patient_id ? ` · ${x.patient_id}` : ""}</p>
                </div>
                <div className="flex shrink-0 gap-1">
                  {x.patient_id && can("clinical.view") && <Link className="text-xs text-brand hover:underline" to={`/patient-record?id=${x.patient_id}`}>Open record</Link>}
                  {!x.read_at && <Button size="sm" variant="ghost" onClick={() => post("/api/notifications/read", { ids: [x.id] }).then(n.reload)}>Read</Button>}
                </div>
              </li>
            ))}
            {!n.data.notifications.length && <p className="py-3 text-sm text-ink-muted">No notifications.</p>}
          </ul>
        )}
      </Card>
      {m.data && (
        <Card title="Clinical messages" className="mt-4">
          <SimpleTable rows={m.data.messages} cols={[
            { label: "When", render: (x: any) => when(x.created_at) }, { label: "From → To", render: (x: any) => `${x.from_name} → ${x.to_name}` },
            { label: "Type", render: (x: any) => x.kind }, { label: "Patient", render: (x: any) => x.patient_id },
            { label: "Message", render: (x: any) => <><b>{x.subject}</b> {x.body}</> }]} empty="No messages." />
        </Card>
      )}
    </>
  );
}
