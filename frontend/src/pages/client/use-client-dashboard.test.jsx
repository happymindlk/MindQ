import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { invalidateQuery } from '../../lib/query-cache';
import { CLIENT_DASHBOARD_KEY, useClientDashboard } from './use-client-dashboard';

const getDashboard = vi.fn();

vi.mock('../../lib/clientApi', () => ({
  clientApi: { getDashboard: (...args) => getDashboard(...args) },
}));

const PAYLOAD = {
  corporate: { name: 'Acme' },
  packages: [
    {
      id: 'p1',
      title: 'Backend Engineer',
      target_role: 'Engineering',
      close_time: '2026-10-30T23:59:00Z',
      total_invited: 2,
      total_completed: 1,
      candidates: [
        { id: 'c1', name: 'Ada Lovelace', email: 'ada@example.com' },
        { id: 'c2', name: 'Alan Turing', email: 'alan@example.com' },
      ],
    },
    {
      id: 'p2',
      title: 'Designer',
      target_role: null,
      close_time: null,
      total_invited: 1,
      total_completed: 0,
      candidates: [{ id: 'c3', name: 'Grace Hopper', email: 'grace@example.com' }],
    },
  ],
};

function renderAt(url) {
  getDashboard.mockResolvedValue(PAYLOAD);
  const wrapper = ({ children }) => (
    <MemoryRouter initialEntries={[url]}>{children}</MemoryRouter>
  );
  return renderHook(() => ({ dash: useClientDashboard(), location: useLocation() }), { wrapper });
}

afterEach(() => {
  invalidateQuery(CLIENT_DASHBOARD_KEY);
  getDashboard.mockReset();
});

describe('useClientDashboard search URL state', () => {
  it('restores the filter from ?q= on load', async () => {
    const { result } = renderAt('/client/dashboard?q=grace');
    await waitFor(() => expect(result.current.dash.loading).toBe(false));
    expect(result.current.dash.search).toBe('grace');
    expect(result.current.dash.packages.map((p) => p.id)).toEqual(['p2']);
  });

  it('writes the search to ?q= and removes it when cleared', async () => {
    const { result } = renderAt('/client/dashboard');
    await waitFor(() => expect(result.current.dash.loading).toBe(false));
    expect(result.current.dash.packages).toHaveLength(2);

    act(() => result.current.dash.setSearch('turing'));
    expect(result.current.location.search).toBe('?q=turing');
    expect(result.current.dash.packages).toHaveLength(1);
    expect(result.current.dash.packages[0].candidates.map((c) => c.id)).toEqual(['c2']);

    act(() => result.current.dash.setSearch(''));
    expect(result.current.location.search).toBe('');
    expect(result.current.dash.packages).toHaveLength(2);
  });

  it('keeps package deadlines when the search narrows to matching candidates', async () => {
    const { result } = renderAt('/client/dashboard?q=ada');
    await waitFor(() => expect(result.current.dash.loading).toBe(false));
    const [pkg] = result.current.dash.packages;
    expect(pkg.id).toBe('p1');
    expect(pkg.candidates.map((c) => c.id)).toEqual(['c1']);
    expect(pkg.close_time).toBe('2026-10-30T23:59:00Z');
  });

  it('passes through a null deadline for open suites', async () => {
    const { result } = renderAt('/client/dashboard');
    await waitFor(() => expect(result.current.dash.loading).toBe(false));
    const p2 = result.current.dash.packages.find((p) => p.id === 'p2');
    expect(p2.close_time).toBeNull();
  });
});
