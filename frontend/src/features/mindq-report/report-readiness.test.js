import { describe, expect, it } from 'vitest';
import { isReportReady } from './report-readiness';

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
