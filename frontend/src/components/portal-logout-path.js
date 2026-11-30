/**
 * Build the post-logout portal login path, keeping the invite code when known.
 *
 * @returns {string}
 */
export function portalLoginPathAfterLogout() {
  const code = localStorage.getItem('candidateAccessCode')?.trim();
  return code ? `/portal?code=${encodeURIComponent(code)}` : '/portal';
}

/**
 * True on the candidate login entry routes (`/portal`, `/candidate/login`).
 *
 * @param {string} pathname
 * @returns {boolean}
 */
export function isPortalLoginPath(pathname) {
  return /^\/(portal|candidate\/login)\/?$/.test(pathname);
}

/**
 * True while the candidate is on the timed assessment runner.
 *
 * @param {string} pathname
 * @returns {boolean}
 */
export function isPortalTestRunnerPath(pathname) {
  return /^\/portal\/test(\/|$)/.test(pathname);
}
