import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import PortalLayout from './PortalLayout';
import { ThemeProvider } from '../context/ThemeProvider';
import { ApiError } from '../lib/api-error';
import { invalidateQuery } from '../lib/query-cache';
import { CANDIDATE_DASHBOARD_KEY } from '../features/candidate-dashboard/module-status';

const getDashboard = vi.fn();

vi.mock('../api/client', () => ({
  api: { candidate: { getDashboard: (...args) => getDashboard(...args) } },
}));

function renderAt(path) {
  return render(
    <ThemeProvider>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/portal" element={<PortalLayout />}>
            <Route index element={<p>Login page</p>} />
            <Route path="dashboard" element={<p>Dashboard page</p>} />
          </Route>
        </Routes>
      </MemoryRouter>
    </ThemeProvider>,
  );
}

describe('PortalLayout header auth actions', () => {
  beforeEach(() => {
    localStorage.clear();
    invalidateQuery(CANDIDATE_DASHBOARD_KEY);
    getDashboard.mockReset();
  });

  afterEach(() => {
    localStorage.clear();
  });

  it('never shows Log out for a stale token that the API rejects', async () => {
    localStorage.setItem('candidateToken', 'expired-jwt');
    let reject;
    getDashboard.mockReturnValue(
      new Promise((_resolve, rej) => {
        reject = rej;
      }),
    );
    renderAt('/portal/dashboard');

    expect(screen.queryByRole('button', { name: 'Log out' })).not.toBeInTheDocument();
    reject(new ApiError('Invalid or expired token', 401));

    await waitFor(() => expect(localStorage.getItem('candidateToken')).toBeNull());
    expect(screen.queryByRole('button', { name: 'Log out' })).not.toBeInTheDocument();
  });

  it('shows Log out only after the session is verified', async () => {
    localStorage.setItem('candidateToken', 'valid-jwt');
    getDashboard.mockResolvedValue({ modules: [] });
    renderAt('/portal/dashboard');

    expect(screen.queryByRole('button', { name: 'Log out' })).not.toBeInTheDocument();
    expect(await screen.findByRole('button', { name: 'Log out' })).toBeInTheDocument();
  });

  it('does not show Log out on the login route', async () => {
    localStorage.setItem('candidateToken', 'valid-jwt');
    getDashboard.mockResolvedValue({ modules: [] });
    renderAt('/portal');

    expect(screen.getByText('Login page')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Log out' })).not.toBeInTheDocument();
    expect(getDashboard).not.toHaveBeenCalled();
  });
});
