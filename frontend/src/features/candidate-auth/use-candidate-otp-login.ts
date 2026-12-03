import { useCallback, useEffect, useRef, useState } from 'react';
import { persistLoginDraft } from '../../lib/device';
import { friendlyErrorMessage } from '../../lib/friendly-error';
import { isAbortError } from '../../lib/request-deadline';
import {
  normalizeEmail,
  persistCandidateSession,
  sendCandidateOtp,
  verifyCandidateOtp,
  type CandidateIdentity,
  type CandidateSession,
} from './candidate-otp-api';

export type CandidateLoginStep = 'details' | 'code';

export const OTP_MIN_LENGTH = 6;
export const OTP_MAX_LENGTH = 6;
/** Matches the backend per-email resend cooldown so the button never invites a 429. */
export const RESEND_COOLDOWN_SECONDS = 60;

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

function retryAfterSeconds(err: unknown): number {
  if (typeof err !== 'object' || err === null) return 0;
  const { status, retryAfterSeconds: seconds } = err as { status?: unknown; retryAfterSeconds?: unknown };
  return status === 429 && typeof seconds === 'number' && seconds > 0 ? Math.ceil(seconds) : 0;
}

function message(err: unknown, fallback: string): string {
  // Clean 4xx details (including the HTTP 409 single-device lock) pass through verbatim.
  return friendlyErrorMessage(err, fallback);
}

export function isIdentityComplete(identity: CandidateIdentity): boolean {
  return (
    identity.accessCode.trim().length > 0 &&
    identity.firstName.trim().length > 0 &&
    identity.lastName.trim().length > 0 &&
    EMAIL_PATTERN.test(normalizeEmail(identity.email))
  );
}

/**
 * Two-step candidate sign-in: identity + access code, then email OTP.
 *
 * @param initialAccessCode Code from the invite link (`?code=`), if any.
 * @param onAuthenticated Called once the candidate session is persisted.
 */
export function useCandidateOtpLogin(
  initialAccessCode: string,
  onAuthenticated: (session: CandidateSession) => void,
) {
  const [step, setStep] = useState<CandidateLoginStep>('details');
  const [identity, setIdentity] = useState<CandidateIdentity>({
    accessCode: initialAccessCode,
    firstName: '',
    lastName: '',
    email: '',
  });
  const [termsAccepted, setTermsAccepted] = useState(false);
  const [code, setCodeState] = useState('');
  const [tempToken, setTempToken] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [cooldown, setCooldown] = useState(0);

  useEffect(() => {
    if (initialAccessCode) {
      setIdentity((prev) => ({ ...prev, accessCode: initialAccessCode }));
      persistLoginDraft({ accessCode: initialAccessCode });
    }
  }, [initialAccessCode]);

  const mountedRef = useRef(true);
  // At most one OTP request in flight; aborted on unmount or when superseded.
  const requestRef = useRef<AbortController | null>(null);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      requestRef.current?.abort();
      requestRef.current = null;
    };
  }, []);

  const beginRequest = useCallback((): AbortController | null => {
    if (requestRef.current) return null; // `loading` in a stale closure cannot stop double submits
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

  // One interval per cooldown window: started when the cooldown becomes active,
  // cleared when it reaches 0, when verification succeeds (cooldown forced to 0),
  // or on unmount / navigation away from the login page.
  const cooldownActive = cooldown > 0;
  useEffect(() => {
    if (!cooldownActive) return undefined;
    const id = window.setInterval(() => setCooldown((s) => Math.max(0, s - 1)), 1000);
    return () => window.clearInterval(id);
  }, [cooldownActive]);

  const updateField = useCallback((field: keyof CandidateIdentity, value: string) => {
    setIdentity((prev) => {
      const next = { ...prev, [field]: field === 'accessCode' ? value.trim() : value };
      // Mirror draft fields so Technical Support can prefill email / name / code.
      persistLoginDraft({
        email: next.email,
        accessCode: next.accessCode,
        fullName: `${next.firstName.trim()} ${next.lastName.trim()}`.trim(),
      });
      return next;
    });
  }, []);

  const setCode = useCallback((value: string) => {
    setCodeState(value.replace(/\D/g, '').slice(0, OTP_MAX_LENGTH));
  }, []);

  const sendCode = useCallback(async () => {
    if (!isIdentityComplete(identity) || !termsAccepted) return;
    const controller = beginRequest();
    if (!controller) return;
    try {
      const token = await sendCandidateOtp(identity, { signal: controller.signal });
      if (!mountedRef.current) return;
      setTempToken(token);
      setCodeState('');
      setStep('code');
      setCooldown(RESEND_COOLDOWN_SECONDS);
    } catch (err) {
      if (!mountedRef.current || isAbortError(err)) return;
      setError(message(err, 'Could not send the verification code'));
      const wait = retryAfterSeconds(err);
      if (wait > 0) setCooldown(wait);
    } finally {
      endRequest(controller);
    }
  }, [identity, termsAccepted, beginRequest, endRequest]);

  const resendCode = useCallback(async () => {
    if (cooldown > 0 || requestRef.current) return;
    await sendCode();
  }, [cooldown, sendCode]);

  const verifyCode = useCallback(async () => {
    if (code.length < OTP_MIN_LENGTH || !tempToken || !termsAccepted) return;
    const controller = beginRequest();
    if (!controller) return;
    let session: CandidateSession | null = null;
    try {
      session = await verifyCandidateOtp(identity, code, tempToken, { signal: controller.signal });
      persistCandidateSession(session);
    } catch (err) {
      if (mountedRef.current && !isAbortError(err)) {
        setError(message(err, 'Invalid or expired code'));
      }
      return;
    } finally {
      endRequest(controller);
    }
    // Login succeeded: stop the resend countdown so no timer keeps running.
    if (mountedRef.current) setCooldown(0);
    try {
      onAuthenticated(session);
    } catch (err) {
      if (mountedRef.current) {
        setError(message(err, 'Signed in, but the workspace could not be opened.'));
      }
    }
  }, [code, identity, tempToken, termsAccepted, beginRequest, endRequest, onAuthenticated]);

  const editDetails = useCallback(() => {
    requestRef.current?.abort();
    requestRef.current = null;
    setLoading(false);
    setStep('details');
    setCodeState('');
    setTempToken('');
    setError(null);
  }, []);

  return {
    step,
    identity,
    termsAccepted,
    setTermsAccepted,
    code,
    tempToken,
    loading,
    error,
    cooldown,
    canSend: isIdentityComplete(identity) && termsAccepted,
    canVerify: code.length >= OTP_MIN_LENGTH && termsAccepted,
    updateField,
    setCode,
    sendCode,
    resendCode,
    verifyCode,
    editDetails,
  };
}
