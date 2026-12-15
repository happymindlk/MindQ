import { describe, expect, it } from 'vitest';
import { DEFAULT_REPORT_PLAN, normalizeReportPlan, reportPlanLabel } from './report-plan';

describe('report plan', () => {
  it('defaults existing and unknown packages to Plan B', () => {
    expect(DEFAULT_REPORT_PLAN).toBe('B');
    for (const value of [undefined, null, '', 'D', 'essentials', 3]) {
      expect(normalizeReportPlan(value)).toBe('B');
    }
  });

  it('keeps valid plans and tolerates case and whitespace', () => {
    expect(normalizeReportPlan('A')).toBe('A');
    expect(normalizeReportPlan(' c ')).toBe('C');
  });

  it('labels Plan A as Essentials and Plans B and C as Full', () => {
    expect(reportPlanLabel('A')).toBe('Plan A, Essentials report');
    expect(reportPlanLabel('B')).toBe('Plan B, Full report');
    expect(reportPlanLabel('C')).toBe('Plan C, Full report');
    expect(reportPlanLabel(undefined)).toBe('Plan B, Full report');
  });
});
