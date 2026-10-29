import {
  BarChart3, Database, FileClock, LayoutDashboard, LogOut, Menu, MessageSquareText, Settings, ShieldCheck,
  Upload, Users, X, type LucideIcon,
} from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { Navigate, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { api } from "../api/client";
import { ROLE_LABEL, useAuth } from "../auth/AuthContext";
import { applyTheme, type Theme } from "../lib/theme";
import { Logo } from "./Logo";
import { Badge, Button, EmptyState, Spinner, cx } from "./ui";
import { Lock } from "lucide-react";

interface NavItem { to: string; label: string; icon: LucideIcon; cap: string }

const MAIN: NavItem[] = [
  { to: "/dashboard", label: "Dashboard", icon: LayoutDashboard, cap: "dashboard.view" },
  { to: "/query-studio", label: "Query Studio", icon: MessageSquareText, cap: "query.run" },
  { to: "/data-explorer", label: "Data Explorer", icon: Database, cap: "explorer.view" },
  { to: "/analytics", label: "Analytics", icon: BarChart3, cap: "analytics.view" },
  { to: "/history", label: "History", icon: FileClock, cap: "history.view_own" },
  { to: "/audit", label: "Audit Trail", icon: ShieldCheck, cap: "audit.view_own" },
];
const ADMIN: NavItem[] = [
  { to: "/admin/users", label: "Users & Roles", icon: Users, cap: "users.manage" },
  { to: "/admin/uploads", label: "Data Imports", icon: Upload, cap: "uploads.manage" },
];

function NavGroup({ items, title, onNavigate }: { items: NavItem[]; title?: string; onNavigate: () => void }) {
  const { can } = useAuth();
  const visible = items.filter((i) => can(i.cap));
  if (!visible.length) return null;
  return (
    <div className="space-y-0.5">
      {title && <p className="px-3 pb-1 pt-4 text-[11px] font-semibold uppercase tracking-wider text-nav-ink/60">{title}</p>}
      {visible.map(({ to, label, icon: Icon }) => (
        <NavLink
          key={to}
          to={to}
          onClick={onNavigate}
          className={({ isActive }) =>
            cx(
              "flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition-colors focus-ring focus-visible:ring-offset-nav",
              isActive ? "bg-nav-active text-white" : "text-nav-ink hover:bg-nav-active/60 hover:text-white",
            )
          }
        >
          <Icon className="h-4 w-4" aria-hidden />
          {label}
        </NavLink>
      ))}
    </div>
  );
}

export function AppLayout() {
  const { user, logout } = useAuth();
  const [open, setOpen] = useState(false);
  const navigate = useNavigate();
  const location = useLocation();

  useEffect(() => {
    api.get("/api/settings").then((s) => applyTheme(s.settings.theme as Theme)).catch(() => undefined);
  }, []);
  useEffect(() => setOpen(false), [location.pathname]);

  if (!user) return null;
  const initials = user.full_name.split(" ").map((p) => p[0]).slice(0, 2).join("").toUpperCase();

  const sidebar = (
    <nav aria-label="Main" className="flex h-full flex-col bg-nav px-3 py-4">
      <div className="flex items-center justify-between px-2 pb-4">
        <Logo inverted />
        <button className="rounded p-1 text-nav-ink lg:hidden focus-ring" onClick={() => setOpen(false)} aria-label="Close menu">
          <X className="h-5 w-5" />
        </button>
      </div>
      <NavGroup items={MAIN} onNavigate={() => setOpen(false)} />
      <NavGroup items={ADMIN} title="Administration" onNavigate={() => setOpen(false)} />
      <div className="mt-auto space-y-0.5 pt-4">
        <NavGroup items={[{ to: "/settings", label: "Settings", icon: Settings, cap: "dashboard.view" }]} onNavigate={() => setOpen(false)} />
        <p className="px-3 pt-3 text-[11px] leading-snug text-nav-ink/60">Synthetic dataset · not for clinical decisions</p>
      </div>
    </nav>
  );

  return (
    <div className="flex h-full">
      <a href="#main" className="skip-link rounded bg-brand px-3 py-2 text-brand-ink">Skip to content</a>
      <aside className="hidden w-60 shrink-0 lg:block">{sidebar}</aside>
      {open && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div className="absolute inset-0 bg-black/40" onClick={() => setOpen(false)} aria-hidden />
          <aside className="absolute inset-y-0 left-0 w-64">{sidebar}</aside>
        </div>
      )}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 shrink-0 items-center justify-between gap-3 border-b border-line bg-surface px-4">
          <button className="rounded p-1.5 text-ink-soft lg:hidden focus-ring" onClick={() => setOpen(true)} aria-label="Open menu">
            <Menu className="h-5 w-5" />
          </button>
          <div className="hidden text-sm text-ink-muted lg:block">Hospital analytics workspace</div>
          <div className="flex items-center gap-3">
            <div className="text-right leading-tight">
              <p className="text-sm font-medium text-ink">{user.full_name}</p>
              <p className="text-xs text-ink-muted">{user.email}</p>
            </div>
            <Badge tone="brand">{ROLE_LABEL[user.role]}</Badge>
            <span className="hidden h-8 w-8 items-center justify-center rounded-full bg-brand-soft text-xs font-semibold text-brand-strong sm:flex" aria-hidden>
              {initials}
            </span>
            <Button variant="ghost" size="sm" icon={LogOut}
              onClick={async () => { await logout(); navigate("/login", { replace: true }); }}>
              <span className="hidden sm:inline">Sign out</span>
            </Button>
          </div>
        </header>
        <main id="main" className="min-w-0 flex-1 overflow-y-auto px-4 py-6 sm:px-6 lg:px-8">
          <div className="mx-auto max-w-7xl">
            <Outlet />
          </div>
        </main>
      </div>
    </div>
  );
}

/** Client-side guard for UX only — every API endpoint enforces the same rules server-side. */
export function Protected({ cap, children }: { cap?: string; children: ReactNode }) {
  const { user, loading, can } = useAuth();
  const location = useLocation();
  if (loading) return <div className="p-8"><Spinner label="Checking your session…" /></div>;
  if (!user) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  if (user.must_change_password && location.pathname !== "/settings") return <Navigate to="/settings" replace />;
  if (cap && !can(cap)) {
    return (
      <EmptyState icon={Lock} title="You don't have access to this page">
        Your role ({ROLE_LABEL[user.role]}) is not permitted to use this feature. Contact an administrator if you need access.
      </EmptyState>
    );
  }
  return <>{children}</>;
}
