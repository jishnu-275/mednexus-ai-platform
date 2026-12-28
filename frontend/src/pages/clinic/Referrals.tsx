import { Share2 } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { Badge, Button, Card, Field, PageHeader, Spinner, Tabs } from "../../components/ui";
import { useApi, useDocumentTitle } from "../../lib/hooks";
import { KeyValues, StatusBadge, post, useAction, when } from "./common";

function ReferralCard({ r, incoming, onChange }: { r: any; incoming: boolean; onChange: () => void }) {
  const [note, setNote] = useState("");
  const a = useAction();
  const act = (action: string, ok: string) => a.run(() => post(`/api/referrals/${r.referral_id}/${action}`, { note }), ok).then((x) => { if (x) { setNote(""); onChange(); } });
  const open = !["Rejected", "Completed", "Cancelled"].includes(r.status);
  return (
    <Card title={<>{r.referral_id} · {r.patient_name ?? r.patient_id} {r.urgency !== "routine" && <Badge tone="bad">{r.urgency}</Badge>}</>}
      subtitle={`${r.from_department_name ?? "—"} → ${r.to_department_name} · ${when(r.created_at)}`} actions={<StatusBadge status={r.status} />}>
      <KeyValues items={[["Referring doctor", r.from_name], ["Receiving doctor", r.accepted_by_name ?? r.to_name ?? "Any doctor in department"],
        ["Reason", r.reason], ["Shared records", (r.shared_categories ?? []).join(", ")],
        ["Consent", r.consent ? `${r.consent.method} — ${r.consent.given_by}${r.consent.withdrawn_at ? " (withdrawn)" : ""}` : "—"],
        ["Access", (r.grants ?? []).map((g: any) => `${g.state} until ${when(g.expires_at)}`).join("; ") || "—"],
        ["Handover", r.handover_summary], ["Response", r.response]]} />
      <p className="mt-2 text-sm"><Link className="text-brand underline" to={`/patient-record?id=${r.patient_id}`}>Open the shared patient record</Link></p>
      {open && <div className="mt-3 flex flex-wrap items-end gap-2">
        <Field className="min-w-[16rem] flex-1" label="Note / reason" value={note} onChange={(e) => setNote(e.target.value)} />
        {incoming ? <>
          {r.status !== "Accepted" && <Button size="sm" onClick={() => act("accept", "Referral accepted.")}>Accept</Button>}
          <Button size="sm" variant="secondary" onClick={() => act("request_info", "Information requested.")}>Request info</Button>
          {r.status !== "Accepted" && <Button size="sm" variant="ghost" onClick={() => act("reject", "Referral rejected.")}>Reject</Button>}
          {r.status === "Accepted" || r.status === "Scheduled" ? <Button size="sm" variant="secondary" onClick={() => act("complete", "Referral completed; response sent.")}>Complete &amp; respond</Button> : null}
        </> : <Button size="sm" variant="ghost" onClick={() => act("cancel", "Referral cancelled; access revoked.")}>Cancel referral</Button>}
      </div>}
      {a.feedback}
    </Card>
  );
}

export default function Referrals() {
  useDocumentTitle("Referrals");
  const data = useApi<{ incoming: any[]; outgoing: any[] }>("/api/referrals");
  const [tab, setTab] = useState<"incoming" | "outgoing">("incoming");
  const list = data.data?.[tab] ?? [];
  return (
    <>
      <PageHeader icon={Share2} title="Referrals" description="Specialist referrals. Shared access is limited to the categories, purpose and time the referring doctor set, and ends on expiry, revocation or consent withdrawal." />
      <div className="mb-4"><Tabs label="Referrals" value={tab} onChange={setTab} options={[{ value: "incoming", label: `Incoming (${data.data?.incoming.length ?? 0})` }, { value: "outgoing", label: `Outgoing (${data.data?.outgoing.length ?? 0})` }]} /></div>
      {!data.data ? <Spinner /> : list.length === 0 ? <p className="text-sm text-ink-muted">No referrals.</p> :
        <div className="space-y-4">{list.map((r) => <ReferralCard key={r.referral_id} r={r} incoming={tab === "incoming"} onChange={data.reload} />)}</div>}
    </>
  );
}
