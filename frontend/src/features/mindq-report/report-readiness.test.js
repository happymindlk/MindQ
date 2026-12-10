import { describe, expect, it } from 'vitest';
import {
  isPayloadFailed,
  isPayloadGenerating,
  isReportGenerating,
  isReportReady,
  isSynthesisCapError,
  reportReadiness,
} from './report-readiness';

describe('isReportReady', () => {
  it('is ready for completed candidates with a report', () => {
    expect(isReportReady({ status: 'completed', report_available: true })).toBe(true);
  });

  it('is ready for incomplete candidates after the deadline when the API allows it', () => {
    expect(isReportReady({ status: 'incomplete', report_available: true })).toBe(true);
  });

  it('is not ready for 0/Y incomplete candidates or in-progress ones', () => {
    expect(isReportReady({ status: 'incomplete', report_available: false })).toBe(false);
    expect(isReportReady({ status: 'in_progress', report_available: true })).toBe(false);
    expect(isReportReady(undefined)).toBe(false);
  });
});

describe('report readiness states', () => {
  const available = { status: 'completed', report_available: true };

  it('maps report_status onto readiness, treating legacy payloads as ready', () => {
    expect(reportReadiness({ ...available, report_status: 'ready' })).toBe('ready');
    expect(reportReadiness({ ...available, report_status: 'generating' })).toBe('generating');
    expect(reportReadiness({ ...available, report_status: 'failed' })).toBe('failed');
    expect(reportReadiness(available)).toBe('ready');
    expect(reportReadiness({ status: 'in_progress', report_status: 'ready' })).toBeNull();
  });

  it('only treats ready reports as openable', () => {
    expect(isReportReady({ ...available, report_status: 'generating' })).toBe(false);
    expect(isReportReady({ ...available, report_status: 'failed' })).toBe(false);
    expect(isReportGenerating({ ...available, report_status: 'generating' })).toBe(true);
  });

  it('polls only while synthesis is actively generating', () => {
    expect(isPayloadGenerating({ synthesis_status: 'generating', report_status: 'generating' })).toBe(true);
    expect(isPayloadGenerating({ synthesis_status: 'pending', report_status: 'generating' })).toBe(false);
    expect(isPayloadGenerating({ report_status: 'generating' })).toBe(true);
    expect(isPayloadGenerating(null)).toBe(false);
    expect(isPayloadFailed({ report_status: 'failed' })).toBe(true);
    expect(isPayloadFailed({ synthesis_status: 'ok', report_status: 'ready' })).toBe(false);
  });

  it('recognises the synthesis cap error code', () => {
    expect(isSynthesisCapError({ code: 'SYNTHESIS_CAP' })).toBe(true);
    expect(isSynthesisCapError(new Error('x'))).toBe(false);
  });
});
