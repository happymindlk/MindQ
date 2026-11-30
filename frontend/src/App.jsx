import React, { useSyncExternalStore } from 'react';
import { BrowserRouter, Routes, Route, Navigate, useLocation, useSearchParams } from 'react-router-dom';

import { AuthProvider } from './context/AuthContext.jsx';
import { useAuth } from './context/useAuth';
import ProtectedRoute from './components/ProtectedRoute';

import Layout from './components/Layout';
import ClientLayout from './components/ClientLayout';
import PortalLayout from './components/PortalLayout';

import AdminLogin from './pages/admin/Login';
import ForgotPassword from './pages/admin/ForgotPassword';
import ResetPassword from './pages/admin/ResetPassword';
import Dashboard from './pages/admin/Dashboard';
import Corporates from './pages/admin/Corporates';
import CorporateDetail from './pages/admin/corporates/corporate-detail';
import AssessmentLibrary from './pages/admin/AssessmentLibrary';
import SuiteBuilder from './pages/admin/SuiteBuilder';
import AssessmentHistory from './pages/admin/AssessmentHistory';
import CandidateReport from './pages/admin/CandidateReport';
import CandidateReportPreview from './pages/admin/CandidateReportPreview';
import AccountSettings from './pages/admin/AccountSettings';
import PendingApproval from './pages/PendingApproval';

import ClientLogin from './pages/client/login';
import ClientReview from './pages/client/Review';
import ClientDashboard from './pages/client/dashboard';
import ClientCandidateReport from './pages/client/candidate-report';
import ClientRoute from './pages/client/client-route';
import ClientSessionProvider from './pages/client/client-session-provider';

import Login from './pages/portal/Login';
import Guidelines from './pages/portal/Guidelines';
import TestDashboard from './pages/portal/TestDashboard';
import TestRunner from './pages/portal/TestRunner';
import PublicTrack from './pages/public/PublicTrack';
import PageLoader from './components/ui/PageLoader';
import { RouteTitle } from './hooks/use-page-title';

import { RESET_PASSWORD_PATH, isRecoveryPending, subscribeRecovery } from './lib/password-recovery';

function AssessmentRedirect() {
  const [params] = useSearchParams();
  const code = params.get('code');
  const search = code ? `?code=${encodeURIComponent(code)}` : '';
  return <Navigate to={`/portal${search}`} replace />;
}

/**
 * A recovery link may land on the Supabase Site URL (`/`, `/admin/login`, …)
 * instead of `/admin/reset-password` when the redirect URL is not on the Auth
 * allow-list. The recovery session then looks like a normal sign-in, so every
 * other route must yield to the reset screen until the password is changed.
 */
function RecoveryRedirect({ children }) {
  const location = useLocation();
  const recovering = useSyncExternalStore(subscribeRecovery, isRecoveryPending, () => false);
  if (location.pathname !== RESET_PASSWORD_PATH && recovering) {
    return <Navigate to={`${RESET_PASSWORD_PATH}${location.search}`} replace />;
  }
  return children;
}

/**
 * `/` is the product entry, not a client bounce.
 * Unauthenticated → /admin/login. Ops/admin → /admin/dashboard. HR → /client/*.
 */
function RootRedirect() {
  const { session, corporateId, loading, isOps } = useAuth();

  if (loading) {
    return <PageLoader />;
  }

  if (!session) {
    return <Navigate to="/admin/login" replace />;
  }

  if (!corporateId) {
    return <Navigate to="/pending-approval" replace />;
  }

  if (isOps) {
    return <Navigate to="/admin/dashboard" replace />;
  }

  return <Navigate to="/client/dashboard" replace />;
}

function App() {
  return (
    <AuthProvider>
      <ClientSessionProvider>
      <BrowserRouter>
        <RouteTitle />
        <RecoveryRedirect>
        <Routes>
          <Route path="/" element={<RootRedirect />} />

          <Route path="/admin/login" element={<AdminLogin />} />
          <Route path="/admin/forgot-password" element={<ForgotPassword />} />
          <Route path="/admin/reset-password" element={<ResetPassword />} />
          <Route path="/client/login" element={<ClientLogin />} />
          <Route path="/pending-approval" element={<PendingApproval />} />
          <Route path="/public/track/:secret" element={<PublicTrack />} />
          <Route path="/client/review/:packageToken" element={<ClientReview />} />

          <Route
            path="/admin"
            element={
              <ProtectedRoute>
                <Layout />
              </ProtectedRoute>
            }
          >
            <Route index element={<Dashboard />} />
            <Route path="dashboard" element={<Dashboard />} />
            <Route path="corporates" element={<Corporates />} />
            <Route path="corporates/:corporateId" element={<CorporateDetail />} />
            <Route path="library" element={<AssessmentLibrary />} />
            <Route path="packages/create" element={<SuiteBuilder />} />
            <Route path="packages/edit/:packageId" element={<SuiteBuilder />} />
            <Route path="packages/:packageId" element={<SuiteBuilder />} />
            <Route path="history" element={<AssessmentHistory />} />
            <Route path="history/:companyId" element={<AssessmentHistory />} />
            <Route path="history/:companyId/:packageId" element={<AssessmentHistory />} />
            <Route path="track" element={<Navigate to="/admin/history" replace />} />
            <Route path="candidates/:candidateId" element={<CandidateReport />} />
            <Route path="candidates/:candidateId/report" element={<CandidateReportPreview />} />
            <Route path="candidates" element={<Navigate to="/admin/history" replace />} />
            <Route path="settings" element={<AccountSettings />} />
          </Route>

          <Route path="/track/:packageId" element={<Navigate to="/admin/history" replace />} />

          <Route
            path="/client"
            element={
              <ClientRoute>
                <ClientLayout />
              </ClientRoute>
            }
          >
            <Route index element={<Navigate to="/client/dashboard" replace />} />
            <Route path="dashboard" element={<ClientDashboard />} />
            <Route path="candidates/:candidateId" element={<ClientCandidateReport />} />
          </Route>

          <Route path="/assessment" element={<AssessmentRedirect />} />

          <Route path="/candidate/login" element={<PortalLayout />}>
            <Route index element={<Login />} />
          </Route>

          <Route path="/portal" element={<PortalLayout />}>
            <Route index element={<Login />} />
            <Route path="guidelines" element={<Guidelines />} />
            <Route path="dashboard" element={<TestDashboard />} />
            <Route path="test/:testId" element={<TestRunner />} />
          </Route>
        </Routes>
        </RecoveryRedirect>
      </BrowserRouter>
      </ClientSessionProvider>
    </AuthProvider>
  );
}

export default App;
