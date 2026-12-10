import React from 'react';
import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import ModuleProgressList from './module-progress-list';

const base = { assessment_id: 'a1', title: 'IPIP-IPC' };

describe('ModuleProgressList', () => {
  it('renders a timer auto-submitted 32/32 module as Completed', () => {
    render(
      <ModuleProgressList
        modules={[{ ...base, status: 'time_up', answered_questions: 32, total_questions: 32 }]}
      />,
    );
    expect(screen.getByText('32 / 32 questions answered')).toBeInTheDocument();
    expect(screen.getByText('Completed')).toBeInTheDocument();
    expect(screen.queryByText('Time up')).not.toBeInTheDocument();
  });

  it('keeps Time up when questions were left unanswered', () => {
    render(
      <ModuleProgressList
        modules={[{ ...base, status: 'time_up', answered_questions: 20, total_questions: 32 }]}
      />,
    );
    expect(screen.getByText('Time up')).toBeInTheDocument();
  });
});
