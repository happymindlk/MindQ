import React, { useEffect, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import BrandLogo from './BrandLogo';
import PortalFooter from './PortalFooter';
import SupportModal from './SupportModal';
import ToastProvider from './ui/Toast';
import RouteErrorBoundary from './route-error-boundary';
import ThemeToggle from './ThemeToggle';
import PortalLogoutButton from './portal-logout-button';
import { isPortalLoginPath } from './portal-logout-path';
import KeepAliveOutlet from './keep-alive-outlet';
import { PORTAL_KEEP_PATTERNS } from './keep-alive-routes';
import { api } from '../api/client';
import {
  clearLocalCandidateSession,
} from '../features/candidate-auth/candidate-otp-api';
import { CANDIDATE_DASHBOARD_KEY } from '../features/candidate-dashboard/module-status';
import { ApiError } from '../lib/api-error';
import { cachedQuery } from '../lib/query-cache';

/**
 * Candidate assessment shell. Shares Design System tokens with admin Operate surfaces.
 */
function readCandidateToken() {
  try {
    return localStorage.getItem('candidateToken');
  } catch {
    return null;
  }
}

export default function PortalLayout() {
  const { pathname } = useLocation();
  // The token that has been confirmed against the API. Header auth actions key
  // off this rather than raw localStorage so a stale JWT never flashes them in.
  const [verifiedToken, setVerifiedToken] = useState(null);
  const hasSession = verifiedToken !== null;
  const brandTo = hasSession ? '/portal/dashboard' : '/portal';
  const onLoginRoute = isPortalLoginPath(pathname);

  // Re-read the token on navigation so a fresh OTP login (or a logout) is
  // picked up. Verifying also warms the dashboard cache for remounts; a 401
  // from an expired JWT clears the local session quietly (no toast).
  // The login route runs its own stale-session check, so skip it there.
  useEffect(() => {
    const token = readCandidateToken();
    if (!token) {
      setVerifiedToken(null);
      return undefined;
    }
    if (token === verifiedToken || onLoginRoute) return undefined;

    let cancelled = false;
    cachedQuery(CANDIDATE_DASHBOARD_KEY, () => api.candidate.getDashboard()).then(
      () => {
        if (!cancelled) setVerifiedToken(token);
      },
      (err) => {
        if (cancelled) return;
        const status = err instanceof ApiError ? err.status : err?.status;
        if (status === 401) {
          clearLocalCandidateSession();
          setVerifiedToken(null);
        } else {
          // Network/5xx: the token was not rejected, keep the session usable.
          setVerifiedToken(token);
        }
      },
    );
    return () => {
      cancelled = true;
    };
  }, [pathname, onLoginRoute, verifiedToken]);

  return (
    <ToastProvider>
      <div className="min-h-screen bg-canvas flex flex-col text-foreground">
        <header className="border-b border-border bg-surface sticky top-0 z-10">
          <div className="max-w-4xl mx-auto px-3 sm:px-4 h-12 flex items-center justify-between gap-3">
            <Link
              to={brandTo}
              aria-label="MindQ home"
              className="flex items-center min-w-0 focus-visible:ring-2 focus-visible:ring-primary rounded-md"
            >
              <BrandLogo collapsed={false} className="h-7 w-auto" />
            </Link>
            <div className="flex items-center gap-2 shrink-0">
              <p className="text-xs font-medium text-muted hidden sm:block">Assessment Portal</p>
              <ThemeToggle />
              <PortalLogoutButton hasSession={hasSession} />
            </div>
          </div>
        </header>

        <main className="flex-1 flex flex-col items-center p-3 sm:p-4">
          <div className="w-full max-w-3xl flex-1 flex flex-col">
            <RouteErrorBoundary>
              <KeepAliveOutlet patterns={PORTAL_KEEP_PATTERNS} />
            </RouteErrorBoundary>
          </div>
        </main>

        <PortalFooter />
        <SupportModal />
      </div>
    </ToastProvider>
  );
}
