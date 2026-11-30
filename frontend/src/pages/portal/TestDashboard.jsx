import React, { useCallback, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import { Loader2, RefreshCw, FileText } from 'lucide-react';
import StatusTile from '../../components/ui/StatusTile';
import PageHeader from '../../components/ui/PageHeader';
import EmptyState from '../../components/ui/EmptyState';
import Button from '../../components/ui/Button';
import Skeleton from '../../components/ui/Skeleton';
import { api } from '../../api/client';
import { clearLocalCandidateSession } from '../../features/candidate-auth/candidate-otp-api';
import DeadlineNotice from '../../features/candidate-dashboard/deadline-notice';
import PackageCompleteScreen from '../../features/candidate-dashboard/package-complete-screen';
import {
  lockedReasonFor,
  usePackageWindow,
} from '../../features/candidate-dashboard/use-package-window';
import { resolveTestDurationSeconds } from '../../features/candidate-dashboard/catalog-duration';
import { CANDIDATE_DASHBOARD_STALE_MS } from '../../features/candidate-dashboard/dashboard-cache';
import {
  CANDIDATE_DASHBOARD_KEY,
  normalizeModuleStatus,
} from '../../features/candidate-dashboard/module-status';
import { formatDurationBadge } from '../../features/assessment-builder/types/module';
import { useCachedQuery } from '../../hooks/use-cached-query';
import { cachedQuery, candidateTestKey } from '../../lib/query-cache';

const TEST_PREFETCH_STALE_MS = 60000;

/**
 * 401 details that mean "sign in again": an expired JWT, or a server-ended
 * portal session (logged out, superseded, revoked by HR reset, or used from a
 * different device).
 */
function isExpiredCandidateTokenError(message) {
  return typeof message === 'string' && /invalid or expired token|session ended/i.test(message);
}

export default function TestDashboard() {
  const navigate = useNavigate();
  const fetcher = useCallback(() => api.candidate.getDashboard(), []);
  const {
    data: dashboardData,
    error: loadError,
    isLoading,
    isValidating,
    reload: loadDashboard,
  } = useCachedQuery(CANDIDATE_DASHBOARD_KEY, fetcher, {
    // Keep prior cards on remount (SWR / keepPreviousData equivalent).
    staleTime: CANDIDATE_DASHBOARD_STALE_MS,
  });

  // Expired JWT → OTP login with the package code preserved (no scary banner).
  useEffect(() => {
    if (!isExpiredCandidateTokenError(loadError)) return undefined;
    const code = localStorage.getItem('candidateAccessCode') || '';
    clearLocalCandidateSession();
    const search = code ? `?code=${encodeURIComponent(code)}` : '';
    navigate(`/portal${search}`, { replace: true });
    return undefined;
  }, [loadError, navigate]);

  const windowState = usePackageWindow(
    dashboardData?.window_state,
    dashboardData?.open_time,
    dashboardData?.close_time,
  );

  if (isLoading || isExpiredCandidateTokenError(loadError)) {
    return (
      <div className="w-full py-6 space-y-4" role="status" aria-label="Loading assessments">
        <Skeleton className="h-7 w-48" />
        <Skeleton className="h-4 w-72" />
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-2">
          <Skeleton className="h-36" />
          <Skeleton className="h-36" />
          <Skeleton className="h-36" />
        </div>
      </div>
    );
  }

  if (loadError || !dashboardData) {
    return (
      <div className="w-full py-6">
        <div className="rounded-lg border border-danger/30 bg-danger/5 px-4 py-3 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div>
            <p className="text-sm font-medium text-foreground">Could not load assessments</p>
            <p className="text-xs text-muted mt-0.5">{loadError || 'Please check your connection.'}</p>
          </div>
          <Button variant="secondary" size="sm" onClick={loadDashboard}>
            <RefreshCw className="w-3.5 h-3.5" />
            Retry
          </Button>
        </div>
      </div>
    );
  }

  const { candidate_name, tests, company_name: companyName } = dashboardData;
  const remainingTests = tests.filter(
    (t) => normalizeModuleStatus(t.status) !== 'completed',
  ).length;

  if (tests.length > 0 && remainingTests === 0) {
    return <PackageCompleteScreen companyName={companyName} />;
  }

  return (
    <div className="w-full py-6 space-y-4">
      <DeadlineNotice
        windowState={windowState}
        openTime={dashboardData.open_time}
        closeTime={dashboardData.close_time}
      />

      <div className="flex items-start justify-between gap-3">
        <PageHeader className="flex-1" title={`Hello, ${candidate_name}`} />
        {isValidating ? (
          <span
            className="inline-flex shrink-0 items-center gap-1.5 pt-1 text-xs text-muted"
            role="status"
            aria-live="polite"
          >
            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
            Updating…
          </span>
        ) : null}
      </div>

      <div className="rounded-lg border border-border bg-surface px-4 py-3">
        <h3 className="text-sm font-semibold text-foreground">Before You Begin</h3>
        <ul className="mt-2 text-xs text-muted space-y-1.5 list-disc list-inside leading-relaxed">
          <li>Ensure you have a stable internet connection.</li>
          <li>Choose a quiet place where you can concentrate without interruptions.</li>
          <li>
            Each assessment is timed and the timer keeps running if you leave the page, so finish
            it in one sitting.
          </li>
          <li>
            Answer each question honestly and based on your own abilities, preferences, or typical
            behaviour. There are no right or wrong answers for questions that assess your personality
            or behavioural preferences.
          </li>
        </ul>
      </div>

      <p className="text-xs text-neutral-500 dark:text-neutral-400">
        {`You have ${remainingTests} test${remainingTests !== 1 ? 's' : ''} remaining in your assessment suite.`}
      </p>

      {tests.length === 0 ? (
        <EmptyState
          icon={FileText}
          title="No assessments assigned"
          description="Your assessment suite has no tests yet. Contact HR if this looks wrong."
        />
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          {tests.map((test) => {
            const status = normalizeModuleStatus(test.status);
            return (
              <StatusTile
                key={test.id}
                title={test.title}
                description={test.description}
                status={status}
                durationLabel={formatDurationBadge(resolveTestDurationSeconds(test))}
                lockedReason={lockedReasonFor(status, windowState)}
                expiresAt={test.expires_at ?? null}
                serverNow={test.server_now ?? dashboardData.server_now ?? null}
                remainingSeconds={test.remaining_seconds ?? null}
                onTimerExpired={() => {
                  // Optimistic Submitting... is already on the tile; refresh to COMPLETED.
                  void loadDashboard();
                }}
                onPrefetch={() => {
                  // Prefetch is safe: GET /test no longer marks IN_PROGRESS.
                  // In-progress uses force so a hover-warmed GET can be shared with
                  // the runner mount (same in-flight promise) for zero click lag.
                  void cachedQuery(
                    candidateTestKey(test.id),
                    () => api.candidate.getTest(test.id),
                    status === 'in_progress'
                      ? { force: true }
                      : { staleTime: TEST_PREFETCH_STALE_MS },
                  ).catch(() => undefined);
                }}
                onClick={() => {
                  // Navigate immediately — never await network before routing.
                  // The runner mounts a skeleton and loads/initializes itself.
                  navigate(`/portal/test/${test.id}`);
                }}
              />
            );
          })}
        </div>
      )}
    </div>
  );
}
