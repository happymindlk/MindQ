const REPORT_STATUSES = new Set(['completed', 'incomplete']);

/** Tooltip copy shared by single and bulk report actions. */
export const REPORT_PENDING_HINT =
  'Available once the candidate completes all assessments or the deadline passes';

/** Tooltip while the AI synthesis is still being written. */
export const REPORT_GENERATING_HINT = 'The report is being generated. This usually takes under a minute.';

/** Tooltip when synthesis failed or stalled and can be retried. */
export const REPORT_FAILED_HINT = 'Report generation did not finish. Use Retry to try again.';

/** Copy when the synthesis budget is spent and no further retries are allowed. */
export const REPORT_SUPPORT_HINT = 'Report generation failed — contact support.';

/** Backend error code when the per-candidate synthesis budget is spent. */
export const SYNTHESIS_CAP_CODE = 'SYNTHESIS_CAP';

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
 * Readiness of an available report: `generating` | `ready` | `failed`, or
 * `null` when no report is available. Payloads from an older backend
 * without `report_status` are treated as ready.
 *
 * @param {{ status?: string, report_available?: boolean, report_status?: string | null }} candidate
 * @returns {'generating' | 'ready' | 'failed' | null}
 */
export function reportReadiness(candidate) {
  if (!isReportAvailable(candidate)) return null;
  const status = candidate?.report_status;
  if (status === 'generating' || status === 'failed') return status;
  return 'ready';
}

/**
 * A report is ready to open once it is available and its AI synthesis
 * (competency breakdown, strengths and areas to explore) has landed.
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
 * Whether a report payload has a synthesis job actively writing it, so the
 * page should poll. `pending` (scores still withheld, nothing queued) does
 * not poll even though its `report_status` is `generating`.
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
 * @param {{ report_status?: string | null, synthesis_status?: string | null } | null | undefined} payload
 * @returns {boolean}
 */
export function isPayloadFailed(payload) {
  if (!payload) return false;
  return payload.report_status === 'failed' || payload.synthesis_status === 'failed';
}

/**
 * @param {unknown} err
 * @returns {boolean}
 */
export function isSynthesisCapError(err) {
  return Boolean(err && typeof err === 'object' && /** @type {any} */ (err).code === SYNTHESIS_CAP_CODE);
}
