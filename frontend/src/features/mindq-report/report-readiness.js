const REPORT_STATUSES = new Set(['completed', 'incomplete']);

/** Tooltip copy shared by single and bulk report actions. */
export const REPORT_PENDING_HINT =
  'Available once the candidate completes all assessments or the deadline passes';

/**
 * A report is ready when every assessment is done, or when the package
 * deadline passed and at least one assessment was finished (Incomplete).
 * The backend decides via `report_available`.
 *
 * @param {{ status?: string, report_available?: boolean }} candidate
 * @returns {boolean}
 */
export function isReportReady(candidate) {
  return REPORT_STATUSES.has(candidate?.status) && Boolean(candidate?.report_available);
}
