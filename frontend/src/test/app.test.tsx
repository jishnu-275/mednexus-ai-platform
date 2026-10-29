import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppRoutes } from "../App";
import { AuthProvider } from "../auth/AuthContext";
import { Chart } from "../components/charts";
import { ResultView, type QueryResult } from "../pages/QueryStudio";

type Handler = (url: string, init?: RequestInit) => { status?: number; body: unknown };
let handler: Handler;
const calls: { url: string; init?: RequestInit }[] = [];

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

const ME = {
  user: { id: 1, email: "nurse@x.org", full_name: "Asha Nurse", role: "NURSE", is_active: 1, must_change_password: 0, created_at: "", last_login_at: null },
  csrf_token: "csrf-123", capabilities: ["dashboard.view", "query.run", "explorer.view", "analytics.view", "history.view_own", "audit.view_own"],
  data_access: { description: "", deidentified: false },
};

function renderAt(path: string) {
  return render(<MemoryRouter initialEntries={[path]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}><AuthProvider><AppRoutes /></AuthProvider></MemoryRouter>);
}

describe("authentication flows", () => {
  it("redirects unauthenticated users from protected pages to the login page", async () => {
    handler = () => ({ status: 401, body: { detail: "Not signed in" } });
    renderAt("/dashboard");
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Create an account" })).toHaveAttribute("href", "/register");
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

  it("hides admin navigation and blocks admin pages for non-admin roles", async () => {
    handler = (url) => (url.endsWith("/api/auth/me") ? { body: ME } : url.includes("/api/settings") ? { body: { settings: { theme: "system" } } } : { body: {} });
    renderAt("/admin/users");
    expect(await screen.findByText("You don't have access to this page")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Users & Roles/ })).not.toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: /Query Studio/ }).length).toBeGreaterThan(0);
    expect(screen.getByText("Asha Nurse")).toBeInTheDocument();
  });
});

const BASE: QueryResult = {
  status: "success", question: "beds by status", interpretation: "Computes COUNT from beds grouped by status.",
  interpretation_steps: ["Main table: beds"], sql: 'SELECT "status", COUNT(*) FROM "beds" GROUP BY 1', engine: "rule-based-fallback",
  engine_detail: "Rule-based pattern matcher (not an AI model)", columns: ["status", "count"],
  rows: [["Cleaning", 64], ["Occupied", 62]], row_count: 2, truncated: false, duration_ms: 12, execution_ms: 1,
  summary: "Returned 2 rows.", chart: null, error: null, error_code: null, clarification: null, warnings: [], history_id: 5, can_export: false,
};

describe("query results", () => {
  it("shows engine, summary, a SQL toggle and the result table", async () => {
    render(<ResultView result={BASE} showSqlDefault={false} canEditSql={false} onRunSql={() => {}} onClarify={() => {}} />);
    expect(screen.getByText("Rule engine")).toBeInTheDocument();
    expect(screen.getByText("Returned 2 rows.")).toBeInTheDocument();
    expect(screen.queryByText(/SELECT/)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show SQL" }));
    expect(screen.getByText(/SELECT "status"/)).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "Occupied" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Export CSV" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
  });

  it("offers explicit alternatives for ambiguous questions", async () => {
    const onClarify = vi.fn();
    render(<ResultView onClarify={onClarify} showSqlDefault={false} canEditSql={false} onRunSql={() => {}} result={{
      ...BASE, status: "needs_clarification", sql: null, rows: [], clarification: { term: "visits", message: "Which do you mean?",
        options: [{ label: "All clinical encounters", description: "", question: "how many encounters last month" },
          { label: "Scheduled appointments", description: "", question: "how many appointments last month" }] } }} />);
    await userEvent.click(screen.getByRole("button", { name: /Scheduled appointments/ }));
    expect(onClarify).toHaveBeenCalledWith("how many appointments last month");
  });

  it("reports restricted and failed queries without showing rows", () => {
    render(<ResultView showSqlDefault={false} canEditSql={false} onRunSql={() => {}} onClarify={() => {}} result={{
      ...BASE, status: "cannot_answer", error_code: "restricted", error: "This question needs data from diagnoses.", rows: [], sql: null, engine: null }} />);
    expect(screen.getByText("Restricted data")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("labels model-generated SQL with a verification notice", () => {
    render(<ResultView showSqlDefault={false} canEditSql onRunSql={() => {}} onClarify={() => {}}
      result={{ ...BASE, engine: "local-model", engine_detail: "ollama (local): qwen2.5:3b" }} />);
    expect(screen.getByText("Local AI model")).toBeInTheDocument();
    expect(screen.getByText(/check the SQL matches your intent/)).toBeInTheDocument();
  });
});

describe("charts", () => {
  it("falls back to a table view and handles empty data", () => {
    const { rerender } = render(<Chart kind="table" columns={["a", "b"]} rows={[["x", 1]]} x="a" y={["b"]} />);
    expect(screen.getByRole("table")).toBeInTheDocument();
    rerender(<Chart kind="bar" columns={["a", "b"]} rows={[]} x="a" y={["b"]} />);
    expect(screen.getByText("No data")).toBeInTheDocument();
  });
});
