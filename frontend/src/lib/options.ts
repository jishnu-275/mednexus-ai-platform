// Display ordering for dropdown options (mirrors backend app/lib/ordering.py).
// Text: A→Z, case-insensitive, trimmed, de-duplicated; underlying values untouched.
// Ordinal sets (severity, triage, priority, workflow states), numbers and dates keep their
// natural order. Lists with intentional order (metrics, page sizes) are simply not passed here.

const ORDINAL: string[][] = [
  ["Mild", "Moderate", "Severe"],
  ["Low", "Moderate", "High"],
  ["Low", "Medium", "High", "Critical"],
  ["Not applicable", "Low", "Moderate", "High", "Critical"],
  ["Red", "Orange", "Yellow", "Green", "Blue"],
  ["Routine", "Urgent", "STAT"],
  ["Elective", "Urgent", "Emergency"],
  ["I", "II", "III", "IV", "V"],
  ["pending", "accepted", "expired", "revoked"],
  ["Raised", "Approved", "Partially received", "Received", "Cancelled"],
  ["Pending", "In progress", "Completed", "Cancelled"],
];

const key = (v: unknown) => String(v ?? "").trim().toLocaleLowerCase();
const NUM = /^-?\d+(\.\d+)?$/;
const DATE = /^\d{4}-\d{2}(-\d{2})?/;

export function sortValues<T>(values: T[]): T[] {
  const seen = new Set<string>();
  const unique = values.filter((v) => {
    const k = key(v);
    if (seen.has(k)) return false;
    seen.add(k);
    return true;
  });
  const keys = new Set(unique.map(key));
  for (const seq of ORDINAL) {
    const order = seq.map((s) => s.toLocaleLowerCase());
    if (keys.size >= 2 && [...keys].every((k) => order.includes(k))) {
      return [...unique].sort((a, b) => order.indexOf(key(a)) - order.indexOf(key(b)));
    }
  }
  if (unique.every((v) => typeof v === "number" || NUM.test(String(v).trim()))) {
    return [...unique].sort((a, b) => Number(a) - Number(b));
  }
  if (unique.every((v) => DATE.test(String(v).trim()))) return [...unique].sort((a, b) => key(a).localeCompare(key(b)));
  return [...unique].sort((a, b) => key(a).localeCompare(key(b), undefined, { sensitivity: "base" }));
}

/** Sort {value,label} options by label with the same rules. */
export function sortOptions<T extends { label: string }>(opts: T[]): T[] {
  const order = sortValues(opts.map((o) => o.label));
  return [...opts].sort((a, b) => order.indexOf(a.label) - order.indexOf(b.label));
}
