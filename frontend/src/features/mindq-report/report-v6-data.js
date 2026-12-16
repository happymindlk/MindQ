import { IMPORTANCE_DISPLAY } from './report-copy';

/**
 * Maps the v6 narrative fields (priority coverage, structured interview focus
 * items) from the report payload into render-ready rows.
 */

const IMPORTANCE_RANK = { critical: 0, important: 1, helpful: 2 };

/**
 * @typedef {{ key: string, label: string, importanceLabel: string, assessed: boolean }} CoverageRow
 * @typedef {{ topic: string, linkedTo: string, notAssessed: boolean, why: string, questions: string[], listenFor: string }} InterviewItem
 */

/**
 * Priority coverage rows, Critical first.
 *
 * @param {unknown} raw
 * @returns {CoverageRow[]}
 */
export function toPriorityCoverage(raw) {
  if (!Array.isArray(raw)) return [];
  return raw
    .map((item, index) => {
      if (!item || typeof item !== 'object') return null;
      const label = String(item.capability_label || '').trim();
      const importance = String(item.importance || '').trim().toLowerCase();
      if (!label || !(importance in IMPORTANCE_RANK)) return null;
      return {
        index,
        rank: IMPORTANCE_RANK[importance],
        row: {
          key: String(item.capability_key || label),
          label,
          importanceLabel: IMPORTANCE_DISPLAY[importance],
          assessed: item.assessed === true,
        },
      };
    })
    .filter(Boolean)
    .sort((a, b) => a.rank - b.rank || a.index - b.index)
    .map(({ row }) => row);
}

/**
 * Structured interview focus items. Plain strings (the pre-v6 shape) are
 * dropped so a stale payload never renders as a v6 card.
 *
 * @param {unknown} raw
 * @returns {InterviewItem[]}
 */
export function toInterviewFocus(raw) {
  if (!Array.isArray(raw)) return [];
  return raw
    .map((item) => {
      if (!item || typeof item !== 'object') return null;
      const topic = String(item.topic || '').trim();
      const questions = Array.isArray(item.questions)
        ? item.questions.map((q) => String(q ?? '').trim()).filter(Boolean).slice(0, 2)
        : [];
      if (!topic || questions.length === 0) return null;
      const linkedTo = String(item.linked_to || '').trim();
      return {
        topic,
        linkedTo,
        notAssessed: linkedTo.toLowerCase().includes('not assessed'),
        why: String(item.why || '').trim(),
        questions,
        listenFor: String(item.listen_for || '').trim(),
      };
    })
    .filter(Boolean);
}
