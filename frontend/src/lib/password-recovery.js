/**
 * Password-recovery detection that survives supabase-js stripping the URL.
 *
 * GoTrue lands the browser on the ``redirect_to`` URL — or, when that URL is
 * not on the Auth allow-list, on the Site URL (often ``/``) — with either
 * ``#access_token=…&type=recovery`` (implicit flow) or ``?code=…`` (PKCE).
 * ``detectSessionInUrl`` consumes and clears those params during client init,
 * and the resulting session looks like a normal sign-in to the rest of the app,
 * so routing would send the admin to the dashboard or ``/admin/login``.
 *
 * ``captureRecoveryFromUrl`` runs at import time from ``supabaseClient.js``
 * (before ``createClient``) and remembers the recovery for this tab so the
 * router can send the user to ``/admin/reset-password``.
 */

export const RESET_PASSWORD_PATH = '/admin/reset-password';

const STORAGE_KEY = 'mindq:password-recovery';
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Paths where a bare ``?code=`` may be a Supabase PKCE recovery code. */
const CODE_LANDING_PATHS = new Set(['/', RESET_PASSWORD_PATH]);

let memoryState = null;
const listeners = new Set();

function notify() {
  listeners.forEach((listener) => listener());
}

/**
 * Subscribe to recovery flag changes (for ``useSyncExternalStore``).
 *
 * @param {() => void} listener
 * @returns {() => void} Unsubscribe.
 */
export function subscribeRecovery(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function readStored() {
  try {
    const raw = window.sessionStorage.getItem(STORAGE_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function writeStored(value) {
  try {
    if (value) window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(value));
    else window.sessionStorage.removeItem(STORAGE_KEY);
  } catch {
    // Private mode / blocked storage: the in-memory copy still covers this load.
  }
}

/**
 * Inspect a URL for Supabase recovery params.
 *
 * Candidate access codes (``HM-…``) also travel as ``?code=``; only a UUID
 * code on ``/`` or the reset route is treated as a Supabase auth code.
 *
 * @param {{ pathname?: string, search?: string, hash?: string }} location
 * @returns {{ code: string | null, error: string | null } | null} Recovery
 *   details, or null when the URL is not a recovery landing.
 */
export function parseRecoveryUrl(location) {
  const pathname = (location?.pathname || '/').replace(/\/+$/, '') || '/';
  const hash = new URLSearchParams((location?.hash || '').replace(/^#/, ''));
  const search = new URLSearchParams(location?.search || '');

  if (hash.get('type') === 'recovery' || search.get('type') === 'recovery') {
    return { code: null, error: null };
  }

  const code = search.get('code');
  if (code && UUID_RE.test(code) && CODE_LANDING_PATHS.has(pathname)) {
    return { code, error: null };
  }

  // GoTrue reports an expired/used link via ``#error_code=…`` on redirect_to.
  if (pathname === RESET_PASSWORD_PATH && (hash.get('error_code') || hash.get('error'))) {
    return {
      code: null,
      error: hash.get('error_description') || 'This reset link is invalid or has expired.',
    };
  }
  return null;
}

/**
 * Record a recovery landing from the current URL. Call before ``createClient``.
 *
 * @param {Location} [location] - Defaults to ``window.location``.
 */
export function captureRecoveryFromUrl(location = typeof window !== 'undefined' ? window.location : null) {
  if (!location) return;
  const found = parseRecoveryUrl(location);
  if (found) markRecoveryPending(found);
}

/**
 * Flag this tab as mid-recovery (e.g. on the ``PASSWORD_RECOVERY`` event).
 *
 * @param {{ code?: string | null, error?: string | null }} [details]
 */
export function markRecoveryPending(details = {}) {
  const prev = getRecoveryState();
  memoryState = {
    code: details.code ?? prev?.code ?? null,
    error: details.error ?? null,
  };
  writeStored(memoryState);
  notify();
}

/** @returns {{ code: string | null, error: string | null } | null} */
export function getRecoveryState() {
  if (memoryState) return memoryState;
  if (typeof window === 'undefined') return null;
  memoryState = readStored();
  return memoryState;
}

/** @returns {boolean} True while a recovery link is being completed in this tab. */
export function isRecoveryPending() {
  return getRecoveryState() !== null;
}

/** Forget the recovery (password updated, signed out, or user backed out). */
export function clearRecovery() {
  const had = memoryState !== null;
  memoryState = null;
  writeStored(null);
  if (had) notify();
}
