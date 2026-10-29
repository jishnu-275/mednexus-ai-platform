import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api } from "../api/client";

export interface AsyncState<T> {
  data: T | null;
  error: ApiError | null;
  loading: boolean;
  reload: () => void;
}

/** GET a URL and track loading/error state. Re-fetches when the URL changes; aborts stale requests. */
export function useApi<T = any>(url: string | null): AsyncState<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(!!url);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!url) return;
    const ctrl = new AbortController();
    setLoading(true);
    setError(null);
    api
      .get<T>(url, ctrl.signal)
      .then((d) => setData(d))
      .catch((e) => {
        if (e.name !== "AbortError") setError(e instanceof ApiError ? e : new ApiError(String(e), 0));
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoading(false);
      });
    return () => ctrl.abort();
  }, [url, tick]);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  return { data, error, loading, reload };
}

export function useDebounced<T>(value: T, ms = 300): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

export function useDocumentTitle(title: string) {
  const prev = useRef(document.title);
  useEffect(() => {
    const old = prev.current;
    document.title = `${title} · MEDNEXUS AI`;
    return () => {
      document.title = old;
    };
  }, [title]);
}
