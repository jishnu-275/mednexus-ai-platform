import { ArrowLeft, Lock, LogOut, Menu, X } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { Link, Navigate, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { PAGE_DEFS, pageLabel } from "../lib/pages";
import { applyTheme, type Theme } from "../lib/theme";
import { Logo } from "./Logo";
import { Badge, Button, Spinner, cx } from "./ui";

const SECTIONS: { id: "workspace" | "analytics" | "admin" | "account"; title?: string }[] = [
  { id: "workspace" }, { id: "analytics", title: "Analytics" }, { id: "admin", title: "Administration" },
  { id: "account", title: "My account" },
];

function Nav({ onNavigate }: { onNavigate: () => void }) {
  const { user, pages } = useAuth();
  if (!user) return null;
  return (
    <>
      {SECTIONS.map(({ id, title }) => {
        const items = pages.filter((p) => PAGE_DEFS[p]?.section === id);
        if (!items.length) return null;
        return (
          <div key={id} className="space-y-0.5">
            {title && <p className="px-3 pb-1 pt-4 text-[11px] font-semibold uppercase tracking-wider text-nav-ink/60">{title}</p>}
            {items.map((p) => {
              const { path, icon: Icon } = PAGE_DEFS[p];
              return (
                <NavLink key={p} to={path} onClick={onNavigate} end
                  className={({ isActive }) => cx(
                    "flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition-colors focus-ring focus-visible:ring-offset-nav",
                    isActive ? "bg-nav-active text-white" : "text-nav-ink hover:bg-nav-active/60 hover:text-white",
                  )}>
                  <Icon className="h-4 w-4 shrink-0" aria-hidden />
                  <span className="truncate" title={pageLabel(user.role, p)}>{pageLabel(user.role, p)}</span>
                </NavLink>
              );
            })}
          </div>
        );
      })}
    </>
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
    <nav aria-label="Main" className="flex h-full flex-col overflow-y-auto bg-nav px-3 py-4">
      <div className="flex items-center justify-between px-2 pb-3">
        <Logo inverted />
        <button className="rounded p-1 text-nav-ink lg:hidden focus-ring" onClick={() => setOpen(false)} aria-label="Close menu">
          <X className="h-5 w-5" />
        </button>
      </div>
      <p className="mx-2 mb-2 rounded-md bg-white/5 px-2 py-1.5 text-[11px] font-medium uppercase tracking-wider text-[#7fe0d2]">
        {user.role_label} workspace
      </p>
      <Nav onNavigate={() => setOpen(false)} />
      <p className="mt-auto px-3 pt-4 text-[11px] leading-snug text-nav-ink/60">Synthetic dataset · not for clinical decisions</p>
    </nav>
  );

  return (
    <div className="flex h-full overflow-hidden">
      <a href="#main" className="skip-link rounded bg-brand px-3 py-2 text-brand-ink">Skip to content</a>
      <aside className="hidden w-64 shrink-0 lg:block">{sidebar}</aside>
      {open && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div className="absolute inset-0 bg-black/40" onClick={() => setOpen(false)} aria-hidden />
          <aside className="absolute inset-y-0 left-0 w-72 max-w-[85vw]">{sidebar}</aside>
        </div>
      )}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 shrink-0 items-center justify-between gap-3 border-b border-line bg-surface px-4">
          <button className="rounded p-1.5 text-ink-soft lg:hidden focus-ring" onClick={() => setOpen(true)} aria-label="Open menu">
            <Menu className="h-5 w-5" />
          </button>
          <div className="hidden min-w-0 truncate text-sm text-ink-muted lg:block">Hospital analytics workspace</div>
          <div className="flex min-w-0 items-center gap-2 sm:gap-3">
            <div className="hidden min-w-0 text-right leading-tight sm:block">
              <p className="truncate text-sm font-medium text-ink">{user.full_name}</p>
              <p className="truncate text-xs text-ink-muted">{user.email}</p>
            </div>
            <Badge tone="brand">{user.role_label}</Badge>
            <span className="hidden h-8 w-8 shrink-0 items-center justify-center rounded-full bg-brand-soft text-xs font-semibold text-brand-strong md:flex" aria-hidden>
              {initials}
            </span>
            <Button variant="ghost" size="sm" icon={LogOut}
              onClick={async () => { await logout(); navigate("/login", { replace: true }); }}>
              <span className="hidden sm:inline">Sign out</span>
            </Button>
          </div>
        </header>
        <main id="main" className="min-w-0 flex-1 overflow-y-auto overflow-x-hidden px-4 py-6 sm:px-6 lg:px-8">
          <div className="mx-auto min-w-0 max-w-7xl">
            <Outlet />
          </div>
        </main>
      </div>
    </div>
  );
}

export function AccessDenied({ message }: { message?: string }) {
  const { user } = useAuth();
  return (
    <div className="mx-auto max-w-lg py-16 text-center" role="alert">
      <span className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-bad/10 text-bad">
        <Lock className="h-6 w-6" aria-hidden />
      </span>
      <h1 className="mt-4 text-xl font-semibold text-ink">Access denied</h1>
      <p className="mt-2 text-sm text-ink-soft">
        {message ?? `This page is not part of the ${user?.role_label ?? "your"} workspace. Access is enforced by the server; contact an administrator if you need it.`}
      </p>
      <Link to="/dashboard" className="mt-6 inline-flex items-center gap-2 rounded-lg bg-brand px-4 py-2 text-sm font-medium text-brand-ink hover:bg-brand-strong focus-ring">
        <ArrowLeft className="h-4 w-4" /> Back to my dashboard
      </Link>
    </div>
  );
}

/** Client-side guard for UX only — every API endpoint enforces the same rules server-side. */
export function Protected({ page, children }: { page?: string; children: ReactNode }) {
  const { user, loading, canPage, home } = useAuth();
  const location = useLocation();
  if (loading) return <div className="p-8"><Spinner label="Checking your session…" /></div>;
  if (!user) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  if (user.must_change_password && location.pathname !== "/settings") return <Navigate to="/settings" replace />;
  // Roles without the analytics dashboard (reception, patients) land on their own home page.
  if (page === "dashboard" && !canPage("dashboard") && PAGE_DEFS[home]) return <Navigate to={PAGE_DEFS[home].path} replace />;
  if (page && !canPage(page)) return <AccessDenied />;
  return <>{children}</>;
}
