import React, { Fragment, memo, useCallback, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ChevronDown, FileText, Users } from 'lucide-react';
import ClientStatusBadge from './client-status-badge';
import ModuleProgressList from '../../features/candidate-progress/module-progress-list';
import {
  REPORT_PENDING_HINT,
  isReportReady,
} from '../../features/mindq-report/report-readiness';
import { completionLabel } from '../../lib/completion-labels';

function formatScore(score) {
  return score == null ? '—' : `${Number(score).toFixed(1)}%`;
}

/** @param {{ candidates: Array<object> }} props */
function CandidateTable({ candidates }) {
  const navigate = useNavigate();
  const showScore = candidates.some((c) => c.raw_score != null);
  const [expanded, setExpanded] = useState(() => new Set());
  const toggle = useCallback((id) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);
  const columns = showScore ? 5 : 4;

  if (candidates.length === 0) {
    return (
      <div className="flex flex-col items-center gap-2 rounded-md border border-dashed border-border px-4 py-8 text-center">
        <Users className="h-5 w-5 text-muted" aria-hidden="true" />
        <p className="text-sm font-medium text-foreground">No candidates yet</p>
        <p className="text-xs text-muted">
          Share the candidate link and PIN above. Candidates appear here once they sign in.
        </p>
      </div>
    );
  }

  return (
    <div className="overflow-x-auto rounded-md border border-border">
      <table className="w-full min-w-[640px] text-left text-sm">
        <thead className="bg-surface-raised text-2xs uppercase tracking-wider text-muted">
          <tr>
            <th scope="col" className="px-4 py-2 font-medium">Candidate Name</th>
            <th scope="col" className="px-4 py-2 font-medium">Email</th>
            <th scope="col" className="px-4 py-2 font-medium">Status</th>
            {showScore && (
              <th scope="col" className="px-4 py-2 text-right font-medium">Score</th>
            )}
            <th scope="col" className="px-4 py-2 text-right font-medium">
              <span className="sr-only">Action</span>
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border">
          {candidates.map((c) => {
            const ready = isReportReady(c);
            const modules = c.assessments ?? [];
            const open = expanded.has(c.candidate_id);
            const detailsId = `candidate-modules-${c.candidate_id}`;
            return (
              <Fragment key={c.candidate_id}>
                <tr className="transition-colors hover:bg-surface-raised/60">
                  <td className="max-w-[14rem] truncate px-4 py-2.5 font-medium text-foreground" title={c.name}>
                    {c.name}
                  </td>
                  <td className="max-w-[16rem] truncate px-4 py-2.5 text-muted" title={c.email}>
                    {c.email}
                  </td>
                  <td className="px-4 py-2.5">
                    <div className="flex flex-col items-start gap-1">
                      <ClientStatusBadge status={c.status} />
                      {c.status === 'incomplete' && (
                        <span className="text-2xs text-muted">{completionLabel(c)}</span>
                      )}
                      {modules.length > 0 && (
                        <button
                          type="button"
                          onClick={() => toggle(c.candidate_id)}
                          aria-expanded={open}
                          aria-controls={detailsId}
                          className="inline-flex items-center gap-1 text-2xs font-medium text-primary-text hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                        >
                          <ChevronDown
                            aria-hidden="true"
                            className={`h-3 w-3 transition-transform ${open ? '' : '-rotate-90'}`}
                          />
                          {open ? 'Hide details' : 'Details'}
                        </button>
                      )}
                    </div>
                  </td>
                  {showScore && (
                    <td className="px-4 py-2.5 text-right font-mono tabular-nums text-foreground">
                      {formatScore(c.raw_score)}
                    </td>
                  )}
                  <td className="px-4 py-2.5 text-right">
                    <button
                      type="button"
                      disabled={!ready}
                      onClick={() => navigate(c.report_path || `/client/candidates/${c.candidate_id}`)}
                      title={ready ? 'Open MindQ Report' : REPORT_PENDING_HINT}
                      className="inline-flex h-7 items-center gap-1.5 rounded-md px-2.5 text-xs font-medium text-primary-text transition-colors hover:bg-primary/10 active:bg-primary/15 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:ring-offset-canvas disabled:cursor-not-allowed disabled:bg-transparent disabled:text-muted"
                    >
                      <FileText className="h-3.5 w-3.5" aria-hidden="true" />
                      View Report
                    </button>
                  </td>
                </tr>
                {open && (
                  <tr id={detailsId} className="bg-surface-raised/40">
                    <td colSpan={columns} className="px-4 py-3">
                      <ModuleProgressList modules={modules} />
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export default memo(CandidateTable);
