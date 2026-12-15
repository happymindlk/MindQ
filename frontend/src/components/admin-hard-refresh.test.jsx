import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, act } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';

/**
 * Integration: the real AuthProvider + ProtectedRoute on a cold mount, which is
 * what a hard refresh (Ctrl+Shift+R) of an /admin route does.
 */
const sb = vi.hoisted(() => ({ session: null, listeners: [] }));
const membership = vi.hoisted(() => ({ resolve: null, value: null }));

vi.mock('../lib/supabaseClient', () => ({
  supabase: {
    auth: {
      getSession: vi.fn(async () => ({ data: { session: sb.session }, error: null })),
      onAuthStateChange: vi.fn((cb) => {
        sb.listeners.push(cb);
        return { data: { subscription: { unsubscribe: vi.fn() } } };
      }),
      refreshSession: vi.fn(async () => ({ data: { session: sb.session }, error: null })),
      signOut: vi.fn(async () => ({ error: null })),
    },
  },
}));

// The role lives in hr_users, not the JWT; resolve the lookup on demand so the
// test controls the window in which the session is known but the role is not.
vi.mock('../lib/hr-membership', () => ({
  fetchHrMembership: vi.fn(
    () =>
      new Promise((resolve) => {
        membership.resolve = () => resolve(membership.value);
      }),
  ),
}));

import { AuthProvider } from '../context/AuthContext';
import ProtectedRoute from './ProtectedRoute';

function mountAt(path) {
  return render(
    <AuthProvider>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route
            path="/admin"
            element={
              <ProtectedRoute>
                <p>admin shell</p>
              </ProtectedRoute>
            }
          />
          <Route
            path="/admin/history"
            element={
              <ProtectedRoute>
                <p>admin history</p>
              </ProtectedRoute>
            }
          />
          <Route path="/admin/login" element={<p>admin login</p>} />
          <Route path="/client/login" element={<p>client login</p>} />
        </Routes>
      </MemoryRouter>
    </AuthProvider>,
  );
}

describe('hard refresh on /admin routes', () => {
  beforeEach(() => {
    sb.session = null;
    sb.listeners = [];
    membership.resolve = null;
    membership.value = null;
  });

  it('keeps an authenticated admin on the requested /admin route', async () => {
    // JWT carries no role claim; only the hr_users lookup says "admin".
    sb.session = { access_token: 't', user: { id: 'admin-1', app_metadata: {} } };
    membership.value = { user_id: 'admin-1', role: 'admin', corporate_id: null };

    mountAt('/admin/history');

    // Session restored, role still resolving: neutral loader, never client login.
    await act(async () => {});
    expect(screen.getByRole('status')).toBeInTheDocument();
    expect(screen.queryByText('client login')).not.toBeInTheDocument();
    expect(screen.queryByText('admin login')).not.toBeInTheDocument();

    await act(async () => {
      membership.resolve();
    });

    expect(await screen.findByText('admin history')).toBeInTheDocument();
    expect(screen.queryByText('client login')).not.toBeInTheDocument();
  });

  it('lands an authenticated admin on the admin root without client login', async () => {
    sb.session = { access_token: 't', user: { id: 'admin-1', app_metadata: {} } };
    membership.value = { user_id: 'admin-1', role: 'owner', corporate_id: null };

    mountAt('/admin');
    await act(async () => {});
    expect(screen.queryByText('client login')).not.toBeInTheDocument();
    await act(async () => {
      membership.resolve();
    });

    expect(await screen.findByText('admin shell')).toBeInTheDocument();
  });

  it('sends an unauthenticated visitor to /admin/login, not client login', async () => {
    mountAt('/admin/history');

    expect(await screen.findByText('admin login')).toBeInTheDocument();
    expect(screen.queryByText('client login')).not.toBeInTheDocument();
  });
});
