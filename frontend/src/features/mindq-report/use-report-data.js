import { useCallback, useEffect, useRef, useState } from 'react';
import { cachedQuery, DEFAULT_STALE_TIME_MS, peekQuery } from '../../lib/query-cache';
import { friendlyErrorMessage } from '../../lib/friendly-error';
import {
  REPORT_SUPPORT_HINT,
  isPayloadFailed,
  isPayloadGenerating,
  isSynthesisCapError,
} from './report-readiness';

/** Fixed re-fetch cadence while the AI synthesis is being written. */
export const REPORT_POLL_INTERVAL_MS = 2500;
/** While narrative is generating, do not serve a stale poll result. */
const GENERATING_STALE_TIME_MS = 0;
/**
 * Stop polling after this much waiting. Kept below the backend's 5-minute
 * retry cooldown so a failed background run surfaces as `stalled` (with a
 * Retry action) instead of re-queuing Gemini on every poll.
 */
export const NARRATIVE_POLL_BUDGET_MS = 3 * 60 * 1000;
/** Transient poll errors tolerated before giving up (rate limit, blip). */
export const MAX_CONSECUTIVE_POLL_FAILURES = 2;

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
 * @typedef {'generating' | 'ready' | 'failed' | 'stalled'} NarrativeStatus
 */

/**
 * Load a candidate's MindQ Report payload.
 *
 * Scores render from the first response. While the backend reports
 * `synthesis_status === 'generating'` the payload is silently re-fetched every
 * 2.5s (paused while the tab is hidden) until the narrative arrives. When the
 * poll budget is spent or polls keep failing, `narrativeStatus` becomes
 * `stalled` and `retryNarrative` can re-queue synthesis.
 *
 * @param {string | undefined} candidateId
 * @param {(candidateId: string) => Promise<Record<string, any>>} fetchReportData
 * @param {{
 *   retryReport?: (candidateId: string) => Promise<unknown>,
 *   onReady?: (payload: Record<string, any>) => void,
 * }} [options]
 */
export function useReportData(candidateId, fetchReportData, { retryReport, onReady } = {}) {
  const [data, setData] = useState(/** @type {Record<string, any> | null} */ (null));
  const [error, setError] = useState(/** @type {string | null} */ (null));
  const [capped, setCapped] = useState(false);
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);
  const [pollTick, setPollTick] = useState(0);
  const [pollStopped, setPollStopped] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [retryError, setRetryError] = useState(/** @type {string | null} */ (null));
  const pollRef = useRef({ count: 0, waitedMs: 0, failures: 0 });
  const sawGeneratingRef = useRef(false);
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
    setCapped(false);
    const cached = peekQuery(reportDataCacheKey(candidateId));
    // A cached "still generating" (or failed) payload must never be served
    // as-is: refetch so a finished report shows without a hard refresh.
    const staleCache = Boolean(cached) && (isPayloadGenerating(cached) || isPayloadFailed(cached));
    cachedReportFetch(candidateId, fetchReportData, { force: attempt > 0 || staleCache })
      .then((payload) => {
        if (!cancelled) accept(payload);
      })
      .catch((err) => {
        if (cancelled) return;
        if (isSynthesisCapError(err)) {
          setCapped(true);
          setError(REPORT_SUPPORT_HINT);
          return;
        }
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
        .catch((err) => {
          if (cancelled) return;
          if (isSynthesisCapError(err)) {
            setCapped(true);
            setPollStopped(true);
            return;
          }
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

  const retryNarrative = useCallback(async () => {
    if (!candidateId || !retryReport || retrying) return;
    setRetrying(true);
    setRetryError(null);
    try {
      await retryReport(candidateId);
      setData((prev) =>
        prev ? { ...prev, synthesis_status: 'generating', report_status: 'generating' } : prev,
      );
      sawGeneratingRef.current = true;
      resetPoll();
      setPollTick((n) => n + 1);
    } catch (err) {
      if (isSynthesisCapError(err)) setCapped(true);
      else setRetryError(friendlyErrorMessage(err, 'Could not retry report generation'));
    } finally {
      setRetrying(false);
    }
  }, [candidateId, retryReport, retrying, resetPoll]);

  /** @type {NarrativeStatus | null} */
  let narrativeStatus = null;
  if (data) {
    if (capped) narrativeStatus = 'failed';
    else if (generating) narrativeStatus = pollStopped ? 'stalled' : 'generating';
    else if (isPayloadFailed(data)) narrativeStatus = 'failed';
    else narrativeStatus = 'ready';
  }

  return {
    data,
    error,
    loading,
    retry,
    narrativeLoading: narrativeStatus === 'generating',
    narrativeStatus,
    synthesisCapped: capped,
    retryNarrative: retryReport ? retryNarrative : undefined,
    retryingNarrative: retrying,
    retryNarrativeError: retryError,
  };
}
