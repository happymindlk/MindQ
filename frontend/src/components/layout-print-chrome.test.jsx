import React from 'react';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';

/**
 * Printing a report page (browser print / Save as PDF) must show only the
 * report sheet: the app header, sidebar, footer and toasts are hidden, and the
 * shell adds no padding, scroll container or clipping around the A4 sheet.
 */
vi.mock('./keep-alive-outlet', () => ({
  default: () => <div data-testid="report-page">report</div>,
}));
vi.mock('./ThemeToggle', () => ({ default: () => null }));
vi.mock('../hooks/use-idle-timer', () => ({ useIdleTimer: () => undefined }));
vi.mock('../lib/query-cache', () => ({ cachedQuery: () => Promise.resolve(null) }));
vi.mock('../pages/client/use-client-session', () => ({
  useClientSession: () => ({
    corporate: { name: 'Acme', logo_url: null },
    signOut: vi.fn(),
    lock: vi.fn(),
    isAuthenticated: false,
  }),
}));
vi.mock('../context/useAuth', () => ({
  useAuth: () => ({
    user: { email: 'admin@example.com' },
    profile: { full_name: 'Admin User', role: 'admin' },
    signOut: vi.fn(),
    lockSession: vi.fn(),
  }),
}));

import ClientLayout from './ClientLayout';
import Layout from './Layout';

const hiddenInPrint = (el) => Boolean(el.closest('.print\\:hidden'));

function classesUpTo(el, stop) {
  const classes = [];
  for (let node = el.parentElement; node && node !== stop; node = node.parentElement) {
    classes.push(node.className || '');
  }
  return classes;
}

describe('report print chrome', () => {
  it('client shell prints only the report page', () => {
    const { container } = render(
      <MemoryRouter initialEntries={['/client/candidates/cand-1/report']}>
        <ClientLayout />
      </MemoryRouter>,
    );
    expect(hiddenInPrint(container.querySelector('header'))).toBe(true);
    expect(hiddenInPrint(container.querySelector('footer'))).toBe(true);
    expect(hiddenInPrint(screen.getByRole('button', { name: /sign out/i }))).toBe(true);

    const page = screen.getByTestId('report-page');
    expect(hiddenInPrint(page)).toBe(false);
    const main = page.closest('main');
    expect(main.className).toContain('print:p-0');
    expect(main.className).toContain('print:max-w-none');
  });

  it('admin shell hides the sidebar and header and stops clipping the report', () => {
    const { container } = render(
      <MemoryRouter initialEntries={['/admin/candidates/cand-1/report']}>
        <Layout />
      </MemoryRouter>,
    );
    expect(hiddenInPrint(screen.getByRole('complementary', { name: 'Primary navigation' }))).toBe(true);
    expect(hiddenInPrint(container.querySelector('header'))).toBe(true);

    const page = screen.getByTestId('report-page');
    expect(hiddenInPrint(page)).toBe(false);
    // Every scroll / overflow container between the page and the shell root
    // must turn visible in print, or the browser prints only the first screen.
    for (const cls of classesUpTo(page, container)) {
      if (/\boverflow-(hidden|y-auto|auto)\b/.test(cls)) {
        expect(cls).toContain('print:overflow-visible');
      }
    }
    expect(page.closest('main').className).toContain('print:p-0');
  });
});
