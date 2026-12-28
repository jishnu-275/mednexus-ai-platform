import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppRoutes } from "../App";
import { AuthProvider } from "../auth/AuthContext";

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

function me(role: string, pages: string[], home = "dashboard", caps: string[] = []) {
  return {
    user: { id: 7, email: `${role.toLowerCase()}@x.org`, full_name: `Asha ${role}`, role, role_label: role, is_active: 1,
      must_change_password: 0, created_at: "", last_login_at: null, employee_id: null, department: null, designation: null },
    csrf_token: "c", capabilities: caps, pages, home, data_access: { description: "", deidentified: false, can_export: false },
  };
}
const REF = { departments: [{ id: "DEP001", name: "Emergency" }], categories: [], triage_protocol: { 1: { name: "Resuscitation", colour: "red", target_minutes: 0 } },
  dispositions: [], doctor_doc_types: [], nurse_doc_types: [], nurse_procedures: [], analyst_subroles: {}, roles: [], shifts: [], employment_statuses: [] };

function renderAt(path: string) {
  return render(<MemoryRouter initialEntries={[path]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}><AuthProvider><AppRoutes /></AuthProvider></MemoryRouter>);
}

describe("clinical workflows UI", () => {
  it("sends a patient to the portal instead of the analytics dashboard", async () => {
    handler = (url) => url.endsWith("/api/auth/me") ? { body: me("PATIENT", ["portal.home", "notifications", "settings"], "portal.home", ["portal.view"]) }
      : url.endsWith("/api/portal") ? { status: 409, body: { detail: "Your portal account is not linked to a verified patient record yet." } }
        : { body: {} };
    renderAt("/dashboard");
    expect(await screen.findByText(/not linked to a verified patient record/)).toBeInTheDocument();
  });

  it("asks the shared reception account for the operator's staff ID and PIN before anything else", async () => {
    handler = (url, init) => {
      if (url.endsWith("/api/auth/me")) return { body: me("RECEPTIONIST", ["reception.home", "notifications", "settings"], "reception.home", ["patients.register"]) };
      if (url.endsWith("/api/reception/operator") && (!init || init.method === "GET" || !init.method)) return { body: { operator: null } };
      if (url.endsWith("/api/reception/operator")) return { status: 403, body: { detail: "Incorrect PIN." } };
      return { body: {} };
    };
    renderAt("/reception");
    expect(await screen.findByRole("heading", { name: "Identify yourself" })).toBeInTheDocument();
    expect(screen.queryByText(/Register a new patient/)).not.toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Staff identifier"), "DESK-1");
    await userEvent.type(screen.getByLabelText("PIN"), "000000");
    await userEvent.click(screen.getByRole("button", { name: "Start working" }));
    expect(await screen.findByText("Incorrect PIN.")).toBeInTheDocument();
    const sent = calls.find((c) => c.init?.method === "POST" && c.url.endsWith("/api/reception/operator"));
    expect(JSON.parse(String(sent?.init?.body))).toEqual({ staff_identifier: "DESK-1", pin: "000000" });
  });

  it("offers audited break-glass access to a doctor who is refused a record", async () => {
    handler = (url) => url.endsWith("/api/auth/me") ? { body: me("DOCTOR", ["dashboard", "doctor.home", "clinical.mypatients"], "doctor.home", ["break_glass", "clinical.view"]) }
      : url.includes("/api/patients/MNX-P000001") ? { status: 403, body: { detail: "You do not have access to this part of the patient's record." } }
        : url.endsWith("/api/clinic/reference") ? { body: REF } : { body: {} };
    renderAt("/patient-record?id=MNX-P000001");
    expect(await screen.findByText(/You do not have access/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Request emergency access" })).toBeInTheDocument();
    expect(screen.getByText(/every view is audited/)).toBeInTheDocument();
  });

  it("does not offer break-glass to nurses", async () => {
    handler = (url) => url.endsWith("/api/auth/me") ? { body: me("NURSE", ["dashboard", "nurse.home", "clinical.mypatients"], "nurse.home", ["clinical.view"]) }
      : url.includes("/api/patients/") ? { status: 403, body: { detail: "You do not have access to this part of the patient's record." } } : { body: {} };
    renderAt("/patient-record?id=MNX-P000001");
    expect(await screen.findByText(/You do not have access/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Request emergency access" })).not.toBeInTheDocument();
  });

  it("patients can self-register for the portal without choosing a role", async () => {
    handler = (url) => url.includes("register-patient") ? { status: 201, body: { message: "Registration received. The hospital will verify your identity.", user: { is_active: false } } }
      : { status: 401, body: {} };
    renderAt("/register-patient");
    await userEvent.type(await screen.findByLabelText("First name"), "Meera");
    await userEvent.type(screen.getByLabelText("Last name"), "Iyer");
    await userEvent.type(screen.getByLabelText("Date of birth"), "1980-05-17");
    await userEvent.type(screen.getByLabelText("Email"), "meera@x.org");
    await userEvent.type(screen.getByLabelText("Password"), "Str0ng!Passw0rd");
    await userEvent.type(screen.getByLabelText("Confirm password"), "Str0ng!Passw0rd");
    await userEvent.click(screen.getByRole("button", { name: "Register" }));
    expect(await screen.findByText(/verify your identity/)).toBeInTheDocument();
    const body = JSON.parse(String(calls.find((c) => c.url.includes("register-patient"))?.init?.body));
    expect(body.role).toBeUndefined();
    expect(body.first_name).toBe("Meera");
  });
  const REC = { patient: { patient_id: "PAT00041", full_name: "Ravi Kumar", date_of_birth: "1970-01-01", sex: "Male" },
    categories: ["demographics", "allergies", "history", "labs", "medications", "orders", "radiology", "vitals", "notes", "emergency"],
    access_basis: "assigned", can_document: true, care_team: [], doc_types: [], grants: [], orders: [], allergies: [] };
  const AI = { generation_id: "g1", patient_id: "PAT00041", generated_at: "2026-12-28T10:00:00+05:30", model: "qwen2.5:3b",
    ai_status: "ok", ai_message: null, observations_used: true, categories_used: ["allergies", "labs"], elapsed_ms: 4200, dropped: [],
    summary: { patient: { age: 56, sex: "Male" }, documented: [{ label: "Allergies", items: ["Penicillin — rash (Severe, Active)"] }], interpretation: ["Possible anaemia worth review."] },
    safety_alerts: [{ level: "critical", kind: "allergy", title: "Allergy: Penicillin", detail: "rash; severity Severe", source: "Allergy record" }],
    next_steps: [{ id: "step-1", step: "Repeat examination", rationale: "New symptoms", uncertainty: "No recent vitals" }],
    investigations: [{ id: "inv-1", name: "12-lead ECG", category: "ecg", reason: "Chest tightness", supporting_findings: [], limitations: null, already_performed: null },
      { id: "inv-2", name: "CBC", category: "blood", reason: "Anaemia", supporting_findings: [], limitations: null,
        already_performed: { name: "Complete blood count", at: "2026-12-10", days_ago: 18, result: null, flag: "Low" } }],
    referrals: [{ id: "ref-1", department_id: "DEP001", department: "Emergency", specialization: "Emergency physician", reason: "Chest pain",
      supporting_information: [], same_department: false, available_doctors: [{ id: 9, full_name: "Dr Rao", specialization: "EM", has_hours: true }] }],
    information_gaps: ["Duration of symptoms"], concerns: ["Possible cardiac cause"] };
  const doctorHandler: Handler = (url) => url.endsWith("/api/auth/me") ? { body: me("DOCTOR", ["dashboard", "doctor.home", "clinical.mypatients"], "doctor.home", ["clinical.view", "orders.create"]) }
    : url.endsWith("/ai-assist") ? { body: AI } : url.endsWith("/ai-assist/actions") ? { body: { recorded: true } }
      : url.endsWith("/api/patients/PAT00041") ? { body: REC } : url.endsWith("/api/clinic/reference") ? { body: REF }
        : url.includes("/api/directory/doctors") ? { body: { doctors: [{ id: 9, full_name: "Dr Rao", specialization: "EM" }] } } : { body: {} };

  it("shows AI Clinical Assistance with record facts, rule-based alerts and labelled AI suggestions", async () => {
    handler = doctorHandler;
    renderAt("/patient-record?id=PAT00041");
    await userEvent.click(await screen.findByRole("tab", { name: "AI Clinical Assistance" }));
    expect(screen.getAllByText(/for professional review only and do not replace clinical judgment/).length).toBeGreaterThan(0);
    await userEvent.click(screen.getByRole("button", { name: "Add Clinical Observations" }));
    await userEvent.type(screen.getByLabelText(/Additional clinical observations/), "Chest tightness");
    await userEvent.click(screen.getByRole("button", { name: "Generate AI Suggestions" }));
    expect(await screen.findByText("Allergy: Penicillin")).toBeInTheDocument();
    const sent = calls.find((c) => c.url.endsWith("/ai-assist"));
    expect(JSON.parse(String(sent?.init?.body))).toEqual({ observations: "Chest tightness" });
    for (const t of ["Patient Clinical Summary", "Suggested Next Clinical Steps", "Recommended Investigations and Tests", "Department and Specialist Recommendations", "Clinical Safety Alerts"])
      expect(screen.getByText(t)).toBeInTheDocument();
    expect(screen.getByText("Penicillin — rash (Severe, Active)")).toBeInTheDocument();
    expect(screen.getByText(/possible duplicate/)).toBeInTheDocument();
    expect(screen.getByText(/Dr Rao/)).toBeInTheDocument();
    expect(screen.queryByText(/confidence/i)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Regenerate Suggestions" })).toBeInTheDocument();
    await userEvent.click(screen.getAllByRole("button", { name: "Dismiss" })[0]);
    expect(screen.getByText("Dismissed")).toBeInTheDocument();
    const act = calls.find((c) => c.url.endsWith("/ai-assist/actions"));
    expect(JSON.parse(String(act?.init?.body))).toMatchObject({ action: "dismissed", section: "next_steps", generation_id: "g1" });
  });

  it("accepting an AI investigation opens the order form for review without placing an order", async () => {
    handler = doctorHandler;
    renderAt("/patient-record?id=PAT00041");
    await userEvent.click(await screen.findByRole("tab", { name: "AI Clinical Assistance" }));
    await userEvent.click(screen.getByRole("button", { name: "Generate AI Suggestions" }));
    await userEvent.click((await screen.findAllByRole("button", { name: "Accept & review order" }))[0]);
    expect(await screen.findByText(/Pre-filled from an AI suggestion/)).toBeInTheDocument();
    expect(screen.getByLabelText("Description")).toHaveValue("12-lead ECG");
    expect(screen.getByLabelText("Type")).toHaveValue("investigation");
    expect(calls.some((c) => c.url.endsWith("/orders") && c.init?.method === "POST")).toBe(false);
    // back on the AI tab the suggestions are still there
    await userEvent.click(screen.getByRole("tab", { name: "AI Clinical Assistance" }));
    await userEvent.click(screen.getByRole("button", { name: "Create Referral" }));
    expect(await screen.findByText(/nothing is sent until you select Send referral/)).toBeInTheDocument();
    expect(screen.getByLabelText("Receiving department")).toHaveValue("DEP001");
    expect(calls.some((c) => c.url.endsWith("/api/referrals") && c.init?.method === "POST")).toBe(false);
  });

  it("does not offer AI Clinical Assistance to nurses", async () => {
    handler = (url) => url.endsWith("/api/auth/me") ? { body: me("NURSE", ["dashboard", "nurse.home", "clinical.mypatients"], "nurse.home", ["clinical.view"]) }
      : url.endsWith("/api/patients/PAT00041") ? { body: REC } : url.endsWith("/api/clinic/reference") ? { body: REF } : { body: {} };
    renderAt("/patient-record?id=PAT00041");
    expect(await screen.findByRole("tab", { name: "Overview" })).toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: "AI Clinical Assistance" })).not.toBeInTheDocument();
  });
});
