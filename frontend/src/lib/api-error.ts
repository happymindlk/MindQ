/** Standardized error for FastAPI calls, preserving the structured `detail` body. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string | null;
  readonly detail: unknown;

  constructor(message: string, status: number, code: string | null = null, detail: unknown = null) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.detail = detail;
  }

  get isModuleLocked(): boolean {
    return this.code === 'MODULE_LOCKED';
  }

  get isNetworkError(): boolean {
    return this.code === 'NETWORK';
  }
}

interface ValidationIssue {
  msg?: unknown;
  type?: unknown;
}

const CUSTOM_VALIDATION_PREFIX = /^Value error, /;

/**
 * Message for a 422 validation issue that is safe to show users.
 *
 * Only messages raised by our own validators (`ValueError` → Pydantic type
 * `value_error`, prefixed "Value error, ") are written for people. Built-in
 * Pydantic messages ("Field required", "Input should be a valid integer")
 * describe the wire schema, so the call-site fallback is used instead.
 */
function validationMessage(issue: ValidationIssue, fallback: string): string {
  if (typeof issue?.msg !== 'string') return fallback;
  const isCustom = issue.type === 'value_error' || CUSTOM_VALIDATION_PREFIX.test(issue.msg);
  if (!isCustom) return fallback;
  return issue.msg.replace(CUSTOM_VALIDATION_PREFIX, '').trim() || fallback;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * Convert a failed fetch Response into an ApiError.
 *
 * Handles `{detail: string}`, 422 `{detail: [{msg}]}`, and structured
 * `{detail: {code, message}}` bodies. Raw Pydantic messages are replaced by
 * `fallback`; 5xx bodies are kept on `detail` but filtered at display time by
 * `friendlyErrorMessage`.
 *
 * @param res - Non-ok response.
 * @param fallback - Message used when the body carries nothing readable.
 * @returns ApiError ready to throw.
 */
export async function toApiError(res: Response, fallback: string): Promise<ApiError> {
  let body: unknown = null;
  try {
    body = await res.json();
  } catch {
    return new ApiError(fallback, res.status);
  }
  const detail = isRecord(body) ? body.detail : null;
  if (typeof detail === 'string' && detail) return new ApiError(detail, res.status, null, detail);
  if (Array.isArray(detail) && detail.length > 0) {
    const msg = validationMessage(detail[0] as ValidationIssue, fallback);
    return new ApiError(msg, res.status, 'VALIDATION', detail);
  }
  if (isRecord(detail)) {
    const message = typeof detail.message === 'string' ? detail.message : fallback;
    const code = typeof detail.code === 'string' ? detail.code : null;
    return new ApiError(message, res.status, code, detail);
  }
  return new ApiError(fallback, res.status, null, body);
}
