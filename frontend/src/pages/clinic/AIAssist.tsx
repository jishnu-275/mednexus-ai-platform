// AI Clinical Assistance: suggestions from the hospital's central model for one authorised patient.
// Documented facts and safety alerts come from the record (server-side rules); AI text is labelled as
// such. Nothing here creates an order or referral: accepting opens the existing form for the doctor to
// review and confirm.
import { AlertTriangle, Bot, Check, ChevronDown, ClipboardList, FlaskConical, RefreshCw, Send, Sparkles, Stethoscope, X } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError } from "../../api/client";
import { Alert, Badge, Button, Card, cx } from "../../components/ui";
import { TextArea, post } from "./common";

export const AI_DISCLAIMER = "AI-generated clinical suggestions are for professional review only and do not replace clinical judgment.";

export type OrderPrefill = { order_type: string; description: string; instructions?: string; note?: string };
export type ReferralPrefill = { to_department_id: string; to_user_id?: string; reason: string; handover_summary?: string };

type Alert_ = { level: "critical" | "warning" | "info"; kind: string; title: string; detail: string; source: string };
type Investigation = { id: string; name: string; category: string; reason: string | null; supporting_findings: string[];
  limitations: string | null; already_performed: { name: string; at: string | null; days_ago: number | null; result: string | null; flag: string | null } | null };
type Referral = { id: string; department_id: string; department: string; specialization: string | null; reason: string | null;
  supporting_information: string[]; same_department: boolean; available_doctors: { id: number; full_name: string; specialization: string | null; has_hours: boolean }[] };
type Step = { id: string; step: string; rationale: string | null; uncertainty: string | null };
export type AssistResult = {
  generation_id: string; patient_id: string; generated_at: string; model: string; ai_status: "ok" | "empty" | "invalid" | "unavailable";
  ai_message: string | null; observations_used: boolean; categories_used: string[]; elapsed_ms: number; dropped: string[];
  summary: { patient: { age: number | null; sex: string | null }; documented: { label: string; items: string[] }[]; interpretation: string[] };
  safety_alerts: Alert_[]; next_steps: Step[]; investigations: Investigation[]; referrals: Referral[];
  information_gaps: string[]; concerns: string[];
};
type Decision = "accepted" | "dismissed";

function Section({ title, icon: Icon, count, children, defaultOpen = true }: { title: string; icon: typeof Bot; count?: number; children: ReactNode; defaultOpen?: boolean }) {
  return (
    <details open={defaultOpen} className="group rounded-lg border border-line bg-surface">
      <summary className="flex cursor-pointer list-none items-center gap-2 px-3 py-2.5 text-sm font-semibold text-ink">
        <Icon className="h-4 w-4 text-brand" aria-hidden />{title}
        {count !== undefined && <Badge className="ml-1">{count}</Badge>}
        <ChevronDown className="ml-auto h-4 w-4 transition group-open:rotate-180" aria-hidden />
      </summary>
      <div className="space-y-2 border-t border-line px-3 py-3">{children}</div>
    </details>
  );
}

function AiTag() {
  return <Badge tone="info" className="shrink-0"><Sparkles className="mr-1 inline h-3 w-3" aria-hidden />AI suggestion</Badge>;
}

function DecisionButtons({ state, onAccept, onDismiss, acceptLabel = "Accept" }: { state?: Decision; onAccept: () => void; onDismiss: () => void; acceptLabel?: string }) {
  if (state) return <Badge tone={state === "accepted" ? "good" : "neutral"}>{state === "accepted" ? "Accepted" : "Dismissed"}</Badge>;
  return (
    <div className="flex shrink-0 gap-1">
      <Button size="sm" variant="secondary" icon={Check} onClick={onAccept}>{acceptLabel}</Button>
      <Button size="sm" variant="ghost" icon={X} onClick={onDismiss}>Dismiss</Button>
    </div>
  );
}

const LEVEL_TONE = { critical: "bad", warning: "warn", info: "info" } as const;

export default function AIAssist({ pid, onOpenOrder, onOpenReferral }: { pid: string; onOpenOrder: (p: OrderPrefill) => void; onOpenReferral: (p: ReferralPrefill) => void }) {
  const [observations, setObservations] = useState("");
  const [showObs, setShowObs] = useState(false);
  const [result, setResult] = useState<AssistResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [decisions, setDecisions] = useState<Record<string, Decision>>({});
  const [reviewOnly, setReviewOnly] = useState(false);
  const request = useRef(0);

  // A different patient: forget everything generated for the previous one.
  useEffect(() => { request.current++; setResult(null); setDecisions({}); setObservations(""); setError(null); setBusy(false); }, [pid]);

  const shown = result && result.patient_id === pid ? result : null;

  const log = (action: string, section: string, id?: string, label?: string) => {
    if (!shown) return;
    post(`/api/patients/${pid}/ai-assist/actions`, { action, section, suggestion_id: id, label, generation_id: shown.generation_id }).catch(() => undefined);
  };
  const decide = (section: string, id: string, label: string, d: Decision) => {
    setDecisions((x) => ({ ...x, [id]: d }));
    log(d, section, id, label);
  };

  async function generate(regenerate = false) {
    const mine = ++request.current;
    setBusy(true); setError(null);
    if (regenerate && shown) log("regenerated", "panel");
    try {
      const r = await post<AssistResult>(`/api/patients/${pid}/ai-assist`, { observations: observations.trim() || undefined });
      if (mine !== request.current || r.patient_id !== pid) return; // patient changed while waiting
      setResult(r); setDecisions({});
    } catch (e) {
      if (mine === request.current) setError(e instanceof ApiError ? e.message : "AI suggestions could not be generated.");
    } finally {
      if (mine === request.current) setBusy(false);
    }
  }

  const invs = shown?.investigations.filter((i) => !reviewOnly || !decisions[i.id]) ?? [];

  return (
    <Card title="AI Clinical Assistance" subtitle="Decision support from the hospital's own AI model, using only this patient's record that you are authorised to see."
      actions={<Bot className="h-5 w-5 text-brand" aria-hidden />}>
      <Alert tone="warn" className="mb-3">{AI_DISCLAIMER}</Alert>
      <div className="flex flex-wrap items-center gap-2">
        {!shown
          ? <Button icon={Sparkles} loading={busy} onClick={() => generate(false)}>Generate AI Suggestions</Button>
          : <Button icon={RefreshCw} variant="secondary" loading={busy} onClick={() => generate(true)}>Regenerate Suggestions</Button>}
        <Button variant="ghost" icon={ClipboardList} onClick={() => setShowObs((v) => !v)} aria-expanded={showObs}>Add Clinical Observations</Button>
        {shown && shown.investigations.length > 0 && (
          <Button variant="ghost" icon={FlaskConical} onClick={() => { setReviewOnly((v) => !v); document.getElementById("ai-investigations")?.scrollIntoView({ behavior: "smooth" }); }}>
            {reviewOnly ? "Show all investigations" : "Review Suggested Investigations"}
          </Button>
        )}
      </div>
      {showObs && (
        <TextArea label="Additional clinical observations (sent to the AI with this request; not saved to the record)" className="mt-3" maxLength={2000}
          placeholder="e.g. Presents today with chest tightness on exertion for 3 days; no fever." value={observations} onChange={(e) => setObservations(e.target.value)} />
      )}
      {busy && (
        <div role="status" className="mt-3 flex items-center gap-2 rounded-lg border border-line bg-raised px-3 py-2.5 text-sm text-ink-soft">
          <RefreshCw className="h-4 w-4 animate-spin" aria-hidden />Analysing the record with the hospital AI model — this can take up to a minute.
        </div>
      )}
      {error && <Alert tone="bad" className="mt-3">{error}</Alert>}

      {shown && (
        <div className="mt-4 space-y-3">
          <p className="text-xs text-ink-muted">Generated {new Date(shown.generated_at).toLocaleString()} · model {shown.model} · {(shown.elapsed_ms / 1000).toFixed(1)} s
            {shown.observations_used ? " · includes your observations" : ""} · record categories used: {shown.categories_used.join(", ")}</p>
          {shown.ai_message && <Alert tone="warn">{shown.ai_message}</Alert>}

          <Section title="Clinical Safety Alerts" icon={AlertTriangle} count={shown.safety_alerts.length + shown.concerns.length}>
            <p className="text-xs text-ink-muted">Rule-based alerts are computed from the documented record (allergies, vital-sign thresholds, laboratory flags, conditions, missing data).</p>
            {shown.safety_alerts.map((a, i) => (
              <Alert key={i} tone={LEVEL_TONE[a.level]} title={a.title}><span>{a.detail} <span className="text-ink-muted">· Source: {a.source}</span></span></Alert>
            ))}
            {!shown.safety_alerts.length && <p className="text-sm text-ink-muted">No rule-based alerts for the documented record.</p>}
            {shown.concerns.length > 0 && (
              <div className="rounded-lg border border-dashed border-line p-3">
                <p className="mb-1 flex items-center gap-2 text-sm font-medium">AI-flagged concerns <AiTag /></p>
                <p className="mb-2 text-xs text-ink-muted">Not verified findings — review against the record.</p>
                <ul className="list-disc space-y-1 pl-5 text-sm">{shown.concerns.map((c, i) => <li key={i}>{c}</li>)}</ul>
              </div>
            )}
          </Section>

          <Section title="Patient Clinical Summary" icon={Stethoscope}>
            <p className="text-xs font-semibold uppercase tracking-wide text-ink-muted">Documented in the record</p>
            <dl className="grid gap-x-4 gap-y-2 text-sm sm:grid-cols-[11rem_1fr]">
              {shown.summary.documented.map((s) => (
                <div key={s.label} className="contents"><dt className="font-medium text-ink">{s.label}</dt>
                  <dd><ul className="space-y-0.5 text-ink-soft">{s.items.map((it, i) => <li key={i}>{it}</li>)}</ul></dd></div>
              ))}
            </dl>
            {shown.summary.interpretation.length > 0 && (
              <div className="mt-2 rounded-lg border border-dashed border-line p-3">
                <p className="mb-1 flex items-center gap-2 text-sm font-medium">AI interpretation <AiTag /></p>
                <ul className="list-disc space-y-1 pl-5 text-sm">{shown.summary.interpretation.map((t, i) => <li key={i}>{t}</li>)}</ul>
              </div>
            )}
          </Section>

          <Section title="Suggested Next Clinical Steps" icon={ClipboardList} count={shown.next_steps.length + shown.information_gaps.length}>
            {shown.next_steps.map((s) => (
              <div key={s.id} className={cx("flex flex-wrap items-start gap-3 rounded-lg border border-line p-3", decisions[s.id] === "dismissed" && "opacity-60")}>
                <div className="min-w-0 flex-1 text-sm">
                  <p className="flex items-center gap-2 font-medium">{s.step} <AiTag /></p>
                  {s.rationale && <p className="text-ink-soft"><b>Rationale:</b> {s.rationale}</p>}
                  {s.uncertainty && <p className="text-ink-soft"><b>Uncertainty:</b> {s.uncertainty}</p>}
                </div>
                <DecisionButtons state={decisions[s.id]} onAccept={() => decide("next_steps", s.id, s.step, "accepted")} onDismiss={() => decide("next_steps", s.id, s.step, "dismissed")} />
              </div>
            ))}
            {!shown.next_steps.length && <p className="text-sm text-ink-muted">No next-step suggestions.</p>}
            {shown.information_gaps.length > 0 && (
              <div className="rounded-lg bg-raised p-3 text-sm">
                <p className="mb-1 font-medium">Questions and missing information to consider</p>
                <ul className="list-disc space-y-1 pl-5">{shown.information_gaps.map((g, i) => <li key={i}>{g}</li>)}</ul>
              </div>
            )}
          </Section>

          <div id="ai-investigations">
            <Section title="Recommended Investigations and Tests" icon={FlaskConical} count={shown.investigations.length}>
              <p className="text-xs text-ink-muted">“Already performed” is checked against the patient's actual laboratory and imaging record. Accepting opens the investigation order form for you to review — no order is placed automatically.</p>
              {invs.map((v) => {
                const prev = v.already_performed;
                return (
                  <div key={v.id} className={cx("rounded-lg border border-line p-3 text-sm", decisions[v.id] === "dismissed" && "opacity-60")}>
                    <div className="flex flex-wrap items-start gap-3">
                      <div className="min-w-0 flex-1">
                        <p className="flex flex-wrap items-center gap-2 font-medium">{v.name} <Badge>{v.category}</Badge> <AiTag /></p>
                        {v.reason && <p className="text-ink-soft"><b>Reason:</b> {v.reason}</p>}
                        {v.supporting_findings.length > 0 && <p className="text-ink-soft"><b>Supporting findings (AI-cited, verify):</b> {v.supporting_findings.join("; ")}</p>}
                        <p className="text-ink-soft"><b>Previously performed:</b>{" "}
                          {prev ? <span className={cx(prev.days_ago !== null && prev.days_ago <= 30 && "font-medium text-warn")}>Yes — {prev.name} on {prev.at ?? "unknown date"}{prev.days_ago !== null ? ` (${prev.days_ago} days ago)` : ""}{prev.result ? `: ${prev.result}` : ""}{prev.flag ? ` [${prev.flag}]` : ""}{prev.days_ago !== null && prev.days_ago <= 30 ? " — possible duplicate" : ""}</span> : "No similar investigation found in the record."}</p>
                        {v.limitations && <p className="text-ink-soft"><b>Limitations / missing information:</b> {v.limitations}</p>}
                      </div>
                      <DecisionButtons state={decisions[v.id]} acceptLabel="Accept & review order"
                        onAccept={() => { decide("investigations", v.id, v.name, "accepted"); log("order_form_opened", "investigations", v.id, v.name);
                          onOpenOrder({ order_type: "investigation", description: v.name, instructions: [v.reason, v.supporting_findings.length ? `Findings: ${v.supporting_findings.join("; ")}` : null].filter(Boolean).join("\n") }); }}
                        onDismiss={() => decide("investigations", v.id, v.name, "dismissed")} />
                    </div>
                  </div>
                );
              })}
              {!invs.length && <p className="text-sm text-ink-muted">{shown.investigations.length ? "All investigation suggestions have been reviewed." : "No investigation suggestions."}</p>}
            </Section>
          </div>

          <Section title="Department and Specialist Recommendations" icon={Send} count={shown.referrals.length}>
            <p className="text-xs text-ink-muted">Only departments that exist in this hospital are shown. Create Referral opens the referral form, where you choose what to share, record consent and confirm.</p>
            {shown.referrals.map((r) => (
              <div key={r.id} className={cx("rounded-lg border border-line p-3 text-sm", decisions[r.id] === "dismissed" && "opacity-60")}>
                <div className="flex flex-wrap items-start gap-3">
                  <div className="min-w-0 flex-1">
                    <p className="flex flex-wrap items-center gap-2 font-medium">{r.department}{r.specialization ? ` — ${r.specialization}` : ""} <AiTag />{r.same_department && <Badge>your department</Badge>}</p>
                    {r.reason && <p className="text-ink-soft"><b>Reason:</b> {r.reason}</p>}
                    {r.supporting_information.length > 0 && <p className="text-ink-soft"><b>Supporting information (AI-cited, verify):</b> {r.supporting_information.join("; ")}</p>}
                    <p className="text-ink-soft"><b>Available doctors:</b> {r.available_doctors.length ? r.available_doctors.map((d) => `${d.full_name}${d.specialization ? ` (${d.specialization})` : ""}${d.has_hours ? "" : " — no clinic hours set"}`).join(", ") : "No doctor accounts in this department yet; the referral goes to the department."}</p>
                  </div>
                  <div className="flex shrink-0 flex-col items-end gap-1">
                    <Button size="sm" icon={Send} onClick={() => { decide("referrals", r.id, r.department, "accepted"); log("referral_form_opened", "referrals", r.id, r.department);
                      onOpenReferral({ to_department_id: r.department_id, to_user_id: r.available_doctors.length === 1 ? String(r.available_doctors[0].id) : "", reason: [r.specialization ? `${r.specialization} review` : null, r.reason].filter(Boolean).join(": "), handover_summary: r.supporting_information.join("\n") }); }}>Create Referral</Button>
                    {!decisions[r.id] && <Button size="sm" variant="ghost" icon={X} onClick={() => decide("referrals", r.id, r.department, "dismissed")}>Dismiss</Button>}
                    {decisions[r.id] && <Badge tone={decisions[r.id] === "accepted" ? "good" : "neutral"}>{decisions[r.id] === "accepted" ? "Referral form opened" : "Dismissed"}</Badge>}
                  </div>
                </div>
              </div>
            ))}
            {!shown.referrals.length && <p className="text-sm text-ink-muted">No referral suggestions.</p>}
          </Section>
          <p className="text-xs text-ink-muted">{AI_DISCLAIMER} The doctor remains responsible for all clinical decisions.</p>
        </div>
      )}
    </Card>
  );
}
