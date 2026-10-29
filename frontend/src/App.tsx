import { lazy, Suspense } from "react";
import { BrowserRouter, Link, Route, Routes } from "react-router-dom";
import { AuthProvider } from "./auth/AuthContext";
import { AppLayout, Protected } from "./components/Layout";
import { EmptyState, Spinner } from "./components/ui";
import Landing from "./pages/Landing";
import { Login, Register } from "./pages/Auth";

const Dashboard = lazy(() => import("./pages/Dashboard"));
const QueryStudio = lazy(() => import("./pages/QueryStudio"));
const DataExplorer = lazy(() => import("./pages/DataExplorer"));
const Analytics = lazy(() => import("./pages/Analytics"));
const History = lazy(() => import("./pages/History"));
const Audit = lazy(() => import("./pages/Audit"));
const Settings = lazy(() => import("./pages/Settings"));
const AdminUsers = lazy(() => import("./pages/AdminUsers"));
const AdminUploads = lazy(() => import("./pages/AdminUploads"));

function NotFound() {
  return (
    <div className="p-10">
      <EmptyState title="Page not found">
        <Link to="/" className="text-brand hover:underline">Return to MEDNEXUS AI</Link>
      </EmptyState>
    </div>
  );
}

const guarded = (cap: string, el: JSX.Element) => <Protected cap={cap}>{el}</Protected>;

export function AppRoutes() {
  return (
    <Suspense fallback={<div className="p-8"><Spinner /></div>}>
      <Routes>
        <Route path="/" element={<Landing />} />
        <Route path="/login" element={<Login />} />
        <Route path="/register" element={<Register />} />
        <Route element={<Protected><AppLayout /></Protected>}>
          <Route path="/dashboard" element={guarded("dashboard.view", <Dashboard />)} />
          <Route path="/query-studio" element={guarded("query.run", <QueryStudio />)} />
          <Route path="/data-explorer" element={guarded("explorer.view", <DataExplorer />)} />
          <Route path="/analytics" element={guarded("analytics.view", <Analytics />)} />
          <Route path="/history" element={guarded("history.view_own", <History />)} />
          <Route path="/audit" element={guarded("audit.view_own", <Audit />)} />
          <Route path="/settings" element={guarded("dashboard.view", <Settings />)} />
          <Route path="/admin/users" element={guarded("users.manage", <AdminUsers />)} />
          <Route path="/admin/uploads" element={guarded("uploads.manage", <AdminUploads />)} />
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
