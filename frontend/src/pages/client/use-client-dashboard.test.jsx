import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { invalidateQuery } from '../../lib/query-cache';
import {
  CLIENT_DASHBOARD_KEY,
  DASHBOARD_REPORT_POLL_BUDGET_MS,
  DASHBOARD_REPORT_POLL_MS,
  useClientDashboard,
} from './use-client-dashboard';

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

describe('useClientDashboard report readiness polling', () => {
  const withStatus = (status) => ({
    ...PAYLOAD,
    packages: [
      {
        ...PAYLOAD.packages[0],
        candidates: [{ id: 'c1', name: 'Ada', email: 'a@x.test', report_status: status }],
      },
    ],
  });

  function renderDash() {
    const wrapper = ({ children }) => (
      <MemoryRouter initialEntries={['/client/dashboard']}>{children}</MemoryRouter>
    );
    return renderHook(() => useClientDashboard(), { wrapper });
  }

  afterEach(() => {
    vi.useRealTimers();
  });

  it('refreshes while a report is generating and stops once it is ready', async () => {
    vi.useFakeTimers();
    getDashboard
      .mockResolvedValueOnce(withStatus('generating'))
      .mockResolvedValueOnce(withStatus('ready'));
    const { result } = renderDash();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(getDashboard).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(DASHBOARD_REPORT_POLL_MS);
    });
    expect(getDashboard).toHaveBeenCalledTimes(2);
    expect(result.current.packages[0].candidates[0].report_status).toBe('ready');

    await act(async () => {
      await vi.advanceTimersByTimeAsync(DASHBOARD_REPORT_POLL_MS * 4);
    });
    expect(getDashboard).toHaveBeenCalledTimes(2);
  });

  it('does not poll when nothing is generating', async () => {
    vi.useFakeTimers();
    getDashboard.mockResolvedValue(withStatus('ready'));
    renderDash();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(DASHBOARD_REPORT_POLL_MS * 4);
    });
    expect(getDashboard).toHaveBeenCalledTimes(1);
  });

  it('caps auto-refresh at the poll budget', async () => {
    vi.useFakeTimers();
    getDashboard.mockResolvedValue(withStatus('generating'));
    renderDash();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(DASHBOARD_REPORT_POLL_BUDGET_MS * 2);
    });
    expect(getDashboard).toHaveBeenCalledTimes(
      1 + DASHBOARD_REPORT_POLL_BUDGET_MS / DASHBOARD_REPORT_POLL_MS,
    );
  });
});
