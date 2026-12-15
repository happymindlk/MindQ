import bricolage400 from '../../assets/fonts/bricolage-grotesque-400.woff2?url';
import bricolage500 from '../../assets/fonts/bricolage-grotesque-500.woff2?url';
import bricolage600 from '../../assets/fonts/bricolage-grotesque-600.woff2?url';
import bricolage700 from '../../assets/fonts/bricolage-grotesque-700.woff2?url';

/**
 * Report-private family names bound to self-hosted Bricolage Grotesque (the
 * MindQ brand face, SIL OFL). Static 400/500/600/700 instances are cut from the
 * supplied variable font so the browser and the WeasyPrint template
 * (`backend/app/templates/fonts/BricolageGrotesque-*.ttf`) use identical glyphs.
 * A 300 request maps to the 400 file because the design uses no light weight.
 */
export const REPORT_FONT_SANS = 'MindQ Report Sans';
export const REPORT_FONT_DISPLAY = 'MindQ Report Display';

/**
 * @typedef {{ family: string, weight: number, style: 'normal' | 'italic', url: string }} ReportFontFace
 */

const WEIGHT_FILES = [
  [300, bricolage400],
  [400, bricolage400],
  [500, bricolage500],
  [600, bricolage600],
  [700, bricolage700],
];

/** @type {ReportFontFace[]} */
export const REPORT_FONT_FACES = [REPORT_FONT_SANS, REPORT_FONT_DISPLAY].flatMap((family) =>
  WEIGHT_FILES.map(([weight, url]) => ({ family, weight: Number(weight), style: 'normal', url: String(url) })),
);

/** `@font-face` rules pointing at the bundled same-origin font files. */
export const REPORT_FONT_FACE_CSS = REPORT_FONT_FACES.map(
  (face) =>
    `@font-face{font-family:"${face.family}";font-style:${face.style};font-weight:${face.weight};` +
    `font-display:block;src:url("${face.url}") format("woff2");}`,
).join('\n');
