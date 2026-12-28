// Page id (decided by the server per role) -> route, icon and navigation section.
// The frontend never decides which pages a role has: it renders what /api/auth/me returns.
import {
  Activity, BarChart3, BedDouble, Briefcase, ClipboardList, Cog, Database, FileClock, FlaskConical, HeartPulse,
  Hammer, LayoutDashboard, MailPlus, MessageSquareText, NotebookPen, Package, Pill, Receipt, ScanLine,
  Settings, ShieldCheck, ShieldAlert, Stethoscope, Truck, Upload, Users, Wrench, CalendarClock, LineChart,
  Bell, Siren, Share2, UserRound, UserCog, ConciergeBell, BookUser, CalendarDays, HeartHandshake,
  type LucideIcon,
} from "lucide-react";
import type { Role } from "../auth/AuthContext";

export interface PageDef { path: string; icon: LucideIcon; label: string; section: "workspace" | "analytics" | "admin" | "account" }

export const PAGE_DEFS: Record<string, PageDef> = {
  dashboard: { path: "/dashboard", icon: LayoutDashboard, label: "Dashboard", section: "workspace" },
  query: { path: "/query-studio", icon: MessageSquareText, label: "Query Studio", section: "workspace" },
  history: { path: "/history", icon: FileClock, label: "Query History", section: "account" },
  settings: { path: "/settings", icon: Settings, label: "Profile & Settings", section: "account" },
  explorer: { path: "/data-explorer", icon: Database, label: "Data Explorer", section: "workspace" },
  audit: { path: "/audit", icon: ShieldCheck, label: "Audit Trail", section: "admin" },
  "admin.users": { path: "/admin/users", icon: Users, label: "Users & Roles", section: "admin" },
  "admin.invitations": { path: "/admin/invitations", icon: MailPlus, label: "Employee Invitations", section: "admin" },
  "admin.imports": { path: "/admin/uploads", icon: Upload, label: "Data Import Management", section: "admin" },
  "admin.system": { path: "/admin/system", icon: Cog, label: "System Settings", section: "admin" },
  "analytics.all": { path: "/analytics", icon: BarChart3, label: "Complete Analytics", section: "analytics" },
  "analytics.clinical": { path: "/analytics/clinical", icon: HeartPulse, label: "Clinical Analytics", section: "analytics" },
  "analytics.care": { path: "/analytics/patient-care", icon: Activity, label: "Patient-care Analytics", section: "analytics" },
  "analytics.operations": { path: "/analytics/operations", icon: BarChart3, label: "Operations Analytics", section: "analytics" },
  "analytics.financial": { path: "/analytics/financial", icon: LineChart, label: "Financial Analytics", section: "analytics" },
  "analytics.builder": { path: "/analytics/builder", icon: Hammer, label: "Custom Chart Builder", section: "analytics" },
  "clinical.patients": { path: "/patients", icon: Stethoscope, label: "Patient Records", section: "workspace" },
  "clinical.encounters": { path: "/encounters", icon: ClipboardList, label: "Patient Encounters", section: "workspace" },
  "clinical.diagnoses": { path: "/diagnoses", icon: NotebookPen, label: "Diagnoses & Medical History", section: "workspace" },
  "clinical.labs": { path: "/labs", icon: FlaskConical, label: "Laboratory Results", section: "workspace" },
  "clinical.imaging_rx": { path: "/imaging-prescriptions", icon: ScanLine, label: "Imaging & Prescriptions", section: "workspace" },
  "care.inpatients": { path: "/inpatients", icon: BedDouble, label: "Current Inpatients", section: "workspace" },
  "care.vitals": { path: "/vitals", icon: HeartPulse, label: "Patient Vitals", section: "workspace" },
  "care.medications": { path: "/medications", icon: Pill, label: "Medication Records", section: "workspace" },
  "care.allergies": { path: "/allergies", icon: ShieldAlert, label: "Allergies", section: "workspace" },
  "care.labs": { path: "/care-labs", icon: FlaskConical, label: "Laboratory Results", section: "workspace" },
  "care.notes": { path: "/nursing-notes", icon: NotebookPen, label: "Nursing Notes", section: "workspace" },
  "ops.appointments": { path: "/appointments", icon: CalendarClock, label: "Appointments", section: "workspace" },
  "ops.beds": { path: "/beds", icon: BedDouble, label: "Bed Management", section: "workspace" },
  "ops.equipment": { path: "/equipment", icon: Wrench, label: "Equipment Management", section: "workspace" },
  "ops.pharmacy": { path: "/pharmacy", icon: Package, label: "Pharmacy Inventory", section: "workspace" },
  "ops.procurement": { path: "/procurement", icon: Truck, label: "Procurement", section: "workspace" },
  "ops.billing": { path: "/billing", icon: Receipt, label: "Billing & Insurance", section: "workspace" },
  "ops.workforce": { path: "/workforce", icon: Briefcase, label: "Workforce Overview", section: "workspace" },
  // Clinical workflows
  "admin.accounts": { path: "/admin/accounts", icon: UserCog, label: "Account Management", section: "admin" },
  notifications: { path: "/notifications", icon: Bell, label: "Notifications", section: "account" },
  "doctor.home": { path: "/doctor", icon: Stethoscope, label: "Clinical Dashboard", section: "workspace" },
  "nurse.home": { path: "/nurse", icon: HeartHandshake, label: "Nursing Station", section: "workspace" },
  "clinical.mypatients": { path: "/my-patients", icon: UserRound, label: "My Patients", section: "workspace" },
  "clinical.emergency": { path: "/emergency", icon: Siren, label: "Emergency", section: "workspace" },
  "clinical.referrals": { path: "/referrals", icon: Share2, label: "Referrals", section: "workspace" },
  "doctor.schedule": { path: "/schedule", icon: CalendarDays, label: "My Schedule", section: "workspace" },
  "reception.home": { path: "/reception", icon: ConciergeBell, label: "Reception Desk", section: "workspace" },
  "reception.appointments": { path: "/reception/appointments", icon: CalendarClock, label: "Appointments", section: "workspace" },
  "reception.directory": { path: "/directory", icon: BookUser, label: "Doctor Directory", section: "workspace" },
  "portal.home": { path: "/my-health", icon: HeartPulse, label: "My Health Record", section: "workspace" },
};

// Role-specific names for shared pages (same component, different framing).
const ROLE_LABELS: Partial<Record<Role, Record<string, string>>> = {
  ADMIN: { dashboard: "Administration Dashboard", explorer: "Hospital Data Explorer" },
  DOCTOR: { dashboard: "Doctor Dashboard", history: "My Query History", query: "Clinical Query Studio" },
  NURSE: { dashboard: "Nursing Dashboard", history: "My Query History" },
  STAFF: { dashboard: "Operations Dashboard", history: "My Query History" },
  ANALYST: { dashboard: "Analyst Dashboard", explorer: "De-identified Data Explorer" },
};

export function pageLabel(role: Role, page: string) {
  return ROLE_LABELS[role]?.[page] ?? PAGE_DEFS[page]?.label ?? page;
}

export function pageForPath(pathname: string): string | undefined {
  return Object.entries(PAGE_DEFS).find(([, d]) => d.path === pathname)?.[0];
}

export const PAGE_ICONS: Record<string, LucideIcon> = Object.fromEntries(
  Object.entries(PAGE_DEFS).map(([k, v]) => [k, v.icon])) as Record<string, LucideIcon>;
