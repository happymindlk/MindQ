import React from 'react';
import MindQBrandMark, { MindQIconMark } from './mindq-brand-mark';
import {
  ALIGNMENT_DISPLAY,
  ALIGNMENT_LABEL_NOTE,
  CATEGORY_ORDER,
  CONFIDENCE_DISPLAY,
  FIT_DISCLAIMER,
  FOOTER_ENTITY,
  FOOTER_NOTICE_PREFIX,
  FOOTER_NOTICE_SUFFIX,
  COVERAGE_NOTE,
  IMPORTANCE_DISPLAY,
  INTERVIEW_FOCUS_EMPTY,
  INTERVIEW_NOTE,
  REPORT_TITLE,
  RESPONSIBLE_USE_STATEMENT,
  ROLE_ALIGNMENT_EMPTY,
  SECTION_TITLES,
  TIER_LABELS,
} from './report-copy';
import { REPORT_FONT_FACE_CSS } from './report-fonts';
import { PREPARING_INSIGHTS_COPY } from './report-readiness';
import { safeLogoUrl } from './report-logo';
import {
  DotListSection,
  HeldSection,
  InterviewFocusCards,
  PriorityCoverageList,
  SectionTitle,
} from './report-sections';
import { toInterviewFocus, toPriorityCoverage } from './report-v6-data';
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

/** A bare number (or percentage) is never printed next to a bar. */
const NUMERIC_ONLY = /^-?\d+(?:\.\d+)?\s*%?$/;

/**
 * Text on the right of a result bar: the band, preceded by a descriptive
 * display value (a count such as "2 of 3" or an interpersonal style name).
 * Never a percentage or an average (design guide: "band text on the right").
 *
 * @param {BreakdownRow} row
 * @returns {string}
 */
function formatRowValue(row) {
  const parts = [];
  if (row.displayScore && !NUMERIC_ONLY.test(row.displayScore)) parts.push(row.displayScore);
  if (row.band) parts.push(row.band);
  return parts.join(' · ');
}

/** Gradient bar; its length is the only visual cue for the score. */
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
      <p className="mq-fallback">
        An executive summary is not available for this report. All scores below are complete.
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
        Competency insights are still being prepared and are added to this report automatically
        once ready.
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

/** Calm on-screen caption above narrative placeholders. */
function PreparingCaption() {
  return <p className="mq-preparing">{PREPARING_INSIGHTS_COPY}</p>;
}

const SKELETON_LINE_WIDTHS = ['100%', '96%', '92%', '88%', '64%'];

/**
 * Shimmer placeholder for narrative insights still being prepared.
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
 * @typedef {{ category: string, assessmentName: string, score: number | null, displayScore: string | null, band: string | null, scoreKind: string | null, summary: string, subscaleNotes?: string[], subscales: SubscaleRow[], timedOut: boolean, notStarted: boolean, withheld: boolean, statusLabel: string | null, statusNote: string | null }} BreakdownRow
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
        // v6: performance_summary and role_relevance print as one paragraph;
        // trait modules show facet bars plus subscale notes instead.
        summary:
          subscales.length > 0
            ? ''
            : [item.performance_summary, item.role_relevance]
                .map((part) => String(part || '').trim())
                .filter(Boolean)
                .join(' '),
        subscaleNotes:
          subscales.length > 0 && Array.isArray(item.subscale_notes)
            ? item.subscale_notes
                .map((note) => String((note && typeof note === 'object' ? note.note : note) || '').trim())
                .filter(Boolean)
            : [],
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

const IMPORTANCE_RANK = { critical: 0, important: 1, helpful: 2 };

/**
 * @typedef {{ key: string, label: string, importance: string, importanceLabel: string, alignment: string, alignmentLabel: string, confidenceLabel: string, evidence: string }} RoleAlignmentRow
 */

/**
 * Role-alignment rows, Critical first. Display labels are printed by code,
 * never taken from narrative prose.
 *
 * @param {unknown} raw
 * @returns {RoleAlignmentRow[]}
 */
function toRoleAlignment(raw) {
  if (!Array.isArray(raw)) return [];
  return raw
    .map((item) => {
      if (!item || typeof item !== 'object') return null;
      const label = String(item.capability_label || '').trim();
      const alignment = String(item.alignment || '').trim();
      if (!label || !(alignment in ALIGNMENT_DISPLAY)) return null;
      const importance = String(item.importance || '').trim().toLowerCase();
      const confidence = String(item.confidence || '').trim().toLowerCase();
      return {
        key: String(item.capability_key || label),
        label,
        importance,
        importanceLabel: IMPORTANCE_DISPLAY[importance] ?? '',
        alignment,
        alignmentLabel: ALIGNMENT_DISPLAY[alignment],
        confidenceLabel: CONFIDENCE_DISPLAY[confidence] ?? '',
        evidence: String(item.evidence || '').trim(),
      };
    })
    .filter(Boolean)
    .map((row, index) => ({ row, index }))
    .sort(
      (a, b) =>
        (IMPORTANCE_RANK[a.row.importance] ?? 3) - (IMPORTANCE_RANK[b.row.importance] ?? 3) ||
        a.index - b.index,
    )
    .map(({ row }) => row);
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
  const text = (value) => (typeof value === 'string' && value.trim() ? value.trim() : null);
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

  const reportTier = data.report_tier === 'essentials' ? 'essentials' : 'full';
  const full = reportTier === 'full';
  const heldSections = new Set(Array.isArray(data.held_sections) ? data.held_sections : []);

  return {
    reportTier,
    heldSections,
    companyName: String(data.company_name || '').trim(),
    candidateName: String(data.candidate_full_name || 'Candidate'),
    candidateEmail: String(data.candidate_email || '—'),
    targetRole: data.target_role ? String(data.target_role) : '—',
    totalCompleted,
    totalAssessments,
    showCompletionRatio: partial && totalAssessments > 0,
    scoresWithheld,
    scoreCards: [],
    headline: text(data.headline),
    takeaways: asList(data.key_takeaways).slice(0, 3),
    summary: text(data.executive_summary),
    priorityCoverage: toPriorityCoverage(data.priority_coverage),
    roleAlignment: full ? toRoleAlignment(data.role_alignment) : [],
    synthesisStatus: typeof data.synthesis_status === 'string' ? data.synthesis_status : 'pending',
    strengths: asList(data.strengths),
    risks: asList(data.areas_to_explore),
    workEnvironment: full ? asList(data.work_environment_notes) : [],
    interviewFocus: toInterviewFocus(data.interview_focus_areas),
    supportSuggestions: full ? asList(data.support_suggestions) : [],
    verifySeparately: asList(data.verify_separately),
    reliabilityNotes: asList(data.reliability_notes),
    groups: groupByCategory(breakdown, averages, toCategorySummaries(data.category_summaries)),
    customs: Array.isArray(data.custom_questions) ? data.custom_questions : [],
  };
}

/**
 * @param {{ items: string[], loading: boolean, label: string, empty?: string | null, lines?: number }} props
 */
function NarrativeList({ items, loading, label, empty = null, lines = 3 }) {
  if (items.length > 0) {
    return (
      <ul className="mq-list">
        {items.map((item) => (
          <li key={item}>{item}</li>
        ))}
      </ul>
    );
  }
  if (loading) return <NarrativeSkeleton lines={lines} label={label} />;
  return empty ? <p className="mq-fallback">{empty}</p> : null;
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
        {group.rows.map((row, index) => {
          const value = formatRowValue(row);
          return (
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
                {value ? <span className="mq-score-value">{value}</span> : <span />}
              </div>
              {row.subscales.length > 0 && (
                <ul className="mq-subscales subscale-group">
                  {row.subscales.map((facet) => (
                    <li key={facet.name} className="mq-subscale-row">
                      <span>{facet.name}</span>
                      {facet.positionPct != null ? <ScoreBar score={facet.positionPct} /> : <span />}
                      {facet.band ? <span className="mq-subscale-value">{facet.band}</span> : <span />}
                    </li>
                  ))}
                </ul>
              )}
              {(row.subscaleNotes || []).map((note) => (
                <p key={note} className="mq-subscale-note">
                  {note}
                </p>
              ))}
              {row.summary ? (
                <p className="mq-score-summary">{row.summary}</p>
              ) : (
                narrativeLoading &&
                !row.withheld &&
                !row.notStarted && (
                  <NarrativeSkeleton lines={2} label={`Preparing insight for ${row.assessmentName}`} />
                )
              )}
              {row.statusNote && <p className="mq-status-note">{row.statusNote}</p>}
            </li>
          );
        })}
      </ul>
    </article>
  );
}

/** @param {{ rows: RoleAlignmentRow[] }} props */
function RoleAlignmentTable({ rows }) {
  return (
    <table className="mq-align-table">
      <colgroup>
        <col className="mq-align-col-capability" />
        <col className="mq-align-col-importance" />
        <col className="mq-align-col-result" />
        <col className="mq-align-col-evidence" />
      </colgroup>
      <thead>
        <tr>
          <th scope="col">Capability</th>
          <th scope="col">Importance</th>
          <th scope="col">What the results show</th>
          <th scope="col">Evidence</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.key} className="mq-align-row">
            <th scope="row" className="mq-align-capability">
              {row.label}
            </th>
            <td className="mq-align-importance">{row.importanceLabel}</td>
            <td className="mq-align-result">
              <span className={`mq-align-label mq-align-${row.alignment}`}>{row.alignmentLabel}</span>
              {row.confidenceLabel && <span className="mq-align-confidence">{row.confidenceLabel}</span>}
            </td>
            <td className="mq-align-evidence">{row.evidence}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/**
 * Candidate Assessment Report: the single layout used for the on-screen
 * preview and browser print. `backend/app/templates/report.html` mirrors it
 * section for section for the downloaded PDF.
 *
 * Order (prompt v6 section 7, Essentials and Full layout designs):
 * - Header with the tier pill, headline callout, three takeaway cards,
 *   executive summary.
 * - Essentials: priority coverage + coverage note. Full: role alignment table
 *   + label note.
 * - Results by assessment (gradient bars, band text, never a percentage),
 *   technical detail, strengths and areas to explore side by side.
 * - Full: work environment notes. Both: interview focus cards + interview
 *   note. Full: support suggestions. Both: verify separately, reliability
 *   notes, responsible use.
 * - Footer on every printed page: Q icon and the two fixed notices.
 *
 * @param {{
 *   data: Record<string, any> | null | undefined,
 *   logoSrc?: string | null,
 *   narrativeLoading?: boolean,
 * }} props
 *   `logoSrc` overrides the client logo URL (PDF export passes an inlined data URL).
 *   `narrativeLoading` shows calm shimmer placeholders for insights still being
 *   prepared (on-screen only; print hides the caption).
 */
export default function MindQReport({ data, logoSrc, narrativeLoading = false }) {
  if (!data) return null;
  const vm = toViewModel(data);
  const logo = safeLogoUrl(logoSrc ?? data.company_logo_url);
  const [firstGroup, ...restGroups] = vm.groups;
  const essentials = vm.reportTier === 'essentials';
  const held = (key) => vm.heldSections.has(key);
  // v6 section 7: Essentials shows Priority coverage and no Role alignment;
  // Full shows Role alignment (coverage folded in).
  const showPriorityCoverage =
    essentials &&
    !vm.scoresWithheld &&
    (vm.priorityCoverage.length > 0 || held('priority_coverage'));
  const showRoleAlignment = !essentials && !vm.scoresWithheld;
  const showInterviewFocus = !vm.scoresWithheld;

  return (
    <div className="mindq-report">
      <style data-report-fonts>{REPORT_FONT_FACE_CSS}</style>
      <style>{REPORT_CSS}</style>

      <div className="mq-topbar" aria-hidden="true" />

      <div className="mq-print-frame">
        {/* Print-only spacers: a CSS table header / footer repeats on every printed page. */}
        <div className="mq-print-header-space" data-pdf-print-only aria-hidden="true">
          <div className="mq-print-header-spacer" data-pdf-print-only />
        </div>
        <div className="mq-print-body">
          {/* ───────────── Page 1 ───────────── */}
          <div className={`mq-first-page ${KEEP_TOGETHER}`} data-pdf-block>
            <header className="mq-header">
              <div className="mq-header-top">
                <MindQBrandMark size={34} />
                <div className="mq-client">
                  {vm.companyName && <p className="mq-client-name">{vm.companyName}</p>}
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
                </div>
              </div>
              <p className="mq-eyebrow-row">
                <span className="mq-eyebrow">{REPORT_TITLE}</span>
                <span className="mq-tier-pill">{TIER_LABELS[vm.reportTier]}</span>
              </p>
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

            {vm.headline ? (
              <p className="mq-headline">{vm.headline}</p>
            ) : (
              narrativeLoading && (
                <div className="mq-headline mq-headline-loading">
                  <NarrativeSkeleton lines={2} label="Preparing headline" />
                </div>
              )
            )}

            {vm.takeaways.length > 0 ? (
              <section className="mq-takeaways" aria-label={SECTION_TITLES.takeaways}>
                {vm.takeaways.map((item, index) => (
                  <div key={item} className="mq-takeaway-card">
                    <span className="mq-takeaway-index">{String(index + 1).padStart(2, '0')}</span>
                    <p>{item}</p>
                  </div>
                ))}
              </section>
            ) : (
              narrativeLoading && (
                <section className="mq-takeaways" aria-label={SECTION_TITLES.takeaways}>
                  {[1, 2, 3].map((n) => (
                    <div key={n} className="mq-takeaway-card">
                      <NarrativeSkeleton lines={3} label={`Preparing key takeaway ${n}`} />
                    </div>
                  ))}
                </section>
              )
            )}

            <section className="mq-block summary-box" aria-label={SECTION_TITLES.summary}>
              <SectionTitle>{SECTION_TITLES.summary}</SectionTitle>
              {held('executive_summary') ? (
                <HeldSection />
              ) : vm.summary ? (
                <p className="mq-summary">{vm.summary}</p>
              ) : narrativeLoading ? (
                <NarrativeSkeleton lines={5} label="Preparing executive summary" />
              ) : (
                <SynthesisFallback status={vm.synthesisStatus} withheld={vm.scoresWithheld} />
              )}
            </section>
          </div>

          {showPriorityCoverage && (
            <section
              className="mq-block mq-priority-coverage"
              aria-label={SECTION_TITLES.priorityCoverage}
            >
              <SectionTitle className={KEEP_TOGETHER}>
                {SECTION_TITLES.priorityCoverage}
              </SectionTitle>
              {held('priority_coverage') ? (
                <HeldSection />
              ) : (
                <PriorityCoverageList rows={vm.priorityCoverage} />
              )}
              <p className={`mq-note mq-coverage-note ${KEEP_TOGETHER}`}>{COVERAGE_NOTE}</p>
            </section>
          )}

          {showRoleAlignment && (
            <section
              className="mq-block mq-role-alignment"
              aria-label={SECTION_TITLES.roleAlignment}
            >
              <div className={KEEP_TOGETHER} data-pdf-block>
                <SectionTitle>{SECTION_TITLES.roleAlignment}</SectionTitle>
                {held('role_alignment') && <HeldSection />}
                {!held('role_alignment') &&
                  vm.roleAlignment.length === 0 &&
                  (narrativeLoading ? (
                    <NarrativeSkeleton lines={4} label="Preparing role alignment" />
                  ) : (
                    <p className="mq-fallback">{ROLE_ALIGNMENT_EMPTY}</p>
                  ))}
              </div>
              {vm.roleAlignment.length > 0 && <RoleAlignmentTable rows={vm.roleAlignment} />}
              <p className={`mq-note mq-label-note ${KEEP_TOGETHER}`}>{ALIGNMENT_LABEL_NOTE}</p>
            </section>
          )}

          {/* ───────────── Page 2 onward ───────────── */}
          <section
            className="mq-section mq-results competency-section"
            aria-label={SECTION_TITLES.results}
          >
            {firstGroup ? (
              <>
                {/* Title travels with the first group so it is never orphaned at a page end. */}
                <div className={KEEP_TOGETHER} data-pdf-block>
                  <SectionTitle>{SECTION_TITLES.results}</SectionTitle>
                  {(held('competency_breakdown') || held('category_summaries')) && <HeldSection />}
                  {narrativeLoading && <PreparingCaption />}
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
                <SectionTitle>{SECTION_TITLES.results}</SectionTitle>
                {narrativeLoading ? (
                  <>
                    <PreparingCaption />
                    <NarrativeSkeleton lines={4} label="Preparing competency breakdown" />
                  </>
                ) : (
                  <p className="mq-fallback">Competency scores are not available yet.</p>
                )}
              </div>
            )}
          </section>

          {vm.customs.length > 0 && (
            <section className="mq-section" aria-label={SECTION_TITLES.technical}>
              <SectionTitle className={KEEP_TOGETHER}>{SECTION_TITLES.technical}</SectionTitle>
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

          <section className={`mq-strengths-risks list-section ${KEEP_TOGETHER}`} data-pdf-block>
            {narrativeLoading && (vm.strengths.length === 0 || vm.risks.length === 0) && (
              <PreparingCaption />
            )}
            <div className="mq-sr-col mq-sr-strengths strengths-block">
              <SectionTitle>{SECTION_TITLES.strengths}</SectionTitle>
              {held('strengths') ? (
                <HeldSection />
              ) : (
                <NarrativeList
                  items={vm.strengths}
                  loading={narrativeLoading}
                  label="Preparing strengths"
                  empty="No strengths recorded yet."
                />
              )}
            </div>
            <div className="mq-sr-col mq-sr-risks areas-block">
              <SectionTitle>{SECTION_TITLES.areas}</SectionTitle>
              {held('areas_to_explore') ? (
                <HeldSection />
              ) : (
                <NarrativeList
                  items={vm.risks}
                  loading={narrativeLoading}
                  label="Preparing areas to explore"
                  empty="No areas to explore recorded yet."
                />
              )}
            </div>
          </section>

          <DotListSection
            title={SECTION_TITLES.workEnvironment}
            items={vm.workEnvironment}
            held={!essentials && held('work_environment_notes')}
            className="mq-work-environment"
          />

          {showInterviewFocus && (
            <section className="mq-section mq-interview-focus" aria-label={SECTION_TITLES.interviewFocus}>
              <SectionTitle className={KEEP_TOGETHER}>
                {SECTION_TITLES.interviewFocus}
              </SectionTitle>
              {held('interview_focus_areas') ? (
                <HeldSection />
              ) : vm.interviewFocus.length > 0 ? (
                <InterviewFocusCards items={vm.interviewFocus} />
              ) : narrativeLoading ? (
                <NarrativeSkeleton lines={4} label="Preparing interview focus areas" />
              ) : (
                <p className="mq-fallback">{INTERVIEW_FOCUS_EMPTY}</p>
              )}
              <p className={`mq-note mq-interview-note ${KEEP_TOGETHER}`}>{INTERVIEW_NOTE}</p>
            </section>
          )}

          <DotListSection
            title={SECTION_TITLES.supportSuggestions}
            items={vm.supportSuggestions}
            held={!essentials && held('support_suggestions')}
            className="mq-support"
          />

          <DotListSection
            title={SECTION_TITLES.verifySeparately}
            items={vm.verifySeparately}
            held={held('verify_separately')}
            className="mq-verify"
          />

          <DotListSection
            title={SECTION_TITLES.reliabilityNotes}
            items={vm.reliabilityNotes}
            held={held('reliability_notes')}
            className="mq-reliability"
          />

          <section
            className={`mq-responsible-use ${KEEP_TOGETHER}`}
            aria-label={SECTION_TITLES.responsibleUse}
            data-pdf-block
          >
            <SectionTitle>{SECTION_TITLES.responsibleUse}</SectionTitle>
            <p className="mq-responsible-use-text">{RESPONSIBLE_USE_STATEMENT}</p>
          </section>
        </div>
        <div className="mq-print-footer-space" data-pdf-print-only aria-hidden="true">
          <div className="mq-print-footer-spacer" data-pdf-print-only />
        </div>
      </div>

      <footer className="mq-footer" data-pdf-footer>
        <MindQIconMark />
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
