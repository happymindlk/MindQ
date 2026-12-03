import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from './api-error';
import { TIMEOUT_MESSAGE, isAbortError, runWithDeadline } from './request-deadline';

afterEach(() => {
  vi.useRealTimers();
});

describe('runWithDeadline', () => {
  it('resolves with the task result and leaves no timer behind', async () => {
    vi.useFakeTimers();
    await expect(runWithDeadline(async () => 'ok')).resolves.toBe('ok');
    expect(vi.getTimerCount()).toBe(0);
  });

  it('rejects with a TIMEOUT ApiError when the task outlives the deadline', async () => {
    vi.useFakeTimers();
    let seen: AbortSignal | undefined;
    const pending = runWithDeadline(
      (signal) => {
        seen = signal;
        return new Promise(() => undefined);
      },
      { timeoutMs: 1000 },
    );
    const assertion = expect(pending).rejects.toMatchObject({
      name: 'ApiError',
      code: 'TIMEOUT',
      status: 0,
      message: TIMEOUT_MESSAGE,
    });
    await vi.advanceTimersByTimeAsync(1000);
    await assertion;
    expect(seen?.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('propagates a caller abort as an AbortError, not a timeout', async () => {
    vi.useFakeTimers();
    const caller = new AbortController();
    const pending = runWithDeadline(() => new Promise(() => undefined), { signal: caller.signal });
    caller.abort();
    const err = await pending.catch((e: unknown) => e);
    expect(isAbortError(err)).toBe(true);
    expect(err).not.toBeInstanceOf(ApiError);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('passes task errors through unchanged', async () => {
    const boom = new ApiError('Invalid code', 401);
    await expect(runWithDeadline(async () => Promise.reject(boom))).rejects.toBe(boom);
  });
});
