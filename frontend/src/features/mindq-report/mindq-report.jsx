import React from 'react';
import MindQBrandMark from './mindq-brand-mark';
import {
  CATEGORY_ORDER,
  FIT_DISCLAIMER,
  FOOTER_ENTITY,
  FOOTER_NOTICE_PREFIX,
  FOOTER_NOTICE_SUFFIX,
  REPORT_TITLE,
  RESPONSIBLE_USE_STATEMENT,
} from './report-copy';
import { REPORT_FONT_FACE_CSS } from './report-fonts';
import { safeLogoUrl } from './report-logo';
import { REPORT_CSS } from './report-styles';
import { visibleSubscales } from './report-subscales';

/**
 * Applied to every section that must never be split across pages. The same
 * rule lives in REPORT_CSS because the raster PDF path has no Tailwind.
 */
const KEEP_TOGETHER = 'break-inside-avoid print:break-inside-avoid print:break-after-auto';

/**
 * @param {unknown} value
 * @returns {number | null}
 */
function asNumber(value) {
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (typeof value === 'string' && value.trim() !== '') {
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

/**
 * @param {unknown} value
 * @returns {string[]}
 */
function asList(value) {
  if (!Array.isArray(value)) return [];
  return value.map((item) => String(item ?? '').trim()).filter(Boolean);
}

/**
 * @param {number | null} score
 * @returns {string}
 */
function formatScore(score) {
  if (score == null) return '';
  return `${Math.round(score * 10) / 10}%`;
}

/**
 * @param {BreakdownRow} row
 * @returns {string}
 */
function formatRowValue(row) {
  if (row.displayScore) {
    return row.band ? `${row.displayScore} · ${row.band}` : row.displayScore;
  }
  if (row.score != null) {
    const pct = formatScore(row.score);
    return row.band ? `${pct} · ${row.band}` : pct;
  }
  return row.band || '';
}

/** @param {{ score: number | null }} props */
function ScoreBar({ score }) {
  const width = score == null ? 0 : Math.max(0, Math.min(100, score));
  return (
    <div className="mq-bar-track" aria-hidden="true">
      <div
        className="mq-bar-fill"
        style={{ width: `${width}%`, minWidth: width > 0 ? '2px' : '0' }}
      />
    </div>
  );
}

/** @param {{ status: string, withheld?: boolean }} props */
function SynthesisFallback({ status, withheld = false }) {
  if (withheld) {
    return (
      <p className="mq-fallback">
        Results are withheld until the candidate finishes every assessment or the package
        deadline passes.
      </p>
    );
  }
  if (status === 'failed') {
    return (
      <p className="mq-fallback" role="status">
        The executive summary could not be completed on the last attempt. It retries
        automatically when this report is reopened.
      </p>
    );
  }
  if (status === 'skipped') {
    return (
      <p className="mq-fallback">
        An executive summary needs a target role and at least one completed assessment.
      </p>
    );
  }
  if (status === 'generating') {
    return (
      <p className="mq-fallback">
        The executive summary is still being generated. Reopen this report in a minute.
      </p>
    );
  }
  return (
    <p className="mq-fallback">
      The executive summary is not available yet. Scoring may still be in progress; reopen this
      report shortly.
    </p>
  );
}

const SKELETON_LINE_WIDTHS = ['100%', '96%', '92%', '88%', '64%'];

/**
 * Shimmer placeholder for AI narrative still generating in the background.
 * On-screen only: the PDF export never passes `narrativeLoading`, so exported
 * files fall back to static copy instead of a frozen shimmer.
 *
 * @param {{ lines: number, label: string }} props
 */
function NarrativeSkeleton({ lines, label }) {
  return (
    <div className="mq-skeleton" role="status" aria-live="polite" aria-label={label}>
      {SKELETON_LINE_WIDTHS.slice(-lines).map((width, index) => (
        <span key={index} className="mq-skeleton-line" style={{ width }} />
      ))}
    </div>
  );
}

/**
 * @typedef {{ name: string, mean: number | null, positionPct: number | null, band: string | null }} SubscaleRow
 * @typedef {{ category: string, assessmentName: string, score: number | null, displayScore: string | null, band: string | null, scoreKind: string | null, summary: string, subscales: SubscaleRow[], timedOut: boolean, notStarted: boolean, withheld: boolean, statusLabel: string | null, statusNote: string | null }} BreakdownRow
 * @typedef {{ category: string, average: number | null, rows: BreakdownRow[], summary: string | null }} CategoryGroup
 */

const PSYCHOMETRIC_CATEGORIES = new Set(['Cognitive', 'Personality', 'Behavioral']);

/**
 * @param {unknown} raw
 * @returns {Record<string, string>}
 */
function toCategorySummaries(raw) {
  if (!Array.isArray(raw)) return {};
  /** @type {Record<string, string>} */
  const out = {};
  raw.forEach((item) => {
    if (!item || typeof item !== 'object') return;
    const category = String(item.category || '').trim();
    const summary = String(item.summary || '').trim();
    if (!PSYCHOMETRIC_CATEGORIES.has(category) || !summary) return;
    if (!(category in out)) out[category] = summary;
  });
  return out;
}

/**
 * Module status chip for a score-masked breakdown row.
 *
 * @param {unknown} status
 * @param {boolean} timedOut
 */
function withheldStatusLabel(status, timedOut) {
  if (timedOut) return 'Time up';
  const key = String(status || '').toUpperCase();
  if (key === 'COMPLETED') return 'Completed';
  if (key === 'IN_PROGRESS') return 'In progress';
  return 'Not started';
}

/**
 * @param {unknown} raw
 * @returns {BreakdownRow[]}
 */
function toBreakdownRows(raw) {
  if (!Array.isArray(raw)) return [];
  return raw
    .map((item) => {
      if (!item || typeof item !== 'object') return null;
      const assessmentName = String(item.assessment_name || '').trim();
      if (!assessmentName) return null;
      const parsedSubscales = Array.isArray(item.subscales)
        ? item.subscales
            .filter((row) => row && typeof row === 'object' && String(row.name || '').trim())
            .map((row) => ({
              name: String(row.name).trim(),
              mean: asNumber(row.mean),
              positionPct: asNumber(row.position_pct),
              band: String(row.band_label || row.band || '').trim() || null,
            }))
        : [];
      // Keep parsedSubscales for the empty-row gate; hide duplicate facets in the UI only.
      const subscales = visibleSubscales(assessmentName, parsedSubscales);
      const score = asNumber(item.score);
      const displayScore = item.display_score != null && String(item.display_score).trim()
        ? String(item.display_score).trim()
        : null;
      const timedOut =
        item.timed_out === true || String(item.status || '').toUpperCase() === 'TIMED_OUT';
      // After the deadline: never-started modules are listed with a label, no bar.
      if (!timedOut && String(item.status || '').toUpperCase() === 'NOT_STARTED') {
        return {
          category: String(item.category || 'Technical'),
          assessmentName,
          score: null,
          displayScore: null,
          band: null,
          scoreKind: null,
          summary: '',
          subscales: [],
          timedOut: false,
          notStarted: true,
          withheld: false,
          statusLabel: null,
          statusNote: null,
        };
      }
      // Scores withheld (deadline not passed): list the module with its status
      // only — never drop it, and never draw a fake 0% bar for a time-up module.
      if (item.scores_released === false) {
        return {
          category: String(item.category || 'Technical'),
          assessmentName,
          score: null,
          displayScore: null,
          band: null,
          scoreKind: null,
          summary: '',
          subscales: [],
          timedOut: false,
          notStarted: false,
          withheld: true,
          statusLabel: withheldStatusLabel(item.status, timedOut),
          statusNote: null,
        };
      }
      const statusNote =
        item.status_note != null && String(item.status_note).trim()
          ? String(item.status_note).trim()
          : timedOut
            ? 'Candidate ran out of time before completing all items. Displayed score reflects attempted responses only.'
            : null;
      // Timed-out modules always render so the header count matches the cards.
      if (!timedOut && score == null && !displayScore && parsedSubscales.length === 0) return null;
      return {
        category: String(item.category || 'Technical'),
        assessmentName,
        score: timedOut && score == null && !displayScore ? 0 : score,
        displayScore: timedOut && score == null && !displayScore ? 'Incomplete' : displayScore,
        band: timedOut
          ? 'Timed Out / Incomplete'
          : item.band != null && String(item.band).trim()
            ? String(item.band).trim()
            : null,
        scoreKind: item.score_kind != null ? String(item.score_kind) : null,
        summary: String(item.performance_summary || '').trim(),
        subscales,
        timedOut,
        notStarted: false,
        withheld: false,
        statusLabel: null,
        statusNote,
      };
    })
    .filter(Boolean);
}

/**
 * @param {BreakdownRow[]} rows
 * @param {Record<string, number>} averages
 * @param {Record<string, string>} summaries
 * @returns {CategoryGroup[]}
 */
function groupByCategory(rows, averages, summaries) {
  const byCategory = new Map();
  rows.forEach((row) => {
    if (!byCategory.has(row.category)) byCategory.set(row.category, []);
    byCategory.get(row.category).push(row);
  });
  const rank = (category) => {
    const index = CATEGORY_ORDER.indexOf(category);
    return index === -1 ? CATEGORY_ORDER.length : index;
  };
  return [...byCategory.keys()]
    .sort((a, b) => rank(a) - rank(b))
    .map((category) => ({
      category,
      average: averages[category] ?? null,
      summary: summaries[category] ?? null,
      rows: byCategory.get(category),
    }));
}

/**
 * Normalize the API payload into render-ready view data.
 *
 * @param {Record<string, any>} data
 */
function toViewModel(data) {
  // Scoring Spec v2: unlike instruments are never averaged into pillar cards.
  /** @type {Record<string, number>} */
  const averages = {};
  const breakdown = toBreakdownRows(data.competency_breakdown);
  const summary =
    typeof data.executive_summary === 'string' && data.executive_summary.trim()
      ? data.executive_summary.trim()
      : null;
  // Prefer the rendered module count so the header never disagrees with the cards.
  const reportedCompleted = asNumber(data.total_assessments_completed);
  const finishedRows = breakdown.filter((row) => !row.notStarted && !row.withheld);
  const incomplete = data.incomplete === true;
  const scoresWithheld =
    data.scores_withheld === true || (!incomplete && breakdown.some((row) => row.withheld));
  // Partial candidates (Incomplete after the deadline, or scores withheld
  // before it) show the API's finalized count as "X / Y".
  const partial = incomplete || scoresWithheld;
  const totalAssessments = Math.max(0, asNumber(data.total_assessments) ?? 0);
  const totalCompleted =
    partial && reportedCompleted != null
      ? Math.max(0, reportedCompleted)
      : finishedRows.length > 0
        ? finishedRows.length
        : Math.max(0, reportedCompleted ?? 0);

  return {
    companyName: String(data.company_name || '').trim(),
    candidateName: String(data.candidate_full_name || 'Candidate'),
    candidateEmail: String(data.candidate_email || '—'),
    targetRole: data.target_role ? String(data.target_role) : '—',
    totalCompleted,
    totalAssessments,
    showCompletionRatio: partial && totalAssessments > 0,
    scoresWithheld,
    scoreCards: [],
    summary,
    synthesisStatus: typeof data.synthesis_status === 'string' ? data.synthesis_status : 'pending',
    strengths: asList(data.strengths),
    risks: asList(data.areas_to_explore ?? data.risks_and_antipatterns),
    groups: groupByCategory(breakdown, averages, toCategorySummaries(data.category_summaries)),
    customs: Array.isArray(data.custom_questions) ? data.custom_questions : [],
  };
}

/**
 * On-screen notice when the AI synthesis stalled or failed. Deterministic
 * scores stay visible; Retry re-queues synthesis unless the budget is spent.
 * Hidden in print and never passed by the PDF export.
 *
 * @param {{
 *   status: 'stalled' | 'failed',
 *   capped: boolean,
 *   onRetry?: () => void,
 *   retrying: boolean,
 *   error?: string | null,
 * }} props
 */
function NarrativeStatusNotice({ status, capped, onRetry, retrying, error }) {
  const title = capped
    ? 'Report generation failed'
    : status === 'stalled'
      ? 'The AI summary is taking longer than expected'
      : "The AI summary couldn't be generated";
  const body = capped
    ? 'Please contact support. Scores below are complete.'
    : 'Scores below are complete. Retry to generate the competency insights, strengths and areas to explore.';
  return (
    <div className="mq-narrative-notice" role="alert">
      <div>
        <p className="mq-narrative-notice-title">{title}</p>
        <p>{error || body}</p>
      </div>
      {!capped && onRetry && (
        <button type="button" className="mq-narrative-retry" onClick={onRetry} disabled={retrying}>
          {retrying ? 'Retrying…' : 'Retry'}
        </button>
      )}
    </div>
  );
}

/** @param {{ group: CategoryGroup, narrativeLoading?: boolean }} props */
function CategoryBreakdown({ group, narrativeLoading = false }) {
  return (
    <article className={`mq-group ${KEEP_TOGETHER}`} data-pdf-block>
      <div className="mq-group-head">
        <h3>{group.category}</h3>
      </div>
      {group.summary && <p className="mq-group-summary">{group.summary}</p>}
      <ul className="mq-score-list">
        {group.rows.map((row, index) => (
          <li
            key={`${row.assessmentName}-${index}`}
            className={`mq-score-item competency-card module-card assessment-card ${KEEP_TOGETHER}`}
            data-pdf-row
          >
            <div className="mq-score-row">
              <span className="mq-score-name">
                {row.assessmentName}
                {row.timedOut && (
                  <span className="mq-timed-out-badge">Timed Out / Incomplete</span>
                )}
                {row.notStarted && <span className="mq-not-started-badge">Not started</span>}
                {row.withheld && (
                  <span className="mq-not-started-badge mq-withheld-badge">{row.statusLabel}</span>
                )}
              </span>
              {row.score != null ? <ScoreBar score={row.score} /> : <span />}
              <span className="mq-score-value">{formatRowValue(row)}</span>
            </div>
            {row.subscales.length > 0 && (
              <ul className="mq-subscales subscale-group">
                {row.subscales.map((facet) => {
                  const facetValue =
                    facet.positionPct != null
                      ? `${formatScore(facet.positionPct)}${facet.band ? ` · ${facet.band}` : ''}`
                      : facet.band || '';
                  return (
                    <li key={facet.name} className="mq-subscale-row">
                      <span>{facet.name}</span>
                      {facet.positionPct != null ? <ScoreBar score={facet.positionPct} /> : <span />}
                      {facetValue ? <span className="mq-subscale-value">{facetValue}</span> : <span />}
                    </li>
                  );
                })}
              </ul>
            )}
            {row.summary ? (
              <p className="mq-score-summary">{row.summary}</p>
            ) : (
              narrativeLoading &&
              !row.withheld &&
              !row.notStarted && (
                <NarrativeSkeleton lines={2} label={`Generating insight for ${row.assessmentName}`} />
              )
            )}
            {row.statusNote && <p className="mq-status-note">{row.statusNote}</p>}
          </li>
        ))}
      </ul>
    </article>
  );
}

/**
 * Candidate Assessment Report: the single layout used for the on-screen
 * preview, browser print, and the exported PDF, so they can never drift.
 * Styles are embedded so SVG capture does not depend on Tailwind (oklch
 * colors break rasterization).
 *
 * Pagination contract (shared by print CSS and the PDF paginator):
 * - `data-pdf-block` elements are kept whole when they fit on one page.
 * - `data-pdf-row` elements are safe cut points inside oversized blocks.
 * - `data-pdf-footer` is repeated at the bottom of every page.
 *
 * @param {{
 *   data: Record<string, any> | null | undefined,
 *   logoSrc?: string | null,
 *   narrativeLoading?: boolean,
 *   narrativeStatus?: 'generating' | 'ready' | 'failed' | 'stalled' | null,
 *   synthesisCapped?: boolean,
 *   onRetryNarrative?: () => void,
 *   retryingNarrative?: boolean,
 *   retryNarrativeError?: string | null,
 * }} props
 *   `logoSrc` overrides the client logo URL (PDF export passes an inlined data URL).
 *   `narrativeLoading` shows shimmer placeholders for AI sections still generating.
 *   `narrativeStatus` `stalled` / `failed` shows an on-screen Retry notice.
 */
export default function MindQReport({
  data,
  logoSrc,
  narrativeLoading = false,
  narrativeStatus = null,
  synthesisCapped = false,
  onRetryNarrative,
  retryingNarrative = false,
  retryNarrativeError = null,
}) {
  if (!data) return null;
  const vm = toViewModel(data);
  const logo = safeLogoUrl(logoSrc ?? data.company_logo_url);
  const [firstGroup, ...restGroups] = vm.groups;

  return (
    <div className="mindq-report font-['Poppins']">
      <style data-report-fonts>{REPORT_FONT_FACE_CSS}</style>
      <style>{REPORT_CSS}</style>

      <div className="mq-print-frame">
        <div className="mq-print-body">
          {/* Page 1 is kept as one unit so the overview never splits. */}
          <div className={`mq-first-page ${KEEP_TOGETHER}`} data-pdf-block>
            <header className="mq-header">
              <div className="mq-header-top">
                <MindQBrandMark size={32} />
                <div className="mq-client">
                  {logo ? (
                    <img
                      className="mq-logo"
                      src={logo}
                      alt={`${vm.companyName || 'Client'} logo`}
                    />
                  ) : (
                    <div className="mq-logo-fallback" aria-hidden="true">
                      {(vm.companyName || 'C').charAt(0).toUpperCase()}
                    </div>
                  )}
                  {vm.companyName && <p className="mq-client-name">{vm.companyName}</p>}
                </div>
              </div>
              <p className="mq-eyebrow">{REPORT_TITLE}</p>
              <h1 className="mq-title">{vm.candidateName}</h1>
              <dl className="mq-meta-grid">
                <div>
                  <dt>Target role</dt>
                  <dd>{vm.targetRole}</dd>
                </div>
                <div>
                  <dt>Email</dt>
                  <dd className="mq-break">{vm.candidateEmail}</dd>
                </div>
                <div>
                  <dt>Assessments completed</dt>
                  {vm.showCompletionRatio ? (
                    <dd>
                      {vm.totalCompleted} / {vm.totalAssessments}
                    </dd>
                  ) : (
                    <dd>{vm.totalCompleted}</dd>
                  )}
                </div>
              </dl>
            </header>

            {vm.scoreCards.length > 0 && (
              <section
                className="mq-dashboard"
                aria-label="Category scores"
                style={{ '--mq-dash-cols': String(vm.scoreCards.length) }}
              >
                {vm.scoreCards.map(({ category, average }) => (
                  <div key={category} className="mq-dash-card">
                    <p className="mq-dash-label">{category}</p>
                    <p className="mq-dash-value">{formatScore(average)}</p>
                  </div>
                ))}
              </section>
            )}

            <section className="mq-card summary-box">
              <h2>Executive Summary</h2>
              {vm.summary ? (
                <p className="mq-summary">{vm.summary}</p>
              ) : narrativeLoading ? (
                <NarrativeSkeleton lines={5} label="Generating executive summary" />
              ) : (
                <SynthesisFallback status={vm.synthesisStatus} withheld={vm.scoresWithheld} />
              )}
            </section>

            <section className="mq-card mq-responsible-use" aria-label="Responsible use">
              <p className="mq-responsible-use-text">{RESPONSIBLE_USE_STATEMENT}</p>
            </section>
          </div>

          {(narrativeStatus === 'stalled' || narrativeStatus === 'failed') &&
            (onRetryNarrative || synthesisCapped) && (
              <NarrativeStatusNotice
                status={narrativeStatus}
                capped={synthesisCapped}
                onRetry={onRetryNarrative}
                retrying={retryingNarrative}
                error={retryNarrativeError}
              />
            )}

          <section className="mq-section competency-section" aria-label="Competency Breakdown">
            {firstGroup ? (
              <>
                {/* Title travels with the first group so it is never orphaned at a page end. */}
                <div className={KEEP_TOGETHER} data-pdf-block>
                  <h2 className="mq-section-title">Competency Breakdown</h2>
                  <CategoryBreakdown group={firstGroup} narrativeLoading={narrativeLoading} />
                </div>
                {restGroups.map((group) => (
                  <CategoryBreakdown
                    key={group.category}
                    group={group}
                    narrativeLoading={narrativeLoading}
                  />
                ))}
              </>
            ) : (
              <div className={KEEP_TOGETHER} data-pdf-block>
                <h2 className="mq-section-title">Competency Breakdown</h2>
                {narrativeLoading ? (
                  <NarrativeSkeleton lines={4} label="Generating competency breakdown" />
                ) : (
                  <p className="mq-fallback">Competency scores are not available yet.</p>
                )}
              </div>
            )}
          </section>

          <section className={`mq-strengths-risks list-section ${KEEP_TOGETHER}`} data-pdf-block>
            <div className="mq-sr-col mq-sr-strengths strengths-block">
              <h2>Strengths</h2>
              {vm.strengths.length === 0 && narrativeLoading ? (
                <NarrativeSkeleton lines={3} label="Generating strengths" />
              ) : vm.strengths.length === 0 ? (
                <p className="mq-fallback">No strengths recorded yet.</p>
              ) : (
                <ul>
                  {vm.strengths.map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              )}
            </div>
            <div className="mq-sr-col mq-sr-risks areas-block">
              <h2>Areas to explore</h2>
              {vm.risks.length === 0 && narrativeLoading ? (
                <NarrativeSkeleton lines={3} label="Generating areas to explore" />
              ) : vm.risks.length === 0 ? (
                <p className="mq-fallback">No areas to explore recorded yet.</p>
              ) : (
                <ul>
                  {vm.risks.map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              )}
            </div>
          </section>

          {vm.customs.length > 0 && (
            <section className="mq-section">
              <h2 className={`mq-section-title ${KEEP_TOGETHER}`} data-pdf-block>
                Granular Technical Assessment
              </h2>
              <div className="mq-q-stack">
                {vm.customs.map((q, index) => {
                  const score = asNumber(q.score);
                  const status = String(q.ai_eval_status || '').toLowerCase();
                  const evaluation =
                    typeof q.ai_evaluation === 'string' && q.ai_evaluation.trim()
                      ? q.ai_evaluation.trim()
                      : null;
                  const showFallback = !evaluation || status === 'failed';
                  const scorecard = asList(q.scorecard);
                  const answer =
                    q.response_summary != null && String(q.response_summary).trim()
                      ? String(q.response_summary).trim()
                      : null;

                  return (
                    <article
                      key={String(q.id || index)}
                      className={`mq-q-card ${KEEP_TOGETHER}`}
                      data-pdf-block
                    >
                      <div className="mq-q-top">
                        <p className="mq-q-index">Question {index + 1}</p>
                        {score != null && (
                          <span className="mq-score-badge">{formatScore(score)}</span>
                        )}
                      </div>
                      <h3 className="mq-q-prompt">{String(q.prompt || 'Untitled question')}</h3>
                      {q.evaluated_competency && (
                        <p className="mq-chip">{String(q.evaluated_competency)}</p>
                      )}
                      {answer && (
                        <blockquote className="mq-answer">
                          <p className="mq-answer-label">Candidate answer</p>
                          <pre>{answer}</pre>
                        </blockquote>
                      )}
                      <div className="mq-eval-box">
                        <p className="mq-eval-label">Evaluation / Feedback</p>
                        {showFallback ? (
                          <p className="mq-fallback">
                            Evaluation pending or unavailable for this item.
                          </p>
                        ) : (
                          <p className="mq-eval-text">{evaluation}</p>
                        )}
                        {!showFallback && scorecard.length > 0 && (
                          <ul className="mq-scorecard">
                            {scorecard.map((bullet) => (
                              <li key={bullet}>{bullet}</li>
                            ))}
                          </ul>
                        )}
                      </div>
                    </article>
                  );
                })}
              </div>
            </section>
          )}
        </div>
        {/* Print-only spacer — stripped from PDF rasterization; empty so print engines emit no glyphs. */}
        <div className="mq-print-footer-space" data-pdf-print-only aria-hidden="true">
          <div className="mq-print-footer-spacer" data-pdf-print-only />
        </div>
      </div>

      <footer className="mq-footer" data-pdf-footer>
        <MindQBrandMark />
        <div className="mq-footer-notes">
          <p className="mq-footer-text">
            {FOOTER_NOTICE_PREFIX}
            <span className="mq-entity">{FOOTER_ENTITY}</span>
            {FOOTER_NOTICE_SUFFIX}
          </p>
          <p className="mq-footer-text mq-footer-disclaimer">{FIT_DISCLAIMER}</p>
        </div>
      </footer>
    </div>
  );
}
