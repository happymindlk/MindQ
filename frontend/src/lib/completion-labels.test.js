import { describe, expect, it } from 'vitest';
import {
  completionLabel,
  effectiveModuleStatus,
  moduleStatusLabel,
  questionProgressLabel,
} from './completion-labels';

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

  it('treats a fully answered (32/32) time-up module as Completed', () => {
    expect(
      effectiveModuleStatus({ status: 'time_up', answered_questions: 32, total_questions: 32 }),
    ).toBe('completed');
    expect(
      effectiveModuleStatus({ status: 'time_up', answered_questions: 20, total_questions: 32 }),
    ).toBe('time_up');
    expect(
      effectiveModuleStatus({ status: 'time_up', answered_questions: 0, total_questions: 0 }),
    ).toBe('time_up');
    expect(
      effectiveModuleStatus({ status: 'in_progress', answered_questions: 32, total_questions: 32 }),
    ).toBe('in_progress');
    expect(effectiveModuleStatus(undefined)).toBe('not_started');
  });
});
