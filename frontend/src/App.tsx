import { lazy, Suspense, type ReactElement } from "react";
import { BrowserRouter, Link, Route, Routes } from "react-router-dom";
import { AuthProvider } from "./auth/AuthContext";
import { AppLayout, Protected } from "./components/Layout";
import { EmptyState, Spinner } from "./components/ui";
import { PAGE_DEFS } from "./lib/pages";
import Landing from "./pages/Landing";
import { Login, Register, RegisterPatient } from "./pages/Auth";

const Dashboard = lazy(() => import("./pages/Dashboard"));
const QueryStudio = lazy(() => import("./pages/QueryStudio"));
const DataExplorer = lazy(() => import("./pages/DataExplorer"));
const AnalyticsPage = lazy(() => import("./pages/Analytics"));
const BuilderPage = lazy(() => import("./pages/Analytics").then((m) => ({ default: m.BuilderPage })));
const History = lazy(() => import("./pages/History"));
const Audit = lazy(() => import("./pages/Audit"));
const Settings = lazy(() => import("./pages/Settings"));
const AdminUsers = lazy(() => import("./pages/AdminUsers"));
const AdminUploads = lazy(() => import("./pages/AdminUploads"));
const AdminSystem = lazy(() => import("./pages/AdminSystem"));
const Invitations = lazy(() => import("./pages/Invitations"));
const AcceptInvite = lazy(() => import("./pages/AcceptInvite"));
const WorkspacePage = lazy(() => import("./pages/Workspace"));
const PatientRecords = lazy(() => import("./pages/Workspace").then((m) => ({ default: m.PatientRecordsPage })));
const Inpatients = lazy(() => import("./pages/Workspace").then((m) => ({ default: m.InpatientsPage })));
const AdminAccounts = lazy(() => import("./pages/clinic/AdminAccounts"));
const Notifications = lazy(() => import("./pages/clinic/Notifications"));
const DoctorHome = lazy(() => import("./pages/clinic/DoctorHome"));
const NurseHome = lazy(() => import("./pages/clinic/NurseHome"));
const MyPatients = lazy(() => import("./pages/clinic/MyPatients"));
const PatientRecord = lazy(() => import("./pages/clinic/PatientRecord"));
const Emergency = lazy(() => import("./pages/clinic/Emergency"));
const Referrals = lazy(() => import("./pages/clinic/Referrals"));
const Schedule = lazy(() => import("./pages/clinic/Schedule"));
const ReceptionHome = lazy(() => import("./pages/clinic/Reception"));
const Appointments = lazy(() => import("./pages/clinic/Appointments"));
const Directory = lazy(() => import("./pages/clinic/Directory"));
const Portal = lazy(() => import("./pages/clinic/Portal"));

function NotFound() {
  return (
    <div className="p-10">
      <EmptyState title="Page not found">
        <Link to="/" className="text-brand hover:underline">Return to MEDNEXUS AI</Link>
      </EmptyState>
    </div>
  );
}

// Page id -> component. Which ids a user may open is decided by the server (/api/auth/me).
const PAGE_COMPONENTS: Record<string, () => ReactElement> = {
  dashboard: () => <Dashboard />,
  query: () => <QueryStudio />,
  history: () => <History />,
  settings: () => <Settings />,
  explorer: () => <DataExplorer />,
  audit: () => <Audit />,
  "admin.users": () => <AdminUsers />,
  "admin.invitations": () => <Invitations />,
  "admin.imports": () => <AdminUploads />,
  "admin.system": () => <AdminSystem />,
  "analytics.builder": () => <BuilderPage />,
  "clinical.patients": () => <PatientRecords />,
  "care.inpatients": () => <Inpatients />,
  "admin.accounts": () => <AdminAccounts />,
  notifications: () => <Notifications />,
  "doctor.home": () => <DoctorHome />,
  "nurse.home": () => <NurseHome />,
  "clinical.mypatients": () => <MyPatients />,
  "clinical.emergency": () => <Emergency />,
  "clinical.referrals": () => <Referrals />,
  "doctor.schedule": () => <Schedule />,
  "reception.home": () => <ReceptionHome />,
  "reception.appointments": () => <Appointments />,
  "reception.directory": () => <Directory />,
  "portal.home": () => <Portal />,
};
const ANALYTICS_PAGES = ["analytics.all", "analytics.clinical", "analytics.care", "analytics.operations", "analytics.financial"];

function render(page: string) {
  if (PAGE_COMPONENTS[page]) return PAGE_COMPONENTS[page]();
  if (ANALYTICS_PAGES.includes(page)) return <AnalyticsPage key={page} page={page} />;
  return <WorkspacePage key={page} page={page} />;
}

export function AppRoutes() {
  return (
    <Suspense fallback={<div className="p-8"><Spinner /></div>}>
      <Routes>
        <Route path="/" element={<Landing />} />
        <Route path="/login" element={<Login />} />
        <Route path="/register" element={<Register />} />
        <Route path="/invite" element={<AcceptInvite />} />
        <Route path="/register-patient" element={<RegisterPatient />} />
        <Route element={<Protected><AppLayout /></Protected>}>
          {Object.entries(PAGE_DEFS).map(([page, def]) => (
            // Settings must stay reachable during a forced password change; Protected handles that.
            <Route key={page} path={def.path} element={<Protected page={page}>{render(page)}</Protected>} />
          ))}
          {/* The central patient record: opened from My Patients, notifications, emergency and referrals. */}
          <Route path="/patient-record" element={<Protected page="clinical.mypatients"><PatientRecord /></Protected>} />
        </Route>
        <Route path="*" element={<NotFound />} />
      </Routes>
    </Suspense>
  );
}

export default function App() {
  return (
    <BrowserRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </BrowserRouter>
  );
}
