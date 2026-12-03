import { ApiError } from './api-error';

/** Hard cap for sign-in requests (OTP send / verify); a stalled socket must not spin forever. */
export const AUTH_REQUEST_TIMEOUT_MS = 20_000;

export const TIMEOUT_MESSAGE = 'The server took too long to respond. Try again.';

export interface DeadlineOptions {
  /** Caller cancellation (e.g. component unmount). Rejects with the AbortError untouched. */
  signal?: AbortSignal;
  timeoutMs?: number;
}

/** True for the DOMException fetch throws when its signal aborts. */
export function isAbortError(err: unknown): boolean {
  return (
    typeof err === 'object' &&
    err !== null &&
    (err as { name?: unknown }).name === 'AbortError'
  );
}

/**
 * Run `task` with a deadline and an optional caller signal.
 *
 * The task receives one combined signal. When the deadline fires the result is
 * an `ApiError` with code `TIMEOUT` (status 0); when the caller aborts, the
 * AbortError propagates so callers can ignore it. The timer and listeners are
 * always released, so nothing outlives the request.
 *
 * @param task - Request to run; should pass the signal to `fetch`.
 * @param options - Caller signal and deadline.
 * @returns The task's result.
 */
export async function runWithDeadline<T>(
  task: (signal: AbortSignal) => Promise<T>,
  { signal, timeoutMs = AUTH_REQUEST_TIMEOUT_MS }: DeadlineOptions = {},
): Promise<T> {
  const controller = new AbortController();
  let timedOut = false;
  const forwardAbort = () => controller.abort();
  if (signal?.aborted) controller.abort();
  else signal?.addEventListener('abort', forwardAbort, { once: true });
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);
  // Settle even if the task ignores its signal (test doubles, odd runtimes).
  let onAborted: (() => void) | undefined;
  const aborted = new Promise<never>((_, reject) => {
    onAborted = () => reject(new DOMException('The operation was aborted.', 'AbortError'));
    if (controller.signal.aborted) onAborted();
    else controller.signal.addEventListener('abort', onAborted, { once: true });
  });
  try {
    return await Promise.race([task(controller.signal), aborted]);
  } catch (err) {
    if (timedOut) throw new ApiError(TIMEOUT_MESSAGE, 0, 'TIMEOUT', String(err));
    throw err;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', forwardAbort);
    if (onAborted) controller.signal.removeEventListener('abort', onAborted);
  }
}
