import React from 'react';
import { Navigate, useLocation, useNavigate } from 'react-router-dom';
import { useAuth } from '../context/useAuth';
import SessionLockModal from './session-lock-modal';
import PageLoader from './ui/PageLoader';

/**
 * Gates the internal ops portal on a Supabase session with an ops role.
 * The HR client portal uses its own token and guard (`pages/client/client-route`).
 */
export default function ProtectedRoute({ children }) {
  const { session, loading, isOps, locked, lockedEmail, unlockSession, clearLock } =
    useAuth();
  const location = useLocation();
  const navigate = useNavigate();

  if (locked && !session) {
    return (
      <div className="min-h-screen bg-canvas">
        <SessionLockModal
          variant="password"
          email={lockedEmail}
          onUnlock={async (password) => {
            // Idle unlock used to leave the user on whatever route they timed
            // out on (often /admin/history). Always land on the dashboard.
            await unlockSession(password);
            navigate('/admin/dashboard', { replace: true });
          }}
          onSwitchAccount={() => {
            clearLock();
            // Do not restore a stale `from` path after timeout → switch account.
            navigate('/admin/login', { replace: true });
          }}
        />
      </div>
    );
  }

  // Wait for auth hydration before any redirect. On a hard refresh the session
  // is restored before the hr_users role lookup finishes, so `isOps` is briefly
  // false and judging it then bounced valid admins to /client/login. Once an
  // ops tree is mounted, background auth events (loading flips) must not
  // unmount it — that wipes drawers / form state — so only gate when the
  // verdict would be a redirect.
  if (loading && (!session || !isOps)) {
    return <PageLoader />;
  }

  if (!session) {
    return <Navigate to="/admin/login" replace state={{ from: location }} />;
  }

  if (!isOps) {
    return <Navigate to="/client/login" replace />;
  }

  return children;
}
