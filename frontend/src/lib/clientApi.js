import {
  clearClientSession,
  readClientSession,
  writeClientSession,
} from '../pages/client/client-session';
import { ApiError } from './api-error';
import { API_ORIGIN as API_BASE } from './api-origin';
import { apiFetch, requestJson } from './api-request';
import { runWithDeadline } from './request-deadline';
import { saveAttachmentResponse, saveReportResponse } from './download-response';
import { reportsZipFilename } from '../features/mindq-report/report-filename';

export class ClientAuthError extends Error {
  constructor(message = 'Your session has expired. Please sign in again.') {
    super(message);
    this.name = 'ClientAuthError';
  }
}

async function readError(res, fallback) {
  let detail = fallback;
  try {
    const payload = await res.json();
    detail = payload?.detail || fallback;
  } catch {
    /* non-JSON error body */
  }
  return typeof detail === 'string' ? detail : fallback;
}

/**
 * Build an Error from a failed response, keeping `status` so display code
 * can hide 5xx bodies via `friendlyErrorMessage`.
 *
 * @param {Response} res
 * @param {string} fallback
 * @returns {Promise<Error & { status: number }>}
 */
async function responseError(res, fallback) {
  const err = new Error(await readError(res, fallback));
  err.status = res.status;
  return err;
}

/**
 * Map ApiError 401 onto ClientAuthError (clear session + notify route guard).
 *
 * @param {unknown} err
 * @returns {never}
 */
function rethrowClientAuth(err) {
  if (err instanceof ApiError && err.status === 401) {
    clearClientSession();
    window.dispatchEvent(new Event('client-session-expired'));
    throw new ClientAuthError();
  }
  throw err;
}

/**
 * Authenticated request against the client API using the client JWT only.
 * A 401 means the token expired or was revoked: drop it so the route guard
 * sends the user back to /client/login.
 *
 * JSON Content-Type is omitted on body-less GETs so browsers do not force an
 * unnecessary CORS preflight. AbortSignal skips inflight coalesce (zip downloads).
 *
 * @param {string} path Path starting with `/api`.
 * @param {string} fallback Message used when the error body carries nothing readable.
 * @param {{ signal?: AbortSignal }} [options]
 * @returns {Promise<Response>} A successful (2xx) response.
 */
async function clientRequest(path, fallback, { signal } = {}) {
  const session = readClientSession();
  if (!session) throw new ClientAuthError();
  try {
    return await apiFetch(
      `${API_BASE}${path}`,
      {
        signal,
        headers: {
          Authorization: `Bearer ${session.token}`,
        },
      },
      fallback,
    );
  } catch (err) {
    rethrowClientAuth(err);
  }
}

async function clientFetch(path, fallback, { method = 'GET' } = {}) {
  const session = readClientSession();
  if (!session) throw new ClientAuthError();
  try {
    return await requestJson(
      `${API_BASE}${path}`,
      {
        method,
        headers: {
          Authorization: `Bearer ${session.token}`,
        },
      },
      fallback,
    );
  } catch (err) {
    rethrowClientAuth(err);
  }
}

/**
 * HR client portal API. Scorecards and reports are server-masked
 * (psychometric modules stripped) and tenant-scoped by the client JWT.
 */
export const clientApi = {
  /**
   * Ask the backend to email a one-time code (FastAPI + AWS SES; no
   * Supabase Auth email is involved).
   *
   * @param {string} email Registered corporate email.
   * @param {{ signal?: AbortSignal }} [options] Caller cancellation (unmount).
   * @returns {Promise<string>} Temp token that must accompany the code at verify.
   */
  async requestOtp(email, { signal } = {}) {
    return runWithDeadline(
      async (deadlineSignal) => {
        const res = await fetch(`${API_BASE}/api/v1/hr/auth/otp/send`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ email }),
          signal: deadlineSignal,
        });
        if (!res.ok) {
          const err = await responseError(res, 'Could not send code');
          const retryAfter = Number.parseInt(res.headers?.get?.('Retry-After') || '', 10);
          err.retryAfterSeconds = Number.isFinite(retryAfter) && retryAfter > 0 ? retryAfter : 0;
          throw err;
        }
        const payload = await res.json();
        if (!payload?.temp_token) {
          throw new Error('Verification did not return a session. Request a new code.');
        }
        return payload.temp_token;
      },
      { signal },
    );
  },

  /**
   * Verify the emailed code against the backend challenge. The response is
   * the backend-minted client JWT session directly; there is no Supabase
   * session to exchange or discard.
   *
   * @param {string} email Corporate email the code was sent to.
   * @param {string} token Six-digit code from the email.
   * @param {string} tempToken Temp token returned by {@link clientApi.requestOtp}.
   * @param {{ signal?: AbortSignal }} [options] Caller cancellation (unmount).
   * @returns {Promise<import('../pages/client/client-session').ClientSession>}
   */
  async verifyOtp(email, token, tempToken, { signal } = {}) {
    const payload = await runWithDeadline(
      async (deadlineSignal) => {
        const res = await fetch(`${API_BASE}/api/v1/hr/auth/otp/verify`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ email, otp_code: token, temp_token: tempToken }),
          signal: deadlineSignal,
        });
        if (!res.ok) throw await responseError(res, 'Could not start client session');
        return res.json();
      },
      { signal },
    );
    return writeClientSession(payload);
  },

  signOut() {
    clearClientSession();
  },

  getDashboard() {
    return clientFetch('/api/v1/client/dashboard', 'Failed to load dashboard');
  },

  getScorecard(candidateId) {
    return clientFetch(
      `/api/v1/client/candidates/${encodeURIComponent(candidateId)}/scorecard`,
      'Failed to load scorecard',
    );
  },

  /** Report payload for the on-screen preview. */
  getReportData(candidateId) {
    return clientFetch(
      `/api/v1/client/candidates/${encodeURIComponent(candidateId)}/report-data`,
      'Failed to load report data',
    );
  },

  /**
   * Re-queue AI synthesis for a failed or stalled report (idempotent).
   *
   * @param {string} candidateId
   * @returns {Promise<{ report_status: 'generating' | 'ready' | 'failed' }>}
   */
  retryReport(candidateId) {
    return clientFetch(
      `/api/v1/client/candidates/${encodeURIComponent(candidateId)}/report/retry`,
      'Could not retry report generation',
      { method: 'POST' },
    );
  },

  /**
   * Download the server-rendered (WeasyPrint, cached) report PDF — the same
   * file admins get from `adminApi.downloadReport`.
   *
   * @param {string} candidateId
   * @returns {Promise<import('./download-response').ReportDownloadResult>}
   */
  async downloadReport(candidateId) {
    const res = await clientRequest(
      `/api/v1/client/candidates/${encodeURIComponent(candidateId)}/report`,
      'Failed to download report',
    );
    return saveReportResponse(res, `MindQ Report - ${candidateId}`);
  },

  /**
   * Download every completed MindQ Report in a package as one server-built ZIP.
   *
   * @param {string} packageId
   * @param {string} [packageTitle] Fallback filename stem when the response
   *   omits `Content-Disposition`.
   * @param {{ signal?: AbortSignal }} [options]
   * @returns {Promise<import('./download-response').ZipDownloadResult>}
   */
  async downloadPackageReportsZip(packageId, packageTitle = '', { signal } = {}) {
    // The server caps each ZIP (memory bound) and points at the next part with
    // X-Report-Zip-Next-Offset; save every part in order.
    const base = `/api/v1/client/packages/${encodeURIComponent(packageId)}/reports-zip`;
    let offset = 0;
    let parts = 0;
    let succeeded = 0;
    let failed = 0;
    let filename = '';
    for (;;) {
      const res = await clientRequest(
        offset > 0 ? `${base}?offset=${offset}` : base,
        'Failed to download reports',
        { signal },
      );
      const saved = await saveAttachmentResponse(res, reportsZipFilename(packageTitle));
      parts += 1;
      if (!filename) filename = saved;
      succeeded += Number(res.headers.get('x-report-zip-count') || 0);
      failed += Number(res.headers.get('x-report-zip-failed') || 0);
      const next = Number.parseInt(res.headers.get('x-report-zip-next-offset') || '', 10);
      if (!Number.isFinite(next) || next <= offset) break;
      offset = next;
    }
    return parts > 1 ? { filename, succeeded, failed, parts } : { filename, succeeded, failed };
  },

  async getBlindReview(packageToken) {
    const res = await fetch(
      `${API_BASE}/api/v1/packages/review/${encodeURIComponent(packageToken)}`,
    );
    if (!res.ok) throw await responseError(res, 'Review link is invalid or expired');
    return res.json();
  },

  async approveBlindReview(packageToken) {
    const res = await fetch(
      `${API_BASE}/api/v1/client/review/${encodeURIComponent(packageToken)}/approve`,
      { method: 'POST' },
    );
    if (!res.ok) throw await responseError(res, 'Approval failed');
    return res.json();
  },
};
