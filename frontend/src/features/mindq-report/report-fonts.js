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

/**
 * @param {(face: ReportFontFace) => string} srcFor
 * @returns {string}
 */
function fontFaceCss(srcFor) {
  return REPORT_FONT_FACES.map(
    (face) =>
      `@font-face{font-family:"${face.family}";font-style:${face.style};font-weight:${face.weight};` +
      `font-display:block;src:url("${srcFor(face)}") format("woff2");}`,
  ).join('\n');
}

/** `@font-face` rules pointing at the bundled same-origin font files. */
export const REPORT_FONT_FACE_CSS = fontFaceCss((face) => face.url);

/**
 * Wait until every report face is decoded so layout measurement uses the
 * final glyph metrics instead of a fallback font.
 *
 * @returns {Promise<void>}
 */
export async function ensureReportFontsLoaded() {
  if (typeof document === 'undefined' || !document.fonts?.load) return;
  await Promise.all(
    REPORT_FONT_FACES.map((face) =>
      document.fonts.load(`${face.style} ${face.weight} 16px "${face.family}"`).catch((err) => {
        console.warn('mindq_report_font_load_failed', face.family, face.weight, err);
        return [];
      }),
    ),
  );
  await document.fonts.ready;
}

/**
 * @param {string} url
 * @returns {Promise<string>}
 */
async function toDataUrl(url) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`Font fetch failed (${res.status}) for ${url}`);
  const blob = await res.blob();
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () =>
      typeof reader.result === 'string'
        ? resolve(reader.result)
        : reject(new Error('Font could not be encoded'));
    reader.onerror = () => reject(reader.error ?? new Error('Font could not be encoded'));
    reader.readAsDataURL(blob);
  });
}

/** @type {Promise<string> | null} */
let inlinedCssPromise = null;

/**
 * `@font-face` rules with the font binaries embedded as data URLs, for the
 * sandboxed SVG image that cannot load external resources. Cached per session.
 *
 * @returns {Promise<string>}
 */
export function inlinedReportFontCss() {
  if (!inlinedCssPromise) {
    inlinedCssPromise = Promise.all(REPORT_FONT_FACES.map((face) => toDataUrl(face.url)))
      .then((dataUrls) => {
        const byUrl = new Map(REPORT_FONT_FACES.map((face, i) => [face.url, dataUrls[i]]));
        return fontFaceCss((face) => byUrl.get(face.url) ?? face.url);
      })
      .catch((err) => {
        inlinedCssPromise = null;
        throw err;
      });
  }
  return inlinedCssPromise;
}
