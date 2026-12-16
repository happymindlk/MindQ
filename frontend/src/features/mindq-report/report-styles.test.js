import { describe, expect, it } from 'vitest';
import {
  A4_HEIGHT_MM,
  A4_WIDTH_MM,
  REPORT_CSS,
  REPORT_MARGIN_MM,
  REPORT_WIDTH_MM,
} from './report-styles';

const css = REPORT_CSS.replace(/\/\*[\s\S]*?\*\//g, ' ').replace(/\s+/g, ' ');
const printBlock = css.slice(css.indexOf('@media print { @page'));

/** Selector lists of every rule whose declarations contain `declaration`. */
function selectorsWith(source, declaration) {
  return [...source.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .filter(([, , body]) => body.includes(declaration))
    .flatMap(([, selectors]) => selectors.split(',').map((s) => s.trim()));
}

describe('report print stylesheet (A4)', () => {
  it('sizes the sheet as A4 portrait with 16 mm side margins', () => {
    expect(A4_WIDTH_MM).toBe(210);
    expect(A4_HEIGHT_MM).toBe(297);
    expect(REPORT_MARGIN_MM).toBe(16);
    expect(REPORT_WIDTH_MM + REPORT_MARGIN_MM * 2).toBe(A4_WIDTH_MM);
    expect(printBlock).toContain(`@page { size: A4 portrait; margin: 0 ${REPORT_MARGIN_MM}mm; }`);
  });

  it('never lets the report run wider than the printable width', () => {
    expect(printBlock).toMatch(
      new RegExp(`\\.mindq-report \\{ width: 100%; max-width: ${REPORT_WIDTH_MM}mm;[^}]*overflow: visible;`),
    );
    expect(selectorsWith(css, 'overflow-wrap: break-word;')).toContain('.mindq-report');
    expect(selectorsWith(css, 'max-width: 100%;')).toContain('.mindq-report img');
  });

  it('keeps cards whole and headings with the content they introduce', () => {
    const avoidInside = selectorsWith(css, 'break-inside: avoid');
    for (const card of [
      '.mindq-report .mq-takeaway-card',
      '.mindq-report .mq-headline',
      '.mindq-report .mq-align-row',
      '.mindq-report .mq-q-card',
      '.mindq-report .mq-sr-col',
      '.mindq-report .mq-responsible-use',
      '.mindq-report .mq-coverage-row',
      '.mindq-report .mq-ifa-card',
      '.mindq-report .mq-note',
      '.mindq-report .mq-subscale-note',
      '.mindq-report .mq-footer',
      '.mq-score-item',
    ]) {
      expect(avoidInside).toContain(card);
    }
    const avoidAfter = selectorsWith(css, 'break-after: avoid');
    for (const heading of [
      '.mindq-report h2',
      '.mindq-report h3',
      '.mindq-report .mq-section-title',
      '.mindq-report .mq-group-head',
      '.mindq-report .mq-q-top',
      '.mindq-report .mq-align-table thead',
      '.mindq-report .mq-ifa-top',
      '.mindq-report .mq-ifa-ask-label',
    ]) {
      expect(avoidAfter).toContain(heading);
    }
  });

  it('lets bullet sections break between bullets, keeping each bullet whole', () => {
    expect(selectorsWith(css, 'break-inside: auto')).toContain('.mindq-report .mq-dot-section');
    expect(selectorsWith(css, 'break-inside: avoid')).not.toContain('.mindq-report .mq-dot-section');
    expect(selectorsWith(css, 'break-inside: avoid')).toContain('.mindq-report li');
    expect(selectorsWith(css, 'break-after: avoid')).toContain('.mindq-report .mq-section-title');
  });

  it('carries no section badge styles', () => {
    expect(css).not.toContain('.mq-badge');
  });

  it('lets the results section flow on from page 1 instead of forcing a page break', () => {
    expect(selectorsWith(printBlock, 'break-before: page')).not.toContain('.mindq-report .mq-results');
  });

  it('prints brand colours exactly and a white page behind the report', () => {
    const exact = selectorsWith(printBlock, 'print-color-adjust: exact');
    expect(exact).toEqual(expect.arrayContaining(['.mindq-report', '.mindq-report *', '.mq-topbar']));
    expect(selectorsWith(printBlock, 'background: #ffffff !important')).toEqual(['html', 'body']);
    // On-screen "preparing" notes never reach paper.
    expect(selectorsWith(css, 'display: none !important;')).toContain('.mq-preparing');
  });
});
