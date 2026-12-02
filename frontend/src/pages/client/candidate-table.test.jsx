import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import CandidateTable from './candidate-table';

const navigate = vi.fn();
vi.mock('react-router-dom', async (importOriginal) => ({
  ...(await importOriginal()),
  useNavigate: () => navigate,
}));

const modules = [
  ...Array.from({ length: 4 }, (_, i) => ({
    assessment_id: `m${i}`,
    title: `Module ${i + 1}`,
    position: i,
    status: 'completed',
    answered_questions: 10,
    total_questions: 10,
  })),
  {
    assessment_id: 'm4',
    title: 'Timed Logic',
    position: 4,
    status: 'time_up',
    answered_questions: 7,
    total_questions: 10,
  },
  {
    assessment_id: 'm5',
    title: 'Values',
    position: 5,
    status: 'not_started',
    answered_questions: 0,
    total_questions: 12,
  },
  {
    assessment_id: 'm6',
    title: 'Culture',
    position: 6,
    status: 'not_started',
    answered_questions: 0,
    total_questions: 8,
  },
];

const incomplete = {
  candidate_id: 'cand-1',
  name: 'Ada Lovelace',
  email: 'ada@example.com',
  status: 'incomplete',
  raw_score: null,
  completed_assessments: 5,
  total_assessments: 7,
  report_available: true,
  report_path: '/client/candidates/cand-1',
  assessments: modules,
};

function renderTable(candidates) {
  return render(
    <MemoryRouter>
      <CandidateTable candidates={candidates} />
    </MemoryRouter>,
  );
}

describe('CandidateTable incomplete candidates', () => {
  it('shows Incomplete with X / Y and enables the report after the deadline', async () => {
    const user = userEvent.setup();
    renderTable([incomplete]);

    expect(screen.getByText('Incomplete')).toBeInTheDocument();
    expect(screen.getByText('Incomplete - 5 / 7 assessments completed')).toBeInTheDocument();
    const view = screen.getByRole('button', { name: /view report/i });
    expect(view).toBeEnabled();
    await user.click(view);
    expect(navigate).toHaveBeenCalledWith('/client/candidates/cand-1');
  });

  it('expands per-assessment status and question counts', async () => {
    const user = userEvent.setup();
    renderTable([incomplete]);

    expect(screen.queryByText('Timed Logic')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Details' }));

    expect(screen.getByText('Time up')).toBeInTheDocument();
    expect(screen.getByText('7 / 10 questions answered')).toBeInTheDocument();
    expect(screen.getAllByText('Not started')).toHaveLength(2);
    expect(screen.getByText('0 / 12 questions answered')).toBeInTheDocument();
    expect(screen.getAllByText('Completed')).toHaveLength(4);
  });

  it('keeps the report disabled for an incomplete candidate with nothing finished', () => {
    renderTable([
      { ...incomplete, completed_assessments: 0, report_available: false, report_path: null },
    ]);
    const view = screen.getByRole('button', { name: /view report/i });
    expect(view).toBeDisabled();
    expect(view).toHaveAttribute(
      'title',
      'Available once the candidate completes all assessments or the deadline passes',
    );
  });
});
