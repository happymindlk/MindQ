import {
  SRI_LANKA_ZONE_LABEL,
  formatSriLankaDateTime,
} from '../features/package-schedule/sri-lanka-time';

/** Copy shown wherever a package has no close time configured. */
export const NO_DEADLINE_LABEL = 'No fixed deadline';

/**
 * Format a package close time for invitation copy (matches SES invite email).
 *
 * Renders in Sri Lanka time so the calendar day and clock match what admins
 * configure in Suite Builder and what candidates see on the portal.
 *
 * @param {string | Date | null | undefined} closeTime ISO string, Date, or unset.
 * @returns {string} e.g. ``31 Oct 2026, 5:29 AM (Sri Lanka Time - GMT+5:30)``
 *   or ``No fixed deadline``.
 */
export function formatDeadlineTimestamp(closeTime) {
  if (closeTime == null || closeTime === '') return NO_DEADLINE_LABEL;
  let iso = closeTime;
  if (closeTime instanceof Date) {
    // toISOString() throws RangeError on an Invalid Date.
    if (Number.isNaN(closeTime.getTime())) return NO_DEADLINE_LABEL;
    iso = closeTime.toISOString();
  }
  const formatted = formatSriLankaDateTime(iso);
  if (!formatted) return NO_DEADLINE_LABEL;
  return `${formatted} (${SRI_LANKA_ZONE_LABEL})`;
}

/** True when `closeTime` resolves to a real deadline instant. */
export function hasDeadline(closeTime) {
  return formatDeadlineTimestamp(closeTime) !== NO_DEADLINE_LABEL;
}
