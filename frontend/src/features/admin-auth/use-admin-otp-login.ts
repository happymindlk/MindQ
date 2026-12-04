import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError } from '../../lib/api-error';
import { friendlyErrorMessage } from '../../lib/friendly-error';
import { isAbortError } from '../../lib/request-deadline';
import {
  establishAdminSession,
  requestAdminOtp,
  verifyAdminOtp,
} from './admin-otp-api';

export const OTP_LENGTH = 6;
export const OTP_TTL_SECONDS = 5 * 60;
export const RESEND_COOLDOWN_SECONDS = 120;
export const OTP_EXPIRED_MESSAGE = 'OTP expired. Request a new OTP.';

export type AdminLoginStep = 'credentials' | 'otp';

function message(err: unknown, fallback: string): string {
  return friendlyErrorMessage(err, fallback);
}

function isExpiredCode(err: unknown): boolean {
  return err instanceof ApiError && err.status === 401 && /^OTP expired/i.test(err.message);
}

function isExpiredSession(err: unknown): boolean {
  return err instanceof ApiError && err.status === 401 && /verification session/i.test(err.message);
}

/**
 * Format a countdown as `mm:ss`.
 *
 * @param totalSeconds - Remaining whole seconds.
 * @returns Zero-padded clock, never negative.
 */
export function formatClock(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds));
  const minutes = Math.floor(safe / 60);
  const seconds = safe % 60;
  return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
}

/**
 * Admin sign-in: password, then a 6-digit email code.
 *
 * The temp token and password stay in component state so a resend can repeat
 * the password grant. Neither is written to web storage.
 *
 * @param onAuthenticated - Called after the admin session is stored.
 */
export function useAdminOtpLogin(onAuthenticated: () => Promise<void> | void) {
  const [step, setStep] = useState<AdminLoginStep>('credentials');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [tempToken, setTempToken] = useState<string | null>(null);
  const [code, setCodeState] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [expiresAt, setExpiresAt] = useState<number | null>(null);
  const [resendAt, setResendAt] = useState<number | null>(null);
  // Set when the server reports the code (or its temp token) expired.
  const [serverExpired, setServerExpired] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const submitted = useRef<string | null>(null);
  const onAuthenticatedRef = useRef(onAuthenticated);
  onAuthenticatedRef.current = onAuthenticated;
  const mountedRef = useRef(true);
  // At most one request in flight; aborted on unmount.
  const requestRef = useRef<AbortController | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      requestRef.current?.abort();
      requestRef.current = null;
    };
  }, []);

  // One 1s tick, only while a countdown (code expiry or resend) is still
  // running; it stops once both reach zero and restarts with a new challenge.
  const ticking =
    step === 'otp' &&
    ((expiresAt !== null && expiresAt > now) || (resendAt !== null && resendAt > now));
  useEffect(() => {
    if (!ticking) return undefined;
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [ticking]);

  const beginRequest = useCallback((): AbortController | null => {
    if (requestRef.current) return null;
    const controller = new AbortController();
    requestRef.current = controller;
    setLoading(true);
    setError(null);
    return controller;
  }, []);

  const endRequest = useCallback((controller: AbortController) => {
    if (requestRef.current === controller) requestRef.current = null;
    if (mountedRef.current) setLoading(false);
  }, []);

  const secondsRemaining =
    expiresAt === null ? OTP_TTL_SECONDS : Math.max(0, Math.ceil((expiresAt - now) / 1000));
  const resendCooldown =
    resendAt === null ? RESEND_COOLDOWN_SECONDS : Math.max(0, Math.ceil((resendAt - now) / 1000));
  const expired =
    step === 'otp' && ((expiresAt !== null && secondsRemaining === 0) || serverExpired);
  const canResend = step === 'otp' && !loading && resendCooldown === 0 && password.length > 0;

  const applyChallenge = useCallback((token: string) => {
    const started = Date.now();
    setTempToken(token);
    setCodeState('');
    submitted.current = null;
    setExpiresAt(started + OTP_TTL_SECONDS * 1000);
    setResendAt(started + RESEND_COOLDOWN_SECONDS * 1000);
    setServerExpired(false);
    setNow(started);
    setStep('otp');
  }, []);

  const setCode = useCallback((value: string) => {
    setCodeState(value.replace(/\D/g, '').slice(0, OTP_LENGTH));
    setError(null);
  }, []);

  const submitCredentials = useCallback(async () => {
    if (!email.trim() || !password) return;
    const controller = beginRequest();
    if (!controller) return;
    try {
      const challenge = await requestAdminOtp(email.trim(), password, { signal: controller.signal });
      if (mountedRef.current) applyChallenge(challenge.temp_token);
    } catch (err) {
      if (mountedRef.current && !isAbortError(err)) setError(message(err, 'Sign-in failed. Try again.'));
    } finally {
      endRequest(controller);
    }
  }, [applyChallenge, beginRequest, endRequest, email, password]);

  const verify = useCallback(
    async (otp: string) => {
      if (!tempToken || otp.length !== OTP_LENGTH || expired) return;
      if (submitted.current === otp) return;
      const controller = beginRequest();
      if (!controller) return;
      submitted.current = otp;
      try {
        const session = await verifyAdminOtp(tempToken, otp, { signal: controller.signal });
        await establishAdminSession(session);
        if (mountedRef.current) setPassword('');
      } catch (err) {
        submitted.current = null;
        if (!mountedRef.current || isAbortError(err)) return;
        if (isExpiredCode(err)) {
          setCodeState('');
          setServerExpired(true);
          setError(OTP_EXPIRED_MESSAGE);
          return;
        }
        if (isExpiredSession(err)) {
          setStep('credentials');
          setServerExpired(false);
          setTempToken(null);
          setPassword('');
          setCodeState('');
          setExpiresAt(null);
          setResendAt(null);
          setError('This verification session expired. Sign in again.');
          return;
        }
        setCodeState('');
        setError(message(err, 'That code is not valid. Try again.'));
        return;
      } finally {
        endRequest(controller);
      }
      try {
        await onAuthenticatedRef.current();
      } catch (err) {
        if (mountedRef.current) {
          setError(message(err, 'Signed in, but the workspace could not be opened.'));
        }
      }
    },
    [beginRequest, endRequest, expired, tempToken],
  );

  useEffect(() => {
    if (code.length !== OTP_LENGTH || step !== 'otp' || loading || expired) return;
    void verify(code);
  }, [code, expired, loading, step, verify]);

  const resend = useCallback(async () => {
    if (!canResend) return;
    const controller = beginRequest();
    if (!controller) return;
    try {
      const challenge = await requestAdminOtp(email.trim(), password, { signal: controller.signal });
      if (mountedRef.current) applyChallenge(challenge.temp_token);
    } catch (err) {
      if (mountedRef.current && !isAbortError(err)) setError(message(err, 'Could not resend the code. Try again.'));
    } finally {
      endRequest(controller);
    }
  }, [applyChallenge, beginRequest, canResend, endRequest, email, password]);

  const backToCredentials = useCallback(() => {
    setStep('credentials');
    setTempToken(null);
    setCodeState('');
    setPassword('');
    setError(null);
    setExpiresAt(null);
    setResendAt(null);
    setServerExpired(false);
    submitted.current = null;
  }, []);

  return {
    step,
    email,
    setEmail,
    password,
    setPassword,
    code,
    setCode,
    error: error ?? (expired ? OTP_EXPIRED_MESSAGE : null),
    loading,
    secondsRemaining,
    resendCooldown,
    expired,
    canResend,
    submitCredentials,
    verify,
    resend,
    backToCredentials,
  };
}
