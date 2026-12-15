import React, { useEffect } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { LogOut } from 'lucide-react';
import BrandLogo from './BrandLogo';
import PortalFooter from './PortalFooter';
import ToastProvider from './ui/Toast';
import RouteErrorBoundary from './route-error-boundary';
import ThemeToggle from './ThemeToggle';
import KeepAliveOutlet from './keep-alive-outlet';
import { CLIENT_KEEP_PATTERNS } from './keep-alive-routes';
import CorporateLogo from '../pages/admin/corporates/corporate-logo';
import { CLIENT_DASHBOARD_KEY } from '../pages/client/use-client-dashboard';
import { useClientSession } from '../pages/client/use-client-session';
import { useIdleTimer } from '../hooks/use-idle-timer';
import { clientApi } from '../lib/clientApi';
import { cachedQuery } from '../lib/query-cache';

export default function ClientLayout() {
  const navigate = useNavigate();
  const { corporate, signOut, lock, isAuthenticated } = useClientSession();

  useIdleTimer({ onIdle: lock });

  // Warm the dashboard payload once at the shell so the dashboard mount hits cache.
  useEffect(() => {
    if (!isAuthenticated) return undefined;
    void cachedQuery(CLIENT_DASHBOARD_KEY, () => clientApi.getDashboard()).catch(() => undefined);
    return undefined;
  }, [isAuthenticated]);

  const handleSignOut = () => {
    signOut();
    navigate('/client/login', { replace: true });
  };

  return (
    <ToastProvider>
      <div className="flex min-h-screen flex-col bg-canvas text-foreground print:block print:min-h-0 print:bg-white">
        <header className="sticky top-0 z-30 flex h-14 print:hidden items-center justify-between gap-4 border-b border-border bg-surface/95 px-4 backdrop-blur sm:px-6">
          <Link
            to="/client/dashboard"
            className="flex min-w-0 items-center gap-3 rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
          >
            <CorporateLogo name={corporate?.name ?? ''} logoUrl={corporate?.logo_url} size="sm" />
            <span className="min-w-0">
              <span className="block truncate text-sm font-semibold text-foreground">
                {corporate?.name ?? 'Client Portal'}
              </span>
              <span className="mt-0.5 flex items-center gap-1.5 text-2xs text-muted">
                <span className="uppercase tracking-wider">Powered by</span>
                <BrandLogo collapsed={false} className="h-4 w-auto inline-block" />
              </span>
            </span>
          </Link>
          <div className="flex shrink-0 items-center gap-2">
            <ThemeToggle />
            <button
              type="button"
              onClick={handleSignOut}
              className="inline-flex h-8 items-center gap-1.5 rounded-md border border-border px-3 text-xs font-medium text-muted transition-colors hover:border-primary/40 hover:bg-primary/10 hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
            >
              <LogOut className="h-3.5 w-3.5" aria-hidden="true" />
              Sign Out
            </button>
          </div>
        </header>
        <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-6 sm:px-6 print:max-w-none print:p-0">
          <RouteErrorBoundary>
            <KeepAliveOutlet patterns={CLIENT_KEEP_PATTERNS} />
          </RouteErrorBoundary>
        </main>
        <div className="print:hidden">
          <PortalFooter showLegalLinks={false} />
        </div>
      </div>
    </ToastProvider>
  );
}
