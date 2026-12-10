/**
 * Shared copy for deadline-aware completion across the HR portal and Admin
 * Assessment History.
 *
 * Module statuses come from the API (`CandidateModuleProgress.status`):
 * `completed`, `time_up` (ran out of time; counts as completed),
 * `in_progress`, `not_started`.
 */

export const MODULE_STATUS_LABEL = {
  completed: 'Completed',
  time_up: 'Time up',
  in_progress: 'In progress',
  not_started: 'Not started',
};

/** Tailwind classes per module status chip (light + dark). */
export const MODULE_STATUS_CLASS = {
  completed: 'border-indigo-600/40 bg-indigo-600/10 text-indigo-700 dark:text-indigo-300',
  time_up: 'border-orange-500/30 bg-orange-500/10 text-orange-700 dark:text-orange-300',
  in_progress: 'border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300',
  not_started: 'border-border bg-surface-raised text-muted',
};

/**
 * @param {string | undefined | null} status
 * @returns {string}
 */
export function moduleStatusLabel(status) {
  return MODULE_STATUS_LABEL[status] ?? MODULE_STATUS_LABEL.not_started;
}

/**
 * Display status for a module, treating a finalized attempt with every
 * question answered (e.g. `32 / 32`) as `completed` even when the timer
 * auto-submitted it. Unfinished attempts keep their API status.
 *
 * @param {{ status?: string, answered_questions?: number, total_questions?: number } | null | undefined} module
 * @returns {string}
 */
export function effectiveModuleStatus(module) {
  const status = module?.status ?? 'not_started';
  const answered = Number(module?.answered_questions ?? 0);
  const total = Number(module?.total_questions ?? 0);
  if (status === 'time_up' && total > 0 && answered >= total) return 'completed';
  return status;
}

/**
 * `Incomplete - 5 / 7 assessments completed`.
 *
 * @param {{ completed_assessments?: number, total_assessments?: number }} row
 * @returns {string}
 */
export function completionLabel(row) {
  const done = Number(row?.completed_assessments ?? 0);
  const total = Number(row?.total_assessments ?? 0);
  return `Incomplete - ${done} / ${total} assessments completed`;
}

/**
 * `7 / 10 questions answered`.
 *
 * @param {{ answered_questions?: number, total_questions?: number }} module
 * @returns {string}
 */
export function questionProgressLabel(module) {
  const answered = Number(module?.answered_questions ?? 0);
  const total = Number(module?.total_questions ?? 0);
  return `${answered} / ${total} questions answered`;
}
