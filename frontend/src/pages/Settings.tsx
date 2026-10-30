import { KeyRound, Save, Settings as SettingsIcon } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { ApiError, api } from "../api/client";
import { ROLE_LABEL, useAuth } from "../auth/AuthContext";
import { Alert, Badge, Button, Card, PageHeader, PasswordField, Select, Spinner } from "../components/ui";
import { formatDateTime } from "../lib/format";
import { useApi, useDocumentTitle } from "../lib/hooks";
import { applyTheme, type Theme } from "../lib/theme";

interface Prefs { nl_engine: string; show_sql_by_default: boolean; page_size: number; theme: Theme; voice_input: boolean }

function PasswordForm({ forced }: { forced: boolean }) {
  const { refresh } = useAuth();
  const navigate = useNavigate();
  const [f, setF] = useState({ current_password: "", new_password: "", confirm_password: "" });
  const [err, setErr] = useState<{ field?: string | null; msg: string } | null>(null);
  const [ok, setOk] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(e: FormEvent) {
    e.preventDefault();
    setErr(null); setOk(null);
    if (f.new_password !== f.confirm_password) return setErr({ field: "confirm_password", msg: "New passwords do not match." });
    setBusy(true);
    try {
      const r = await api.post("/api/auth/change-password", f);
      setOk(r.message);
      setF({ current_password: "", new_password: "", confirm_password: "" });
      await refresh();
      // A forced (temporary-password) change unlocks the workspace: go to the role dashboard.
      if (forced) navigate("/dashboard", { replace: true, state: { passwordChanged: true } });
    } catch (e) {
      setErr(e instanceof ApiError ? { field: e.field, msg: e.message } : { msg: "Failed." });
    } finally { setBusy(false); }
  }
  const fe = (k: string) => (err?.field === k ? err.msg : null);
  return (
    <Card title="Change password" subtitle={forced ? "Required: replace the temporary password issued by an administrator." : "Other sessions are signed out after a change."}>
      <form onSubmit={submit} className="grid max-w-md gap-3" noValidate>
        {err && !err.field && <Alert tone="bad">{err.msg}</Alert>}
        {ok && <Alert tone="good">{ok}</Alert>}
        <PasswordField label={forced ? "Temporary password" : "Current password"} autoComplete="current-password" value={f.current_password}
          onChange={(e) => setF({ ...f, current_password: e.target.value })} error={fe("current_password")} />
        <PasswordField label="New password" autoComplete="new-password" value={f.new_password}
          onChange={(e) => setF({ ...f, new_password: e.target.value })} error={fe("new_password")}
          hint="10+ characters with upper- and lowercase letters, a digit and a symbol." />
        <PasswordField label="Confirm new password" autoComplete="new-password" value={f.confirm_password}
          onChange={(e) => setF({ ...f, confirm_password: e.target.value })} error={fe("confirm_password")} />
        <div><Button type="submit" icon={KeyRound} loading={busy}>Update password</Button></div>
      </form>
    </Card>
  );
}

export default function Settings() {
  useDocumentTitle("Settings");
  const { user } = useAuth();
  const { data, loading, error } = useApi<any>("/api/settings");
  const [prefs, setPrefs] = useState<Prefs | null>(null);
  const [msg, setMsg] = useState<{ tone: "good" | "bad"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (data) setPrefs(data.settings); }, [data]);
  if (!user) return null;
  const forced = !!user.must_change_password;
  const acct = data?.account;

  async function save() {
    if (!prefs) return;
    setBusy(true); setMsg(null);
    try {
      const r = await api.patch("/api/settings", prefs);
      setPrefs(r.settings);
      applyTheme(r.settings.theme);
      setMsg({ tone: "good", text: r.message });
    } catch (e) {
      setMsg({ tone: "bad", text: e instanceof ApiError ? e.message : "Saving failed." });
    } finally { setBusy(false); }
  }

  return (
    <>
      <PageHeader icon={SettingsIcon} title="Profile & Settings" description="Your account, access level and preferences." />
      {forced && (
        <Alert tone="warn" title="Password change required" className="mb-5">
          You signed in with a temporary password issued by an administrator. Other pages stay locked until you choose a new
          password; you will then be taken to your dashboard.
        </Alert>
      )}
      <div className="grid gap-6 lg:grid-cols-2">
        <Card title="Account">
          {/* Account facts come from the server (/api/settings), never from client state. */}
          <dl className="grid grid-cols-[8rem_minmax(0,1fr)] gap-y-2 text-sm">
            <dt className="text-ink-muted">Name</dt><dd className="break-words text-ink">{acct?.full_name ?? user.full_name}</dd>
            <dt className="text-ink-muted">Email</dt><dd className="break-all text-ink">{acct?.email ?? user.email}</dd>
            <dt className="text-ink-muted">Role</dt><dd><Badge tone="brand">{acct?.role_label ?? ROLE_LABEL[user.role]}</Badge></dd>
            {acct?.employee_id && <><dt className="text-ink-muted">Employee ID</dt><dd className="text-ink">{acct.employee_id}</dd></>}
            {acct?.department && <><dt className="text-ink-muted">Department</dt><dd className="text-ink">{acct.department}</dd></>}
            {acct?.designation && <><dt className="text-ink-muted">Designation</dt><dd className="text-ink">{acct.designation}</dd></>}
            <dt className="text-ink-muted">Account status</dt><dd><Badge tone={acct?.is_active === 0 ? "bad" : "good"}>{acct?.is_active === 0 ? "Inactive" : "Active"}</Badge></dd>
            <dt className="text-ink-muted">Member since</dt><dd className="text-ink">{formatDateTime(acct?.created_at ?? user.created_at)}</dd>
            <dt className="text-ink-muted">Last sign-in</dt><dd className="text-ink">{formatDateTime(acct?.last_login_at ?? user.last_login_at)}</dd>
          </dl>
          {data && (
            <div className="mt-4 rounded-lg bg-raised p-3 text-sm">
              <p className="font-medium text-ink">Your data access</p>
              <p className="mt-1 text-ink-soft">{data.access.description}</p>
              <p className="mt-2 text-xs text-ink-muted">{data.access.table_count} tables · exports {data.access.can_export ? "allowed" : "not permitted"}
                {Object.keys(data.access.restricted_columns).length > 0 && ` · hidden columns: ${Object.entries(data.access.restricted_columns).map(([t, c]) => `${t}.(${(c as string[]).join(", ")})`).join("; ")}`}
                {Object.keys(data.access.row_filters ?? {}).length > 0 && ` · row limits on: ${Object.keys(data.access.row_filters).join(", ")}`}</p>
              <p className="mt-2 text-xs text-ink-muted">Workspace: {data.access.pages.join(" · ")}</p>
              <p className="mt-2 text-xs text-ink-muted">Roles are assigned by administrators and cannot be changed here.</p>
            </div>
          )}
        </Card>
        <PasswordForm forced={forced} />
        {!forced && (
          <Card title="Preferences">
            {loading || !prefs ? <Spinner /> : error ? <Alert tone="bad">{error.message}</Alert> : (
              <div className="grid max-w-md gap-4">
                <Select label="Question engine" value={prefs.nl_engine} onChange={(e) => setPrefs({ ...prefs, nl_engine: e.target.value })}
                  disabled={data.server.nl_engine === "rules"}>
                  <option value="hybrid">Hybrid — rule engine when certain, otherwise local AI (recommended)</option>
                  <option value="auto">AI first — local model, rule engine as fallback</option>
                  <option value="llm">AI only — local model</option>
                  <option value="rules">Rules only — no AI model</option>
                </Select>
                {data.server.nl_engine === "rules" && <p className="-mt-2 text-xs text-ink-muted">The server has disabled the AI model; only the rule engine is available.</p>}
                <Select label="Theme" value={prefs.theme} onChange={(e) => setPrefs({ ...prefs, theme: e.target.value as Theme })}>
                  <option value="system">Match system</option><option value="light">Light</option><option value="dark">Dark</option>
                </Select>
                <Select label="Rows per page (Data Explorer)" value={String(prefs.page_size)} onChange={(e) => setPrefs({ ...prefs, page_size: Number(e.target.value) })}>
                  {[10, 25, 50, 100].map((n) => <option key={n} value={n}>{n}</option>)}
                </Select>
                <label className="flex items-center gap-2 text-sm text-ink">
                  <input type="checkbox" className="h-4 w-4 accent-[rgb(var(--brand))]" checked={prefs.show_sql_by_default}
                    onChange={(e) => setPrefs({ ...prefs, show_sql_by_default: e.target.checked })} />
                  Show generated SQL by default
                </label>
                <label className="flex items-center gap-2 text-sm text-ink">
                  <input type="checkbox" className="h-4 w-4 accent-[rgb(var(--brand))]" checked={prefs.voice_input}
                    onChange={(e) => setPrefs({ ...prefs, voice_input: e.target.checked })} />
                  Enable voice input in Query Studio (where the browser supports it)
                </label>
                {msg && <Alert tone={msg.tone}>{msg.text}</Alert>}
                <div><Button icon={Save} loading={busy} onClick={save}>Save preferences</Button></div>
              </div>
            )}
          </Card>
        )}
      </div>
    </>
  );
}
