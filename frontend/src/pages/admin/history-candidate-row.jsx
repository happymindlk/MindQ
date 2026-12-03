import React, { memo, useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ChevronDown, Download, RotateCcw, Trash2 } from 'lucide-react';
import Badge from '../../components/ui/Badge';
import ModuleProgressList from '../../features/candidate-progress/module-progress-list';
import { adminApi, maskEmail } from '../../lib/adminApi';
import { completionLabel } from '../../lib/completion-labels';
import { formatDate } from '../../lib/format-date';
import { friendlyErrorMessage } from '../../lib/friendly-error';
import {
  PIPELINE_BADGE_VARIANT,
  PIPELINE_LABEL,
  pipelineStatus,
} from '../../lib/pipeline-status';
import { cachedQuery } from '../../lib/query-cache';

/** Cache prefix for lazily loaded per-candidate module progress. */
export const CANDIDATE_MODULES_KEY = 'admin:candidate-modules:';

/** @param {{ status: string }} props */
export function StatusBadge({ status }) {
  const variant = PIPELINE_BADGE_VARIANT[status] || 'pending';
  return (
    <Badge variant={variant} showDot={status === 'completed'}>
      {PIPELINE_LABEL[status] || status}
    </Badge>
  );
}

/**
 * Lazily fetched per-module status + `answered / total` questions.
 * Mounted only while "Details" is open, so collapsed rows never fetch.
 *
 * @param {{ candidateId: string, id: string }} props
 */
function CandidateModules({ candidateId, id }) {
  const [state, setState] = useState({ modules: null, error: null });

  useEffect(() => {
    let cancelled = false;
    cachedQuery(`${CANDIDATE_MODULES_KEY}${candidateId}`, () =>
      adminApi.getCandidateModules(candidateId),
    )
      .then((modules) => {
        if (!cancelled) setState({ modules: modules || [], error: null });
      })
      .catch((err) => {
        if (!cancelled) {
          setState({
            modules: null,
            error: friendlyErrorMessage(err, 'Failed to load assessment details'),
          });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [candidateId]);

  return (
    <div id={id} className="px-3 pb-3">
      {state.error && (
        <p className="text-2xs text-rose-600 dark:text-rose-400">{state.error}</p>
      )}
      {!state.error && state.modules === null && (
        <p className="text-2xs text-slate-500 dark:text-slate-400">Loading assessment details…</p>
      )}
      {state.modules && state.modules.length === 0 && (
        <p className="text-2xs text-slate-500 dark:text-slate-400">No assessments in this suite.</p>
      )}
      {state.modules && state.modules.length > 0 && <ModuleProgressList modules={state.modules} />}
    </div>
  );
}

/**
 * One Assessment History candidate row. Memoized with its own "Details"
 * state so expanding, downloading, or searching re-renders only the rows
 * whose props changed instead of the whole company / package tree.
 *
 * @param {{
 *   cand: Record<string, any>,
 *   packageId: string,
 *   gridCols: string,
 *   showScore: boolean,
 *   downloading: boolean,
 *   onDownloadReport: (candidateId: string) => void,
 *   onReset: (target: { id: string, full_name: string, package_id: string }) => void,
 *   onDelete: (target: { id: string, full_name: string, package_id: string }) => void,
 * }} props
 */
function HistoryCandidateRow({
  cand,
  packageId,
  gridCols,
  showScore,
  downloading,
  onDownloadReport,
  onReset,
  onDelete,
}) {
  const navigate = useNavigate();
  const [detailsOpen, setDetailsOpen] = useState(false);
  const toggleDetails = useCallback(() => setDetailsOpen((open) => !open), []);

  const status = pipelineStatus(cand);
  const score = cand.technical_score ?? cand.avg_score;
  const canDownload = status === 'completed' || Boolean(cand.report_available);
  const hasModules = Number(cand.total_assessments) > 0;
  const detailsId = `history-modules-${cand.id}`;
  const target = { id: cand.id, full_name: cand.full_name, package_id: packageId };

  return (
    <li>
      <div
        className={`grid grid-cols-[minmax(0,1fr)_auto] gap-x-2 gap-y-1.5 md:gap-2 ${gridCols} px-3 py-2.5 md:py-2 hover:bg-slate-100/70 dark:hover:bg-slate-900/80 transition-colors`}
      >
        <button
          type="button"
          onClick={() => navigate(`/admin/candidates/${cand.id}/report`)}
          className="min-w-0 text-left"
        >
          <span className="block text-sm text-slate-900 dark:text-slate-100 truncate">
            {cand.full_name}
          </span>
          <span className="block text-xs text-slate-500 dark:text-slate-400 truncate">
            {maskEmail(cand.email)}
          </span>
        </button>
        <div className="col-span-2 flex flex-wrap items-center gap-x-4 gap-y-1 md:contents">
          <span className="text-xs text-slate-500 dark:text-slate-400 tabular-nums self-center">
            <span className="md:hidden">Progress </span>
            {cand.completed_assessments}/{cand.total_assessments}
          </span>
          {showScore && (
            <span className="text-xs text-slate-900 dark:text-slate-100 tabular-nums self-center">
              <span className="md:hidden text-slate-500 dark:text-slate-400">Score </span>
              {score != null ? `${score}%` : '-'}
            </span>
          )}
          <span className="self-center flex flex-col items-start gap-1">
            <StatusBadge status={status} />
            {status === 'incomplete' && (
              <span className="text-2xs text-slate-500 dark:text-slate-400">
                {completionLabel(cand)}
              </span>
            )}
            {hasModules && (
              <button
                type="button"
                onClick={toggleDetails}
                aria-expanded={detailsOpen}
                aria-controls={detailsId}
                className="inline-flex items-center gap-1 text-2xs font-medium text-indigo-600 dark:text-indigo-400 hover:underline"
              >
                <ChevronDown
                  aria-hidden="true"
                  className={`w-3 h-3 transition-transform ${detailsOpen ? '' : '-rotate-90'}`}
                />
                {detailsOpen ? 'Hide details' : 'Details'}
              </button>
            )}
          </span>
          <span className="text-xs text-slate-500 dark:text-slate-400 self-center">
            <span className="md:hidden">Completed </span>
            {formatDate(cand.completed_at)}
          </span>
        </div>
        <span className="col-start-2 row-start-1 md:col-start-auto md:row-start-auto self-center flex justify-end gap-0.5">
          {canDownload && (
            <button
              type="button"
              title="Download Report"
              aria-label="Download Report"
              disabled={downloading}
              onClick={() => onDownloadReport(cand.id)}
              className="p-1.5 rounded text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100 hover:bg-slate-100 dark:hover:bg-slate-800 disabled:opacity-40"
            >
              <Download className="w-3.5 h-3.5" />
            </button>
          )}
          {status !== 'pending' && (
            <button
              type="button"
              title="Reset Assessment"
              aria-label={`Reset assessment for ${cand.full_name}`}
              onClick={() => onReset(target)}
              className="p-1.5 rounded text-slate-500 dark:text-slate-400 hover:text-rose-600 dark:hover:text-rose-400 hover:bg-rose-500/10 disabled:opacity-40"
            >
              <RotateCcw className="w-3.5 h-3.5" />
            </button>
          )}
          <button
            type="button"
            title="Delete candidate"
            aria-label={`Delete ${cand.full_name}`}
            onClick={() => onDelete(target)}
            className="p-1.5 rounded text-slate-500 dark:text-slate-400 hover:text-rose-600 dark:hover:text-rose-400 hover:bg-rose-500/10"
          >
            <Trash2 className="w-3.5 h-3.5" aria-hidden="true" />
          </button>
        </span>
      </div>
      {detailsOpen && <CandidateModules candidateId={cand.id} id={detailsId} />}
    </li>
  );
}

export default memo(HistoryCandidateRow);
