const TECHNICAL_PATTERNS = [
  /integrityerror/i,
  /global_modules?/i,
  /template_questions?/i,
  /sqlalchemy|psycopg|asyncpg|postgres/i,
  /\b(select|insert|update|delete)\b.+\b(from|into|set)\b/i,
  /violates .+ constraint/i,
  /traceback|exception/i,
  /request failed \(\d{3}\)/i,
  /failed to fetch|networkerror|load failed/i,
  /internal server error|bad gateway|service unavailable|gateway time-?out/i,
  /<\/?(html|body|head)\b|<!doctype/i,
  /^an error occurred$/i,
];

/**
 * Built-in Pydantic v2 messages describe the wire schema, not the user's
 * mistake ("Field required", "Input should be a valid integer"). Messages from
 * our own validators arrive as "Value error, <text>" and are kept.
 */
const PYDANTIC_PATTERNS = [
  /^field required$/i,
  /^input should\b/i,
  /^string should\b/i,
  /^list should\b/i,
  /^value should\b/i,
  /^extra inputs are not permitted$/i,
  /^value is not a valid\b/i,
  /^unable to parse\b/i,
  /^json decode error$/i,
];

const CUSTOM_VALIDATION_PREFIX = /^Value error,\s*/;

/**
 * Return a message safe to show users, hiding server and database internals.
 *
 * Passes clean 4xx messages through; falls back for 5xx responses, raw
 * Pydantic validation text and anything that looks technical.
 *
 * @param {unknown} err - Error thrown by an API helper (may carry `status`).
 * @param {string} fallback - Action-specific message used when the raw one is technical.
 * @returns {string}
 */
export function friendlyErrorMessage(err, fallback) {
  const raw = typeof err?.message === 'string' ? err.message.trim() : '';
  const message = raw.replace(CUSTOM_VALIDATION_PREFIX, '').trim();
  if (!message) return fallback;
  if (typeof err?.status === 'number' && err.status >= 500) return fallback;
  if (PYDANTIC_PATTERNS.some((pattern) => pattern.test(message))) return fallback;
  if (TECHNICAL_PATTERNS.some((pattern) => pattern.test(message))) return fallback;
  return message;
}
