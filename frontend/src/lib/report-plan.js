/**
 * Client plans (MindQ report v6). Plan A gets the Essentials report; Plans B
 * and C get the Full report. Mirrors `backend/app/services/report_tier.py`.
 */
export const REPORT_PLAN_OPTIONS = Object.freeze([
  { value: 'A', label: 'Plan A: Essentials report (one assessment per category)' },
  { value: 'B', label: 'Plan B: Full report' },
  { value: 'C', label: 'Plan C: Full report' },
]);

export const DEFAULT_REPORT_PLAN = 'B';

/**
 * @param {unknown} value
 * @returns {'A' | 'B' | 'C'}
 */
export function normalizeReportPlan(value) {
  const plan = String(value || '').trim().toUpperCase();
  return /** @type {'A' | 'B' | 'C'} */ (
    REPORT_PLAN_OPTIONS.some((option) => option.value === plan) ? plan : DEFAULT_REPORT_PLAN
  );
}

/**
 * Short label for package cards, e.g. "Plan A, Essentials report".
 *
 * @param {unknown} value
 */
export function reportPlanLabel(value) {
  const plan = normalizeReportPlan(value);
  return `Plan ${plan}, ${plan === 'A' ? 'Essentials' : 'Full'} report`;
}
