import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import PackageAccordion from './package-accordion';

vi.mock('../../components/ui/useToast', () => ({ useToast: () => ({ toast: vi.fn() }) }));
vi.mock('./candidate-table', () => ({ default: () => null }));
vi.mock('../../features/mindq-report/download-all-reports-button', () => ({ default: () => null }));

const basePkg = {
  id: 'p1',
  title: 'Backend Suite',
  target_role: 'Engineer',
  access_code: 'PIN99',
  candidate_path: '/portal?code=PIN99',
  total_invited: 0,
  total_completed: 0,
  candidates: [],
};

function renderCard(pkg) {
  return render(
    <ul>
      <PackageAccordion pkg={pkg} open onToggle={() => {}} companyName="Acme" />
    </ul>,
  );
}

describe('PackageAccordion deadline', () => {
  it('shows the exact Sri Lanka deadline on the suite card and share banner', () => {
    // Far-future so the label reads "Closes" regardless of when tests run.
    renderCard({ ...basePkg, close_time: '2099-10-30T23:59:00Z' });
    const header = screen.getByRole('button', { expanded: true });
    expect(header).toHaveTextContent('Closes 31 Oct 2099, 5:29 AM');
    expect(header).toHaveTextContent('(Sri Lanka Time - GMT+5:30)');
    expect(header.querySelector('time')).toHaveAttribute('dateTime', '2099-10-30T23:59:00Z');
    expect(
      screen.getByText('31 Oct 2099, 5:29 AM (Sri Lanka Time - GMT+5:30)', { selector: 'dd' }),
    ).toBeInTheDocument();
  });

  it('marks a past deadline as Closed', () => {
    renderCard({ ...basePkg, close_time: '2020-01-01T00:00:00Z' });
    expect(screen.getByRole('button', { expanded: true })).toHaveTextContent(
      'Closed 1 Jan 2020, 5:30 AM',
    );
  });

  it('shows a No fixed deadline fallback when the suite has no close time', () => {
    renderCard({ ...basePkg, close_time: null });
    expect(screen.getByRole('button', { expanded: true })).toHaveTextContent('No fixed deadline');
    expect(screen.getByText('No fixed deadline', { selector: 'dd' })).toBeInTheDocument();
  });
});
