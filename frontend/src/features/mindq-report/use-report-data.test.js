import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { invalidateQuery, setQuery } from '../../lib/query-cache';
import {
  MAX_CONSECUTIVE_POLL_FAILURES,
  NARRATIVE_POLL_BUDGET_MS,
  REPORT_POLL_INTERVAL_MS,
  narrativePollDelay,
  reportDataCacheKey,
  useReportData,
} from './use-report-data';

const GENERATING = { synthesis_status: 'generating', executive_summary: '' };
const READY = { synthesis_status: 'ok', executive_summary: 'Strong analytical candidate.' };

async function flush() {
  await act(async () => {
    await Promise.resolve();
  });
}

async function advance(ms) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

function setHidden(hidden) {
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
}

beforeEach(() => {
  vi.useFakeTimers();
  setHidden(false);
  invalidateQuery();
});

afterEach(() => {
  vi.useRealTimers();
  setHidden(false);
  invalidateQuery();
});

describe('useReportData narrative polling', () => {
  it('renders scores immediately and polls until the narrative arrives', async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(GENERATING)
      .mockResolvedValueOnce(GENERATING)
      .mockResolvedValueOnce(READY);
    const { result } = renderHook(() => useReportData('cand-1', fetch));
    await flush();

    expect(result.current.loading).toBe(false);
    expect(result.current.data).toEqual(GENERATING);
    expect(result.current.narrativeLoading).toBe(true);

    await advance(narrativePollDelay(0));
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(result.current.loading).toBe(false);

    await advance(narrativePollDelay(1));
    expect(fetch).toHaveBeenCalledTimes(3);
    expect(result.current.data).toEqual(READY);
    expect(result.current.narrativeLoading).toBe(false);

    await advance(60000);
    expect(fetch).toHaveBeenCalledTimes(3);
  });

  it.each(['ok', 'pending', 'failed', 'skipped'])('does not poll when status is %s', async (status) => {
    const fetch = vi.fn().mockResolvedValue({ synthesis_status: status });
    const { result } = renderHook(() => useReportData('cand-1', fetch));
    await flush();
    await advance(60000);
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(result.current.narrativeLoading).toBe(false);
  });

  it('gives up after the poll budget so a stuck job cannot poll forever', async () => {
    const fetch = vi.fn().mockResolvedValue(GENERATING);
    const { result } = renderHook(() => useReportData('cand-1', fetch));
    await flush();

    // The budget counts poll intervals; 1s test steps re-arm each timer on a
    // step boundary (≈3s per cycle), so advance well past the budget.
    for (let waited = 0; waited < NARRATIVE_POLL_BUDGET_MS * 1.5; waited += 1000) {
      await advance(1000);
    }
    const callsAtBudget = fetch.mock.calls.length;
    // 3 min at a fixed 2.5s cadence ≈ 72 polls + the initial load.
    expect(callsAtBudget).toBeGreaterThan(60);
    expect(callsAtBudget).toBeLessThanOrEqual(1 + NARRATIVE_POLL_BUDGET_MS / REPORT_POLL_INTERVAL_MS);
    expect(result.current.narrativeLoading).toBe(false);
    expect(result.current.narrativeStatus).toBe('stalled');
    expect(result.current.data).toEqual(GENERATING);

    for (let waited = 0; waited < 120000; waited += 1000) {
      await advance(1000);
    }
    expect(fetch).toHaveBeenCalledTimes(callsAtBudget);
  });

  it('pauses while the tab is hidden without spending the budget', async () => {
    const fetch = vi.fn().mockResolvedValueOnce(GENERATING).mockResolvedValueOnce(READY);
    const { result } = renderHook(() => useReportData('cand-1', fetch));
    await flush();

    setHidden(true);
    for (let waited = 0; waited < NARRATIVE_POLL_BUDGET_MS * 2; waited += 1000) {
      await advance(1000);
    }
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(result.current.narrativeLoading).toBe(true);

    setHidden(false);
    await advance(narrativePollDelay(0));
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(result.current.data).toEqual(READY);
  });

  it('tolerates one failed re-fetch and keeps polling', async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(GENERATING)
      .mockRejectedValueOnce(new Error('Too many requests. Try again later.'))
      .mockResolvedValueOnce(READY);
    const { result } = renderHook(() => useReportData('cand-1', fetch));
    await flush();

    await advance(REPORT_POLL_INTERVAL_MS);
    await flush();
    expect(result.current.narrativeLoading).toBe(true);
    await advance(REPORT_POLL_INTERVAL_MS);
    expect(fetch).toHaveBeenCalledTimes(3);
    expect(result.current.data).toEqual(READY);
    expect(result.current.narrativeStatus).toBe('ready');
  });

  it('stalls after consecutive failed re-fetches but keeps the loaded scores', async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(GENERATING)
      .mockRejectedValue(new Error('Too many requests. Try again later.'));
    const { result } = renderHook(() => useReportData('cand-1', fetch));
    await flush();

    for (let i = 0; i < MAX_CONSECUTIVE_POLL_FAILURES; i += 1) {
      await advance(REPORT_POLL_INTERVAL_MS);
      await flush();
    }
    expect(result.current.error).toBeNull();
    expect(result.current.data).toEqual(GENERATING);
    expect(result.current.narrativeLoading).toBe(false);
    expect(result.current.narrativeStatus).toBe('stalled');

    await advance(60000);
    expect(fetch).toHaveBeenCalledTimes(1 + MAX_CONSECUTIVE_POLL_FAILURES);
  });

  it('restarts polling on manual retry', async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(GENERATING)
      .mockRejectedValueOnce(new Error('boom'))
      .mockRejectedValueOnce(new Error('boom'));
    const { result } = renderHook(() => useReportData('cand-1', fetch));
    await flush();
    for (let i = 0; i < MAX_CONSECUTIVE_POLL_FAILURES; i += 1) {
      await advance(REPORT_POLL_INTERVAL_MS);
      await flush();
    }
    expect(result.current.narrativeLoading).toBe(false);

    fetch.mockResolvedValueOnce(GENERATING).mockResolvedValueOnce(READY);
    act(() => result.current.retry());
    await flush();
    expect(result.current.narrativeLoading).toBe(true);
    await advance(narrativePollDelay(0));
    expect(result.current.data).toEqual(READY);
  });
});

describe('useReportData readiness, cache and retry', () => {
  it('polls every 2.5 seconds', async () => {
    expect(REPORT_POLL_INTERVAL_MS).toBe(2500);
    expect(narrativePollDelay(0)).toBe(2500);
    expect(narrativePollDelay(40)).toBe(2500);
    const fetch = vi.fn().mockResolvedValue(GENERATING);
    renderHook(() => useReportData('cand-1', fetch));
    await flush();
    await advance(2499);
    expect(fetch).toHaveBeenCalledTimes(1);
    await advance(1);
    expect(fetch).toHaveBeenCalledTimes(2);
    await advance(2500);
    expect(fetch).toHaveBeenCalledTimes(3);
  });

  it('never serves a cached generating payload without refetching', async () => {
    setQuery(reportDataCacheKey('cand-1'), GENERATING);
    const fetch = vi.fn().mockResolvedValue(READY);
    const { result } = renderHook(() => useReportData('cand-1', fetch));
    await flush();
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(result.current.data).toEqual(READY);
  });

  it('serves a fresh cached ready payload without a network round trip', async () => {
    setQuery(reportDataCacheKey('cand-1'), READY);
    const fetch = vi.fn().mockResolvedValue(READY);
    renderHook(() => useReportData('cand-1', fetch));
    await flush();
    expect(fetch).not.toHaveBeenCalled();
  });

  it('calls onReady once generation finishes', async () => {
    const onReady = vi.fn();
    const fetch = vi.fn().mockResolvedValueOnce(GENERATING).mockResolvedValueOnce(READY);
    renderHook(() => useReportData('cand-1', fetch, { onReady }));
    await flush();
    expect(onReady).not.toHaveBeenCalled();
    await advance(REPORT_POLL_INTERVAL_MS);
    expect(onReady).toHaveBeenCalledTimes(1);
    expect(onReady).toHaveBeenCalledWith(READY);
  });

  it('reports failed synthesis and re-queues it on retryNarrative', async () => {
    const FAILED = { synthesis_status: 'failed', report_status: 'failed' };
    const fetch = vi.fn().mockResolvedValueOnce(FAILED).mockResolvedValueOnce(READY);
    const retryReport = vi.fn().mockResolvedValue({ report_status: 'generating' });
    const { result } = renderHook(() => useReportData('cand-1', fetch, { retryReport }));
    await flush();
    expect(result.current.narrativeStatus).toBe('failed');

    await act(async () => {
      await result.current.retryNarrative();
    });
    expect(retryReport).toHaveBeenCalledWith('cand-1');
    expect(result.current.narrativeStatus).toBe('generating');

    await advance(REPORT_POLL_INTERVAL_MS);
    expect(result.current.data).toEqual(READY);
    expect(result.current.narrativeStatus).toBe('ready');
  });

  it('retries a stalled report and resets the poll budget', async () => {
    const fetch = vi.fn().mockResolvedValue(GENERATING);
    const retryReport = vi.fn().mockResolvedValue({ report_status: 'generating' });
    const { result } = renderHook(() => useReportData('cand-1', fetch, { retryReport }));
    await flush();
    for (let waited = 0; waited <= NARRATIVE_POLL_BUDGET_MS + 5000; waited += 2500) {
      await advance(2500);
    }
    expect(result.current.narrativeStatus).toBe('stalled');
    const calls = fetch.mock.calls.length;

    await act(async () => {
      await result.current.retryNarrative();
    });
    expect(result.current.narrativeStatus).toBe('generating');
    await advance(REPORT_POLL_INTERVAL_MS);
    expect(fetch.mock.calls.length).toBe(calls + 1);
  });

  it('surfaces the synthesis cap as a support message without retry', async () => {
    const cap = Object.assign(new Error('Limit reached'), { code: 'SYNTHESIS_CAP', status: 429 });
    const fetch = vi.fn().mockRejectedValue(cap);
    const { result } = renderHook(() =>
      useReportData('cand-1', fetch, { retryReport: vi.fn() }),
    );
    await flush();
    expect(result.current.synthesisCapped).toBe(true);
    expect(result.current.error).toMatch(/contact support/i);
  });

  it('marks the report capped when Retry hits the synthesis cap', async () => {
    const FAILED = { synthesis_status: 'failed', report_status: 'failed' };
    const fetch = vi.fn().mockResolvedValue(FAILED);
    const cap = Object.assign(new Error('Limit reached'), { code: 'SYNTHESIS_CAP', status: 409 });
    const retryReport = vi.fn().mockRejectedValue(cap);
    const { result } = renderHook(() => useReportData('cand-1', fetch, { retryReport }));
    await flush();
    await act(async () => {
      await result.current.retryNarrative();
    });
    expect(result.current.synthesisCapped).toBe(true);
    expect(result.current.narrativeStatus).toBe('failed');
  });

  it('does not poll a withheld (pending) report even though report_status is generating', async () => {
    const fetch = vi
      .fn()
      .mockResolvedValue({ synthesis_status: 'pending', report_status: 'generating' });
    renderHook(() => useReportData('cand-1', fetch));
    await flush();
    await advance(60000);
    expect(fetch).toHaveBeenCalledTimes(1);
  });
});
