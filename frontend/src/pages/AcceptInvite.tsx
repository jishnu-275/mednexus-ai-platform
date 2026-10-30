import { CheckCircle2, UserPlus } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiError, api } from "../api/client";
import { Logo } from "../components/Logo";
import { Alert, Button, PasswordField, Spinner } from "../components/ui";
import { formatDateTime } from "../lib/format";
import { useDocumentTitle } from "../lib/hooks";

interface Inv { full_name: string; email: string; employee_id: string; department: string | null; designation: string | null;
  role: string; role_label: string; expires_at: string; hospital_name: string }

/** The token arrives in the URL fragment (#token=...), which browsers never send to the server. */
function readToken(): string {
  const m = /token=([A-Za-z0-9_-]+)/.exec(window.location.hash);
  return m?.[1] ?? "";
}

export default function AcceptInvite() {
  useDocumentTitle("Accept invitation");
  const navigate = useNavigate();
  const [token] = useState(readToken);
  const [inv, setInv] = useState<Inv | null>(null);
  const [state, setState] = useState<"checking" | "valid" | "invalid" | "done">("checking");
  const [error, setError] = useState<string | null>(null);
  const [pw, setPw] = useState({ password: "", confirm_password: "" });
  const [fieldErr, setFieldErr] = useState<Record<string, string>>({});
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!token) { setState("invalid"); setError("This page needs the invitation link from your email."); return; }
    api.post<{ invitation: Inv }>("/api/invitations/verify", { token })
      .then((r) => { setInv(r.invitation); setState("valid"); })
      .catch((e) => { setState("invalid"); setError(e instanceof ApiError ? e.message : "The invitation could not be checked."); });
  }, [token]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const fe: Record<string, string> = {};
    const p = pw.password;
    if (p.length < 10 || !/[a-z]/.test(p) || !/[A-Z]/.test(p) || !/\d/.test(p) || !/[^A-Za-z0-9]/.test(p))
      fe.password = "Use 10+ characters with upper- and lowercase letters, a digit and a symbol.";
    if (pw.confirm_password !== p) fe.confirm_password = "Passwords do not match.";
    setFieldErr(fe);
    if (Object.keys(fe).length || !confirmed) return;
    setBusy(true); setError(null);
    try {
      await api.post("/api/invitations/accept", { token, ...pw });
      setState("done");
      window.history.replaceState(null, "", "/invite");  // drop the token from the address bar
    } catch (x) {
      if (x instanceof ApiError && x.field) setFieldErr({ [x.field]: x.message });
      else setError(x instanceof ApiError ? x.message : "Registration failed.");
    } finally { setBusy(false); }
  }

  return (
    <div className="flex min-h-full items-center justify-center px-4 py-10">
      <div className="w-full max-w-lg">
        <Link to="/" className="inline-block rounded focus-ring"><Logo /></Link>
        <div className="card mt-6 p-6">
          {state === "checking" && <Spinner label="Checking your invitation…" />}
          {state === "invalid" && (
            <>
              <h1 className="text-xl font-semibold text-ink">Invitation unavailable</h1>
              <Alert tone="bad" className="mt-4">{error}</Alert>
              <p className="mt-4 text-sm text-ink-soft">Ask your hospital administrator to resend the invitation. <Link to="/login" className="text-brand hover:underline">Sign in</Link> if you already have an account.</p>
            </>
          )}
          {state === "done" && (
            <>
              <CheckCircle2 className="h-8 w-8 text-good" />
              <h1 className="mt-3 text-xl font-semibold text-ink">Account created</h1>
              <p className="mt-2 text-sm text-ink-soft">Your {inv?.role_label} account is ready. Sign in with your email and new password.</p>
              <Button className="mt-5" onClick={() => navigate("/login", { replace: true, state: { registered: inv?.email } })}>Go to sign in</Button>
            </>
          )}
          {state === "valid" && inv && (
            <>
              <p className="text-xs font-medium uppercase tracking-wide text-brand">{inv.hospital_name}</p>
              <h1 className="mt-1 text-xl font-semibold text-ink">Welcome, {inv.full_name}</h1>
              <p className="mt-1 text-sm text-ink-soft">Confirm your details and create a password to activate your MEDNEXUS AI account.</p>
              <dl className="mt-5 grid grid-cols-[8rem_1fr] gap-y-2 rounded-lg bg-raised p-4 text-sm">
                <dt className="text-ink-muted">Email</dt><dd className="break-all text-ink">{inv.email}</dd>
                <dt className="text-ink-muted">Employee ID</dt><dd className="text-ink">{inv.employee_id}</dd>
                {inv.department && <><dt className="text-ink-muted">Department</dt><dd className="text-ink">{inv.department}</dd></>}
                {inv.designation && <><dt className="text-ink-muted">Designation</dt><dd className="text-ink">{inv.designation}</dd></>}
                <dt className="text-ink-muted">Role</dt><dd className="font-semibold text-ink">{inv.role_label}</dd>
                <dt className="text-ink-muted">Link expires</dt><dd className="text-ink">{formatDateTime(inv.expires_at)}</dd>
              </dl>
              <p className="mt-2 text-xs text-ink-muted">These details were set by your administrator and cannot be changed here.</p>
              <form onSubmit={submit} className="mt-5 space-y-4" noValidate>
                {error && <Alert tone="bad">{error}</Alert>}
                <PasswordField label="Create password" autoComplete="new-password" value={pw.password}
                  onChange={(e) => setPw({ ...pw, password: e.target.value })} error={fieldErr.password}
                  hint="10+ characters with upper- and lowercase letters, a digit and a symbol." />
                <PasswordField label="Confirm password" autoComplete="new-password" value={pw.confirm_password}
                  onChange={(e) => setPw({ ...pw, confirm_password: e.target.value })} error={fieldErr.confirm_password} />
                <label className="flex items-start gap-2 text-sm text-ink">
                  <input type="checkbox" className="mt-0.5 h-4 w-4 accent-[rgb(var(--brand))]" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
                  I confirm the details above are mine.
                </label>
                <Button type="submit" icon={UserPlus} loading={busy} disabled={!confirmed} className="w-full">Create my account</Button>
              </form>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
