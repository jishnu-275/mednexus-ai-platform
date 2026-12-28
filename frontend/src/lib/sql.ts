// Display helpers for the SQL panel. Display only: the SQL that runs is always the server-validated text.

export type SqlTokenKind = "keyword" | "function" | "string" | "number" | "identifier" | "operator" | "comment" | "plain";
export interface SqlToken { kind: SqlTokenKind; text: string }

const KEYWORDS = new Set(`select distinct from where and or not in is null like escape between as on join left right inner
outer cross group by order having limit offset asc desc case when then else end with union all intersect except exists
over partition cast collate glob`.split(/\s+/));
const FUNCTIONS = new Set(`count sum avg min max round substr substring date datetime julianday strftime coalesce ifnull
nullif lower upper length replace trim abs rank dense_rank row_number lag lead total iif instr printf`.split(/\s+/));

const TOKEN = /(--[^\n]*)|('(?:[^']|'')*')|("(?:[^"]|"")*")|(\b\d+(?:\.\d+)?\b)|([A-Za-z_][A-Za-z0-9_]*)|(<=|>=|<>|!=|\|\||[=<>*+\-/%(),.;])|(\s+)|(.)/g;

export function tokenizeSql(sql: string): SqlToken[] {
  const out: SqlToken[] = [];
  for (const m of sql.matchAll(TOKEN)) {
    const [text, comment, str, ident, num, word, op] = m;
    if (comment) out.push({ kind: "comment", text });
    else if (str) out.push({ kind: "string", text });
    else if (ident) out.push({ kind: "identifier", text });
    else if (num) out.push({ kind: "number", text });
    else if (word) {
      const w = word.toLowerCase();
      out.push({ kind: KEYWORDS.has(w) ? "keyword" : FUNCTIONS.has(w) ? "function" : "plain", text });
    } else if (op) out.push({ kind: "operator", text });
    else out.push({ kind: "plain", text });
  }
  return out;
}

/** Split tokens into display lines (for line numbers). */
export function sqlLines(sql: string): SqlToken[][] {
  const lines: SqlToken[][] = [[]];
  for (const t of tokenizeSql(sql)) {
    const parts = t.text.split("\n");
    parts.forEach((p, i) => {
      if (i > 0) lines.push([]);
      if (p) lines[lines.length - 1].push({ kind: t.kind, text: p });
    });
  }
  return lines;
}
