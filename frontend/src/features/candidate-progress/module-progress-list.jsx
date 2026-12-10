import React, { memo } from 'react';
import {
  MODULE_STATUS_CLASS,
  effectiveModuleStatus,
  moduleStatusLabel,
  questionProgressLabel,
} from '../../lib/completion-labels';

/**
 * Per-assessment status chips and `answered / total` question counts.
 *
 * @param {{
 *   modules: Array<{
 *     assessment_id: string,
 *     title: string,
 *     status: 'completed' | 'time_up' | 'in_progress' | 'not_started',
 *     answered_questions: number,
 *     total_questions: number,
 *   }>,
 *   className?: string,
 * }} props
 */
function ModuleProgressList({ modules, className = '' }) {
  if (!modules?.length) return null;
  return (
    <ul className={`divide-y divide-border rounded-md border border-border ${className}`}>
      {modules.map((m) => {
        const status = effectiveModuleStatus(m);
        return (
          <li
            key={m.assessment_id}
            className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 px-3 py-2 text-xs"
          >
            <span className="min-w-0 flex-1 truncate text-foreground" title={m.title}>
              {m.title}
            </span>
            <span className="flex shrink-0 items-center gap-3">
              <span className="font-mono tabular-nums text-muted">{questionProgressLabel(m)}</span>
              <span
                className={`inline-flex items-center rounded-full border px-2 py-0.5 text-2xs font-medium ${
                  MODULE_STATUS_CLASS[status] ?? MODULE_STATUS_CLASS.not_started
                }`}
              >
                {moduleStatusLabel(status)}
              </span>
            </span>
          </li>
        );
      })}
    </ul>
  );
}

export default memo(ModuleProgressList);
