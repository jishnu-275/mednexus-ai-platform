import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, setCsrfToken, setUnauthorizedHandler } from "../api/client";

export type Role = "ADMIN" | "DOCTOR" | "NURSE" | "STAFF" | "ANALYST" | "RECEPTIONIST" | "PATIENT";

export interface User {
  id: number;
  email: string;
  full_name: string;
  role: Role;
  role_label: string;
  is_active: number;
  must_change_password: number;
  created_at: string;
  last_login_at: string | null;
  employee_id: string | null;
  department: string | null;
  designation: string | null;
  username?: string | null;
  phone?: string | null;
  analyst_subrole?: string | null;
  patient_id?: string | null;
}

interface MePayload {
  user: User;
  home?: string;
  csrf_token: string;
  capabilities: string[];
  pages: string[];
  data_access: { description: string; deidentified: boolean; can_export: boolean };
}

interface AuthState {
  user: User | null;
  capabilities: string[];
  pages: string[];
  dataAccess: MePayload["data_access"] | null;
  /** Landing page id decided by the server (e.g. reception.home for the shared reception account). */
  home: string;
  loading: boolean;
  can: (capability: string) => boolean;
  canPage: (page: string) => boolean;
  login: (email: string, password: string) => Promise<User>;
  logout: () => Promise<void>;
  refresh: () => Promise<void>;
}

const Ctx = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<MePayload | null>(null);
  const [loading, setLoading] = useState(true);

  const apply = useCallback((p: MePayload | null) => {
    setMe(p);
    setCsrfToken(p?.csrf_token ?? null);
  }, []);

  const refresh = useCallback(async () => {
    try {
      apply(await api.get<MePayload>("/api/auth/me"));
    } catch {
      apply(null);
    } finally {
      setLoading(false);
    }
  }, [apply]);

  useEffect(() => {
    setUnauthorizedHandler(() => apply(null));
    refresh();
    return () => setUnauthorizedHandler(null);
  }, [apply, refresh]);

  const login = useCallback(
    async (email: string, password: string) => {
      const p = await api.post<MePayload>("/api/auth/login", { email, password });
      apply(p);
      return p.user;
    },
    [apply],
  );

  const logout = useCallback(async () => {
    try {
      await api.post("/api/auth/logout");
    } finally {
      apply(null);
    }
  }, [apply]);

  const value = useMemo<AuthState>(
    () => ({
      user: me?.user ?? null,
      capabilities: me?.capabilities ?? [],
      pages: me?.pages ?? [],
      dataAccess: me?.data_access ?? null,
      home: me?.home ?? "dashboard",
      loading,
      can: (c: string) => !!me?.capabilities.includes(c),
      canPage: (p: string) => !!me?.pages.includes(p),
      login,
      logout,
      refresh,
    }),
    [me, loading, login, logout, refresh],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useAuth() {
  const v = useContext(Ctx);
  if (!v) throw new Error("useAuth outside AuthProvider");
  return v;
}

export const ROLE_LABEL: Record<Role, string> = {
  ADMIN: "Administrator",
  DOCTOR: "Doctor",
  NURSE: "Nurse",
  STAFF: "Operations Staff",
  ANALYST: "Analyst",
  RECEPTIONIST: "Reception (shared account)",
  PATIENT: "Patient",
};
