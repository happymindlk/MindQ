import { describe, expect, it } from 'vitest';
import { completionLabel, moduleStatusLabel, questionProgressLabel } from './completion-labels';

describe('completion labels', () => {
  it('formats the incomplete session count', () => {
    expect(completionLabel({ completed_assessments: 5, total_assessments: 7 })).toBe(
      'Incomplete - 5 / 7 assessments completed',
    );
  });

  it('formats per-assessment question progress', () => {
    expect(questionProgressLabel({ answered_questions: 7, total_questions: 10 })).toBe(
      '7 / 10 questions answered',
    );
    expect(questionProgressLabel({})).toBe('0 / 0 questions answered');
  });

  it('labels module statuses, treating unknown values as Not started', () => {
    expect(moduleStatusLabel('completed')).toBe('Completed');
    expect(moduleStatusLabel('time_up')).toBe('Time up');
    expect(moduleStatusLabel('in_progress')).toBe('In progress');
    expect(moduleStatusLabel('not_started')).toBe('Not started');
    expect(moduleStatusLabel(undefined)).toBe('Not started');
  });
});
