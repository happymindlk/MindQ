import React, { memo, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { FileText, Loader2 } from 'lucide-react';
import {
  REPORT_GENERATING_HINT,
  REPORT_PENDING_HINT,
  reportReadiness,
} from '../../features/mindq-report/report-readiness';

/**
 * How long a row may read "Generating…" before View Report unlocks anyway.
 * The report page always shows the quantitative scores and keeps preparing
 * insights in place, so a slow synthesis never locks HR out.
 */
export const REPORT_GENERATING_UNLOCK_MS = 90 * 1000;

const BASE =
  'inline-flex h-7 items-center gap-1.5 rounded-md px-2.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:ring-offset-canvas';
const READY = `${BASE} bg-primary text-primary-fg shadow-sm hover:bg-primary/90 active:bg-primary/80`;
const MUTED = `${BASE} cursor-not-allowed bg-transparent text-muted`;

/**
 * View Report action for one candidate row.
 *
 * - `ready`: brand-purple, opens the full report.
 * - `generating`: muted + disabled with a "Generating…" spinner; after
 *   `REPORT_GENERATING_UNLOCK_MS` it turns purple and opens the score report
 *   while insights finish in place.
 * - not available yet: muted + disabled with the pending hint.
 *
 * @param {{
 *   candidate: { candidate_id: string, status?: string, report_available?: boolean, report_status?: string | null, report_path?: string | null },
 * }} props
 */
function ReportAction({ candidate }) {
  const navigate = useNavigate();
  const status = reportReadiness(candidate);
  const generating = status === 'generating';
  const [unlocked, setUnlocked] = useState(false);

  useEffect(() => {
    if (!generating) {
      setUnlocked(false);
      return undefined;
    }
    const timer = setTimeout(() => setUnlocked(true), REPORT_GENERATING_UNLOCK_MS);
    return () => clearTimeout(timer);
  }, [generating]);

  if (status === 'ready' || (generating && unlocked)) {
    return (
      <button
        type="button"
        onClick={() =>
          navigate(candidate.report_path || `/client/candidates/${candidate.candidate_id}`)
        }
        title={generating ? REPORT_GENERATING_HINT : 'Open MindQ Report'}
        className={READY}
      >
        <FileText className="h-3.5 w-3.5" aria-hidden="true" />
        View Report
      </button>
    );
  }

  if (generating) {
    return (
      <button type="button" disabled title={REPORT_GENERATING_HINT} className={MUTED}>
        <Loader2 className="h-3.5 w-3.5 animate-spin motion-reduce:animate-none" aria-hidden="true" />
        Generating…
      </button>
    );
  }

  return (
    <button type="button" disabled title={REPORT_PENDING_HINT} className={MUTED}>
      <FileText className="h-3.5 w-3.5" aria-hidden="true" />
      View Report
    </button>
  );
}

export default memo(ReportAction);
