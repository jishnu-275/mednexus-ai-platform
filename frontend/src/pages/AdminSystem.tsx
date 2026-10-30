import { Cog, Save } from "lucide-react";
import { useEffect, useState } from "react";
import { ApiError, api } from "../api/client";
import { Alert, Badge, Button, Card, PageHeader, Select, Spinner } from "../components/ui";
import { formatDateTime } from "../lib/format";
import { useApi, useDocumentTitle } from "../lib/hooks";

interface Setting { key: string; label: string; type: "choice" | "int" | "text"; choices?: string[]; min?: number; max?: number;
  value: string | number; default: string | number; overridden: boolean; updated_at: string | null }

export default function AdminSystem() {
  useDocumentTitle("System Settings");
  const { data, loading, error, reload } = useApi<any>("/api/admin/system");
  const [values, setValues] = useState<Record<string, string | number>>({});
  const [msg, setMsg] = useState<{ tone: "good" | "bad"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (data) setValues(Object.fromEntries(data.settings.map((s: Setting) => [s.key, s.value])));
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

  const s = data?.status;
  return (
    <>
      <PageHeader icon={Cog} title="System Settings" description="Application settings stored in the application database, plus read-only status and environment configuration." />
      {error && <Alert tone="bad">{error.message}</Alert>}
      {loading && !data ? <Spinner /> : data && (
        <div className="grid gap-6 lg:grid-cols-2">
          <Card title="Application settings" subtitle="Changes take effect immediately and are audited.">
            <div className="grid max-w-md gap-4">
              {data.settings.map((st: Setting) => (
                <div key={st.key}>
                  {st.type === "choice" ? (
                    <Select label={st.label} value={String(values[st.key] ?? "")} onChange={(e) => setValues({ ...values, [st.key]: e.target.value })}>
                      {st.choices!.map((c) => <option key={c} value={c}>{c}</option>)}
                    </Select>
                  ) : (
                    <>
                      <label htmlFor={`set-${st.key}`} className="label">{st.label}</label>
                      <input id={`set-${st.key}`} className="input" type={st.type === "int" ? "number" : "text"} min={st.min} max={st.max}
                        value={values[st.key] ?? ""} onChange={(e) => setValues({ ...values, [st.key]: st.type === "int" ? Number(e.target.value) : e.target.value })} />
                    </>
                  )}
                  <p className="mt-1 text-xs text-ink-muted">Default: {String(st.default)}{st.overridden && st.updated_at ? ` · changed ${formatDateTime(st.updated_at)}` : ""}</p>
                </div>
              ))}
              {msg && <Alert tone={msg.tone}>{msg.text}</Alert>}
              <div><Button icon={Save} loading={busy} onClick={save}>Save settings</Button></div>
            </div>
          </Card>
          <Card title="System status">
            <ul className="space-y-2 text-sm">
              <li className="flex justify-between gap-2"><span className="text-ink-soft">Hospital database</span><Badge tone={s.database.connectivity === "ok" ? "good" : "bad"}>{s.database.connectivity ?? "unavailable"}</Badge></li>
              <li className="flex justify-between gap-2"><span className="text-ink-soft">Original database integrity</span><Badge tone={s.database.original_unchanged ? "good" : "bad"}>{s.database.original_unchanged ? "unchanged" : "CHANGED"}</Badge></li>
              <li className="flex justify-between gap-2"><span className="text-ink-soft">Language model</span><Badge tone={s.model.available ? "good" : "warn"}>{s.model.available ? s.model.model : "unavailable"}</Badge></li>
              <li className="flex justify-between gap-2"><span className="text-ink-soft">Email delivery</span>
                <Badge tone={data.email.mode === "smtp" && data.email.configured ? "good" : "warn"}>{data.email.mode === "smtp" ? `SMTP (${data.email.smtp_host ?? "not configured"})` : "development (not sent)"}</Badge></li>
              <li className="flex justify-between gap-2"><span className="text-ink-soft">Invitation links</span><span className="break-all text-right text-ink">{data.email.public_base_url}</span></li>
              <li className="flex justify-between gap-2"><span className="text-ink-soft">Session length</span><span className="text-ink">{data.security.session_hours} h</span></li>
              <li className="flex justify-between gap-2"><span className="text-ink-soft">Secure cookies</span><span className="text-ink">{data.security.cookie_secure ? "on" : "off (HTTP)"}</span></li>
              <li className="flex justify-between gap-2"><span className="text-ink-soft">Query limits</span><span className="text-ink">{data.security.query_timeout_seconds}s · {data.security.max_result_rows} rows</span></li>
            </ul>
            <p className="mt-4 break-all text-xs text-ink-muted">Original: {s.database.original_path}<br />SHA-256 {s.database.original_sha256}</p>
            <p className="mt-2 text-xs text-ink-muted">{data.environment_note}</p>
          </Card>
        </div>
      )}
    </>
  );
}
