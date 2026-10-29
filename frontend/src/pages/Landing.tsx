import { ArrowRight, BarChart3, Database, Lock, MessageSquareText, ShieldCheck, Upload } from "lucide-react";
import { Link } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { Logo } from "../components/Logo";
import { useApi, useDocumentTitle } from "../lib/hooks";

const FEATURES = [
  { icon: MessageSquareText, title: "Ask in plain English", text: "Questions become validated, read-only SQL using a local model or a transparent rule engine — with the SQL always visible." },
  { icon: BarChart3, title: "Analytics from real records", text: "Every chart and metric is computed from the hospital database itself. No placeholder statistics." },
  { icon: Database, title: "Schema-aware exploration", text: "Browse tables, columns, relationships and data-quality notes, filtered to what your role may see." },
  { icon: Lock, title: "Least-privilege by role", text: "Admin, doctor, nurse, staff and analyst roles are enforced on the server, down to individual columns." },
  { icon: ShieldCheck, title: "Tamper-evident audit", text: "Sign-ins, queries, exports and imports are recorded in an append-only, hash-chained audit trail." },
  { icon: Upload, title: "Controlled data imports", text: "CSV, Excel and SQLite files are validated, mapped and previewed before a transactional, backed-up import." },
];

export default function Landing() {
  useDocumentTitle("Welcome");
  const { user } = useAuth();
  const health = useApi<{ status: string; database: boolean }>("/api/health");
  return (
    <div className="min-h-full bg-canvas">
      <header className="border-b border-line bg-surface">
        <div className="mx-auto flex max-w-6xl items-center justify-between px-6 py-4">
          <Logo />
          <nav className="flex items-center gap-2">
            {user ? (
              <Link to="/dashboard" className="rounded-lg bg-brand px-3.5 py-2 text-sm font-medium text-brand-ink hover:bg-brand-strong focus-ring">
                Open workspace
              </Link>
            ) : (
              <>
                <Link to="/login" className="rounded-lg px-3.5 py-2 text-sm font-medium text-ink-soft hover:text-ink focus-ring">Sign in</Link>
                <Link to="/register" className="rounded-lg bg-brand px-3.5 py-2 text-sm font-medium text-brand-ink hover:bg-brand-strong focus-ring">
                  Create account
                </Link>
              </>
            )}
          </nav>
        </div>
      </header>

      <section className="relative overflow-hidden bg-nav">
        <div className="pointer-events-none absolute inset-0 opacity-[0.07]"
          style={{ backgroundImage: "radial-gradient(circle at 1px 1px, white 1px, transparent 0)", backgroundSize: "22px 22px" }} />
        <div className="relative mx-auto grid max-w-6xl gap-10 px-6 py-16 md:grid-cols-[1.2fr_1fr] md:py-24">
          <div>
            <p className="mb-3 inline-flex items-center gap-2 rounded-full border border-white/15 px-3 py-1 text-xs font-medium text-[#7fe0d2]">
              Healthcare analytics · natural-language SQL
            </p>
            <h1 className="text-3xl font-semibold leading-tight tracking-tight text-white md:text-5xl">
              Ask your hospital data a question.<br />Get an answer you can verify.
            </h1>
            <p className="mt-5 max-w-xl text-base leading-relaxed text-nav-ink">
              MEDNEXUS AI connects clinicians, operations teams and analysts to the hospital database through plain-English
              questions, role-aware dashboards and a governed data workflow — running entirely on local infrastructure.
            </p>
            <div className="mt-8 flex flex-wrap gap-3">
              <Link to={user ? "/dashboard" : "/login"} className="inline-flex items-center gap-2 rounded-lg bg-[#2fb6a6] px-5 py-2.5 text-sm font-semibold text-[#06201f] hover:bg-[#46c7b8] focus-ring">
                {user ? "Go to dashboard" : "Enter MEDNEXUS AI"} <ArrowRight className="h-4 w-4" />
              </Link>
              {!user && (
                <Link to="/register" className="inline-flex items-center rounded-lg border border-white/20 px-5 py-2.5 text-sm font-medium text-white hover:bg-white/10 focus-ring">
                  Create an account
                </Link>
              )}
            </div>
          </div>
          <div className="self-center rounded-xl border border-white/10 bg-white/[0.04] p-5 font-mono text-[13px] leading-relaxed text-nav-ink shadow-2xl">
            <p className="text-[#7fe0d2]">› average length of stay for emergency admissions by ward type</p>
            <p className="mt-3 text-white/50">-- rule engine · validated · read-only</p>
            <p><span className="text-[#8fb8ff]">SELECT</span> w.ward_type, <span className="text-[#8fb8ff]">ROUND</span>(<span className="text-[#8fb8ff]">AVG</span>(a.length_of_stay_days), 2)</p>
            <p><span className="text-[#8fb8ff]">FROM</span> admissions a <span className="text-[#8fb8ff]">JOIN</span> wards w <span className="text-[#8fb8ff]">ON</span> w.ward_id = a.ward_id</p>
            <p><span className="text-[#8fb8ff]">WHERE</span> a.admission_type = <span className="text-[#f2b36b]">'Emergency'</span></p>
            <p><span className="text-[#8fb8ff]">GROUP BY</span> w.ward_type</p>
            <p className="mt-3 text-white/50">-- the SQL is always shown so results can be checked</p>
          </div>
        </div>
      </section>

      <section className="mx-auto max-w-6xl px-6 py-14">
        <h2 className="text-lg font-semibold text-ink">What you can do</h2>
        <div className="mt-5 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {FEATURES.map(({ icon: Icon, title, text }) => (
            <div key={title} className="card p-5">
              <Icon className="h-5 w-5 text-brand" aria-hidden />
              <h3 className="mt-3 font-semibold text-ink">{title}</h3>
              <p className="mt-1.5 text-sm leading-relaxed text-ink-soft">{text}</p>
            </div>
          ))}
        </div>
        <p className="mt-10 text-xs text-ink-muted">
          Server status: {health.loading ? "checking…" : health.data?.database ? "connected to hospital database" : "database unavailable"}.
          The bundled dataset is entirely synthetic and must not be used for clinical decisions.
        </p>
      </section>
    </div>
  );
}
