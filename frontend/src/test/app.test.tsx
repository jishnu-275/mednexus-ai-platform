import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppRoutes } from "../App";
import { AuthProvider } from "../auth/AuthContext";
import { ResultViz } from "../components/charts";
import { LabResultsPanel } from "../components/LabResults";
import { PasswordField } from "../components/ui";
import { ResultView, TryAsking, type QueryResult } from "../pages/QueryStudio";

type Handler = (url: string, init?: RequestInit) => { status?: number; body: unknown };
let handler: Handler;
const calls: { url: string; init?: RequestInit }[] = [];
const FUTURE = { v7_startTransition: true, v7_relativeSplatPath: true };

beforeEach(() => {
  calls.length = 0;
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, init });
    const { status = 200, body } = handler(url, init);
    return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  }));
  (globalThis as any).ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
});
afterEach(() => vi.unstubAllGlobals());

function me(role: string, pages: string[], extra: Record<string, unknown> = {}) {
  return {
    user: { id: 1, email: `${role.toLowerCase()}@x.org`, full_name: `Asha ${role}`, role, role_label: role === "STAFF" ? "Operations Staff" : role[0] + role.slice(1).toLowerCase(),
      is_active: 1, must_change_password: 0, created_at: "", last_login_at: null, employee_id: null, department: null, designation: null, ...extra },
    csrf_token: "csrf-123", capabilities: ["dashboard.view", "query.run"], pages,
    data_access: { description: "", deidentified: false, can_export: false },
  };
}
const NURSE_PAGES = ["dashboard", "care.inpatients", "care.vitals", "care.medications", "care.allergies", "care.labs", "care.notes",
  "analytics.care", "query", "history", "settings"];

function renderAt(path: string) {
  return render(<MemoryRouter initialEntries={[path]} future={FUTURE}><AuthProvider><AppRoutes /></AuthProvider></MemoryRouter>);
}

describe("authentication", () => {
  it("redirects unauthenticated users to sign in", async () => {
    handler = (url) => (url.includes("registration-info") ? { body: { mode: "open", default_role: "ANALYST", password_rules: [] } }
      : { status: 401, body: { detail: "Not signed in" } });
    renderAt("/dashboard");
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "Create an account" })).toHaveAttribute("href", "/register");
  });

  it("hides public sign-up when the Super Admin creates all accounts", async () => {
    handler = (url) => (url.includes("registration-info") ? { body: { mode: "disabled", default_role: "ANALYST", password_rules: [] } }
      : { status: 401, body: { detail: "Not signed in" } });
    renderAt("/login");
    expect(await screen.findByText(/created by the hospital's Super Admin/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Create an account" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Register for the patient portal" })).toHaveAttribute("href", "/register-patient");
  });

  it("shows the server's error for invalid credentials", async () => {
    handler = (url) => (url.includes("/login") ? { status: 401, body: { detail: "Invalid email or password." } } : { status: 401, body: {} });
    renderAt("/login");
    await userEvent.type(await screen.findByLabelText("Email address"), "a@b.org");
    await userEvent.type(screen.getByLabelText("Password"), "Wrong!Pass1");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid email or password.");
  });

  it("validates registration on the client and never sends a role", async () => {
    handler = (url) => (url.includes("registration-info") ? { body: { mode: "open", default_role: "ANALYST", password_rules: [] } }
      : url.includes("/register") ? { status: 201, body: { user: { email: "n@x.org", is_active: true }, message: "ok" } } : { status: 401, body: {} });
    renderAt("/register");
    const submit = await screen.findByRole("button", { name: "Create Account" });
    expect(screen.queryByLabelText(/role/i)).not.toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Full name"), "New Person");
    await userEvent.type(screen.getByLabelText("Email address"), "n@x.org");
    await userEvent.type(screen.getByLabelText("Password"), "weak");
    await userEvent.type(screen.getByLabelText("Confirm password"), "other");
    await userEvent.click(submit);
    expect(screen.getByText(/Use 10\+ characters/)).toBeInTheDocument();
    expect(screen.getByText("Passwords do not match.")).toBeInTheDocument();
    expect(calls.some((c) => c.url.endsWith("/api/auth/register"))).toBe(false);
    await userEvent.clear(screen.getByLabelText("Password"));
    await userEvent.type(screen.getByLabelText("Password"), "Str0ng!Passw0rd");
    await userEvent.clear(screen.getByLabelText("Confirm password"));
    await userEvent.type(screen.getByLabelText("Confirm password"), "Str0ng!Passw0rd");
    await userEvent.click(submit);
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/api/auth/register"))).toBe(true));
    const body = JSON.parse(String(calls.find((c) => c.url.endsWith("/api/auth/register"))!.init!.body));
    expect(body.role).toBeUndefined();
    expect(await screen.findByText("Account created")).toBeInTheDocument();
  });

  it("forces a temporary-password change before any other page", async () => {
    handler = (url) => (url.endsWith("/api/auth/me") ? { body: me("NURSE", NURSE_PAGES, { must_change_password: 1 }) }
      : url.includes("/api/settings") ? { body: { settings: { theme: "system" }, account: {}, access: { description: "", restricted_columns: {}, pages: [], table_count: 1 }, server: {} } } : { body: {} });
    renderAt("/care-labs");
    expect(await screen.findByText("Password change required")).toBeInTheDocument();
    expect(screen.getByLabelText("Temporary password")).toBeInTheDocument();
  });
});

describe("password visibility", () => {
  it("toggles visibility without clearing the value", async () => {
    render(<PasswordField label="Password" defaultValue="" />);
    const input = screen.getByLabelText("Password") as HTMLInputElement;
    expect(input.type).toBe("password");
    await userEvent.type(input, "S3cret!pass");
    await userEvent.click(screen.getByRole("button", { name: "Show password" }));
    expect(input.type).toBe("text");
    expect(input.value).toBe("S3cret!pass");
    await userEvent.click(screen.getByRole("button", { name: "Hide password" }));
    expect(input.type).toBe("password");
    expect(input.value).toBe("S3cret!pass");
  });
});

describe("role workspaces", () => {
  it("renders only the server-provided navigation for the role", async () => {
    handler = (url) => (url.endsWith("/api/auth/me") ? { body: me("NURSE", NURSE_PAGES) }
      : url.includes("/api/settings") ? { body: { settings: { theme: "system" } } } : { body: {} });
    renderAt("/admin/users");
    expect(await screen.findByRole("heading", { name: "Access denied" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Back to my dashboard/ })).toHaveAttribute("href", "/dashboard");
    const nav = screen.getByRole("navigation", { name: "Main" });
    expect(within(nav).getByRole("link", { name: "Nursing Dashboard" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Patient Vitals" })).toBeInTheDocument();
    expect(within(nav).queryByRole("link", { name: /Users & Roles/ })).not.toBeInTheDocument();
    expect(within(nav).queryByRole("link", { name: /Billing/ })).not.toBeInTheDocument();
    expect(screen.getByText("Nurse workspace")).toBeInTheDocument();
  });
});

const BASE: QueryResult = {
  status: "success", question: "beds by status", interpretation: "Computes COUNT from beds grouped by status.",
  interpretation_steps: ["Main table: beds"], sql: 'SELECT "status", COUNT(*) FROM "beds" GROUP BY 1', columns: ["status", "count"],
  rows: [["Cleaning", 64], ["Occupied", 62], ["Available", 59], ["Maintenance", 55]], row_count: 4, truncated: false, duration_ms: 12, execution_ms: 1,
  summary: "Returned 4 rows.", answer: "Across 4 status groups, Cleaning has the highest number of beds (64).", kpi: null,
  chart: null, error: null, error_code: null, clarification: null, warnings: [], history_id: 5, can_export: false,
};

describe("query results", () => {
  it("shows the answer, a chart with type selection, the table and always-visible SQL", async () => {
    render(<ResultView result={BASE} showSqlDefault={false} canEditSql={false} onRunSql={() => {}} onClarify={() => {}} />);
    expect(screen.getByTestId("answer")).toHaveTextContent("Cleaning has the highest number of beds (64)");
    expect(document.body.textContent).not.toMatch(/ollama|traceback/i);
    // Bug 9: SQL is displayed with every result, without a Show/Hide toggle.
    expect(screen.getByTestId("sql-code")).toHaveTextContent('SELECT "status", COUNT(*) FROM "beds" GROUP BY 1');
    expect(screen.queryByRole("button", { name: "Show SQL" })).not.toBeInTheDocument();
    const picker = screen.getByLabelText("Chart") as HTMLSelectElement;
    const labels = [...picker.options].map((o) => o.textContent);
    expect(labels[0]).toMatch(/^Auto/);
    expect(labels).toEqual(expect.arrayContaining(["Bar", "Horizontal bar", "Pie", "Donut"]));
    expect(labels).not.toContain("Scatter");  // incompatible with one measure
    await userEvent.selectOptions(picker, "donut");
    expect(picker.value).toBe("donut");
    await userEvent.click(screen.getByRole("tab", { name: "Table" }));
    expect(screen.getByRole("cell", { name: "Occupied" })).toBeInTheDocument();
  });

  it("shows interpretation, sort direction, stages and separate execution / verification status", () => {
    render(<ResultView canEditSql={false} onRunSql={() => {}} onClarify={() => {}} result={{
      ...BASE, intent: "sorting", mode: "rules", fallback_used: true, fallback_reason: "the local model is not running",
      execution_status: "executed", validation_status: "passed",
      plan: { tables: ["patients"], order_by: [{ column: "city", direction: "ASC" }, { column: "age", direction: "DESC" }] },
      verification: { status: "verified", checks: [{ name: "sorting", status: "pass", detail: "ok" }] },
      stages: [{ key: "executed", label: "Executed", status: "passed", detail: "" }, { key: "verified", label: "Semantically verified", status: "passed", detail: "" }],
    }} />);
    expect(screen.getByTestId("intent")).toHaveTextContent("sorting");
    const terms = screen.getAllByTestId("sort-term").map((t) => t.textContent);
    expect(terms).toEqual(["cityascending", "agedescending"]);
    const badges = screen.getByTestId("status-badges").textContent;
    expect(badges).toContain("Executed");
    expect(badges).toContain("Verified");
    expect(screen.getByTestId("exec-info")).toHaveTextContent(/Rule engine.*Fallback/);
    expect(document.querySelector('[data-stage="verified"]')).toHaveAttribute("data-status", "passed");
  });

  it("never shows a success state for a query whose result failed verification", () => {
    render(<ResultView canEditSql={false} onRunSql={() => {}} onClarify={() => {}} result={{
      ...BASE, status: "error", rows: [], row_count: 0, answer: null, error_code: "verification_failed",
      error_category: "nlp_interpretation", error: "The query ran, but its result does not match what was asked.",
      hint: "Rephrase the question.", execution_status: "executed",
      verification: { status: "failed", checks: [{ name: "sorting", status: "fail", detail: "asks for ascending but sorts descending" }] },
    }} />);
    expect(screen.getByTestId("status-badges")).toHaveTextContent("Failed");
    expect(screen.queryByTestId("answer")).not.toBeInTheDocument();
    expect(screen.getByText(/asks for ascending but sorts descending/)).toBeInTheDocument();
    expect(screen.getByText(/What you can do/)).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("uses a KPI card for single values", () => {
    render(<ResultView showSqlDefault={false} canEditSql={false} onRunSql={() => {}} onClarify={() => {}}
      result={{ ...BASE, columns: ["count"], rows: [[1200]], row_count: 1, answer: "There are 1,200 patients.",
        kpi: { label: "Number of patients", value: 1200, display: "1,200" } }} />);
    expect(screen.getByRole("group", { name: "Number of patients" })).toHaveTextContent("1,200");
    expect(screen.queryByLabelText("Chart")).not.toBeInTheDocument();
  });

  it("offers explicit alternatives and an explicit 'run anyway' for partial understanding", async () => {
    const onClarify = vi.fn();
    render(<ResultView onClarify={onClarify} showSqlDefault={false} canEditSql={false} onRunSql={() => {}} result={{
      ...BASE, status: "needs_clarification", rows: [], clarification: { kind: "partial", term: null, message: "Not understood: 'zebras'.",
        options: [{ label: "Run this interpretation anyway", description: "Computes COUNT", question: "lab orders for zebras", accept: true }] } }} />);
    expect(screen.getByText("I only partly understood this question")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Run this interpretation anyway/ }));
    expect(onClarify).toHaveBeenCalledWith("lab orders for zebras", true);
  });

  it("reports restricted queries without rows", () => {
    render(<ResultView showSqlDefault={false} canEditSql={false} onRunSql={() => {}} onClarify={() => {}} result={{
      ...BASE, status: "cannot_answer", error_code: "restricted", error: "This question needs data from diagnoses.", rows: [], sql: null, answer: null }} />);
    expect(screen.getByText("Restricted data")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.getByTestId("no-sql")).toHaveTextContent("refused");
  });
});

describe("Try asking", () => {
  const SUGGESTIONS = ["How many patients are there?", "Encounters by department", "Monthly encounters", "Top 5 diagnoses",
    "Average length of stay by admission type", "How many critical lab results in 2026", "Average SpO2 by ventilator status",
    "Medication administration by status", "Severe allergies by substance", "Beds by status"];

  it("is collapsed by default and fills the input without executing", async () => {
    const onPick = vi.fn();
    render(<TryAsking examples={SUGGESTIONS} onPick={onPick} />);
    const toggle = screen.getByRole("button", { name: /Try asking/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(toggle).toHaveTextContent("10");
    expect(screen.getByRole("button", { name: "Beds by status", hidden: true })).toHaveAttribute("tabindex", "-1");
    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    for (const s of SUGGESTIONS) expect(screen.getByRole("button", { name: s })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Top 5 diagnoses" }));
    expect(onPick).toHaveBeenCalledWith("Top 5 diagnoses");
    expect(calls.length).toBe(0); // nothing was sent to the server
  });
});

describe("visualisations", () => {
  it("offers line/area for time series and heatmap for matrix data", async () => {
    const { unmount } = render(<ResultViz label="t" columns={["month", "n"]} rows={[["2024-01", 3], ["2024-02", 5], ["2024-03", 4]]} />);
    let opts = [...(screen.getByLabelText("Chart") as HTMLSelectElement).options].map((o) => o.textContent);
    expect(opts[0]).toBe("Auto (Line)");
    expect(opts).toEqual(expect.arrayContaining(["Line", "Area", "Bar"]));
    unmount();
    render(<ResultViz label="m" columns={["ward_type", "status", "count"]} rows={[["ICU", "Occupied", 3], ["ICU", "Available", 2], ["Private", "Occupied", 4]]} />);
    opts = [...(screen.getByLabelText("Chart") as HTMLSelectElement).options].map((o) => o.textContent);
    expect(opts[0]).toBe("Auto (Heatmap)");
    expect(opts).toEqual(expect.arrayContaining(["Grouped bar", "Stacked bar"]));
    expect(screen.getByRole("img", { name: /Heatmap of count by ward_type and status/ })).toBeInTheDocument();
  });

  it("switching chart type keeps the same rows in the table", async () => {
    const rows = [["A", 1], ["B", 2], ["C", 3]];
    render(<ResultViz label="x" columns={["k", "v"]} rows={rows} />);
    await userEvent.selectOptions(screen.getByLabelText("Chart"), "hbar");
    await userEvent.click(screen.getByRole("tab", { name: "Table" }));
    expect(screen.getAllByRole("row")).toHaveLength(4);
    expect(screen.getByRole("cell", { name: "C" })).toBeInTheDocument();
  });
});

const ADMIN_PAGES = ["dashboard", "admin.users", "admin.invitations", "explorer", "analytics.all", "admin.imports", "audit", "query",
  "history", "admin.system", "settings"];

describe("final-review changes", () => {
  it("shows roles as fixed labels — no role picker for anyone", async () => {
    handler = (url) => (url.endsWith("/api/auth/me") ? { body: me("ADMIN", ADMIN_PAGES) }
      : url.endsWith("/api/admin/users") ? { body: { policies: [], users: [
          { id: 1, email: "admin@x.org", full_name: "Asha ADMIN", role: "ADMIN", role_label: "Administrator", is_active: 1, must_change_password: 0,
            registration_source: "cli", created_at: "", last_login_at: null, employee_id: null, department: null, protected: true },
          { id: 2, email: "doc@x.org", full_name: "Test Doctor", role: "DOCTOR", role_label: "Doctor", is_active: 1, must_change_password: 0,
            registration_source: "invitation", created_at: "", last_login_at: null, employee_id: "EMP-1", department: null, protected: false }] } }
      : url.includes("/api/settings") ? { body: { settings: { theme: "system" } } } : { body: {} });
    renderAt("/admin/users");
    expect(await screen.findByText("Test Doctor")).toBeInTheDocument();
    expect(screen.queryAllByRole("combobox")).toHaveLength(0);
    expect(screen.getByTestId("role-2")).toHaveTextContent("Doctor");
    expect(screen.getAllByLabelText("Role cannot be changed")).toHaveLength(2);
    expect(document.body.textContent).not.toMatch(/\bCLI\b|command-line/);
  });

  it("system settings show plain status only", async () => {
    handler = (url) => (url.endsWith("/api/auth/me") ? { body: me("ADMIN", ADMIN_PAGES) }
      : url.endsWith("/api/admin/system") ? { body: { invitation_delivery: "on_screen", status: { records_available: true, integrity_verified: true },
          settings: [{ key: "hospital_name", label: "Hospital name shown in invitations", type: "text", value: "City Hospital", default: "", overridden: false, updated_at: null }] } }
      : url.includes("/api/settings") ? { body: { settings: { theme: "system" } } } : { body: {} });
    renderAt("/admin/system");
    expect(await screen.findByText("Service status")).toBeInTheDocument();
    expect(screen.getByText("Passed")).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/\bmodel\b|SHA-?256|sqlite|SMTP|\.env\b|engine/i);
  });

  it("lab results: the test and flag dropdowns re-query the summary", async () => {
    const summary = (test: string | null, flag: string | null) => ({
      tests: ["Hemoglobin", "Sodium"], flags: ["Normal", "Low", "High", "Critical"], test, flag, total: 30,
      title: test ? `${test} results by flag` : flag ? `${flag} results by test` : "Lab results by test and flag",
      columns: test ? ["flag", "results"] : flag ? ["test", "results"] : ["test", "Normal", "Low", "High", "Critical"],
      rows: test ? [["Normal", 10], ["Low", 5], ["High", 10], ["Critical", 5]] : flag ? [["Sodium", 6], ["Hemoglobin", 4]]
        : [["Hemoglobin", 4, 3, 4, 2], ["Sodium", 6, 3, 6, 2]],
    });
    handler = (url) => {
      const u = new URL(url, "http://x");
      return { body: summary(u.searchParams.get("test"), u.searchParams.get("flag")) };
    };
    render(<LabResultsPanel />);
    expect(await screen.findByTestId("lab-summary")).toHaveTextContent("across 2 tests");
    await userEvent.selectOptions(screen.getByLabelText("Flag"), "High");
    await waitFor(() => expect(screen.getByTestId("lab-summary")).toHaveTextContent("flagged High across 2 tests; Sodium has the most (6)"));
    expect(calls.at(-1)!.url).toContain("flag=High");
    await userEvent.selectOptions(screen.getByLabelText("Flag"), "");
    await userEvent.selectOptions(screen.getByLabelText("Test"), "Hemoglobin");
    await waitFor(() => expect(screen.getByTestId("lab-summary")).toHaveTextContent("Hemoglobin: 30 results"));
    expect(calls.at(-1)!.url).toContain("test=Hemoglobin");
    expect(calls.at(-1)!.url).not.toContain("flag=");
  });
});
