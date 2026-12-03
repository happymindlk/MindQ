import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const { sendCandidateOtp, verifyCandidateOtp, persistCandidateSession } = vi.hoisted(() => ({
  sendCandidateOtp: vi.fn(),
  verifyCandidateOtp: vi.fn(),
  persistCandidateSession: vi.fn(),
}));

vi.mock('./candidate-otp-api', () => ({
  normalizeEmail: (email: string) => email.trim().toLowerCase(),
  sendCandidateOtp,
  verifyCandidateOtp,
  persistCandidateSession,
}));

import { RESEND_COOLDOWN_SECONDS, isIdentityComplete, useCandidateOtpLogin } from './use-candidate-otp-login';

const complete = { accessCode: 'HM-1', firstName: 'Ada', lastName: 'Lovelace', email: 'ada@example.com' };

function fill(result: { current: ReturnType<typeof useCandidateOtpLogin> }) {
  act(() => {
    result.current.updateField('firstName', complete.firstName);
    result.current.updateField('lastName', complete.lastName);
    result.current.updateField('email', complete.email);
    result.current.setTermsAccepted(true);
  });
}

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  vi.useRealTimers();
});

describe('isIdentityComplete', () => {
  it.each([
    ['access code', { ...complete, accessCode: '  ' }],
    ['first name', { ...complete, firstName: '   ' }],
    ['last name', { ...complete, lastName: '' }],
    ['valid email', { ...complete, email: 'ada@' }],
  ])('requires a %s', (_label, identity) => {
    expect(isIdentityComplete(identity)).toBe(false);
  });

  it('accepts a fully filled identity', () => {
    expect(isIdentityComplete(complete)).toBe(true);
  });
});

describe('useCandidateOtpLogin', () => {
  it('prefills the invite access code and blocks sending until all fields are valid', async () => {
    const { result } = renderHook(() => useCandidateOtpLogin('HM-1', vi.fn()));
    expect(result.current.identity.accessCode).toBe('HM-1');
    expect(result.current.canSend).toBe(false);
    await act(() => result.current.sendCode());
    expect(sendCandidateOtp).not.toHaveBeenCalled();
  });

  it('blocks sending until terms are accepted even when identity is complete', async () => {
    const { result } = renderHook(() => useCandidateOtpLogin('HM-1', vi.fn()));
    act(() => {
      result.current.updateField('firstName', complete.firstName);
      result.current.updateField('lastName', complete.lastName);
      result.current.updateField('email', complete.email);
    });
    expect(result.current.canSend).toBe(false);
    await act(() => result.current.sendCode());
    expect(sendCandidateOtp).not.toHaveBeenCalled();
    act(() => result.current.setTermsAccepted(true));
    expect(result.current.canSend).toBe(true);
  });

  it('moves to the code step and starts the resend cooldown after sending', async () => {
    sendCandidateOtp.mockResolvedValue('temp-token-value');
    const { result } = renderHook(() => useCandidateOtpLogin('HM-1', vi.fn()));
    fill(result);
    await act(() => result.current.sendCode());
    expect(sendCandidateOtp).toHaveBeenCalledWith(complete, { signal: expect.any(AbortSignal) });
    expect(result.current.tempToken).toBe('temp-token-value');
    expect(result.current.step).toBe('code');
    expect(result.current.cooldown).toBe(RESEND_COOLDOWN_SECONDS);
  });

  it('stays on the details step and shows the error when sending fails', async () => {
    sendCandidateOtp.mockRejectedValue(new Error('Email rate limit exceeded'));
    const { result } = renderHook(() => useCandidateOtpLogin('HM-1', vi.fn()));
    fill(result);
    await act(() => result.current.sendCode());
    expect(result.current.step).toBe('details');
    expect(result.current.error).toBe('Email rate limit exceeded');
    expect(result.current.loading).toBe(false);
  });

  it('stays on Step 1 and shows the HTTP 409 single-device lock when OTP send is blocked', async () => {
    const conflict =
      'You’re already logged in from one device, please close the other device’s session and try again from this device';
    const err = new Error(conflict) as Error & { status?: number };
    err.status = 409;
    sendCandidateOtp.mockRejectedValue(err);
    const { result } = renderHook(() => useCandidateOtpLogin('HM-1', vi.fn()));
    fill(result);
    await act(() => result.current.sendCode());
    expect(result.current.step).toBe('details');
    expect(result.current.error).toBe(conflict);
    expect(result.current.tempToken).toBe('');
    expect(result.current.loading).toBe(false);
  });

  it('blocks resend during the cooldown and allows it once the timer elapses', async () => {
    vi.useFakeTimers();
    sendCandidateOtp.mockResolvedValue('temp-token-value');
    const { result } = renderHook(() => useCandidateOtpLogin('HM-1', vi.fn()));
    fill(result);
    await act(() => result.current.sendCode());

    await act(() => result.current.resendCode());
    expect(sendCandidateOtp).toHaveBeenCalledTimes(1);

    for (let i = 0; i < RESEND_COOLDOWN_SECONDS; i += 1) {
      act(() => {
        vi.advanceTimersByTime(1000);
      });
    }
    expect(result.current.cooldown).toBe(0);
    sendCandidateOtp.mockResolvedValue('temp-token-v2');
    await act(() => result.current.resendCode());
    expect(sendCandidateOtp).toHaveBeenCalledTimes(2);
    expect(result.current.tempToken).toBe('temp-token-v2');
  });

  it('strips non-digits from the code and caps its length at six digits', () => {
    const { result } = renderHook(() => useCandidateOtpLogin('HM-1', vi.fn()));
    act(() => result.current.setCode('12-34 56789x'));
    expect(result.current.code).toBe('123456');
  });

  it('persists the session and notifies the caller on a valid code', async () => {
    sendCandidateOtp.mockResolvedValue('temp-token-value');
    const session = { token: 't', id: 'c1', firstName: 'Ada', fullName: 'Ada Lovelace', accessCode: 'HM-1' };
    verifyCandidateOtp.mockResolvedValue(session);
    const onAuthenticated = vi.fn();
    const { result } = renderHook(() => useCandidateOtpLogin('HM-1', onAuthenticated));
    fill(result);
    await act(() => result.current.sendCode());
    act(() => result.current.setCode('123456'));
    await act(() => result.current.verifyCode());

    expect(verifyCandidateOtp).toHaveBeenCalledWith(complete, '123456', 'temp-token-value', {
      signal: expect.any(AbortSignal),
    });
    expect(persistCandidateSession).toHaveBeenCalledWith(session);
    expect(onAuthenticated).toHaveBeenCalledWith(session);
    expect(result.current.loading).toBe(false);
  });

  it('stops the resend countdown as soon as verification succeeds', async () => {
    vi.useFakeTimers();
    sendCandidateOtp.mockResolvedValue('temp-token-value');
    const session = { token: 't', id: 'c1', firstName: 'Ada', fullName: 'Ada Lovelace', accessCode: 'HM-1' };
    verifyCandidateOtp.mockResolvedValue(session);
    const { result } = renderHook(() => useCandidateOtpLogin('HM-1', vi.fn()));
    fill(result);
    await act(() => result.current.sendCode());
    expect(result.current.cooldown).toBe(RESEND_COOLDOWN_SECONDS);
    expect(vi.getTimerCount()).toBe(1);

    act(() => result.current.setCode('123456'));
    await act(() => result.current.verifyCode());

    expect(result.current.cooldown).toBe(0);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('keeps the countdown running when verification fails', async () => {
    vi.useFakeTimers();
    sendCandidateOtp.mockResolvedValue('temp-token-value');
    verifyCandidateOtp.mockRejectedValue(new Error('Invalid or expired code'));
    const { result } = renderHook(() => useCandidateOtpLogin('HM-1', vi.fn()));
    fill(result);
    await act(() => result.current.sendCode());
    act(() => result.current.setCode('999999'));
    await act(() => result.current.verifyCode());

    expect(result.current.cooldown).toBeGreaterThan(0);
    expect(vi.getTimerCount()).toBe(1);
  });

  it('clears the countdown interval on unmount', async () => {
    vi.useFakeTimers();
    sendCandidateOtp.mockResolvedValue('temp-token-value');
    const { result, unmount } = renderHook(() => useCandidateOtpLogin('HM-1', vi.fn()));
    fill(result);
    await act(() => result.current.sendCode());
    expect(vi.getTimerCount()).toBe(1);
    unmount();
    expect(vi.getTimerCount()).toBe(0);
  });

  it('clears loading even when onAuthenticated throws after a successful verify', async () => {
    sendCandidateOtp.mockResolvedValue('temp-token-value');
    const session = { token: 't', id: 'c1', firstName: 'Ada', fullName: 'Ada Lovelace', accessCode: 'HM-1' };
    verifyCandidateOtp.mockResolvedValue(session);
    const onAuthenticated = vi.fn(() => {
      throw new Error('Navigation failed');
    });
    const { result } = renderHook(() => useCandidateOtpLogin('HM-1', onAuthenticated));
    fill(result);
    await act(() => result.current.sendCode());
    act(() => result.current.setCode('123456'));
    await act(() => result.current.verifyCode());

    expect(persistCandidateSession).toHaveBeenCalledWith(session);
    expect(onAuthenticated).toHaveBeenCalledWith(session);
    expect(result.current.loading).toBe(false);
    expect(result.current.error).toBe('Navigation failed');
  });

  it('keeps the candidate on the code step with an error when verification fails', async () => {
    sendCandidateOtp.mockResolvedValue('temp-token-value');
    verifyCandidateOtp.mockRejectedValue(new Error('Token has expired or is invalid'));
    const onAuthenticated = vi.fn();
    const { result } = renderHook(() => useCandidateOtpLogin('HM-1', onAuthenticated));
    fill(result);
    await act(() => result.current.sendCode());
    act(() => result.current.setCode('999999'));
    await act(() => result.current.verifyCode());

    expect(result.current.step).toBe('code');
    expect(result.current.error).toBe('Token has expired or is invalid');
    expect(result.current.loading).toBe(false);
    expect(persistCandidateSession).not.toHaveBeenCalled();
    expect(onAuthenticated).not.toHaveBeenCalled();
  });

  it('surfaces the HTTP 409 single-device lock detail without a generic fallback', async () => {
    const conflict =
      'You’re already logged in from one device, please close the other device’s session and try again from this device';
    sendCandidateOtp.mockResolvedValue('temp-token-value');
    const err = new Error(conflict) as Error & { status?: number };
    err.status = 409;
    verifyCandidateOtp.mockRejectedValue(err);
    const onAuthenticated = vi.fn();
    const { result } = renderHook(() => useCandidateOtpLogin('HM-1', onAuthenticated));
    fill(result);
    await act(() => result.current.sendCode());
    act(() => result.current.setCode('123456'));
    await act(() => result.current.verifyCode());

    expect(result.current.error).toBe(conflict);
    expect(persistCandidateSession).not.toHaveBeenCalled();
    expect(onAuthenticated).not.toHaveBeenCalled();
  });

  it('does not verify a short code', async () => {
    const { result } = renderHook(() => useCandidateOtpLogin('HM-1', vi.fn()));
    act(() => result.current.setCode('123'));
    await act(() => result.current.verifyCode());
    expect(verifyCandidateOtp).not.toHaveBeenCalled();
  });

  it('returns to the details step and clears the code and temp token when editing details', async () => {
    sendCandidateOtp.mockResolvedValue('temp-token-value');
    const { result } = renderHook(() => useCandidateOtpLogin('HM-1', vi.fn()));
    fill(result);
    await act(() => result.current.sendCode());
    act(() => result.current.setCode('123456'));
    act(() => result.current.editDetails());
    expect(result.current.step).toBe('details');
    expect(result.current.code).toBe('');
    expect(result.current.tempToken).toBe('');
    expect(result.current.termsAccepted).toBe(true);
    expect(result.current.identity.firstName).toBe('Ada');
    expect(result.current.identity.lastName).toBe('Lovelace');
  });

  it('ignores a second send while the first is still in flight', async () => {
    let resolveSend: (token: string) => void = () => undefined;
    sendCandidateOtp.mockImplementation(
      () => new Promise<string>((resolve) => {
        resolveSend = resolve;
      }),
    );
    const { result } = renderHook(() => useCandidateOtpLogin('HM-1', vi.fn()));
    fill(result);
    let first: Promise<void> = Promise.resolve();
    act(() => {
      first = result.current.sendCode();
    });
    expect(result.current.loading).toBe(true);
    await act(() => result.current.sendCode());
    expect(sendCandidateOtp).toHaveBeenCalledTimes(1);
    await act(async () => {
      resolveSend('temp-token-value');
      await first;
    });
    expect(result.current.loading).toBe(false);
    expect(result.current.step).toBe('code');
  });

  it('aborts an in-flight send on unmount and starts no timer afterwards', async () => {
    vi.useFakeTimers();
    let signal: AbortSignal | undefined;
    let resolveSend: (token: string) => void = () => undefined;
    sendCandidateOtp.mockImplementation(
      (_identity: unknown, options: { signal: AbortSignal }) => {
        signal = options.signal;
        return new Promise<string>((resolve) => {
          resolveSend = resolve;
        });
      },
    );
    const { result, unmount } = renderHook(() => useCandidateOtpLogin('HM-1', vi.fn()));
    fill(result);
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = result.current.sendCode();
    });
    unmount();
    expect(signal?.aborted).toBe(true);
    resolveSend('late-token');
    await pending;
    expect(vi.getTimerCount()).toBe(0);
  });

  it('clears loading and shows the timeout message when the request times out', async () => {
    const timeout = Object.assign(new Error('The server took too long to respond. Try again.'), {
      status: 0,
      code: 'TIMEOUT',
    });
    sendCandidateOtp.mockRejectedValue(timeout);
    const { result } = renderHook(() => useCandidateOtpLogin('HM-1', vi.fn()));
    fill(result);
    await act(() => result.current.sendCode());
    expect(result.current.loading).toBe(false);
    expect(result.current.error).toBe('The server took too long to respond. Try again.');
  });

  it('starts the resend countdown from Retry-After on a 429', async () => {
    vi.useFakeTimers();
    const err = Object.assign(new Error('Please wait 42 seconds before requesting another code.'), {
      status: 429,
      retryAfterSeconds: 42,
    });
    sendCandidateOtp.mockRejectedValue(err);
    const { result } = renderHook(() => useCandidateOtpLogin('HM-1', vi.fn()));
    fill(result);
    await act(() => result.current.sendCode());
    expect(result.current.cooldown).toBe(42);
    expect(vi.getTimerCount()).toBe(1);
  });

  it('keeps exactly one interval for the whole cooldown and none after it ends', async () => {
    vi.useFakeTimers();
    sendCandidateOtp.mockResolvedValue('temp-token-value');
    const setIntervalSpy = vi.spyOn(window, 'setInterval');
    const { result } = renderHook(() => useCandidateOtpLogin('HM-1', vi.fn()));
    fill(result);
    await act(() => result.current.sendCode());
    for (let i = 0; i < RESEND_COOLDOWN_SECONDS; i += 1) {
      act(() => {
        vi.advanceTimersByTime(1000);
      });
      expect(vi.getTimerCount()).toBeLessThanOrEqual(1);
    }
    expect(result.current.cooldown).toBe(0);
    expect(vi.getTimerCount()).toBe(0);
    expect(setIntervalSpy).toHaveBeenCalledTimes(1);
    setIntervalSpy.mockRestore();
  });
});
