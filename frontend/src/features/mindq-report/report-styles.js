/** Printable content width (A4 210mm minus 15mm side margins). */
export const REPORT_WIDTH_MM = 180;
/** ~96dpi px equivalent of 180mm — kept for raster PDF measurement. */
export const REPORT_WIDTH_PX = Math.round((REPORT_WIDTH_MM / 25.4) * 96);

const PRINT_FOOTER_HEIGHT_MM = 24;

const REPORT_FONT_STACK =
  '"MindQ Report Sans", "Poppins", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';
const REPORT_DISPLAY_STACK =
  '"MindQ Report Display", "Poppins", "MindQ Report Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';

export const REPORT_CSS = `
.mindq-report {
  box-sizing: border-box;
  width: ${REPORT_WIDTH_MM}mm;
  max-width: ${REPORT_WIDTH_MM}mm;
  margin: 0 auto;
  padding: 32px 0 24px;
  background: #ffffff;
  color: #111827;
  font-family: ${REPORT_FONT_STACK};
  font-size: 13px;
  line-height: 1.5;
  text-align: left;
}
.mindq-report *, .mindq-report *::before, .mindq-report *::after { box-sizing: border-box; }
.mindq-report h1, .mindq-report h2, .mindq-report h3, .mindq-report p { margin: 0; }

.mq-header { border-bottom: 2px solid #111827; padding-bottom: 16px; margin-bottom: 16px; }
.mq-header-top {
  display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 24px;
}
.mq-client { display: flex; align-items: center; gap: 8px; min-width: 0; }
.mq-client-name {
  max-width: 200px; font-size: 13px; font-weight: 600; color: #374151; text-align: right;
  overflow-wrap: anywhere;
}
.mq-logo {
  width: 56px; height: 56px; object-fit: contain;
  border: 1px solid #e5e7eb; border-radius: 8px; background: #ffffff; padding: 4px;
}
.mq-logo-fallback {
  width: 56px; height: 56px; border-radius: 8px; background: #111827; color: #ffffff;
  display: flex; align-items: center; justify-content: center; font-size: 24px; font-weight: 700;
}
.mq-eyebrow {
  margin-bottom: 4px; font-size: 10px; letter-spacing: 0.14em; text-transform: uppercase;
  color: #7048E2; font-weight: 700;
  font-family: ${REPORT_DISPLAY_STACK};
}
.mq-title {
  margin-bottom: 16px !important; font-size: 26px; font-weight: 700; color: #111827; line-height: 1.2;
  font-family: ${REPORT_DISPLAY_STACK};
}
.mq-meta-grid { display: grid; grid-template-columns: 1fr 1.4fr 1fr; gap: 8px 24px; margin: 0; }
.mq-meta-grid dt {
  margin: 0; font-size: 10px; text-transform: uppercase; letter-spacing: 0.08em; color: #6b7280;
}
.mq-meta-grid dd { margin: 2px 0 0; font-weight: 600; color: #111827; }
.mq-break { word-break: break-all; }

.mq-card, .mq-group, .mq-q-card {
  border: 1px solid #e5e7eb; border-radius: 8px; padding: 16px; background: #ffffff;
}
.mq-card { margin-bottom: 16px; }
.mq-responsible-use {
  background: #f9fafb;
  border-color: #d1d5db;
}
.mq-responsible-use-text {
  margin: 0;
  color: #374151;
  font-size: 12px;
  line-height: 1.5;
}
.mq-section { margin-bottom: 16px; }
.mq-card h2, .mq-sr-col h2, .mq-section-title {
  margin-bottom: 8px; font-size: 11px; letter-spacing: 0.12em; text-transform: uppercase;
  color: #111827; font-weight: 700; border-bottom: 1px solid #d1d5db; padding-bottom: 8px;
  font-family: ${REPORT_DISPLAY_STACK};
}
.mq-section-title { margin-bottom: 16px; }

.mq-dashboard {
  display: grid;
  grid-template-columns: repeat(var(--mq-dash-cols, 3), minmax(0, 1fr));
  gap: 16px;
  margin-bottom: 16px;
}
.mq-dash-card {
  border: 1px solid #e5e7eb; border-top: 3px solid #7048E2; border-radius: 8px; padding: 16px;
  background: #f9fafb; min-height: 96px;
}
.mq-dash-label {
  margin-bottom: 8px; font-size: 10px; letter-spacing: 0.1em; text-transform: uppercase; color: #6b7280;
  font-family: ${REPORT_DISPLAY_STACK};
}
.mq-dash-value {
  font-size: 28px; font-weight: 700; color: #111827; font-variant-numeric: tabular-nums;
  font-family: ${REPORT_DISPLAY_STACK};
}

.mq-summary { white-space: pre-wrap; color: #1f2937; }
.mq-fallback { color: #6b7280; font-style: italic; }

.mq-skeleton { display: flex; flex-direction: column; gap: 8px; padding: 4px 0; }
.mq-skeleton-line {
  display: block; height: 12px; border-radius: 4px;
  background: linear-gradient(90deg, #eef0f3 0%, #e0e3e8 40%, #eef0f3 80%);
  background-size: 200% 100%;
  animation: mq-shimmer 1.4s ease-in-out infinite;
}
@keyframes mq-shimmer {
  from { background-position: 100% 0; }
  to { background-position: -100% 0; }
}
@media (prefers-reduced-motion: reduce) { .mq-skeleton-line { animation: none; } }
@media print { .mq-skeleton-line { animation: none; } }

.mq-narrative-notice {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px;
  margin: 0 0 16px; padding: 12px 14px; border-radius: 8px;
  border: 1px solid #ddd6fe; background: #f5f3ff; color: #4c1d95; font-size: 12.5px; line-height: 1.5;
}
.mq-narrative-notice p { margin: 0; }
.mq-narrative-notice-title { font-weight: 600; }
.mq-narrative-retry {
  display: inline-flex; align-items: center; justify-content: center; min-height: 30px;
  padding: 6px 14px; border: 0; border-radius: 6px; background: #7c3aed; color: #ffffff;
  font: inherit; font-weight: 600; cursor: pointer;
}
.mq-narrative-retry:hover { background: #6d28d9; }
.mq-narrative-retry:focus-visible { outline: 2px solid #7c3aed; outline-offset: 2px; }
.mq-narrative-retry:disabled { cursor: not-allowed; opacity: 0.6; }
@media print { .mq-narrative-notice { display: none !important; } }

.mq-group + .mq-group, .mq-section > div + .mq-group { margin-top: 16px; }
.mq-group-head {
  display: flex; align-items: baseline; justify-content: space-between; gap: 16px; margin-bottom: 8px;
}
.mq-group-head h3 {
  font-size: 15px; font-weight: 700; color: #111827;
  font-family: ${REPORT_DISPLAY_STACK};
}
.mq-avg {
  display: inline-flex; align-items: baseline; gap: 8px; font-size: 18px; font-weight: 700;
  color: #7048E2; font-variant-numeric: tabular-nums;
  font-family: ${REPORT_DISPLAY_STACK};
}
.mq-avg-label {
  font-size: 10px; letter-spacing: 0.1em; text-transform: uppercase; color: #6b7280; font-weight: 600;
}
.mq-group-summary { margin-bottom: 8px !important; font-size: 12.5px; line-height: 1.55; color: #374151; }
.mq-score-list { list-style: none; margin: 0; padding: 0; }
.mq-score-item { padding: 8px 0; border-top: 1px solid #f3f4f6; }
.mq-score-item:first-child { border-top: 0; padding-top: 0; }
.mq-score-row {
  display: grid; grid-template-columns: minmax(0, 220px) 1fr max-content; align-items: center; gap: 16px;
}
.mq-score-name {
  display: flex; flex-direction: column; align-items: flex-start; gap: 4px;
  color: #111827; font-weight: 600; overflow-wrap: anywhere;
}
.mq-score-value {
  display: inline-flex; align-items: center; justify-content: flex-end; gap: 0;
  padding: 4px 10px; border-radius: 999px; background: #f3eefc;
  color: #7048E2; font-weight: 700; font-size: 12px;
  font-variant-numeric: tabular-nums; white-space: nowrap; min-width: fit-content;
  hyphens: none; overflow-wrap: normal; word-break: keep-all;
}
.mq-score-summary { margin-top: 4px !important; font-size: 12.5px; color: #4b5563; }
.mq-subscales { list-style: none; margin: 8px 0 0; padding: 0; }
.mq-subscale-row {
  display: grid;
  grid-template-columns: minmax(0, 200px) minmax(72px, 1fr) max-content;
  align-items: center; gap: 16px;
  padding: 4px 0; font-size: 12px; color: #4b5563;
}
.mq-subscale-value {
  display: inline-flex; align-items: center; justify-content: flex-end;
  padding: 4px 10px; border-radius: 999px; background: #f3f4f6;
  color: #374151; font-weight: 600; font-size: 12px;
  font-variant-numeric: tabular-nums; white-space: nowrap; min-width: fit-content;
  hyphens: none; overflow-wrap: normal; word-break: keep-all;
}
.mq-bar-track {
  height: 8px; width: 100%; min-width: 72px; border-radius: 999px; background: #e5e7eb;
  overflow: hidden; position: relative;
}
.mq-bar-fill {
  display: block; height: 100%; min-height: 8px; border-radius: 999px; background: #7048E2;
  max-width: 100%;
}
.mq-strengths-risks, .list-section, .strengths-block, .areas-block, .competency-card {
  break-inside: avoid; page-break-inside: avoid;
}
.mq-strengths-risks { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-bottom: 16px; }
.mq-sr-col { border-radius: 8px; padding: 16px; border: 1px solid #e5e7eb; }
.mq-sr-strengths { background: #f0fdf4; border-color: #86efac; }
.mq-sr-risks { background: #fff7ed; border-color: #fdba74; }
.mq-sr-col ul, .strengths-block ul, .areas-block ul, .list-section ul {
  margin: 0;
  padding-left: 1.25rem;
  list-style-type: disc;
  list-style-position: outside;
}
.mq-sr-col li, .strengths-block li, .areas-block li, .list-section li {
  display: list-item;
  margin-bottom: 4px;
  color: #1f2937;
}
.mq-status-note { margin-top: 4px !important; font-size: 11.5px; color: #92400e; font-style: italic; }
.mq-timed-out-badge {
  display: inline-flex; align-items: center; margin-top: 4px;
  padding: 2px 8px; border-radius: 999px; background: #fff7ed; color: #9a3412;
  font-size: 11px; font-weight: 600;
}
.mq-not-started-badge {
  display: inline-flex; align-items: center; margin-top: 4px;
  padding: 2px 8px; border-radius: 999px; background: #f3f4f6; color: #4b5563;
  font-size: 11px; font-weight: 600;
}

.mq-q-stack { display: flex; flex-direction: column; gap: 16px; }
.mq-q-top { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; }
.mq-q-index { font-size: 10px; letter-spacing: 0.1em; text-transform: uppercase; color: #6b7280; }
.mq-score-badge {
  display: inline-flex; align-items: center; justify-content: center;
  padding: 4px 10px; border-radius: 999px; background: #f3eefc;
  color: #7048E2; font-weight: 700; font-size: 12px;
  font-variant-numeric: tabular-nums; white-space: nowrap; min-width: fit-content;
  hyphens: none; overflow-wrap: normal; word-break: keep-all;
}
.mq-q-prompt { margin-bottom: 8px !important; font-size: 15px; font-weight: 700; color: #111827; }
.mq-chip {
  display: inline-block; margin-bottom: 8px !important; padding: 2px 8px; border-radius: 999px;
  background: #f3f4f6; color: #374151; font-size: 11px; font-weight: 600;
}
.mq-answer {
  margin: 0 0 8px; padding: 8px 12px; border-left: 3px solid #9ca3af; background: #f9fafb;
  border-radius: 0 6px 6px 0;
}
.mq-answer-label, .mq-eval-label {
  margin-bottom: 4px !important; font-size: 10px; letter-spacing: 0.08em; text-transform: uppercase;
}
.mq-answer-label { color: #6b7280; }
.mq-answer pre {
  margin: 0; white-space: pre-wrap; word-break: break-word;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; color: #111827;
}
.mq-eval-box { border: 1px solid #e4daf8; background: #f7f4fd; border-radius: 6px; padding: 8px 12px; }
.mq-eval-label { color: #7048E2; font-weight: 700; }
.mq-eval-text { white-space: pre-wrap; color: #111827; }
.mq-scorecard { margin: 8px 0 0; padding-left: 18px; }
.mq-scorecard li { margin-bottom: 4px; color: #1f2937; }

.mq-footer {
  display: flex; align-items: flex-start; gap: 16px; margin-top: 24px; padding-top: 12px;
  border-top: 1px solid #d1d5db; background: #ffffff;
}
.mq-footer-notes { display: flex; flex-direction: column; gap: 4px; min-width: 0; max-width: 100%; }
.mq-footer-text { font-size: 10px; line-height: 1.5; color: #6b7280; text-wrap: pretty; }
.mq-footer-disclaimer { color: #92400e; font-weight: 600; }
.mq-entity { white-space: nowrap; }
.mq-brand { display: inline-flex; align-items: center; gap: 8px; flex-shrink: 0; }
.mq-brand img { display: block; }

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
.mindq-report .mq-status-note {
  break-inside: avoid !important;
  page-break-inside: avoid !important;
}
.mindq-report p, .mindq-report li { orphans: 3; widows: 3; }
.mindq-report h2, .mindq-report h3 { break-after: avoid; page-break-after: avoid; }
.mq-print-footer-space,
.mq-print-footer-spacer {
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
  @page {
    size: A4;
    margin: 15mm 15mm 20mm 15mm;
  }
  .mindq-report { width: 100%; max-width: none; padding: 0; }
  /* A CSS table footer repeats on every printed page, reserving room for the fixed footer. */
  .mq-print-frame { display: table; width: 100%; border-collapse: collapse; }
  .mq-print-body { display: table-row-group; }
  .mq-print-footer-space {
    display: table-footer-group !important;
    height: auto !important;
    overflow: visible !important;
    color: transparent !important;
  }
  .mq-print-footer-spacer {
    display: block !important;
    height: ${PRINT_FOOTER_HEIGHT_MM}mm !important;
    font-size: 0 !important;
    line-height: 0 !important;
    overflow: hidden !important;
  }
  .mq-footer {
    position: fixed; left: 0; right: 0; bottom: 0; margin: 0; padding: 8px 0 0;
    min-height: ${PRINT_FOOTER_HEIGHT_MM - 2}mm;
  }
  .mq-score-badge, .mq-score-value, .mq-subscale-value {
    -webkit-print-color-adjust: exact; print-color-adjust: exact;
  }
  .mq-dash-card, .mq-sr-strengths, .mq-sr-risks, .mq-bar-fill, .mq-logo-fallback, .mq-brand img {
    -webkit-print-color-adjust: exact; print-color-adjust: exact;
  }
}
`;
