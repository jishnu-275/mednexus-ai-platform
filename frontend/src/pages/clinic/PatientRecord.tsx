import { ShieldAlert, UserRound } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useAuth } from "../../auth/AuthContext";
import { Alert, Badge, Button, Card, Field, PageHeader, Select, Spinner, Tabs } from "../../components/ui";
import { useApi, useDocumentTitle } from "../../lib/hooks";
import AIAssist, { type OrderPrefill, type ReferralPrefill } from "./AIAssist";
import { Grid, KeyValues, SimpleTable, StatusBadge, TextArea, post, useAction, useReference, when } from "./common";

type Rec = any;

function BreakGlass({ pid, onDone }: { pid: string; onDone: () => void }) {
  const [text, setText] = useState("");
  const a = useAction();
  return (
    <Card title="Emergency (break-glass) access">
      <Alert tone="warn" className="mb-3">Use only in a genuine emergency. Access lasts a few hours, every view is audited and the compliance administrator is notified.</Alert>
      <TextArea label="Clinical justification" value={text} onChange={(e) => setText(e.target.value)} />
      <div className="mt-3"><Button variant="danger" icon={ShieldAlert} loading={a.busy} onClick={async () => { if (await a.run(() => post(`/api/patients/${pid}/break-glass`, { justification: text }))) onDone(); }}>Request emergency access</Button></div>
      {a.feedback}
    </Card>
  );
}

function AddDocument({ pid, types, onDone }: { pid: string; types: string[]; onDone: () => void }) {
  const { user } = useAuth();
  const ref = useReference();
  const [f, setF] = useState<Record<string, any>>({ doc_type: types[0] ?? "" });
  const a = useAction();
  return (
    <Card title={user?.role === "NURSE" ? "Add nursing documentation" : "Add clinical documentation"}>
      <Grid>
        <Select label="Type" value={f.doc_type} onChange={(e) => setF({ ...f, doc_type: e.target.value })}>
          {types.map((t) => <option key={t} value={t}>{t.replace(/_/g, " ")}</option>)}
        </Select>
        <Field label="Title (optional)" value={f.title ?? ""} onChange={(e) => setF({ ...f, title: e.target.value })} />
        {f.doc_type === "nursing_procedure" && ref.data && (
          <Select label="Procedure" value={f.procedure ?? ""} onChange={(e) => setF({ ...f, procedure: e.target.value })}>
            <option value="">Choose…</option>{ref.data.nurse_procedures.map((p) => <option key={p}>{p}</option>)}
          </Select>
        )}
      </Grid>
      <TextArea label="Entry" className="mt-3" value={f.body ?? ""} onChange={(e) => setF({ ...f, body: e.target.value })} />
      {user?.role === "DOCTOR" && ["consultation", "diagnosis", "treatment_plan", "radiology_report", "discharge_summary"].includes(f.doc_type) && (
        <label className="mt-2 flex items-center gap-2 text-sm"><input type="checkbox" checked={!!f.release_to_patient} onChange={(e) => setF({ ...f, release_to_patient: e.target.checked })} /> Release to the patient portal</label>
      )}
      <div className="mt-3"><Button loading={a.busy} onClick={async () => {
        const body = { ...f, data: f.procedure ? { procedure: f.procedure } : undefined };
        if (await a.run(() => post(`/api/patients/${pid}/documents`, body), "Saved to the patient record.")) { setF({ doc_type: f.doc_type }); onDone(); }
      }}>Save entry</Button></div>
      {a.feedback}
    </Card>
  );
}

const VITAL_FIELDS: [string, string][] = [["systolic", "Systolic BP"], ["diastolic", "Diastolic BP"], ["heart_rate", "Heart rate"],
  ["resp_rate", "Respiratory rate"], ["spo2", "SpO2 %"], ["temperature", "Temperature °C"], ["pain_score", "Pain (0–10)"]];

function Vitals({ pid, rows, onDone }: { pid: string; rows: any[]; onDone: () => void }) {
  const { user } = useAuth();
  const [f, setF] = useState<Record<string, string>>({});
  const [fix, setFix] = useState<{ id: number; reason: string; when: string } | null>(null);
  const a = useAction();
  function startCorrection(v: any) {
    // Pre-fill with the original values so correcting one reading never drops the others.
    const vals: Record<string, string> = {};
    for (const [k] of VITAL_FIELDS) if (v[k] !== null && v[k] !== undefined) vals[k] = String(v[k]);
    if (v.consciousness) vals.consciousness = v.consciousness;
    setF(vals);
    setFix({ id: v.id, reason: "", when: when(v.recorded_at) });
  }
  async function submit() {
    const url = fix ? `/api/vitals/${fix.id}/correct` : `/api/patients/${pid}/vitals`;
    const r = await a.run(() => post<any>(url, { ...f, reason: fix?.reason }), (x: any) => x.red_flags?.length ? `Recorded. Abnormal: ${x.red_flags.join(", ")} — the doctor was alerted.` : fix ? "Correction recorded; the original entry is kept." : "Vital signs recorded.");
    if (r) { setF({}); setFix(null); onDone(); }
  }
  return (
    <div className="space-y-4">
      <Card title={fix ? `Correct the entry recorded ${fix.when}` : "Record vital signs"}
        subtitle={fix ? "Change only what was wrong; the original entry is kept and marked as corrected." : undefined}>
        <Grid cols={4}>
          {VITAL_FIELDS.map(([k, l]) => <Field key={k} label={l} inputMode="decimal" value={f[k] ?? ""} onChange={(e) => setF({ ...f, [k]: e.target.value })} />)}
          <Select label="Consciousness" value={f.consciousness ?? ""} onChange={(e) => setF({ ...f, consciousness: e.target.value })}>
            <option value="">—</option>{["Alert", "Confused", "Voice", "Pain", "Unresponsive"].map((c) => <option key={c}>{c}</option>)}
          </Select>
        </Grid>
        {fix && <Field className="mt-3" label="Reason for correction" value={fix.reason} onChange={(e) => setFix({ ...fix, reason: e.target.value })} />}
        <div className="mt-3 flex gap-2"><Button loading={a.busy} onClick={submit}>{fix ? "Save correction" : "Record"}</Button>
          {fix && <Button variant="ghost" onClick={() => { setFix(null); setF({}); }}>Cancel</Button>}</div>
        {a.feedback}
      </Card>
      <SimpleTable rows={rows} cols={[
        { label: "When", render: (v: any) => when(v.recorded_at) }, { label: "BP", render: (v: any) => v.systolic ? `${v.systolic}/${v.diastolic ?? "–"}` : "—" },
        { label: "HR", render: (v: any) => v.heart_rate ?? "—" }, { label: "RR", render: (v: any) => v.resp_rate ?? "—" },
        { label: "SpO2", render: (v: any) => v.spo2 ?? "—" }, { label: "Temp", render: (v: any) => v.temperature ?? "—" },
        { label: "Pain", render: (v: any) => v.pain_score ?? "—" }, { label: "AVPU", render: (v: any) => v.consciousness ?? "—" },
        { label: "By", render: (v: any) => <>{v.recorded_by_name}{v.superseded_by ? <Badge className="ml-1">corrected</Badge> : null}{v.corrects_id ? <Badge tone="info" className="ml-1">correction</Badge> : null}</> },
        { label: "", render: (v: any) => v.recorded_by === user?.id && !v.superseded_by ? <Button size="sm" variant="ghost" onClick={() => startCorrection(v)}>Correct</Button> : null },
      ]} empty="No vital signs recorded in MEDNEXUS yet." />
    </div>
  );
}

function Orders({ pid, rec, onDone, prefill }: { pid: string; rec: Rec; onDone: () => void; prefill?: OrderPrefill | null }) {
  const { user } = useAuth();
  const isDoctor = user?.role === "DOCTOR";
  const [f, setF] = useState<Record<string, string>>(prefill ? { priority: "routine", order_type: prefill.order_type, description: prefill.description, instructions: prefill.instructions ?? "" } : { order_type: "medication", priority: "routine" });
  const [note, setNote] = useState("");
  const [give, setGive] = useState<Record<string, string>>({ status: "Given" });
  const a = useAction();
  const act = (url: string, body: unknown, ok: string) => a.run(() => post(url, body), ok).then((r) => { if (r) { setNote(""); onDone(); } });
  const admins = (rec.medication_administrations ?? []) as any[];
  return (
    <div className="space-y-4">
      {isDoctor && (
        <Card title="New order">
          {prefill && <Alert tone="info" className="mb-3">Pre-filled from an AI suggestion. Review and edit it; the order is placed only when you select Place order.</Alert>}
          <Grid cols={4}>
            <Select label="Type" value={f.order_type} onChange={(e) => setF({ ...f, order_type: e.target.value })}>
              {["medication", "investigation", "procedure", "nursing", "observation"].map((t) => <option key={t}>{t}</option>)}
            </Select>
            <Field label="Description" value={f.description ?? ""} onChange={(e) => setF({ ...f, description: e.target.value })} />
            <Select label="Priority" value={f.priority} onChange={(e) => setF({ ...f, priority: e.target.value })}>{["routine", "urgent", "stat"].map((p) => <option key={p}>{p}</option>)}</Select>
            {f.order_type === "medication" && <>
              <Field label="Medication" value={f.medication ?? ""} onChange={(e) => setF({ ...f, medication: e.target.value })} />
              <Field label="Dose" value={f.dose ?? ""} onChange={(e) => setF({ ...f, dose: e.target.value })} />
              <Field label="Route" value={f.route ?? ""} onChange={(e) => setF({ ...f, route: e.target.value })} />
              <Field label="Frequency" value={f.frequency ?? ""} onChange={(e) => setF({ ...f, frequency: e.target.value })} />
            </>}
          </Grid>
          <TextArea label="Instructions" className="mt-3" value={f.instructions ?? ""} onChange={(e) => setF({ ...f, instructions: e.target.value })} />
          <div className="mt-3"><Button loading={a.busy} onClick={() => act(`/api/patients/${pid}/orders`, f, "Order placed; the care nurses were notified.")}>Place order</Button></div>
        </Card>
      )}
      {a.feedback}
      <Field label={isDoctor ? "Note / reason (cancel, clarification answer)" : "Note (completion, clarification, delay or withholding reason)"} value={note} onChange={(e) => setNote(e.target.value)} />
      <SimpleTable rows={rec.orders ?? []} cols={[
        { label: "Order", render: (o: any) => <><p className="font-medium">{o.order_id} · {o.order_type}</p><p className="text-xs text-ink-muted">{o.description}{o.medication ? ` — ${o.medication} ${o.dose} ${o.route} ${o.frequency ?? ""}` : ""}</p></> },
        { label: "Priority", render: (o: any) => o.priority },
        { label: "By", render: (o: any) => o.doctor_name },
        { label: "Status", render: (o: any) => <StatusBadge status={o.status} /> },
        { label: "Actions", render: (o: any) => ["Completed", "Cancelled"].includes(o.status) ? null : (
          <div className="flex flex-wrap gap-1">
            {!isDoctor && <>
              {o.status === "Active" && <Button size="sm" variant="secondary" onClick={() => act(`/api/orders/${o.order_id}/acknowledge`, {}, "Acknowledged.")}>Acknowledge</Button>}
              {o.order_type !== "medication" && <Button size="sm" variant="secondary" onClick={() => act(`/api/orders/${o.order_id}/complete`, { note }, "Marked complete.")}>Complete</Button>}
              <Button size="sm" variant="ghost" onClick={() => act(`/api/orders/${o.order_id}/clarify`, { note }, "Clarification requested from the prescriber.")}>Request clarification</Button>
              <Button size="sm" variant="ghost" onClick={() => act(`/api/orders/${o.order_id}/delay`, { note }, "Delay documented.")}>Delayed / withheld</Button>
            </>}
            {isDoctor && o.doctor_id === user?.id && <>
              {o.status === "Clarification requested" && <Button size="sm" variant="secondary" onClick={() => act(`/api/orders/${o.order_id}/resolve`, { note }, "Clarification answered.")}>Answer clarification</Button>}
              <Button size="sm" variant="ghost" onClick={() => act(`/api/orders/${o.order_id}/cancel`, { note }, "Order cancelled.")}>Cancel</Button>
            </>}
          </div>) },
      ]} empty="No orders." />
      {!isDoctor && (rec.orders ?? []).some((o: any) => o.order_type === "medication" && !["Cancelled", "Completed"].includes(o.status)) && (
        <Card title="Record medication administration" subtitle="Record what was given. The prescription cannot be changed by nursing — request clarification if an order is unclear or unsafe.">
          <Grid cols={4}>
            <Select label="Order" value={give.order_id ?? ""} onChange={(e) => setGive({ ...give, order_id: e.target.value })}>
              <option value="">Choose…</option>
              {(rec.orders as any[]).filter((o) => o.order_type === "medication" && !["Cancelled", "Completed"].includes(o.status)).map((o) => <option key={o.order_id} value={o.order_id}>{o.medication} {o.dose} ({o.order_id})</option>)}
            </Select>
            <Select label="Status" value={give.status} onChange={(e) => setGive({ ...give, status: e.target.value })}>{["Given", "Delayed", "Withheld", "Refused", "Missed"].map((s) => <option key={s}>{s}</option>)}</Select>
            <Field label="Administered dose (if different)" value={give.administered_dose ?? ""} onChange={(e) => setGive({ ...give, administered_dose: e.target.value })} />
            <Field label="Reason (required if not given)" value={give.reason ?? ""} onChange={(e) => setGive({ ...give, reason: e.target.value })} />
            <Field label="Patient response" value={give.patient_response ?? ""} onChange={(e) => setGive({ ...give, patient_response: e.target.value })} />
          </Grid>
          <div className="mt-3"><Button loading={a.busy} disabled={!give.order_id} onClick={() => a.run(() => post(`/api/orders/${give.order_id}/administrations`, give), "Administration recorded.").then((r) => { if (r) { setGive({ status: "Given" }); onDone(); } })}>Record</Button></div>
        </Card>
      )}
      {admins.length > 0 && <SimpleTable rows={admins} cols={[
        { label: "When", render: (m: any) => when(m.administered_at) }, { label: "Medication", render: (m: any) => m.medication },
        { label: "Prescribed", render: (m: any) => m.prescribed_dose }, { label: "Given", render: (m: any) => m.administered_dose ?? "—" },
        { label: "Status", render: (m: any) => <StatusBadge status={m.status} /> }, { label: "Reason / response", render: (m: any) => [m.reason, m.patient_response].filter(Boolean).join(" · ") || "—" },
        { label: "Nurse", render: (m: any) => `${m.nurse_name}${m.nurse_professional_id ? " (" + m.nurse_professional_id + ")" : ""}` }]} />}
    </div>
  );
}

function Refer({ pid, prefill }: { pid: string; prefill?: ReferralPrefill | null }) {
  const ref = useReference();
  const [f, setF] = useState<Record<string, any>>({ urgency: "routine", categories: ["history", "radiology", "labs", "notes"], access_days: 30, consent_method: "verbal", given_by: "Patient", ...(prefill ?? {}) });
  const docs = useApi<{ doctors: any[] }>(f.to_department_id ? `/api/directory/doctors?department_id=${f.to_department_id}` : null);
  const a = useAction();
  if (!ref.data) return <Spinner />;
  const toggle = (c: string) => setF({ ...f, categories: f.categories.includes(c) ? f.categories.filter((x: string) => x !== c) : [...f.categories, c] });
  return (
    <Card title="Refer patient / share record" subtitle="The receiving doctor reads the same central record — limited to the categories you share, for the time you set. Patient consent (or the legal basis) is recorded.">
      {prefill && <Alert tone="info" className="mb-3">Pre-filled from an AI suggestion. Review the department, reason, shared records and consent; nothing is sent until you select Send referral.</Alert>}
      <Grid>
        <Select label="Receiving department" value={f.to_department_id ?? ""} onChange={(e) => setF({ ...f, to_department_id: e.target.value, to_user_id: "" })}>
          <option value="">Choose…</option>{ref.data.departments.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
        </Select>
        <Select label="Receiving doctor (optional)" value={f.to_user_id ?? ""} onChange={(e) => setF({ ...f, to_user_id: e.target.value })}>
          <option value="">Any doctor in the department</option>{(docs.data?.doctors ?? []).map((d) => <option key={d.id} value={d.id}>{d.full_name} — {d.specialization}</option>)}
        </Select>
        <Select label="Urgency" value={f.urgency} onChange={(e) => setF({ ...f, urgency: e.target.value })}>{["routine", "urgent", "emergency"].map((u) => <option key={u}>{u}</option>)}</Select>
        <Field label="Access for (days)" type="number" value={f.access_days} onChange={(e) => setF({ ...f, access_days: e.target.value })} />
        <Select label="Consent" value={f.consent_method} onChange={(e) => setF({ ...f, consent_method: e.target.value })}>
          <option value="verbal">Verbal consent</option><option value="written">Written consent</option><option value="legal_basis">Legal basis (no consent)</option>
        </Select>
        {f.consent_method === "legal_basis"
          ? <Field label="Legal basis" value={f.legal_basis ?? ""} onChange={(e) => setF({ ...f, legal_basis: e.target.value })} />
          : <Field label="Consent given by" value={f.given_by} onChange={(e) => setF({ ...f, given_by: e.target.value })} />}
      </Grid>
      <fieldset className="mt-3"><legend className="label">Records to share</legend>
        <div className="flex flex-wrap gap-3">{ref.data.categories.map((c) => (
          <label key={c.id} className="flex items-center gap-1.5 text-sm"><input type="checkbox" checked={f.categories.includes(c.id)} onChange={() => toggle(c.id)} />{c.label}</label>))}</div>
      </fieldset>
      <TextArea label="Referral reason" className="mt-3" value={f.reason ?? ""} onChange={(e) => setF({ ...f, reason: e.target.value })} />
      <TextArea label="Clinical handover summary" className="mt-3" value={f.handover_summary ?? ""} onChange={(e) => setF({ ...f, handover_summary: e.target.value })} />
      <div className="mt-3"><Button loading={a.busy} onClick={() => a.run(() => post("/api/referrals", {
        patient_id: pid, to_department_id: f.to_department_id, to_user_id: f.to_user_id ? Number(f.to_user_id) : null, reason: f.reason,
        urgency: f.urgency, categories: f.categories, handover_summary: f.handover_summary, access_days: Number(f.access_days),
        consent: { method: f.consent_method, given_by: f.given_by, legal_basis: f.legal_basis } }), (r: any) => `Referral ${r.referral_id} sent.`)}>Send referral</Button></div>
      {a.feedback}
    </Card>
  );
}

function Sharing({ grants, onDone }: { grants: any[]; onDone: () => void }) {
  const { user } = useAuth();
  const a = useAction();
  return (
    <Card title="Record sharing" subtitle="Who has time-limited access to this record outside the care team.">
      {a.feedback}
      <SimpleTable rows={grants} cols={[
        { label: "Recipient", render: (g: any) => g.grantee_name ?? g.grantee_department_id },
        { label: "Source", render: (g: any) => `${g.source.replace("_", "-")} ${g.source_id ?? ""}` },
        { label: "Categories", render: (g: any) => g.categories.join(", ") },
        { label: "Expires", render: (g: any) => when(g.expires_at) },
        { label: "State", render: (g: any) => <Badge tone={g.state === "active" ? "good" : "neutral"}>{g.state}</Badge> },
        { label: "", render: (g: any) => g.state === "active" && g.granted_by === user?.id ? (
          <div className="flex gap-1">
            <Button size="sm" variant="ghost" onClick={() => a.run(() => post(`/api/access-grants/${g.id}/revoke`, { reason: "No longer needed" }), "Access revoked.").then(onDone)}>Revoke</Button>
            {g.source === "referral" && <Button size="sm" variant="ghost" onClick={() => a.run(() => post(`/api/access-grants/${g.id}/renew`, { days: 30 }), "Renewed for 30 days.").then(onDone)}>Renew 30 d</Button>}
          </div>) : null },
      ]} empty="No shared access." />
    </Card>
  );
}

function Communicate({ pid, team }: { pid: string; team: any[] }) {
  const { user } = useAuth();
  const [f, setF] = useState<Record<string, string>>({ kind: "update" });
  const [nurseId, setNurseId] = useState("");
  const nurses = useApi<{ clinicians: any[] }>(`/api/clinicians?role=NURSE`);
  const a = useAction();
  return (
    <div className="space-y-4">
      <Card title="Care team">
        <ul className="text-sm">{team.map((t) => <li key={t.id}>{t.full_name} — {t.role.toLowerCase()}{t.department_name ? `, ${t.department_name}` : ""}</li>)}</ul>
        <div className="mt-3 flex flex-wrap items-end gap-2">
          <Select label={user?.role === "NURSE" ? "Hand over to nurse" : "Assign nurse"} value={nurseId} onChange={(e) => setNurseId(e.target.value)}>
            <option value="">Choose…</option>{(nurses.data?.clinicians ?? []).map((n) => <option key={n.id} value={n.id}>{n.full_name} ({n.department_name}, {n.shift})</option>)}
          </Select>
          <Button size="sm" disabled={!nurseId} onClick={() => a.run(() => post(`/api/patients/${pid}/assignments`, { user_id: Number(nurseId) }), "Assigned.")}>Assign</Button>
        </div>
      </Card>
      <Card title="Patient-linked message" subtitle="Clinical handovers, clarifications and updates to a member of the care team or a referral partner.">
        <Grid>
          <Select label="To" value={f.to ?? ""} onChange={(e) => setF({ ...f, to: e.target.value })}>
            <option value="">Choose…</option>{team.filter((t) => t.id !== user?.id).map((t) => <option key={t.id} value={t.id}>{t.full_name}</option>)}
          </Select>
          <Select label="Type" value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value })}>{["update", "handover", "clarification", "info_request", "response"].map((k) => <option key={k}>{k}</option>)}</Select>
          <Field label="Subject" value={f.subject ?? ""} onChange={(e) => setF({ ...f, subject: e.target.value })} />
        </Grid>
        <TextArea label="Message" className="mt-3" value={f.body ?? ""} onChange={(e) => setF({ ...f, body: e.target.value })} />
        <div className="mt-3 flex gap-2">
          <Button loading={a.busy} onClick={() => a.run(() => post(`/api/patients/${pid}/messages`, { to_user_id: Number(f.to), kind: f.kind, subject: f.subject, body: f.body }), "Message sent.")}>Send</Button>
          {user?.role === "NURSE" && <Button variant="danger" onClick={() => a.run(() => post(`/api/patients/${pid}/escalate`, { body: f.body }), (r: any) => `Escalated to ${r.notified_doctors} doctor(s).`)}>Escalate deterioration</Button>}
        </div>
        {a.feedback}
      </Card>
    </div>
  );
}

function Timeline({ pid }: { pid: string }) {
  const t = useApi<{ events: any[] }>(`/api/patients/${pid}/timeline`);
  if (t.error) return <Alert tone="warn">{t.error.message}</Alert>;
  if (!t.data) return <Spinner />;
  return (
    <ol className="relative space-y-3 border-l border-line pl-5">
      {t.data.events.map((e, i) => (
        <li key={i}>
          <span className="absolute -left-1.5 mt-1.5 h-3 w-3 rounded-full border-2 border-surface bg-brand" aria-hidden />
          <p className="text-xs text-ink-muted">{when(e.at)} · {e.department ?? ""} {e.author ? `· ${e.author}` : ""}</p>
          <p className="text-sm font-medium text-ink">{e.title}</p>
          {e.summary && <p className="text-sm text-ink-soft">{e.summary}</p>}
          <p className="text-[11px] text-ink-muted">{e.source === "hospital" ? "Hospital record" : "MEDNEXUS"} · {e.table} #{e.record_id}</p>
        </li>
      ))}
      {!t.data.events.length && <p className="text-sm text-ink-muted">No events.</p>}
    </ol>
  );
}

export default function PatientRecord() {
  const [params] = useSearchParams();
  const pid = params.get("id") ?? "";
  const { user } = useAuth();
  useDocumentTitle(`Patient ${pid}`);
  const rec = useApi<Rec>(pid ? `/api/patients/${pid}` : null);
  const [tab, setTab] = useState("overview");
  const [orderPrefill, setOrderPrefill] = useState<OrderPrefill | null>(null);
  const [referralPrefill, setReferralPrefill] = useState<ReferralPrefill | null>(null);
  const [formKey, setFormKey] = useState(0);
  // Another patient: never carry AI-prefilled forms (or the AI tab) over from the previous one.
  useEffect(() => { setOrderPrefill(null); setReferralPrefill(null); setTab((t) => (t === "ai" ? "overview" : t)); }, [pid]);
  if (!pid) return <Alert tone="info">Open a patient from <Link className="text-brand underline" to="/my-patients">My Patients</Link>.</Alert>;
  if (rec.error) return (
    <>
      <PageHeader icon={UserRound} title={`Patient ${pid}`} />
      <Alert tone="warn" className="mb-4">{rec.error.message}</Alert>
      {user?.role === "DOCTOR" && <BreakGlass pid={pid} onDone={rec.reload} />}
    </>
  );
  if (!rec.data) return <Spinner />;
  const r = rec.data;
  const p = r.patient;
  const cats: string[] = r.categories;
  const tabs = [{ value: "overview", label: "Overview" }, { value: "timeline", label: "Timeline" }, { value: "notes", label: "Documentation" },
    { value: "vitals", label: "Vitals" }, { value: "orders", label: "Orders & medication" }, { value: "results", label: "Results" },
    ...(user?.role === "DOCTOR" ? [{ value: "refer", label: "Refer / share" }] : []), { value: "team", label: "Care team & messages" },
    ...(user?.role === "DOCTOR" && cats.some((c) => c !== "demographics") ? [{ value: "ai", label: "AI Clinical Assistance" }] : [])];
  const openOrder = (pf: OrderPrefill) => { setOrderPrefill(pf); setFormKey((k) => k + 1); setTab("orders"); };
  const openReferral = (pf: ReferralPrefill) => { setReferralPrefill(pf); setFormKey((k) => k + 1); setTab("refer"); };
  return (
    <>
      <PageHeader icon={UserRound} title={`${p.full_name}`} description={<>{p.patient_id} · born {p.date_of_birth ?? "unknown"} · {p.sex ?? ""} {p.is_temporary ? <Badge tone="warn">Temporary emergency record</Badge> : null} <Badge tone="info">Access: {r.access_basis}</Badge></>} />
      <div className="mb-4 overflow-x-auto"><Tabs label="Patient record" value={tab} onChange={setTab} options={tabs} /></div>
      {tab === "overview" && (
        <div className="grid gap-4 lg:grid-cols-2">
          <Card title="Patient"><KeyValues items={[["Patient ID", p.patient_id], ["Date of birth", p.date_of_birth], ["Sex", p.sex], ["Blood group", p.blood_group],
            ...(p.contacts_shared === false ? [["Contact details", "Not shared with you"]] as [string, string][] :
              [["Phone", p.phone], ["City", p.city], ["Attendant", p.attendant_name ? `${p.attendant_name} (${p.attendant_phone ?? "—"})` : null]] as [string, string | null][])]} /></Card>
          <Card title="Allergies">{cats.includes("allergies") ? <SimpleTable rows={r.allergies ?? []} cols={[{ label: "Substance", render: (x: any) => x.substance }, { label: "Reaction", render: (x: any) => x.reaction }, { label: "Severity", render: (x: any) => x.severity }]} empty="No recorded allergies." /> : <p className="text-sm text-ink-muted">Not shared with you.</p>}</Card>
          <Card title="Diagnoses">{cats.includes("history") ? <SimpleTable rows={(r.diagnoses ?? []).slice(0, 15)} cols={[{ label: "Diagnosis", render: (x: any) => x.diagnosis_name }, { label: "Status", render: (x: any) => x.status }, { label: "When", render: (x: any) => when(x.at) }]} empty="None." /> : <p className="text-sm text-ink-muted">Not shared with you.</p>}</Card>
          <Card title="Current medications">{cats.includes("medications") ? <SimpleTable rows={(r.orders ?? []).filter((o: any) => o.order_type === "medication" && o.status !== "Cancelled")} cols={[{ label: "Medication", render: (o: any) => `${o.medication} ${o.dose}` }, { label: "Route", render: (o: any) => o.route }, { label: "Frequency", render: (o: any) => o.frequency ?? "—" }, { label: "Status", render: (o: any) => <StatusBadge status={o.status} /> }]} empty="No active medication orders in MEDNEXUS." /> : <p className="text-sm text-ink-muted">Not shared with you.</p>}</Card>
        </div>
      )}
      {tab === "timeline" && <Card title="Shared patient timeline" subtitle="One chronological record across all departments; each event links to its source record."><Timeline pid={pid} /></Card>}
      {tab === "notes" && (
        <div className="space-y-4">
          {r.can_document && <AddDocument pid={pid} types={r.doc_types ?? []} onDone={rec.reload} />}
          <SimpleTable rows={[...(r.documents ?? []), ...(r.hospital_notes ?? []).map((n: any) => ({ ...n, doc_type: n.note_type, body: n.note_text, created_at: n.note_datetime, author_name: "Hospital record" }))]} cols={[
            { label: "When", render: (d: any) => when(d.created_at) }, { label: "Type", render: (d: any) => <>{(d.doc_type ?? "").replace(/_/g, " ")}{d.superseded_by ? <Badge className="ml-1">corrected</Badge> : null}{d.corrects_id ? <Badge tone="info" className="ml-1">correction</Badge> : null}{d.released_to_patient ? <Badge tone="good" className="ml-1">released</Badge> : null}</> },
            { label: "Author", render: (d: any) => d.author_name }, { label: "Entry", render: (d: any) => <span className="whitespace-pre-wrap">{d.title ? <b>{d.title}: </b> : null}{d.body}{d.correction_reason ? <em className="block text-xs text-ink-muted">Correction: {d.correction_reason}</em> : null}</span> }]} empty="No documentation." />
        </div>
      )}
      {tab === "vitals" && <Vitals pid={pid} rows={r.vitals ?? []} onDone={rec.reload} />}
      {tab === "orders" && <Orders key={`o${formKey}`} pid={pid} rec={r} prefill={orderPrefill} onDone={() => { setOrderPrefill(null); rec.reload(); }} />}
      {tab === "results" && (
        <div className="space-y-4">
          <Card title="Laboratory">{cats.includes("labs") ? <SimpleTable rows={r.lab_results ?? []} cols={[{ label: "Test", render: (x: any) => x.test_name }, { label: "Result", render: (x: any) => `${x.result_value ?? x.result_text ?? "pending"} ${x.unit ?? ""}` }, { label: "Flag", render: (x: any) => x.flag ?? "—" }, { label: "Resulted", render: (x: any) => when(x.resulted_at) }]} empty="No laboratory results." /> : <p className="text-sm text-ink-muted">Not shared with you.</p>}</Card>
          <Card title="Radiology">{cats.includes("radiology") ? <SimpleTable rows={r.radiology ?? []} cols={[{ label: "Study", render: (x: any) => `${x.modality} ${x.body_region}` }, { label: "When", render: (x: any) => when(x.performed_at) }, { label: "Status", render: (x: any) => x.status }, { label: "Report", render: (x: any) => x.report_text ?? "—" }]} empty="No radiology studies." /> : <p className="text-sm text-ink-muted">Not shared with you.</p>}</Card>
        </div>
      )}
      {tab === "refer" && <div className="space-y-4"><Refer key={`r${formKey}`} pid={pid} prefill={referralPrefill} /><Sharing grants={r.grants ?? []} onDone={rec.reload} /></div>}
      {tabs.some((t) => t.value === "ai") && <div className={tab === "ai" ? "" : "hidden"}><AIAssist key={pid} pid={pid} onOpenOrder={openOrder} onOpenReferral={openReferral} /></div>}
      {tab === "team" && <Communicate pid={pid} team={r.care_team ?? []} />}
    </>
  );
}
