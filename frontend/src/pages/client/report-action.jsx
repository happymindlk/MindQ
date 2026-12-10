import React, { memo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { FileText, Loader2, RotateCw } from 'lucide-react';
import { clientApi } from '../../lib/clientApi';
import {
  REPORT_FAILED_HINT,
  REPORT_GENERATING_HINT,
  REPORT_PENDING_HINT,
  REPORT_SUPPORT_HINT,
  isSynthesisCapError,
  reportReadiness,
} from '../../features/mindq-report/report-readiness';

const BASE =
  'inline-flex h-7 items-center gap-1.5 rounded-md px-2.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:ring-offset-canvas';
const READY = `${BASE} bg-primary text-primary-fg shadow-sm hover:bg-primary/90 active:bg-primary/80`;
const MUTED = `${BASE} cursor-not-allowed bg-transparent text-muted`;

/**
 * View Report action for one candidate row.
 *
 * - `ready`: brand-purple, opens the full report.
 * - `generating`: muted + disabled with a "Generating…" spinner.
 * - `failed` (incl. stalled): muted + disabled, with a Retry that re-queues
 *   synthesis; once the budget is spent it shows a contact-support note.
 * - not available yet: muted + disabled with the pending hint.
 *
 * @param {{
 *   candidate: { candidate_id: string, status?: string, report_available?: boolean, report_status?: string | null, report_path?: string | null },
 *   onRetried?: () => void,
 * }} props
 */
function ReportAction({ candidate, onRetried }) {
  const navigate = useNavigate();
  const [override, setOverride] = useState(/** @type {'generating' | null} */ (null));
  const [retrying, setRetrying] = useState(false);
  const [capped, setCapped] = useState(false);
  const [retryError, setRetryError] = useState(/** @type {string | null} */ (null));

  const serverStatus = reportReadiness(candidate);
  // A retried row shows Generating until the server reports something else.
  const status = override && serverStatus === 'failed' ? override : serverStatus;

  const onRetry = async () => {
    setRetrying(true);
    setRetryError(null);
    try {
      await clientApi.retryReport(candidate.candidate_id);
      setOverride('generating');
      onRetried?.();
    } catch (err) {
      if (isSynthesisCapError(err)) setCapped(true);
      else setRetryError('Retry failed. Try again.');
    } finally {
      setRetrying(false);
    }
  };

  if (status === 'ready') {
    return (
      <button
        type="button"
        onClick={() =>
          navigate(candidate.report_path || `/client/candidates/${candidate.candidate_id}`)
        }
        title="Open MindQ Report"
        className={READY}
      >
        <FileText className="h-3.5 w-3.5" aria-hidden="true" />
        View Report
      </button>
    );
  }

  if (status === 'generating') {
    return (
      <button type="button" disabled title={REPORT_GENERATING_HINT} className={MUTED}>
        <Loader2 className="h-3.5 w-3.5 animate-spin motion-reduce:animate-none" aria-hidden="true" />
        Generating…
      </button>
    );
  }

  if (status === 'failed') {
    return (
      <div className="inline-flex flex-col items-end gap-1">
        <div className="inline-flex items-center gap-1">
          <button type="button" disabled title={REPORT_FAILED_HINT} className={MUTED}>
            <FileText className="h-3.5 w-3.5" aria-hidden="true" />
            View Report
          </button>
          {!capped && (
            <button
              type="button"
              onClick={onRetry}
              disabled={retrying}
              className={`${BASE} text-primary-text hover:bg-primary/10 disabled:cursor-not-allowed disabled:opacity-60`}
            >
              <RotateCw
                className={`h-3.5 w-3.5 ${retrying ? 'animate-spin motion-reduce:animate-none' : ''}`}
                aria-hidden="true"
              />
              {retrying ? 'Retrying…' : 'Retry'}
            </button>
          )}
        </div>
        {(capped || retryError) && (
          <span role="status" className="text-2xs text-rose-700 dark:text-rose-300">
            {capped ? REPORT_SUPPORT_HINT : retryError}
          </span>
        )}
      </div>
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
