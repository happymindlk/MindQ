/**
 * Report styles, following docs/MindQ_Report_Design_Guide.md and the v6
 * Essentials / Full layout designs (docs/MindQ_Report_Prompt_v6.md section 7).
 * `backend/app/templates/report.html` carries the same palette and type scale
 * for the WeasyPrint PDF; change both together.
 */

/** Side margin of the A4 page (design guide: 16 mm). */
export const REPORT_MARGIN_MM = 16;
/** A4 sheet, portrait (ISO 216). */
export const A4_WIDTH_MM = 210;
export const A4_HEIGHT_MM = 297;
/** Printable content width (A4 210mm minus the two side margins). */
export const REPORT_WIDTH_MM = A4_WIDTH_MM - REPORT_MARGIN_MM * 2;

const TOP_BAR_MM = 4;
const PRINT_HEADER_HEIGHT_MM = 14;
const PRINT_FOOTER_HEIGHT_MM = 26;

/** Brand palette (sampled from the logo gradient). */
export const REPORT_COLORS = Object.freeze({
  violet: '#7449E0',
  orchid: '#B563B5',
  coral: '#FB7D8B',
  ink: '#1F1B3A',
  body: '#3D3A55',
  muted: '#6E6A86',
  line: '#E7E3F3',
  violetTint: '#F5F2FD',
  coralTint: '#FFF1F3',
  alignStrong: '#5B33C9',
  alignPartly: '#8F6BEB',
  alignLess: '#E4DCF8',
});

const C = REPORT_COLORS;
const GRADIENT = `linear-gradient(90deg, ${C.violet} 0%, ${C.coral} 100%)`;

const REPORT_FONT_STACK =
  '"MindQ Report Sans", "Bricolage Grotesque", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';
const REPORT_DISPLAY_STACK =
  '"MindQ Report Display", "MindQ Report Sans", "Bricolage Grotesque", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';

export const REPORT_CSS = `
.mindq-report {
  box-sizing: border-box;
  width: ${REPORT_WIDTH_MM}mm;
  max-width: ${REPORT_WIDTH_MM}mm;
  margin: 0 auto;
  padding: 0 0 24px;
  background: #ffffff;
  color: ${C.body};
  font-family: ${REPORT_FONT_STACK};
  font-size: 10.5pt;
  line-height: 1.5;
  text-align: left;
  overflow-wrap: break-word;
}
.mindq-report img { max-width: 100%; }
.mindq-report *, .mindq-report *::before, .mindq-report *::after { box-sizing: border-box; }
.mindq-report h1, .mindq-report h2, .mindq-report h3, .mindq-report p { margin: 0; }

/* 4 mm brand gradient across the top of the sheet (every printed page). */
.mq-topbar {
  height: ${TOP_BAR_MM}mm;
  margin: 0 -${REPORT_MARGIN_MM}mm 8mm;
  background: ${GRADIENT};
}

/* ── Header ───────────────────────────────────────────── */
.mq-header { margin-bottom: 16px; }
.mq-header-top {
  display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 20px;
}
.mq-client { display: flex; align-items: center; gap: 8px; min-width: 0; }
.mq-client-name {
  max-width: 200px; font-size: 9pt; font-weight: 600; color: ${C.muted}; text-align: right;
  overflow-wrap: anywhere;
}
.mq-logo {
  width: 44px; height: 44px; object-fit: contain;
  border: 1px solid ${C.line}; border-radius: 8px; background: #ffffff; padding: 4px;
}
.mq-logo-fallback {
  width: 44px; height: 44px; border-radius: 8px; background: ${C.violetTint}; color: ${C.alignStrong};
  display: flex; align-items: center; justify-content: center; font-size: 18px; font-weight: 700;
}
.mq-eyebrow {
  margin-bottom: 2px; font-size: 8pt; letter-spacing: 0.14em; text-transform: uppercase;
  color: ${C.violet}; font-weight: 700;
  font-family: ${REPORT_DISPLAY_STACK};
}
.mq-title {
  margin-bottom: 12px !important; font-size: 24pt; font-weight: 700; color: ${C.ink}; line-height: 1.15;
  font-family: ${REPORT_DISPLAY_STACK};
}
.mq-meta-grid {
  display: grid; grid-template-columns: 1fr 1.4fr 1fr; gap: 8px 24px; margin: 0;
  padding: 10px 0; border-top: 1px solid ${C.line}; border-bottom: 1px solid ${C.line};
}
.mq-meta-grid dt {
  margin: 0; font-size: 7.5pt; text-transform: uppercase; letter-spacing: 0.1em; color: ${C.muted};
}
.mq-meta-grid dd { margin: 2px 0 0; font-weight: 600; color: ${C.ink}; }
.mq-break { word-break: break-all; }

/* ── Page 1 narrative ─────────────────────────────────── */
.mq-headline {
  margin: 0 0 14px !important; padding: 12px 16px; border-radius: 8px;
  background: ${C.violetTint}; border-left: 3px solid ${C.violet};
  color: ${C.ink}; font-size: 12pt; font-weight: 600; line-height: 1.4;
  font-family: ${REPORT_DISPLAY_STACK};
}
.mq-takeaways {
  display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin-bottom: 18px;
}
.mq-takeaway-card {
  border: 1px solid ${C.line}; border-radius: 8px; padding: 10px 12px; background: #ffffff;
  font-size: 9.5pt; line-height: 1.45; color: ${C.body};
}
.mq-takeaway-index {
  display: block; margin-bottom: 4px; font-size: 8pt; font-weight: 700; letter-spacing: 0.08em;
  color: ${C.violet};
}

.mq-block, .mq-section { margin-bottom: 18px; }
.mq-section-title {
  display: flex; align-items: center; gap: 8px;
  margin-bottom: 10px; font-size: 11pt; letter-spacing: 0.12em; text-transform: uppercase;
  color: ${C.ink}; font-weight: 700;
  font-family: ${REPORT_DISPLAY_STACK};
}
.mq-section-title::before {
  content: ''; display: inline-block; flex-shrink: 0; width: 14px; height: 4px; border-radius: 2px;
  background: ${GRADIENT};
}
.mq-summary { white-space: pre-wrap; color: ${C.body}; }
.mq-fallback { color: ${C.muted}; font-style: italic; }

/* ── Role alignment ───────────────────────────────────── */
.mq-align-table { width: 100%; border-collapse: collapse; font-size: 9.5pt; table-layout: fixed; }
.mq-align-table th, .mq-align-table td {
  padding: 8px 8px 8px 0; text-align: left; vertical-align: top; border-bottom: 1px solid ${C.line};
}
.mq-align-table thead th {
  padding-top: 0; font-size: 7pt; font-weight: 600; letter-spacing: 0.06em; text-transform: uppercase;
  color: ${C.muted}; white-space: nowrap;
}
/* Column widths from the layout PDF, set on <col> so fixed layout uses them. */
.mq-align-col-capability { width: 30%; }
.mq-align-col-importance { width: 11%; }
.mq-align-col-result { width: 24%; }
.mq-align-col-evidence { width: 35%; }
.mq-align-table th, .mq-align-table td { overflow-wrap: break-word; }
.mq-align-capability { color: ${C.ink}; font-weight: 600; }
.mq-align-importance { color: ${C.muted}; }
.mq-align-evidence { color: ${C.body}; }
.mq-align-row { break-inside: avoid; page-break-inside: avoid; }
/* Wraps inside its column: "Results show less alignment" is wider than the column. */
.mq-align-label {
  display: inline-block; max-width: 100%; box-sizing: border-box; padding: 3px 9px; border-radius: 10px;
  font-size: 8.5pt; line-height: 1.35; font-weight: 600; white-space: normal; overflow-wrap: break-word;
  border: 1px solid transparent;
}
.mq-align-results_strongly_align { background: ${C.alignStrong}; color: #ffffff; }
.mq-align-results_partly_align { background: ${C.alignPartly}; color: #ffffff; }
.mq-align-results_show_less_alignment { background: ${C.alignLess}; color: ${C.alignStrong}; }
.mq-align-not_assessed { background: #ffffff; color: ${C.muted}; border: 1px dashed #B9B5C9; }
.mq-align-confidence { display: block; margin-top: 4px; font-size: 8pt; color: ${C.muted}; }
.mq-label-note { margin-top: 8px !important; font-size: 8.5pt; color: ${C.muted}; }

/* ── v6: tier pill, notes, priority coverage ───── */
.mq-eyebrow-row { display: flex; align-items: center; gap: 10px; margin-bottom: 2px; }
.mq-eyebrow-row .mq-eyebrow { margin: 0; }
.mq-tier-pill {
  display: inline-block; padding: 2px 9px; border-radius: 999px; background: ${C.violetTint};
  color: ${C.alignStrong}; font-size: 7.5pt; font-weight: 700; letter-spacing: 0.1em; text-transform: uppercase;
}
.mq-note { margin-top: 8px !important; font-size: 8.5pt; color: ${C.muted}; font-style: italic; }
.mq-coverage-grid {
  list-style: none; margin: 0; padding: 0;
  display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 24px;
}
.mq-coverage-row {
  display: flex; align-items: center; justify-content: space-between; gap: 10px;
  padding: 8px 0; border-bottom: 1px solid ${C.line};
}
.mq-coverage-name { min-width: 0; }
.mq-coverage-label { color: ${C.ink}; font-weight: 600; font-size: 9.5pt; }
.mq-coverage-importance { margin-left: 6px; color: ${C.muted}; font-size: 8pt; }
.mq-pill {
  display: inline-block; flex-shrink: 0; padding: 2px 10px; border-radius: 999px; font-size: 8pt;
  font-weight: 600; white-space: nowrap; border: 1px solid transparent;
}
.mq-pill-assessed { background: ${C.alignLess}; color: ${C.alignStrong}; }
.mq-pill-not-assessed { background: #ffffff; color: ${C.muted}; border: 1px dashed #B9B5C9; }
.mq-subscale-note {
  margin: 6px 0 0 14px !important; padding-left: 10px; border-left: 3px solid ${C.alignLess};
  font-size: 8.8pt; color: ${C.body};
}

/* ── v6: interview focus cards and bullet sections ─────── */
.mq-ifa-stack { display: flex; flex-direction: column; gap: 12px; }
.mq-ifa-card { border: 1px solid ${C.line}; border-radius: 8px; padding: 14px 16px; background: #ffffff; }
.mq-ifa-top { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; margin-bottom: 6px; }
.mq-ifa-topic { font-size: 10.5pt; font-weight: 700; color: ${C.ink}; font-family: ${REPORT_DISPLAY_STACK}; }
.mq-ifa-index { font-size: 8pt; font-weight: 700; letter-spacing: 0.08em; color: ${C.violet}; }
.mq-ifa-link {
  display: inline-block; margin-bottom: 6px !important; padding: 2px 10px; border-radius: 999px;
  background: ${C.violetTint}; color: ${C.alignStrong}; font-size: 8pt; border: 1px solid transparent;
}
.mq-ifa-link-not-assessed { background: #ffffff; color: ${C.muted}; border: 1px dashed #B9B5C9; }
.mq-ifa-why { margin-bottom: 8px !important; font-size: 8.8pt; color: ${C.muted}; }
.mq-ifa-ask { padding: 8px 14px; border-radius: 6px; background: ${C.violetTint}; margin-bottom: 8px; }
.mq-ifa-ask-label {
  margin-bottom: 3px !important; font-size: 7.5pt; font-weight: 700; letter-spacing: 0.12em;
  text-transform: uppercase; color: ${C.violet};
}
.mq-ifa-question { font-size: 9.8pt; color: ${C.ink}; }
.mq-ifa-question + .mq-ifa-question { margin-top: 4px !important; }
.mq-ifa-listen { font-size: 9pt; color: ${C.body}; }
.mq-ifa-listen strong { color: ${C.ink}; }
.mq-dot-list { list-style: none; margin: 0; padding: 0; }
.mq-dot-list li { position: relative; margin-bottom: 5px; padding-left: 14px; color: ${C.body}; }
.mq-dot-list li::before {
  content: ''; position: absolute; left: 2px; top: 0.62em; width: 4px; height: 4px; border-radius: 50%;
  background: ${C.violet};
}

/* ── Skeletons (on-screen while insights are prepared) ─── */
.mq-skeleton { display: flex; flex-direction: column; gap: 8px; padding: 4px 0; }
.mq-skeleton-line {
  display: block; height: 12px; border-radius: 4px;
  background: linear-gradient(90deg, #efecf8 0%, #e2ddf2 40%, #efecf8 80%);
  background-size: 200% 100%;
  animation: mq-shimmer 1.4s ease-in-out infinite;
}
@keyframes mq-shimmer {
  from { background-position: 100% 0; }
  to { background-position: -100% 0; }
}
@media (prefers-reduced-motion: reduce) { .mq-skeleton-line { animation: none; } }
@media print { .mq-skeleton-line { animation: none; } }

.mq-preparing { margin: 0 0 8px; color: ${C.muted}; font-size: 9.5pt; line-height: 1.5; }
.mq-strengths-risks > .mq-preparing { grid-column: 1 / -1; margin: 0; }
@media print { .mq-preparing { display: none !important; } }

/* ── Results by assessment ────────────────────────────── */
.mq-group { padding: 0; }
.mq-group + .mq-group, .mq-section > div + .mq-group { margin-top: 18px; }
.mq-group-head { margin-bottom: 6px; padding-bottom: 4px; border-bottom: 1px solid ${C.line}; }
.mq-group-head h3 {
  font-size: 11pt; font-weight: 700; color: ${C.ink};
  font-family: ${REPORT_DISPLAY_STACK};
}
.mq-group-summary { margin-bottom: 8px !important; font-size: 9.5pt; line-height: 1.5; color: ${C.body}; }
.mq-score-list { list-style: none; margin: 0; padding: 0; }
.mq-score-item { padding: 8px 0; border-top: 1px solid #F3F1F9; }
.mq-score-item:first-child { border-top: 0; }
.mq-score-row {
  display: grid; grid-template-columns: minmax(0, 200px) 1fr minmax(0, 150px); align-items: center; gap: 14px;
}
.mq-score-name {
  display: flex; flex-direction: column; align-items: flex-start; gap: 4px;
  color: ${C.ink}; font-weight: 600; overflow-wrap: anywhere;
}
.mq-score-value {
  justify-self: end; text-align: right;
  color: ${C.alignStrong}; font-weight: 600; font-size: 9.5pt;
  hyphens: none; overflow-wrap: normal;
}
.mq-score-summary { margin-top: 4px !important; font-size: 9.5pt; color: ${C.body}; }
.mq-subscales { list-style: none; margin: 6px 0 0; padding: 0; }
.mq-subscale-row {
  display: grid;
  grid-template-columns: minmax(0, 186px) minmax(72px, 1fr) minmax(0, 150px);
  align-items: center; gap: 14px;
  padding: 3px 0 3px 14px; font-size: 9pt; color: ${C.body};
}
.mq-subscale-value { justify-self: end; text-align: right; color: ${C.muted}; font-weight: 600; }
.mq-bar-track {
  height: 8px; width: 100%; min-width: 72px; border-radius: 999px; background: ${C.line};
  overflow: hidden; position: relative;
}
.mq-bar-fill {
  display: block; height: 100%; min-height: 8px; border-radius: 999px; background: ${GRADIENT};
  max-width: 100%;
}
.mq-status-note { margin-top: 4px !important; font-size: 8.5pt; color: ${C.muted}; font-style: italic; }
.mq-timed-out-badge, .mq-not-started-badge {
  display: inline-flex; align-items: center;
  padding: 1px 8px; border-radius: 999px; font-size: 8pt; font-weight: 600;
}
.mq-timed-out-badge { background: ${C.alignLess}; color: ${C.alignStrong}; }
.mq-not-started-badge { background: #ffffff; color: ${C.muted}; border: 1px dashed #B9B5C9; }

/* ── Strengths / areas to explore ─────────────────────── */
.mq-strengths-risks, .list-section, .strengths-block, .areas-block, .competency-card {
  break-inside: avoid; page-break-inside: avoid;
}
.mq-strengths-risks { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-bottom: 18px; }
.mq-sr-col { border-radius: 8px; padding: 14px 16px; }
.mq-sr-strengths { background: ${C.violetTint}; }
.mq-sr-risks { background: ${C.coralTint}; }
.mq-list { margin: 0; padding-left: 1.1rem; list-style-type: disc; list-style-position: outside; }
.mq-list li { display: list-item; margin-bottom: 4px; color: ${C.body}; }
.mq-sr-strengths .mq-list li::marker, .mq-sr-risks .mq-list li::marker { color: ${C.ink}; font-size: 1.3em; line-height: 1; }
.mq-interview-focus .mq-list li::marker, .mq-verify .mq-list li::marker { color: ${C.violet}; }

.mq-responsible-use {
  margin-top: 4px; padding: 14px 16px; border-radius: 8px; border: 1px solid ${C.line}; background: #ffffff;
}
.mq-responsible-use-text { margin: 0; color: ${C.body}; font-size: 9.5pt; line-height: 1.5; }

/* ── Technical detail ─────────────────────────────────── */
.mq-q-stack { display: flex; flex-direction: column; gap: 12px; }
.mq-q-card { border: 1px solid ${C.line}; border-radius: 8px; padding: 14px 16px; background: #ffffff; }
.mq-q-top { display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px; }
.mq-q-index { font-size: 7.5pt; letter-spacing: 0.1em; text-transform: uppercase; color: ${C.muted}; }
.mq-score-badge {
  display: inline-flex; align-items: center; justify-content: center;
  padding: 3px 9px; border-radius: 999px; background: ${C.violetTint};
  color: ${C.alignStrong}; font-weight: 700; font-size: 8.5pt;
  font-variant-numeric: tabular-nums; white-space: nowrap;
}
.mq-q-prompt { margin-bottom: 6px !important; font-size: 10.5pt; font-weight: 700; color: ${C.ink}; }
.mq-chip {
  display: inline-block; margin-bottom: 8px !important; padding: 2px 8px; border-radius: 999px;
  background: ${C.violetTint}; color: ${C.body}; font-size: 8pt; font-weight: 600;
}
.mq-answer {
  margin: 0 0 8px; padding: 8px 12px; border-left: 3px solid ${C.line}; background: #FAF9FD;
  border-radius: 0 6px 6px 0;
}
.mq-answer-label, .mq-eval-label {
  margin-bottom: 4px !important; font-size: 7.5pt; letter-spacing: 0.08em; text-transform: uppercase;
}
.mq-answer-label { color: ${C.muted}; }
.mq-answer pre {
  margin: 0; white-space: pre-wrap; word-break: break-word;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 9pt; color: ${C.ink};
}
.mq-eval-box { border: 1px solid ${C.line}; background: ${C.violetTint}; border-radius: 6px; padding: 8px 12px; }
.mq-eval-label { color: ${C.violet}; font-weight: 700; }
.mq-eval-text { white-space: pre-wrap; color: ${C.body}; }
.mq-scorecard { margin: 8px 0 0; padding-left: 18px; }
.mq-scorecard li { margin-bottom: 4px; color: ${C.body}; }

/* ── Footer ───────────────────────────────────────────── */
.mq-footer {
  display: flex; align-items: flex-start; gap: 12px; margin-top: 24px; padding-top: 10px;
  border-top: 1px solid ${C.line}; background: #ffffff;
}
.mq-footer-notes { display: flex; flex-direction: column; gap: 3px; min-width: 0; max-width: 100%; }
.mq-footer-text { font-size: 6.2pt; line-height: 1.35; color: ${C.muted}; text-wrap: pretty; }
.mq-footer-disclaimer { color: ${C.body}; font-weight: 600; }
.mq-entity { white-space: nowrap; }
.mq-brand { display: inline-flex; align-items: center; gap: 8px; flex-shrink: 0; }
.mq-brand img { display: block; }

/* ── Pagination ───────────────────────────────────────── */
.mindq-report [data-pdf-block], .mq-score-item {
  break-inside: avoid; page-break-inside: avoid; break-after: auto; page-break-after: auto;
}
.mindq-report .competency-section > *,
.mindq-report .module-card,
.mindq-report .assessment-card,
.mindq-report .subscale-group,
.mindq-report .summary-box,
.mindq-report .strengths-block,
.mindq-report .areas-block,
.mindq-report li,
.mindq-report .mq-subscale-row,
.mindq-report .mq-score-summary,
.mindq-report .mq-status-note,
.mindq-report .mq-takeaway-card,
.mindq-report .mq-headline,
.mindq-report .mq-align-row,
.mindq-report .mq-q-card,
.mindq-report .mq-sr-col,
.mindq-report .mq-responsible-use,
.mindq-report .mq-coverage-row,
.mindq-report .mq-ifa-card,
.mindq-report .mq-note,
.mindq-report .mq-subscale-note,
.mindq-report .mq-footer {
  break-inside: avoid !important;
  page-break-inside: avoid !important;
}
.mindq-report p, .mindq-report li { orphans: 3; widows: 3; }
/* Bullet sections may break between bullets; each bullet stays whole. */
.mindq-report .mq-dot-section { break-inside: auto; page-break-inside: auto; }
/* A heading never ends a page: it moves with the first block it introduces. */
.mindq-report h2, .mindq-report h3,
.mindq-report .mq-section-title, .mindq-report .mq-group-head, .mindq-report .mq-q-top,
.mindq-report .mq-align-table thead, .mindq-report .mq-ifa-top, .mindq-report .mq-ifa-ask-label {
  break-after: avoid; page-break-after: avoid;
}
.mq-print-header-space, .mq-print-header-spacer,
.mq-print-footer-space, .mq-print-footer-spacer {
  display: none !important;
  height: 0 !important;
  margin: 0 !important;
  padding: 0 !important;
  border: 0 !important;
  overflow: hidden !important;
  font-size: 0 !important;
  line-height: 0 !important;
  color: transparent !important;
}

@media print {
  /* A4 portrait (210 x 297 mm). Top and bottom room comes from the repeated
     header / footer spacers below, so the sheet margin is the 16 mm sides only. */
  @page {
    size: A4 portrait;
    margin: 0 ${REPORT_MARGIN_MM}mm;
  }
  html, body { background: #ffffff !important; }
  /* Fill the printable width exactly: never wider than 178 mm, so nothing clips. */
  .mindq-report { width: 100%; max-width: ${REPORT_WIDTH_MM}mm; padding: 0; overflow: visible; }
  .mq-skeleton-line { background: ${C.line}; }
  /* Fixed elements repeat on every printed page; table header / footer groups reserve their room. */
  .mq-topbar {
    position: fixed; top: 0; left: -${REPORT_MARGIN_MM}mm; right: -${REPORT_MARGIN_MM}mm; margin: 0;
  }
  .mq-print-frame { display: table; width: 100%; border-collapse: collapse; }
  .mq-print-body { display: table-row-group; }
  .mq-print-header-space {
    display: table-header-group !important; height: auto !important; overflow: visible !important;
  }
  .mq-print-header-spacer {
    display: block !important; height: ${PRINT_HEADER_HEIGHT_MM}mm !important; overflow: hidden !important;
  }
  .mq-print-footer-space {
    display: table-footer-group !important; height: auto !important; overflow: visible !important;
  }
  .mq-print-footer-spacer {
    display: block !important; height: ${PRINT_FOOTER_HEIGHT_MM}mm !important; overflow: hidden !important;
  }
  .mq-footer {
    position: fixed; left: 0; right: 0; bottom: 0; margin: 0; padding: 8px 0 8mm;
    min-height: ${PRINT_FOOTER_HEIGHT_MM - 2}mm;
  }
  /* Keep the brand colours: gradient bars, tinted cards and alignment labels. */
  .mindq-report, .mindq-report *, .mindq-report *::before, .mq-topbar {
    -webkit-print-color-adjust: exact; print-color-adjust: exact;
  }
}
`;
