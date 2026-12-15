import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';

const auth = vi.hoisted(() => ({ current: {} }));
vi.mock('../context/useAuth', () => ({ useAuth: () => auth.current }));

import ProtectedRoute from './ProtectedRoute';

function renderAt(path = '/admin/dashboard') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route
          path="/admin/dashboard"
          element={
            <ProtectedRoute>
              <p>ops dashboard</p>
            </ProtectedRoute>
          }
        />
        <Route path="/admin/login" element={<p>admin login</p>} />
        <Route path="/client/login" element={<p>client login</p>} />
        <Route path="/pending-approval" element={<p>pending approval</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

const baseAuth = {
  session: { user: { id: 'u1' } },
  corporateId: 'corp-1',
  loading: false,
  isOps: true,
  locked: false,
  lockedEmail: null,
  unlockSession: vi.fn(),
  clearLock: vi.fn(),
};

describe('ProtectedRoute', () => {
  beforeEach(() => {
    auth.current = { ...baseAuth };
  });

  it('renders the ops dashboard for a signed-in ops user', () => {
    renderAt();
    expect(screen.getByText('ops dashboard')).toBeInTheDocument();
  });

  it('does not send an ops user without a resolved tenant to /pending-approval', () => {
    auth.current = { ...baseAuth, corporateId: null };
    renderAt();
    expect(screen.getByText('ops dashboard')).toBeInTheDocument();
    expect(screen.queryByText('pending approval')).not.toBeInTheDocument();
  });

  it('sends non-ops users to the HR client login', () => {
    auth.current = { ...baseAuth, isOps: false };
    renderAt();
    expect(screen.getByText('client login')).toBeInTheDocument();
  });

  it('sends non-ops users without a tenant to the HR client login, not the waitlist', () => {
    auth.current = { ...baseAuth, isOps: false, corporateId: null };
    renderAt();
    expect(screen.getByText('client login')).toBeInTheDocument();
  });

  it('waits for role hydration instead of bouncing a restored admin to client login', () => {
    // Hard refresh: session restored, hr_users role lookup still in flight.
    auth.current = { ...baseAuth, loading: true, isOps: false };
    renderAt();
    expect(screen.getByRole('status')).toBeInTheDocument();
    expect(screen.queryByText('client login')).not.toBeInTheDocument();
    expect(screen.queryByText('ops dashboard')).not.toBeInTheDocument();
  });

  it('waits for hydration before redirecting a cold boot with no session yet', () => {
    auth.current = { ...baseAuth, loading: true, session: null, isOps: false };
    renderAt();
    expect(screen.getByRole('status')).toBeInTheDocument();
    expect(screen.queryByText('admin login')).not.toBeInTheDocument();
    expect(screen.queryByText('client login')).not.toBeInTheDocument();
  });

  it('keeps a mounted ops tree during background auth loading', () => {
    auth.current = { ...baseAuth, loading: true };
    renderAt();
    expect(screen.getByText('ops dashboard')).toBeInTheDocument();
  });

  it('redirects signed-out visitors to the admin login', () => {
    auth.current = { ...baseAuth, session: null };
    renderAt();
    expect(screen.getByText('admin login')).toBeInTheDocument();
  });
});
