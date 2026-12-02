import React from 'react';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { invalidateQuery } from '../../lib/query-cache';
import AssessmentHistory from './AssessmentHistory';

const { listCorporates, getPackages, getCandidates, downloadReport, toast } = vi.hoisted(() => ({
  listCorporates: vi.fn(),
  getPackages: vi.fn(),
  getCandidates: vi.fn(),
  downloadReport: vi.fn(),
  toast: vi.fn(),
}));

vi.mock('../../lib/adminApi', async (importOriginal) => {
  const actual = await importOriginal();
  return {
    ...actual,
    adminApi: {
      ...actual.adminApi,
      listCorporates,
      getPackages,
      getCandidates,
      downloadReport,
    },
  };
});

vi.mock('../../components/ui/useToast', () => ({
  useToast: () => ({ toast }),
}));

// Needs AuthProvider; unrelated to candidate status rendering.
vi.mock('../../components/InviteCandidateForm', () => ({ default: () => null }));

const CORP = { id: 'corp-1', name: 'Acme', slug: 'acme', contact_email: null };
const PKG = {
  id: 'pkg-1',
  corporate_id: 'corp-1',
  title: 'Analyst Suite',
  status: 'published',
  is_active: true,
  close_time: '2026-11-01T00:00:00Z',
  candidate_count: 2,
};

const modules = [
  { assessment_id: 'a1', title: 'SQL', position: 0, status: 'completed', answered_questions: 10, total_questions: 10 },
  { assessment_id: 'a2', title: 'Logic', position: 1, status: 'time_up', answered_questions: 7, total_questions: 10 },
  { assessment_id: 'a3', title: 'Values', position: 2, status: 'not_started', answered_questions: 0, total_questions: 6 },
];

const incomplete = {
  id: 'cand-1',
  corporate_id: 'corp-1',
  package_id: 'pkg-1',
  full_name: 'Ada Lovelace',
  email: 'ada@example.com',
  total_assessments: 3,
  completed_assessments: 2,
  logged_in_at: '2026-10-20T00:00:00Z',
  pipeline_status: 'incomplete',
  deadline_passed: true,
  report_available: true,
  assessments: modules,
};

const notStarted = {
  ...incomplete,
  id: 'cand-2',
  full_name: 'Bob Byte',
  email: 'bob@example.com',
  completed_assessments: 0,
  logged_in_at: null,
  report_available: false,
  assessments: modules.map((m) => ({ ...m, status: 'not_started', answered_questions: 0 })),
};

function renderPage() {
  return render(
    <MemoryRouter initialEntries={['/admin/history/corp-1/pkg-1']}>
      <Routes>
        <Route path="/admin/history/:companyId/:packageId" element={<AssessmentHistory />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('AssessmentHistory incomplete candidates', () => {
  beforeEach(() => {
    invalidateQuery();
    vi.clearAllMocks();
    listCorporates.mockResolvedValue([CORP]);
    getPackages.mockResolvedValue([PKG]);
    getCandidates.mockResolvedValue([incomplete, notStarted]);
    downloadReport.mockResolvedValue(undefined);
  });

  it('shows Incomplete with X / Y and allows downloading a partial report', async () => {
    const user = userEvent.setup();
    renderPage();

    const row = (await screen.findByText('Ada Lovelace')).closest('li');
    expect(within(row).getByText('Incomplete')).toBeInTheDocument();
    expect(
      within(row).getByText('Incomplete - 2 / 3 assessments completed'),
    ).toBeInTheDocument();

    await user.click(within(row).getByRole('button', { name: 'Download Report' }));
    expect(downloadReport).toHaveBeenCalledWith('cand-1');
  });

  it('hides Download Report for an incomplete candidate with nothing finished', async () => {
    renderPage();
    const row = (await screen.findByText('Bob Byte')).closest('li');
    expect(within(row).getByText('Incomplete - 0 / 3 assessments completed')).toBeInTheDocument();
    expect(within(row).queryByRole('button', { name: 'Download Report' })).not.toBeInTheDocument();
  });

  it('expands per-assessment status and question counts', async () => {
    const user = userEvent.setup();
    renderPage();
    const row = (await screen.findByText('Ada Lovelace')).closest('li');

    await user.click(within(row).getByRole('button', { name: 'Details' }));

    expect(within(row).getByText('Time up')).toBeInTheDocument();
    expect(within(row).getByText('7 / 10 questions answered')).toBeInTheDocument();
    expect(within(row).getByText('Not started')).toBeInTheDocument();
    expect(within(row).getByText('0 / 6 questions answered')).toBeInTheDocument();
  });
});
