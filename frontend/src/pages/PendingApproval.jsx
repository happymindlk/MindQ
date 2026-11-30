import React, { useEffect, useMemo, useState } from 'react';
import { Navigate, useNavigate } from 'react-router-dom';
import { Clock3, LogOut, RefreshCw } from 'lucide-react';
import BrandLogo from '../components/BrandLogo';
import Button from '../components/ui/Button';
import ThemeToggle from '../components/ThemeToggle';
import { useAuth } from '../context/useAuth';
import { isOpsRole } from '../lib/auth-role';
import { supabase } from '../lib/supabaseClient';
import { API_ORIGIN as API_BASE } from '../lib/api-origin';
import { friendlyErrorMessage } from '../lib/friendly-error';

function requestKey(userId) {
  return `beta-access-requested:${userId}`;
}

/**
 * Waitlist screen for authenticated HR users who are not yet tenant-provisioned.
 */
export default function PendingApproval() {
  const navigate = useNavigate();
  const { session, user, corporateId, loading, isOps, signOut, refreshMembership } = useAuth();
  const [sent, setSent] = useState(false);
  const [isSending, setIsSending] = useState(false);
  const [isChecking, setIsChecking] = useState(false);
  const [error, setError] = useState(null);
  const [statusNote, setStatusNote] = useState(null);

  const userId = user?.id;

  useEffect(() => {
    if (!userId) return;
    try {
      if (localStorage.getItem(requestKey(userId)) === '1') {
        setSent(true);
      }
    } catch {
      /* ignore */
    }
  }, [userId]);

  const email = useMemo(() => user?.email || session?.user?.email || '', [user, session]);

  if (loading && !isChecking) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-canvas text-muted">
        Loading...
      </div>
    );
  }

  if (!session) {
    return <Navigate to="/admin/login" replace />;
  }

  if (corporateId) {
    return <Navigate to={isOps ? '/admin/dashboard' : '/client/dashboard'} replace />;
  }

  const handleRequest = async () => {
    setError(null);
    setStatusNote(null);
    setIsSending(true);
    try {
      const { data: { session: active } } = await supabase.auth.getSession();
      const res = await fetch(`${API_BASE}/api/request-beta-access`, {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${active?.access_token ?? ''}`,
          'Content-Type': 'application/json',
        },
      });
      let payload = {};
      try {
        payload = await res.json();
      } catch {
        /* ignore */
      }
      if (!res.ok) {
        throw new Error(
          typeof payload?.detail === 'string' ? payload.detail : 'Failed to send access request',
        );
      }
      if (!payload.success && !payload.already_provisioned) {
        throw new Error(payload.message || 'Failed to send access request');
      }
      if (payload.auto_approved || payload.already_provisioned) {
        const membership = await refreshMembership();
        if (membership?.corporateId) {
          navigate(isOpsRole(membership.role) ? '/admin/dashboard' : '/client/dashboard', { replace: true });
          return;
        }
        throw new Error(
          payload.auto_approved
            ? 'Auto-approved, but membership is not visible yet. Try Check Approval Status.'
            : 'Workspace is provisioned, but membership is not visible yet. Try Check Approval Status.',
        );
      }
      setSent(true);
      if (userId) {
        try {
          localStorage.setItem(requestKey(userId), '1');
        } catch {
          /* ignore */
        }
      }
    } catch (err) {
      setSent(false);
      setError(friendlyErrorMessage(err, 'Failed to send access request'));
    } finally {
      setIsSending(false);
    }
  };

  const handleCheckStatus = async () => {
    setError(null);
    setStatusNote(null);
    setIsChecking(true);
    try {
      const membership = await refreshMembership();
      if (membership?.corporateId) {
        navigate(isOpsRole(membership.role) ? '/admin/dashboard' : '/client/dashboard', { replace: true });
        return;
      }
      setStatusNote('Still pending — your admin has not provisioned a corporate workspace yet.');
    } catch (err) {
      setError(friendlyErrorMessage(err, 'Could not refresh approval status'));
    } finally {
      setIsChecking(false);
    }
  };

  const handleSignOut = async () => {
    await signOut();
    navigate('/admin/login', { replace: true });
  };

  return (
    <div className="min-h-screen bg-canvas text-foreground flex flex-col">
      <header className="h-12 flex items-center justify-between px-4 border-b border-border bg-surface">
        <BrandLogo className="h-5 w-auto" />
        <div className="flex items-center gap-1">
          <ThemeToggle />
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={isSending || isChecking}
            onClick={handleSignOut}
          >
            <LogOut className="w-3.5 h-3.5" aria-hidden="true" />
            Sign out
          </Button>
        </div>
      </header>

      <main className="flex-1 flex items-center justify-center p-6">
        <div className="w-full max-w-md rounded-lg bg-surface border border-border px-6 py-8">
          <div className="w-11 h-11 rounded-full bg-primary/10 text-primary-text flex items-center justify-center mb-6">
            <Clock3 className="w-5 h-5" aria-hidden="true" />
          </div>
          <h1 className="text-xl font-semibold tracking-normal text-foreground">
            Pending approval
          </h1>
          <p className="mt-2 text-sm text-muted leading-relaxed">
            Your account is pending approval. Request beta access to set up your corporate workspace.
          </p>
          {email ? (
            <p className="mt-4 text-xs text-muted font-mono break-all">
              Signed in as {email}
            </p>
          ) : null}

          {error ? (
            <p className="mt-4 text-sm text-danger" role="alert">
              {error}
            </p>
          ) : null}
          {statusNote ? (
            <p className="mt-4 text-sm text-muted" role="status">
              {statusNote}
            </p>
          ) : null}

          <div className="mt-6 space-y-3">
            <Button
              type="button"
              className="w-full"
              isLoading={isSending}
              disabled={sent || isChecking}
              onClick={handleRequest}
            >
              {sent ? 'Request Sent' : 'Request Access'}
            </Button>
            <Button
              type="button"
              variant="secondary"
              className="w-full"
              isLoading={isChecking}
              disabled={isSending}
              onClick={handleCheckStatus}
            >
              <RefreshCw className="w-3.5 h-3.5" aria-hidden="true" />
              Check Approval Status
            </Button>
            {sent ? (
              <p className="pt-1 text-xs text-center text-muted">
                We notified the MindQ team. You&apos;ll regain access once your tenant is
                provisioned — then tap Check Approval Status.
              </p>
            ) : null}
          </div>
        </div>
      </main>
    </div>
  );
}
