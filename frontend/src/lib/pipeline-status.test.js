import { describe, expect, it } from 'vitest';
import { PIPELINE_BADGE_VARIANT, PIPELINE_LABEL, pipelineStatus } from './pipeline-status';

describe('pipelineStatus', () => {
  it('keeps the server incomplete status after the deadline', () => {
    const row = { total_assessments: 7, completed_assessments: 5, pipeline_status: 'incomplete' };
    expect(pipelineStatus(row)).toBe('incomplete');
    expect(PIPELINE_LABEL.incomplete).toBe('Incomplete');
    expect(PIPELINE_BADGE_VARIANT.incomplete).toBe('danger');
  });

  it('never shows a fully finished package as incomplete', () => {
    expect(
      pipelineStatus({ total_assessments: 7, completed_assessments: 7, pipeline_status: 'incomplete' }),
    ).toBe('completed');
  });

  it('falls back to counts without a server status', () => {
    expect(pipelineStatus({ total_assessments: 3, completed_assessments: 1 })).toBe('scoring');
    expect(pipelineStatus({ total_assessments: 3, completed_assessments: 0 })).toBe('pending');
  });
});
