import { CheckCircle2, FileUp, ShieldCheck, Trash2, Upload, XCircle } from "lucide-react";
import { useRef, useState, type DragEvent } from "react";
import { ApiError, api } from "../api/client";
import { Alert, Badge, Button, Card, DataTable, PageHeader, Select, Spinner, cx } from "../components/ui";
import { formatBytes, formatDateTime } from "../lib/format";
import { useApi, useDocumentTitle } from "../lib/hooks";

interface Source { name: string; label: string; rows: number; encoding?: string }
interface Job { id: string; filename: string; kind: string; size_bytes: number; sha256: string; sources: Source[]; warnings: string[] }
interface Inspect {
  headers: string[]; row_count: number; sample: (string | null)[][]; inferred: Record<string, { type: string; non_empty: number }>;
  suggested_targets: { table: string; score: number; matched_columns: number; table_columns: number }[];
  suggested_mapping: { mapping: Record<string, string | null>; reasons: Record<string, string> } | null;
  target_schema?: { table: string; primary_key: string; row_count: number; columns: { name: string; type: string; required: boolean; references: [string, string] | null }[] };
}
interface Summary {
  total_rows: number; insert: number; update: number; skipped: number; rejected: number; warnings: string[];
  rejections: { row: number; key: string | null; reasons: string[] }[]; skipped_rows: { row: number; key: string; reason: string }[];
  row_warnings: { row: number; key: string; warnings: string[] }[]; insert_preview: Record<string, unknown>[];
  update_preview: { key: string; changes: Record<string, { from: unknown; to: unknown }> }[];
}

const STEPS = ["Upload", "Map columns", "Preview", "Import"];

function Stepper({ step }: { step: number }) {
  return (
    <ol className="mb-5 flex flex-wrap gap-2" aria-label="Import progress">
      {STEPS.map((s, i) => (
        <li key={s} aria-current={i === step ? "step" : undefined}
          className={cx("flex items-center gap-2 rounded-full border px-3 py-1 text-xs font-medium",
            i < step ? "border-good/30 bg-good/10 text-good" : i === step ? "border-brand bg-brand-soft text-brand-strong" : "border-line text-ink-muted")}>
          <span className="tabular-nums">{i + 1}</span>{s}
        </li>
      ))}
    </ol>
  );
}

export default function AdminUploads() {
  useDocumentTitle("Data imports");
  const jobs = useApi<{ jobs: any[]; targets: { name: string; row_count: number; primary_key: string }[]; limits: { max_upload_mb: number; max_rows: number; accepted: string[] } }>("/api/admin/uploads");
  const [step, setStep] = useState(0);
  const [job, setJob] = useState<Job | null>(null);
  const [source, setSource] = useState("");
  const [info, setInfo] = useState<Inspect | null>(null);
  const [target, setTarget] = useState("");
  const [mapping, setMapping] = useState<Record<string, string | null>>({});
  const [strategy, setStrategy] = useState<"insert_only" | "upsert">("insert_only");
  const [preview, setPreview] = useState<{ summary: Summary; preview_token: string; can_commit: boolean } | null>(null);
  const [result, setResult] = useState<any>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const [drag, setDrag] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  function resetAll() {
    setStep(0); setJob(null); setSource(""); setInfo(null); setTarget(""); setMapping({}); setPreview(null); setResult(null);
    setError(null); setConfirmed(false); setStrategy("insert_only");
    if (fileRef.current) fileRef.current.value = "";
  }

  async function inspect(j: Job, src: string, tgt?: string) {
    setBusy(true); setError(null);
    try {
      const params = new URLSearchParams({ source: src });
      if (tgt) params.set("target", tgt);
      const r = await api.get<Inspect>(`/api/admin/uploads/${j.id}/inspect?${params}`);
      setInfo(r);
      const t = tgt ?? r.suggested_targets[0]?.table ?? "";
      setTarget(t);
      setMapping(r.suggested_mapping?.mapping ?? {});
      setPreview(null);
      setStep(1);
    } catch (e) { setError(e instanceof ApiError ? e.message : "Inspection failed."); }
    finally { setBusy(false); }
  }

  async function uploadFile(file: File) {
    resetAll();
    const limit = jobs.data?.limits.max_upload_mb ?? 20;
    if (file.size > limit * 1024 * 1024) return setError(`The file exceeds the ${limit} MB limit.`);
    const fd = new FormData();
    fd.append("file", file);
    setBusy(true);
    try {
      const j = await api.upload<Job>("/api/admin/uploads", fd);
      setJob(j);
      jobs.reload();
      if (j.sources.length === 1) { setSource(j.sources[0].name); await inspect(j, j.sources[0].name); }
      else setStep(0);
    } catch (e) { setError(e instanceof ApiError ? e.message : "Upload failed."); }
    finally { setBusy(false); }
  }

  async function runPreview() {
    if (!job) return;
    setBusy(true); setError(null); setConfirmed(false);
    try {
      const r = await api.post(`/api/admin/uploads/${job.id}/preview`, { source, target_table: target, mapping, strategy });
      setPreview(r);
      setStep(2);
      jobs.reload();
    } catch (e) { setError(e instanceof ApiError ? e.message : "Validation failed."); }
    finally { setBusy(false); }
  }

  async function commit() {
    if (!job || !preview) return;
    setBusy(true); setError(null);
    try {
      const r = await api.post(`/api/admin/uploads/${job.id}/commit`, { preview_token: preview.preview_token, confirm: true });
      setResult(r.result);
      setStep(3);
      jobs.reload();
    } catch (e) { setError(e instanceof ApiError ? e.message : "Import failed."); }
    finally { setBusy(false); }
  }

  async function cancel() {
    if (job) await api.del(`/api/admin/uploads/${job.id}`).catch(() => undefined);
    resetAll();
    jobs.reload();
  }

  const onDrop = (e: DragEvent) => { e.preventDefault(); setDrag(false); const f = e.dataTransfer.files[0]; if (f) uploadFile(f); };
  const s = preview?.summary;
  return (
    <>
      <PageHeader icon={Upload} title="Data imports"
        description="Validate, map and preview CSV, Excel or SQLite data before importing it into the working copy of the hospital database. The original supplied database is never modified." />
      <Stepper step={step} />
      {error && <Alert tone="bad" className="mb-4">{error}</Alert>}

      {step === 0 && (
        <Card title="1. Choose a file">
          <div onDragOver={(e) => { e.preventDefault(); setDrag(true); }} onDragLeave={() => setDrag(false)} onDrop={onDrop}
            className={cx("flex flex-col items-center justify-center gap-3 rounded-xl border-2 border-dashed px-6 py-10 text-center transition-colors",
              drag ? "border-brand bg-brand-soft/40" : "border-line")}>
            <FileUp className="h-8 w-8 text-brand" aria-hidden />
            <p className="font-medium text-ink">Drag a file here, or</p>
            <label className="cursor-pointer">
              <span className="inline-flex items-center gap-2 rounded-lg bg-brand px-3.5 py-2 text-sm font-medium text-brand-ink hover:bg-brand-strong focus-within:ring-2 focus-within:ring-brand">
                Browse files
                <input ref={fileRef} type="file" className="sr-only" accept=".csv,.xlsx,.sqlite,.sqlite3,.db"
                  onChange={(e) => { const f = e.target.files?.[0]; if (f) uploadFile(f); }} />
              </span>
            </label>
            {busy && <Spinner label="Uploading and checking file…" />}
            {jobs.data && (
              <ul className="text-xs text-ink-muted">
                {jobs.data.limits.accepted.map((a) => <li key={a}>{a}</li>)}
                <li>Up to {jobs.data.limits.max_upload_mb} MB and {jobs.data.limits.max_rows.toLocaleString()} rows per import.</li>
              </ul>
            )}
          </div>
          {job && job.sources.length > 1 && (
            <div className="mt-4 flex flex-wrap items-end gap-3">
              <Select label={job.kind === "xlsx" ? "Worksheet" : "Table in uploaded database"} value={source} onChange={(e) => setSource(e.target.value)} className="w-72">
                <option value="">Choose…</option>
                {job.sources.map((x) => <option key={x.name} value={x.name}>{x.label} ({x.rows.toLocaleString()} rows)</option>)}
              </Select>
              <Button disabled={!source} loading={busy} onClick={() => inspect(job, source)}>Inspect</Button>
            </div>
          )}
        </Card>
      )}

      {job && step >= 1 && (
        <Card className="mb-4" title={<span className="flex items-center gap-2"><FileUp className="h-4 w-4" />{job.filename}</span>}
          subtitle={`${job.kind.toUpperCase()} · ${formatBytes(job.size_bytes)} · SHA-256 ${job.sha256.slice(0, 16)}… · source “${source}”`}
          actions={step < 3 && <Button variant="ghost" size="sm" icon={Trash2} onClick={cancel}>Cancel upload</Button>}>
          {job.warnings.map((w) => <Alert key={w} tone="warn" className="mb-2">{w}</Alert>)}
          {info && <p className="text-sm text-ink-soft">{info.row_count.toLocaleString()} data rows · {info.headers.length} columns detected{job.sources[0]?.encoding && ` · encoding ${job.sources[0].encoding}`}</p>}
        </Card>
      )}

      {step === 1 && info && job && (
        <div className="space-y-4">
          <Card title="Source preview" subtitle="First 10 rows exactly as read from the file (no conversion yet).">
            <DataTable columns={info.headers} rows={info.sample} maxHeight="16rem" />
          </Card>
          <Card title="2. Destination and column mapping"
            subtitle="Suggestions use exact or case-insensitive name matches only — review every mapping. Unmapped destination columns are left empty.">
            <div className="mb-4 flex flex-wrap items-end gap-3">
              <Select label="Destination table" value={target} onChange={(e) => inspect(job, source, e.target.value)} className="w-72">
                <option value="">Choose…</option>
                {jobs.data?.targets.map((t) => {
                  const sug = info.suggested_targets.find((x) => x.table === t.name);
                  return <option key={t.name} value={t.name}>{t.name}{sug ? ` — ${sug.matched_columns}/${sug.table_columns} columns match` : ""}</option>;
                })}
              </Select>
              <Select label="When a record already exists" value={strategy} onChange={(e) => setStrategy(e.target.value as any)} className="w-80">
                <option value="insert_only">Insert new records only (skip existing)</option>
                <option value="upsert">Insert new and update existing records</option>
              </Select>
            </div>
            {info.target_schema && (
              <div className="overflow-x-auto rounded-lg border border-line">
                <table className="min-w-full text-sm">
                  <thead><tr>{["Destination column", "Type", "Rules", "Source column", "Why suggested", "Detected source type"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
                  <tbody>
                    {info.target_schema.columns.map((c) => (
                      <tr key={c.name}>
                        <td className="td font-mono text-xs">{c.name}</td>
                        <td className="td text-xs">{c.type}</td>
                        <td className="td text-xs">
                          {c.name === info.target_schema!.primary_key && <Badge tone="brand">primary key</Badge>}{" "}
                          {c.required && c.name !== info.target_schema!.primary_key && <Badge>required</Badge>}{" "}
                          {c.references && <Badge tone="info">→ {c.references[0]}</Badge>}
                        </td>
                        <td className="td">
                          <label className="sr-only" htmlFor={`map-${c.name}`}>Source for {c.name}</label>
                          <select id={`map-${c.name}`} className="input w-48 py-1 text-xs" value={mapping[c.name] ?? ""}
                            onChange={(e) => setMapping({ ...mapping, [c.name]: e.target.value || null })}>
                            <option value="">— not mapped —</option>
                            {info.headers.map((h) => <option key={h} value={h}>{h}</option>)}
                          </select>
                        </td>
                        <td className="td text-xs text-ink-muted">{info.suggested_mapping?.reasons[c.name] ?? ""}</td>
                        <td className="td text-xs text-ink-muted">{mapping[c.name] ? info.inferred[mapping[c.name]!]?.type : ""}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <div className="mt-4 flex gap-2">
              <Button icon={ShieldCheck} loading={busy} disabled={!target} onClick={runPreview}>Validate & preview</Button>
              <span className="self-center text-xs text-ink-muted">Validation does not change the database.</span>
            </div>
          </Card>
        </div>
      )}

      {step === 2 && s && preview && (
        <Card title="3. Review the proposed changes" subtitle="Nothing has been written yet.">
          <div className="mb-4 grid gap-3 sm:grid-cols-5">
            {[["Rows read", s.total_rows, "neutral"], ["To insert", s.insert, "good"], ["To update", s.update, "info"], ["Skipped", s.skipped, "neutral"], ["Rejected", s.rejected, s.rejected ? "bad" : "neutral"]].map(([k, v, t]) => (
              <div key={k as string} className="rounded-lg border border-line p-3">
                <p className="text-xs uppercase tracking-wide text-ink-muted">{k}</p>
                <p className={cx("mt-1 text-xl font-semibold tabular-nums", t === "good" && "text-good", t === "bad" && "text-bad", t === "info" && "text-info")}>{(v as number).toLocaleString()}</p>
              </div>
            ))}
          </div>
          {s.warnings.map((w) => <Alert key={w} tone="warn" className="mb-2">{w}</Alert>)}
          {s.rejections.length > 0 && (
            <details open className="mb-3 rounded-lg border border-bad/30">
              <summary className="cursor-pointer px-3 py-2 text-sm font-medium text-bad">Rejected rows ({s.rejected.toLocaleString()}) — will not be imported</summary>
              <ul className="max-h-60 overflow-y-auto px-3 pb-3 text-xs">
                {s.rejections.map((r) => <li key={`${r.row}-${r.key}`} className="border-t border-line py-1.5"><span className="font-mono">Row {r.row}{r.key ? ` (${r.key})` : ""}</span>: {r.reasons.join("; ")}</li>)}
              </ul>
            </details>
          )}
          {s.skipped_rows.length > 0 && (
            <details className="mb-3 rounded-lg border border-line">
              <summary className="cursor-pointer px-3 py-2 text-sm font-medium text-ink-soft">Skipped rows ({s.skipped.toLocaleString()})</summary>
              <ul className="max-h-60 overflow-y-auto px-3 pb-3 text-xs">
                {s.skipped_rows.map((r) => <li key={`${r.row}-${r.key}`} className="border-t border-line py-1.5"><span className="font-mono">Row {r.row} ({r.key})</span>: {r.reason}</li>)}
              </ul>
            </details>
          )}
          {s.row_warnings.length > 0 && (
            <details className="mb-3 rounded-lg border border-warn/30">
              <summary className="cursor-pointer px-3 py-2 text-sm font-medium text-warn">Rows with warnings ({s.row_warnings.length}) — importable, please review</summary>
              <ul className="max-h-60 overflow-y-auto px-3 pb-3 text-xs">
                {s.row_warnings.map((r) => <li key={r.row} className="border-t border-line py-1.5"><span className="font-mono">Row {r.row} ({r.key})</span>: {r.warnings.join("; ")}</li>)}
              </ul>
            </details>
          )}
          {s.insert_preview.length > 0 && (
            <div className="mb-3">
              <p className="mb-1 text-sm font-medium text-ink">First records to insert</p>
              <DataTable columns={Object.keys(s.insert_preview[0])} rows={s.insert_preview.map((r) => Object.values(r))} maxHeight="14rem" />
            </div>
          )}
          {s.update_preview.length > 0 && (
            <div className="mb-3">
              <p className="mb-1 text-sm font-medium text-ink">First records to update</p>
              <ul className="text-xs">
                {s.update_preview.map((u) => (
                  <li key={u.key} className="border-t border-line py-1.5"><span className="font-mono">{u.key}</span>: {Object.entries(u.changes).map(([c, ch]) => `${c} ${String(ch.from)} → ${String(ch.to)}`).join("; ")}</li>
                ))}
              </ul>
            </div>
          )}
          <div className="mt-4 rounded-lg bg-raised p-3">
            {preview.can_commit ? (
              <>
                <label className="flex items-start gap-2 text-sm text-ink">
                  <input type="checkbox" className="mt-0.5 h-4 w-4 accent-[rgb(var(--brand))]" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
                  <span>
                    I have reviewed this preview. Import {s.insert.toLocaleString()} new and update {s.update.toLocaleString()} existing record(s) into <strong className="font-mono">{target}</strong>.
                    A backup of the working copy is taken first and the import runs in a single transaction.
                  </span>
                </label>
                <div className="mt-3 flex gap-2">
                  <Button icon={CheckCircle2} disabled={!confirmed} loading={busy} onClick={commit}>Confirm import</Button>
                  <Button variant="secondary" onClick={() => setStep(1)}>Back to mapping</Button>
                </div>
              </>
            ) : (
              <div className="flex flex-wrap items-center gap-3">
                <p className="text-sm text-ink-soft">There is nothing to import — every row was skipped or rejected.</p>
                <Button variant="secondary" onClick={() => setStep(1)}>Back to mapping</Button>
              </div>
            )}
          </div>
        </Card>
      )}

      {step === 3 && result && (
        <Card title="4. Import complete">
          <Alert tone="good" title="Committed">
            Inserted {result.inserted.toLocaleString()} and updated {result.updated.toLocaleString()} record(s) in <span className="font-mono">{target}</span>
            ({result.rows_before.toLocaleString()} → {result.rows_after.toLocaleString()} rows). Skipped {result.skipped}, rejected {result.rejected}.
            Backup: <span className="font-mono">{result.backup}</span>.
          </Alert>
          <Button className="mt-4" variant="secondary" onClick={resetAll}>Import another file</Button>
        </Card>
      )}

      <Card className="mt-6" title="Import history">
        {jobs.loading && !jobs.data ? <Spinner /> : (
          <div className="overflow-x-auto rounded-lg border border-line">
            <table className="min-w-full text-sm">
              <thead><tr>{["File", "Target", "Status", "Result", "By", "When"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
              <tbody>
                {jobs.data?.jobs.map((j) => (
                  <tr key={j.id}>
                    <td className="td text-xs">{j.filename}<span className="block text-ink-muted">{j.kind} · {formatBytes(j.size_bytes)}</span></td>
                    <td className="td font-mono text-xs">{j.target_table ?? "—"}</td>
                    <td className="td"><Badge tone={j.status === "committed" ? "good" : j.status === "failed" ? "bad" : "neutral"}>
                      {j.status === "committed" ? <CheckCircle2 className="h-3 w-3" /> : j.status === "failed" ? <XCircle className="h-3 w-3" /> : null}{j.status}</Badge></td>
                    <td className="td whitespace-normal text-xs text-ink-soft">
                      {j.result.inserted !== undefined ? `+${j.result.inserted} inserted, ${j.result.updated} updated` :
                        j.result.total_rows !== undefined ? `${j.result.insert} insertable of ${j.result.total_rows}` : ""}
                      {j.result.error && <span className="block text-bad">{j.result.error}</span>}
                    </td>
                    <td className="td text-xs">{j.user_email}</td>
                    <td className="td text-xs">{formatDateTime(j.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {jobs.data?.jobs.length === 0 && <p className="py-6 text-center text-sm text-ink-muted">No uploads yet.</p>}
          </div>
        )}
      </Card>
    </>
  );
}
