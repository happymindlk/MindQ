const REPORT_STATUSES = new Set(['completed', 'incomplete']);

/** Tooltip copy shared by single and bulk report actions. */
export const REPORT_PENDING_HINT =
  'Available once the candidate completes all assessments or the deadline passes';

/** Tooltip while competency insights are still being prepared. */
export const REPORT_GENERATING_HINT =
  'Competency insights are being prepared. This usually takes under a minute.';

/** Calm placeholder copy shown under narrative sections while they are prepared. */
export const PREPARING_INSIGHTS_COPY = 'Preparing competency insights…';

/**
 * Whether the backend considers the report eligible to open (every
 * assessment done, or the deadline passed with at least one finished).
 *
 * @param {{ status?: string, report_available?: boolean }} candidate
 * @returns {boolean}
 */
export function isReportAvailable(candidate) {
  return REPORT_STATUSES.has(candidate?.status) && Boolean(candidate?.report_available);
}

/**
 * Readiness of an available report: `generating` | `ready`, or `null` when
 * no report is available.
 *
 * Generation heals itself on the backend, so there is no user-facing failed
 * state: `failed` (automatic attempts used up) still opens the quantitative
 * score report and reads as `ready`. Payloads from an older backend without
 * `report_status` are treated as ready.
 *
 * @param {{ status?: string, report_available?: boolean, report_status?: string | null }} candidate
 * @returns {'generating' | 'ready' | null}
 */
export function reportReadiness(candidate) {
  if (!isReportAvailable(candidate)) return null;
  return candidate?.report_status === 'generating' ? 'generating' : 'ready';
}

/**
 * A report is ready to open once it is available and its competency
 * insights (breakdown, strengths and areas to explore) have landed.
 *
 * @param {{ status?: string, report_available?: boolean, report_status?: string | null }} candidate
 * @returns {boolean}
 */
export function isReportReady(candidate) {
  return reportReadiness(candidate) === 'ready';
}

/**
 * @param {{ status?: string, report_available?: boolean, report_status?: string | null }} candidate
 * @returns {boolean}
 */
export function isReportGenerating(candidate) {
  return reportReadiness(candidate) === 'generating';
}

/**
 * Whether a report payload has insights actively being prepared, so the page
 * should poll. `pending` (scores still withheld, nothing queued) does not
 * poll even though its `report_status` is `generating`.
 *
 * @param {{ report_status?: string | null, synthesis_status?: string | null } | null | undefined} payload
 * @returns {boolean}
 */
export function isPayloadGenerating(payload) {
  if (!payload) return false;
  if (payload.synthesis_status) return payload.synthesis_status === 'generating';
  return payload.report_status === 'generating';
}

/**
 * Whether insights are unavailable for good (automatic attempts used up).
 * Scores still render; only the narrative sections stay empty.
 *
 * @param {{ report_status?: string | null, synthesis_status?: string | null } | null | undefined} payload
 * @returns {boolean}
 */
export function isPayloadFailed(payload) {
  if (!payload) return false;
  return payload.report_status === 'failed' || payload.synthesis_status === 'failed';
}
