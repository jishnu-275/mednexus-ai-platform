import { Cog, Save } from "lucide-react";
import { useEffect, useState } from "react";
import { ApiError, api } from "../api/client";
import { Alert, Badge, Button, Card, PageHeader, Select, Spinner } from "../components/ui";
import { formatDateTime } from "../lib/format";
import { useApi, useDocumentTitle } from "../lib/hooks";

interface Setting { key: string; label: string; type: "choice" | "int" | "text"; choices?: string[]; min?: number; max?: number;
  value: string | number; default: string | number; overridden: boolean; updated_at: string | null }
interface SystemData {
  settings: Setting[];
  status: { records_available: boolean; integrity_verified: boolean | null };
  invitation_delivery: "email" | "on_screen";
}

const CHOICE_LABEL: Record<string, string> = {
  open: "Open — anyone can register as an Analyst", approval: "Approval — new Analyst accounts wait for an administrator",
  disabled: "Off — employees join by invitation only",
};

export default function AdminSystem() {
  useDocumentTitle("System Settings");
  const { data, loading, error, reload } = useApi<SystemData>("/api/admin/system");
  const [values, setValues] = useState<Record<string, string | number>>({});
  const [msg, setMsg] = useState<{ tone: "good" | "bad"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (data) setValues(Object.fromEntries(data.settings.map((s) => [s.key, s.value])));
  }, [data]);

  async function save() {
    setBusy(true); setMsg(null);
    try {
      const r = await api.patch("/api/admin/system/settings", { values });
      setMsg({ tone: "good", text: r.message });
      reload();
    } catch (e) {
      setMsg({ tone: "bad", text: e instanceof ApiError ? e.message : "Saving failed." });
    } finally { setBusy(false); }
  }

  return (
    <>
      <PageHeader icon={Cog} title="System Settings" description="Hospital-wide settings for MEDNEXUS. Changes take effect immediately and are recorded in the audit trail." />
      {error && <Alert tone="bad">{error.message}</Alert>}
      {loading && !data ? <Spinner /> : data && (
        <div className="grid gap-6 lg:grid-cols-2">
          <Card title="Settings">
            <div className="grid max-w-md gap-4">
              {data.settings.map((st) => (
                <div key={st.key}>
                  {st.type === "choice" ? (
                    <Select label={st.label} value={String(values[st.key] ?? "")} onChange={(e) => setValues({ ...values, [st.key]: e.target.value })}>
                      {st.choices!.map((c) => <option key={c} value={c}>{CHOICE_LABEL[c] ?? c}</option>)}
                    </Select>
                  ) : (
                    <>
                      <label htmlFor={`set-${st.key}`} className="label">{st.label}</label>
                      <input id={`set-${st.key}`} className="input" type={st.type === "int" ? "number" : "text"} min={st.min} max={st.max}
                        value={values[st.key] ?? ""} onChange={(e) => setValues({ ...values, [st.key]: st.type === "int" ? Number(e.target.value) : e.target.value })} />
                    </>
                  )}
                  {st.overridden && st.updated_at && <p className="mt-1 text-xs text-ink-muted">Last changed {formatDateTime(st.updated_at)}</p>}
                </div>
              ))}
              {msg && <Alert tone={msg.tone}>{msg.text}</Alert>}
              <div><Button icon={Save} loading={busy} onClick={save}>Save settings</Button></div>
            </div>
          </Card>
          <Card title="Service status">
            <ul className="space-y-3 text-sm">
              <li className="flex justify-between gap-2"><span className="text-ink-soft">Hospital records</span>
                <Badge tone={data.status.records_available ? "good" : "bad"}>{data.status.records_available ? "Available" : "Unavailable"}</Badge></li>
              <li className="flex justify-between gap-2"><span className="text-ink-soft">Records integrity check</span>
                <Badge tone={data.status.integrity_verified ? "good" : "bad"}>{data.status.integrity_verified ? "Passed" : "Needs attention"}</Badge></li>
              <li className="flex justify-between gap-2"><span className="text-ink-soft">Employee invitations</span>
                <Badge tone={data.invitation_delivery === "email" ? "good" : "warn"}>{data.invitation_delivery === "email" ? "Sent by email" : "Link shown on screen"}</Badge></li>
            </ul>
            {!data.status.integrity_verified && data.status.records_available && (
              <Alert tone="bad" className="mt-4">The hospital records may have been changed outside MEDNEXUS. Contact the IT team.</Alert>
            )}
          </Card>
        </div>
      )}
    </>
  );
}
