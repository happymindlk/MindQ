import { useCallback, useEffect, useMemo, useRef } from 'react';
import { useCachedQuery } from '../../hooks/use-cached-query';
import { useQueryParam } from '../../hooks/use-query-param';
import { clientApi } from '../../lib/clientApi';

/** Cache key for the HR client portal dashboard payload. */
export const CLIENT_DASHBOARD_KEY = 'client:dashboard';

/** Dashboard refresh cadence while any report is still generating. */
export const DASHBOARD_REPORT_POLL_MS = 5000;
/**
 * Stop auto-refreshing after this long. Each refresh lets the backend resume
 * failed or stalled runs, and View Report unlocks on its own after a short
 * wait, so nobody is ever locked out once polling pauses.
 */
export const DASHBOARD_REPORT_POLL_BUDGET_MS = 5 * 60 * 1000;

/**
 * Re-fetch the dashboard while a report is generating so View Report lights
 * up without a hard refresh. Paused while the tab is hidden (not counted
 * against the budget); the budget resets whenever generation stops.
 *
 * @param {boolean} active
 * @param {() => Promise<void>} reload
 * @returns {() => void} Resets the poll budget (e.g. on a manual refresh).
 */
function useDashboardReportPolling(active, reload) {
  const waitedRef = useRef(0);
  const reloadRef = useRef(reload);
  reloadRef.current = reload;

  useEffect(() => {
    if (!active) {
      waitedRef.current = 0;
      return undefined;
    }
    const id = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      if (waitedRef.current >= DASHBOARD_REPORT_POLL_BUDGET_MS) return;
      waitedRef.current += DASHBOARD_REPORT_POLL_MS;
      void reloadRef.current();
    }, DASHBOARD_REPORT_POLL_MS);
    return () => clearInterval(id);
  }, [active]);

  return useCallback(() => {
    waitedRef.current = 0;
  }, []);
}

/**
 * Loads `GET /client/dashboard` and exposes a memoized, search-filtered view.
 * A package matches on title/role (all candidates kept); otherwise only the
 * matching candidates are kept and empty packages are dropped.
 *
 * The search term lives in `?q=` so filtering survives refresh, Back, and shared links.
 *
 * Remounts (including React StrictMode) paint from cache / share one inflight GET.
 */
export function useClientDashboard() {
  const fetcher = useCallback(() => clientApi.getDashboard(), []);
  const {
    data,
    error,
    isLoading,
    reload,
  } = useCachedQuery(CLIENT_DASHBOARD_KEY, fetcher);
  const [search, setSearch] = useQueryParam('q');

  const anyGenerating = useMemo(
    () =>
      (data?.packages ?? []).some((pkg) =>
        (pkg.candidates ?? []).some((c) => c.report_status === 'generating'),
      ),
    [data],
  );
  const resetReportPolling = useDashboardReportPolling(anyGenerating, reload);
  const refetch = useCallback(async () => {
    resetReportPolling();
    await reload();
  }, [reload, resetReportPolling]);

  const packages = useMemo(() => {
    const all = data?.packages ?? [];
    const q = search.trim().toLowerCase();
    if (!q) return all;
    return all
      .map((pkg) => {
        const pkgMatch = `${pkg.title} ${pkg.target_role ?? ''}`.toLowerCase().includes(q);
        if (pkgMatch) return pkg;
        const candidates = pkg.candidates.filter((c) =>
          `${c.name} ${c.email}`.toLowerCase().includes(q),
        );
        return candidates.length ? { ...pkg, candidates } : null;
      })
      .filter(Boolean);
  }, [data, search]);

  const totals = useMemo(() => {
    const all = data?.packages ?? [];
    return {
      packages: all.length,
      invited: all.reduce((sum, p) => sum + p.total_invited, 0),
      completed: all.reduce((sum, p) => sum + p.total_completed, 0),
    };
  }, [data]);

  return {
    corporate: data?.corporate ?? null,
    packages,
    totals,
    hasPackages: (data?.packages?.length ?? 0) > 0,
    loading: isLoading,
    error,
    search,
    setSearch,
    refetch,
  };
}
