import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { ArrowLeft, ArrowRight, Mail, RefreshCw } from 'lucide-react';
import BrandLogo from '../../components/BrandLogo';
import { clientApi } from '../../lib/clientApi';
import { cachedQuery } from '../../lib/query-cache';
import { CLIENT_DASHBOARD_KEY } from './use-client-dashboard';
import { useClientSession } from './use-client-session';
import { friendlyErrorMessage } from '../../lib/friendly-error';
import { isAbortError } from '../../lib/request-deadline';

const CODE_LENGTH = 6;
/**
 * Anti-double-click gap; matches backend HR SEND_COOLDOWN. After 3 sends the
 * backend blocks for 5 minutes and returns Retry-After, which drives the
 * countdown instead.
 */
const RESEND_COOLDOWN_SECONDS = 30;

/** "45s" under a minute, else "m:ss". */
function formatWait(seconds) {
  if (seconds < 60) return `${seconds}s`;
  const m = Math.floor(seconds / 60);
  const s = String(seconds % 60).padStart(2, '0');
  return `${m}:${s}`;
}

function ErrorBanner({ message }) {
  if (!message) return null;
  return (
    <p
      role="alert"
      className="rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-sm text-rose-700 dark:text-rose-300"
    >
      {message}
    </p>
  );
}

function SubmitButton({ loading, disabled, children }) {
  return (
    <button
      type="submit"
      disabled={disabled || loading}
      className="inline-flex h-10 w-full items-center justify-center gap-2 rounded-md bg-indigo-600 px-4 text-sm font-semibold text-white transition-colors hover:bg-indigo-700 active:bg-indigo-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-400 focus-visible:ring-offset-2 focus-visible:ring-offset-canvas disabled:cursor-not-allowed disabled:bg-surface-raised disabled:text-muted"
    >
      {loading ? (
        <span
          aria-hidden="true"
          className="h-4 w-4 animate-spin rounded-full border-2 border-white/30 border-t-white"
        />
      ) : null}
      {children}
    </button>
  );
}

const inputClass =
  'h-10 w-full rounded-md border border-border bg-surface-raised px-3 text-sm text-foreground placeholder:text-muted transition-colors focus:border-indigo-600 focus:outline-none focus:ring-1 focus:ring-indigo-600 disabled:opacity-50';

export default function ClientLogin() {
  const navigate = useNavigate();
  const location = useLocation();
  const { isAuthenticated, signIn } = useClientSession();
  const fromPath = location.state?.from?.pathname;
  const returnTo = fromPath && fromPath.startsWith('/client/') && fromPath !== '/client/login'
    ? fromPath
    : '/client/dashboard';
  const [email, setEmail] = useState('');
  const [tempToken, setTempToken] = useState('');
  const [code, setCode] = useState('');
  const [step, setStep] = useState('email');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [cooldown, setCooldown] = useState(0);

  useEffect(() => {
    if (isAuthenticated) navigate(returnTo, { replace: true });
  }, [isAuthenticated, navigate, returnTo]);

  const mountedRef = useRef(true);
  // At most one OTP request in flight; aborted on unmount or "use a different email".
  const requestRef = useRef(null);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      requestRef.current?.abort();
      requestRef.current = null;
    };
  }, []);

  // One interval per cooldown window (not one per tick): started when the
  // cooldown becomes active, cleared when it reaches 0 or on unmount.
  const cooldownActive = cooldown > 0;
  useEffect(() => {
    if (!cooldownActive) return undefined;
    const id = window.setInterval(() => setCooldown((s) => Math.max(0, s - 1)), 1000);
    return () => window.clearInterval(id);
  }, [cooldownActive]);

  const beginRequest = useCallback(() => {
    if (requestRef.current) return null;
    const controller = new AbortController();
    requestRef.current = controller;
    setError(null);
    setLoading(true);
    return controller;
  }, []);

  const endRequest = useCallback((controller) => {
    if (requestRef.current === controller) requestRef.current = null;
    if (mountedRef.current) setLoading(false);
  }, []);

  const requestOtp = useCallback(async () => {
    const controller = beginRequest();
    if (!controller) return;
    try {
      const issuedTempToken = await clientApi.requestOtp(email.trim().toLowerCase(), {
        signal: controller.signal,
      });
      if (!mountedRef.current) return;
      setTempToken(issuedTempToken);
      setCode('');
      setStep('code');
      setCooldown(RESEND_COOLDOWN_SECONDS);
    } catch (err) {
      if (!mountedRef.current || isAbortError(err)) return;
      setError(friendlyErrorMessage(err, 'Could not send code'));
      if (err.status === 429 && err.retryAfterSeconds > 0) {
        setCooldown(err.retryAfterSeconds);
      }
    } finally {
      endRequest(controller);
    }
  }, [beginRequest, endRequest, email]);

  const sendCode = async (event) => {
    event.preventDefault();
    await requestOtp();
  };

  const resendOtp = async () => {
    if (cooldown > 0 || requestRef.current) return;
    await requestOtp();
  };

  const verify = async (event) => {
    event.preventDefault();
    const controller = beginRequest();
    if (!controller) return;
    try {
      const session = await clientApi.verifyOtp(email.trim().toLowerCase(), code, tempToken, {
        signal: controller.signal,
      });
      // The session is already persisted by verifyOtp; keep context in sync
      // even if the page unmounted meanwhile.
      signIn(session);
    } catch (err) {
      if (mountedRef.current && !isAbortError(err)) {
        setError(friendlyErrorMessage(err, 'Invalid code'));
      }
      return;
    } finally {
      endRequest(controller);
    }
    if (!mountedRef.current) return;
    setCooldown(0);
    try {
      // Warm the dashboard cache before navigation so the first paint hits cache.
      void cachedQuery(CLIENT_DASHBOARD_KEY, () => clientApi.getDashboard()).catch(() => undefined);
      navigate(returnTo, { replace: true });
    } catch (err) {
      setError(friendlyErrorMessage(err, 'Signed in, but the workspace could not be opened.'));
    }
  };

  const resetEmail = () => {
    requestRef.current?.abort();
    requestRef.current = null;
    setLoading(false);
    setStep('email');
    setTempToken('');
    setCode('');
    setError(null);
    setCooldown(0);
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-canvas px-4 py-8">
      <div className="w-full max-w-sm">
        <BrandLogo collapsed={false} className="h-10 w-auto mx-auto mb-6 object-contain" />

        <div className="rounded-lg border border-border bg-surface p-6 shadow-[0_0_0_1px_rgba(0,0,0,0.4)]">
          <div className="mb-6 flex items-center gap-2 text-xs font-medium text-muted">
            <span className={step === 'email' ? 'text-indigo-600 dark:text-indigo-400' : 'text-muted'}>1 Email</span>
            <span aria-hidden="true" className="h-px w-6 bg-surface-raised" />
            <span className={step === 'code' ? 'text-indigo-600 dark:text-indigo-400' : 'text-muted'}>2 Verify</span>
          </div>

          {step === 'email' ? (
            <form onSubmit={sendCode} className="space-y-4" noValidate>
              <div>
                <h1 className="text-lg font-semibold text-foreground">Sign in</h1>
                <p className="mt-1 text-sm text-muted">
                  Enter your registered corporate email to receive a one-time code.
                </p>
              </div>
              <label className="block space-y-1.5">
                <span className="text-xs font-medium text-muted">Corporate email</span>
                <span className="relative block">
                  <Mail
                    aria-hidden="true"
                    className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted"
                  />
                  <input
                    type="email"
                    required
                    autoFocus
                    autoComplete="email"
                    placeholder="hr@company.com"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    disabled={loading}
                    className={`${inputClass} pl-9`}
                  />
                </span>
              </label>
              <ErrorBanner message={error} />
              <SubmitButton loading={loading} disabled={!email.includes('@')}>
                Send code
                {!loading && <ArrowRight className="h-4 w-4" aria-hidden="true" />}
              </SubmitButton>
            </form>
          ) : (
            <form onSubmit={verify} className="space-y-4" noValidate>
              <div>
                <h1 className="text-lg font-semibold text-foreground">Enter code</h1>
                <p className="mt-1 text-sm text-muted">
                  We sent a {CODE_LENGTH}-digit code to{' '}
                  <span className="font-medium text-foreground">{email}</span>.
                </p>
              </div>
              <label className="block space-y-1.5">
                <span className="text-xs font-medium text-muted">One-time code</span>
                <input
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  autoFocus
                  placeholder="000000"
                  maxLength={8}
                  value={code}
                  onChange={(e) => setCode(e.target.value.replace(/\D/g, '').slice(0, 8))}
                  disabled={loading}
                  className={`${inputClass} text-center font-mono text-base tracking-[0.4em] tabular-nums`}
                />
              </label>
              <ErrorBanner message={error} />
              <SubmitButton loading={loading} disabled={code.length < CODE_LENGTH}>
                Verify and continue
              </SubmitButton>
              <div className="flex flex-col gap-1.5">
                <button
                  type="button"
                  onClick={() => void resendOtp()}
                  disabled={loading || cooldown > 0}
                  className="inline-flex w-full items-center justify-center gap-1.5 rounded-md py-1 text-xs text-indigo-600 transition-colors hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-600 disabled:cursor-not-allowed disabled:text-muted disabled:no-underline dark:text-indigo-400"
                >
                  <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                  {cooldown > 0 ? `Resend OTP in ${formatWait(cooldown)}` : 'Resend OTP'}
                </button>
                <button
                  type="button"
                  onClick={resetEmail}
                  disabled={loading}
                  className="inline-flex w-full items-center justify-center gap-1.5 rounded-md py-1 text-xs text-muted transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-600 disabled:opacity-50"
                >
                  <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
                  Use a different email
                </button>
              </div>
            </form>
          )}
        </div>
      </div>
    </div>
  );
}
