import { useCallback, useEffect, useRef, useState } from 'react';
import { cachedQuery, DEFAULT_STALE_TIME_MS, peekQuery } from '../../lib/query-cache';
import { friendlyErrorMessage } from '../../lib/friendly-error';
import { isPayloadFailed, isPayloadGenerating } from './report-readiness';

/** Fixed re-fetch cadence while competency insights are being prepared. */
export const REPORT_POLL_INTERVAL_MS = 2500;
/** While insights are being prepared, never serve a stale poll result. */
const GENERATING_STALE_TIME_MS = 0;
/**
 * Stop polling after this much waiting. Each poll lets the backend resume a
 * failed or lost run (bounded by its in-flight lock and attempt cap), so the
 * budget only guards against a tab polling forever; a refresh starts over.
 */
export const NARRATIVE_POLL_BUDGET_MS = 10 * 60 * 1000;
/** Transient poll errors tolerated before pausing (rate limit, blip). */
export const MAX_CONSECUTIVE_POLL_FAILURES = 4;

/**
 * Cache key for a MindQ Report JSON payload (client or admin preview).
 *
 * @param {string} candidateId
 * @returns {string}
 */
export function reportDataCacheKey(candidateId) {
  return `report:${candidateId}`;
}

/**
 * Delay before the n-th narrative re-fetch (0-based). Constant cadence.
 *
 * @param {number} _pollIndex
 * @returns {number}
 */
export function narrativePollDelay(_pollIndex) {
  return REPORT_POLL_INTERVAL_MS;
}

/**
 * Fetch report JSON through the shared SWR cache.
 *
 * Ready reports stay fresh for ``DEFAULT_STALE_TIME_MS`` so back-navigation
 * paints instantly. Polls (and first loads over a cached generating/failed
 * payload) force a network round-trip, so a stale empty state is never served.
 *
 * @param {string} candidateId
 * @param {(candidateId: string) => Promise<Record<string, any>>} fetchReportData
 * @param {{ force?: boolean }} [options]
 * @returns {Promise<Record<string, any>>}
 */
function cachedReportFetch(candidateId, fetchReportData, { force = false } = {}) {
  return cachedQuery(
    reportDataCacheKey(candidateId),
    () => fetchReportData(candidateId),
    {
      staleTime: force ? GENERATING_STALE_TIME_MS : DEFAULT_STALE_TIME_MS,
      force,
    },
  );
}

/**
 * `generating`: insights are being prepared (skeletons, polling).
 * `delayed`: still preparing after the poll budget; calm copy, no polling.
 * `unavailable`: automatic attempts used up; scores only.
 *
 * @typedef {'generating' | 'ready' | 'delayed' | 'unavailable'} NarrativeStatus
 */

/**
 * Load a candidate's MindQ Report payload.
 *
 * Scores render from the first response. While the backend reports
 * `synthesis_status === 'generating'` the payload is silently re-fetched every
 * 2.5s (paused while the tab is hidden) until the insights arrive. The backend
 * resumes generation on every fetch, so there is no manual retry; if the poll
 * budget is spent or polls keep failing, `narrativeStatus` becomes `delayed`.
 * Once a report has rendered, a failed refetch keeps it on screen; `error` is
 * set only when there is nothing to show for this candidate.
 *
 * @param {string | undefined} candidateId
 * @param {(candidateId: string) => Promise<Record<string, any>>} fetchReportData
 * @param {{ onReady?: (payload: Record<string, any>) => void }} [options]
 */
export function useReportData(candidateId, fetchReportData, { onReady } = {}) {
  const [data, setData] = useState(/** @type {Record<string, any> | null} */ (null));
  const [error, setError] = useState(/** @type {string | null} */ (null));
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);
  const [pollTick, setPollTick] = useState(0);
  const [pollStopped, setPollStopped] = useState(false);
  const pollRef = useRef({ count: 0, waitedMs: 0, failures: 0 });
  const sawGeneratingRef = useRef(false);
  /** Candidate whose payload is currently rendered (null before the first load). */
  const loadedForRef = useRef(/** @type {string | null} */ (null));
  const onReadyRef = useRef(onReady);
  onReadyRef.current = onReady;

  const resetPoll = useCallback(() => {
    pollRef.current = { count: 0, waitedMs: 0, failures: 0 };
    setPollStopped(false);
  }, []);

  const accept = useCallback((payload) => {
    setData(payload);
    if (isPayloadGenerating(payload)) {
      sawGeneratingRef.current = true;
      return;
    }
    if (sawGeneratingRef.current && !isPayloadFailed(payload)) {
      sawGeneratingRef.current = false;
      onReadyRef.current?.(payload);
    }
  }, []);

  useEffect(() => {
    if (!candidateId) return undefined;
    let cancelled = false;
    resetPoll();
    setLoading(true);
    setError(null);
    const cached = peekQuery(reportDataCacheKey(candidateId));
    // A cached "still generating" (or failed) payload must never be served
    // as-is: refetch so a finished report shows without a hard refresh.
    const staleCache = Boolean(cached) && (isPayloadGenerating(cached) || isPayloadFailed(cached));
    cachedReportFetch(candidateId, fetchReportData, { force: attempt > 0 || staleCache })
      .then((payload) => {
        if (cancelled) return;
        loadedForRef.current = candidateId;
        accept(payload);
      })
      .catch((err) => {
        if (cancelled) return;
        // A later refetch (manual retry, remount over cache) that fails must not
        // replace a report that is already on screen with an error page.
        if (loadedForRef.current === candidateId) return;
        setError(friendlyErrorMessage(err, 'Report unavailable'));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [candidateId, fetchReportData, attempt, accept, resetPoll]);

  const generating = isPayloadGenerating(data);

  useEffect(() => {
    if (!candidateId || !generating || pollStopped) return undefined;
    const poll = pollRef.current;
    if (poll.waitedMs >= NARRATIVE_POLL_BUDGET_MS) {
      setPollStopped(true);
      return undefined;
    }
    let cancelled = false;
    const timer = setTimeout(() => {
      if (typeof document !== 'undefined' && document.hidden) {
        setPollTick((n) => n + 1);
        return;
      }
      poll.count += 1;
      poll.waitedMs += REPORT_POLL_INTERVAL_MS;
      cachedReportFetch(candidateId, fetchReportData, { force: true })
        .then((payload) => {
          if (cancelled) return;
          poll.failures = 0;
          accept(payload);
          setPollTick((n) => n + 1);
        })
        .catch(() => {
          if (cancelled) return;
          poll.failures += 1;
          if (poll.failures >= MAX_CONSECUTIVE_POLL_FAILURES) setPollStopped(true);
          else setPollTick((n) => n + 1);
        });
    }, REPORT_POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [candidateId, fetchReportData, generating, pollStopped, pollTick, accept]);

  const retry = useCallback(() => setAttempt((n) => n + 1), []);

  /** @type {NarrativeStatus | null} */
  let narrativeStatus = null;
  if (data) {
    if (generating) narrativeStatus = pollStopped ? 'delayed' : 'generating';
    else if (isPayloadFailed(data)) narrativeStatus = 'unavailable';
    else narrativeStatus = 'ready';
  }

  return {
    data,
    error,
    loading,
    retry,
    narrativeLoading: narrativeStatus === 'generating',
    narrativeStatus,
  };
}
