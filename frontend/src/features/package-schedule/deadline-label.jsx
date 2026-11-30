import React, { memo } from 'react';
import { CalendarClock } from 'lucide-react';
import {
  SRI_LANKA_ZONE_LABEL,
  formatSriLankaDateTime,
  isPastInstant,
} from './sri-lanka-time';

/**
 * Compact "Closes … (Sri Lanka Time - GMT+5:30)" line for package rows and cards.
 *
 * Rendered as a wrapping `<span>` so it is valid inside a `<button>` header and
 * the zone suffix drops to a new line on narrow cards instead of being clipped.
 *
 * @param {object} props
 * @param {string | null | undefined} props.closeTime
 * @param {string} [props.className]
 * @param {boolean} [props.showWhenUnset] Render "No fixed deadline" instead of nothing.
 */
function DeadlineLabel({ closeTime, className = '', showWhenUnset = false }) {
  const formatted = formatSriLankaDateTime(closeTime);
  if (!formatted) {
    if (!showWhenUnset) return null;
    return (
      <span
        className={`flex items-center gap-1 text-2xs text-slate-500 dark:text-slate-400 ${className}`}
      >
        <CalendarClock className="w-3 h-3 shrink-0" aria-hidden="true" />
        No fixed deadline
      </span>
    );
  }
  const closed = isPastInstant(closeTime);
  return (
    <span
      className={`flex flex-wrap items-center gap-x-1 text-2xs tabular-data ${
        closed ? 'text-danger' : 'text-slate-500 dark:text-slate-400'
      } ${className}`}
    >
      <CalendarClock className="w-3 h-3 shrink-0" aria-hidden="true" />
      <span>
        {closed ? 'Closed' : 'Closes'}{' '}
        <time dateTime={closeTime} className="font-medium">
          {formatted}
        </time>
      </span>
      <span>({SRI_LANKA_ZONE_LABEL})</span>
    </span>
  );
}

export default memo(DeadlineLabel);
