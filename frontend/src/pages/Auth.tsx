import { CheckCircle2, LogIn, UserPlus } from "lucide-react";
import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { Link, Navigate, useLocation, useNavigate } from "react-router-dom";
import { ApiError, api } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { Logo } from "../components/Logo";
import { Alert, Button, Field, PasswordField } from "../components/ui";
import { useApi, useDocumentTitle } from "../lib/hooks";

function AuthShell({ title, subtitle, children, footer }: { title: string; subtitle: string; children: ReactNode; footer: ReactNode }) {
  return (
    <div className="grid min-h-full lg:grid-cols-[1fr_1.1fr]">
      <div className="flex flex-col justify-center px-6 py-10 sm:px-12">
        <div className="mx-auto w-full max-w-sm">
          <Link to="/" className="inline-block focus-ring rounded"><Logo /></Link>
          <h1 className="mt-8 text-2xl font-semibold tracking-tight text-ink">{title}</h1>
          <p className="mt-1 text-sm text-ink-soft">{subtitle}</p>
          <div className="mt-6">{children}</div>
          <div className="mt-6 text-sm text-ink-soft">{footer}</div>
        </div>
      </div>
      <div className="relative hidden overflow-hidden bg-nav lg:block">
        <div className="absolute inset-0 opacity-[0.07]"
          style={{ backgroundImage: "radial-gradient(circle at 1px 1px, white 1px, transparent 0)", backgroundSize: "22px 22px" }} />
        <div className="relative flex h-full flex-col justify-end p-12 text-nav-ink">
          <p className="max-w-md text-2xl font-semibold leading-snug text-white">Governed access to hospital data — every query validated, every action audited.</p>
          <ul className="mt-6 space-y-2 text-sm">
            {["Read-only query execution with SQL shown for review", "Role-based access down to individual columns", "Patient data stays inside the hospital"].map((t) => (
              <li key={t} className="flex items-center gap-2"><CheckCircle2 className="h-4 w-4 text-[#7fe0d2]" />{t}</li>
            ))}
          </ul>
        </div>
      </div>
    </div>
  );
}

export function Login() {
  useDocumentTitle("Sign in");
  const { user, login } = useAuth();
  const navigate = useNavigate();
  const location = useLocation() as { state?: { from?: string; registered?: string } };
  const [email, setEmail] = useState(location.state?.registered ?? "");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [showReset, setShowReset] = useState(false);
  const regMode = useApi<{ mode: string }>("/api/auth/registration-info");
  if (user) return <Navigate to={location.state?.from ?? "/dashboard"} replace />;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    if (!email.trim() || !password) return setError("Enter your email and password.");
    setBusy(true);
    try {
      await login(email.trim(), password);
      navigate(location.state?.from ?? "/dashboard", { replace: true });
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Sign-in failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthShell title="Sign in" subtitle="Use your MEDNEXUS AI account."
      footer={<>{regMode.data && regMode.data.mode !== "disabled" && <>New to MEDNEXUS AI? <Link to="/register" className="font-medium text-brand hover:underline">Create an account</Link>{" · "}</>}
        Patient? <Link to="/register-patient" className="font-medium text-brand hover:underline">Register for the patient portal</Link>
        {regMode.data?.mode === "disabled" && <span className="block mt-1">Staff accounts are created by the hospital's Super Admin.</span>}</>}>
      {location.state?.registered && <Alert tone="good" className="mb-4" title="Account created">You can sign in now.</Alert>}
      <form onSubmit={submit} className="space-y-4" noValidate>
        {error && <Alert tone="bad">{error}</Alert>}
        <Field label="Email address" type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} required autoFocus />
        <PasswordField label="Password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
        <Button type="submit" loading={busy} icon={LogIn} className="w-full">Sign in</Button>
      </form>
      <button type="button" className="mt-3 text-sm text-ink-muted hover:text-ink focus-ring rounded" onClick={() => setShowReset((s) => !s)} aria-expanded={showReset}>
        Forgot your password?
      </button>
      {showReset && (
        <Alert tone="info" className="mt-2">
          Self-service email reset is not configured on this server. Ask an administrator to issue a temporary password from
          User Management — you'll be asked to choose a new one when you sign in.
        </Alert>
      )}
    </AuthShell>
  );
}

interface RegInfo { mode: string; default_role: string; password_rules: string[] }

export function Register() {
  useDocumentTitle("Create account");
  const { user } = useAuth();
  const navigate = useNavigate();
  const info = useApi<RegInfo>("/api/auth/registration-info");
  const [form, setForm] = useState({ full_name: "", email: "", password: "", confirm_password: "" });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => setErrors({}), [form.email]);
  if (user) return <Navigate to="/dashboard" replace />;

  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) => setForm({ ...form, [k]: e.target.value });

  function validate() {
    const e: Record<string, string> = {};
    if (form.full_name.trim().length < 2) e.full_name = "Enter your full name.";
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(form.email.trim())) e.email = "Enter a valid email address.";
    const p = form.password;
    if (p.length < 10 || !/[a-z]/.test(p) || !/[A-Z]/.test(p) || !/\d/.test(p) || !/[^A-Za-z0-9]/.test(p))
      e.password = "Use 10+ characters with upper- and lowercase letters, a digit and a symbol.";
    if (form.confirm_password !== p) e.confirm_password = "Passwords do not match.";
    setErrors(e);
    return !Object.keys(e).length;
  }

  async function submit(ev: FormEvent) {
    ev.preventDefault();
    setError(null);
    if (!validate()) return;
    setBusy(true);
    try {
      const r = await api.post("/api/auth/register", { ...form, email: form.email.trim() });
      if (r.user.is_active) navigate("/login", { replace: true, state: { registered: r.user.email } });
      else setPending(r.message);
    } catch (err) {
      if (err instanceof ApiError && err.field) setErrors({ [err.field]: err.message });
      else setError(err instanceof ApiError ? err.message : "Registration failed.");
    } finally {
      setBusy(false);
    }
  }

  const disabled = info.data?.mode === "disabled";
  return (
    <AuthShell title="Create your account" subtitle="Register to access MEDNEXUS AI."
      footer={<>Already have an account? <Link to="/login" className="font-medium text-brand hover:underline">Sign in</Link></>}>
      {pending ? (
        <Alert tone="good" title="Registration received">{pending}</Alert>
      ) : disabled ? (
        <Alert tone="warn" title="Registration is closed">Public sign-up is disabled. Ask an administrator to create your account.</Alert>
      ) : (
        <form onSubmit={submit} className="space-y-4" noValidate>
          {error && <Alert tone="bad">{error}</Alert>}
          <Field label="Full name" autoComplete="name" value={form.full_name} onChange={set("full_name")} error={errors.full_name} required />
          <Field label="Email address" type="email" autoComplete="email" value={form.email} onChange={set("email")} error={errors.email} required />
          <PasswordField label="Password" autoComplete="new-password" value={form.password} onChange={set("password")}
            error={errors.password} hint={info.data?.password_rules.join(" · ")} required />
          <PasswordField label="Confirm password" autoComplete="new-password" value={form.confirm_password}
            onChange={set("confirm_password")} error={errors.confirm_password} required />
          <Alert tone="info">
            New accounts receive the <strong>{info.data?.default_role === "ANALYST" ? "Analyst" : info.data?.default_role ?? "Analyst"}</strong> role
            with de-identified access (no patient names, dates of birth or free-text notes).
            {info.data?.mode === "approval" && " An administrator must approve your account before you can sign in."}
            {" "}Doctors, nurses and operations staff join through an invitation from a hospital administrator.
          </Alert>
          <Button type="submit" loading={busy} icon={UserPlus} className="w-full">Create Account</Button>
        </form>
      )}
    </AuthShell>
  );
}


/** Patient portal self-registration. The account stays inactive until the hospital verifies the
 * patient's identity and links it to their one permanent patient record. */
export function RegisterPatient() {
  useDocumentTitle("Patient portal registration");
  const { user } = useAuth();
  const [f, setF] = useState({ first_name: "", last_name: "", date_of_birth: "", phone: "", email: "", password: "",
    confirm_password: "", claimed_patient_id: "" });
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (user) return <Navigate to="/dashboard" replace />;
  const set = (k: keyof typeof f) => (e: React.ChangeEvent<HTMLInputElement>) => setF({ ...f, [k]: e.target.value });
  async function submit(ev: FormEvent) {
    ev.preventDefault();
    setError(null);
    if (f.password !== f.confirm_password) return setError("Passwords do not match.");
    setBusy(true);
    try {
      const r = await api.post("/api/auth/register-patient", { ...f, email: f.email.trim(), claimed_patient_id: f.claimed_patient_id || null });
      setDone(r.message);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Registration failed.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <AuthShell title="Patient portal" subtitle="One account, linked to your one hospital record after identity verification."
      footer={<>Already registered? <Link to="/login" className="font-medium text-brand hover:underline">Sign in</Link></>}>
      {done ? <Alert tone="good" title="Registration received">{done}</Alert> : (
        <form onSubmit={submit} className="space-y-3" noValidate>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="First name" value={f.first_name} onChange={set("first_name")} required />
            <Field label="Last name" value={f.last_name} onChange={set("last_name")} required />
            <Field label="Date of birth" type="date" value={f.date_of_birth} onChange={set("date_of_birth")} required />
            <Field label="Phone" value={f.phone} onChange={set("phone")} />
          </div>
          <Field label="Email" type="email" value={f.email} onChange={set("email")} required />
          <Field label="Patient ID (if you know it)" value={f.claimed_patient_id} onChange={set("claimed_patient_id")} />
          <PasswordField label="Password" value={f.password} onChange={set("password")} autoComplete="new-password" />
          <PasswordField label="Confirm password" value={f.confirm_password} onChange={set("confirm_password")} autoComplete="new-password" />
          {error && <Alert tone="bad">{error}</Alert>}
          <Button type="submit" loading={busy} className="w-full">Register</Button>
        </form>
      )}
    </AuthShell>
  );
}
