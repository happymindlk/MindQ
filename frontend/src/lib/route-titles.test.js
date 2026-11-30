import { describe, expect, it } from 'vitest';
import { formatDocumentTitle, routeTitleFor } from './route-titles';

describe('routeTitleFor', () => {
  it.each([
    ['/admin/dashboard', 'Manage Corporates'],
    ['/admin/history/abc/def', 'Assessment History'],
    ['/admin/history', 'Assessment History'],
    ['/admin/candidates/42/report', 'Assessment Report'],
    ['/admin/candidates/42', 'Candidate report'],
    ['/client/dashboard', 'Candidate Pipeline'],
    ['/portal/test/7', 'Assessment in progress'],
  ])('maps %s to %s', (pathname, title) => {
    expect(routeTitleFor(pathname)).toBe(title);
  });

  it('returns null for unknown routes', () => {
    expect(routeTitleFor('/nowhere')).toBeNull();
  });
});

describe('formatDocumentTitle', () => {
  it('suffixes the app name', () => {
    expect(formatDocumentTitle('Jane Doe')).toBe('Jane Doe · MindQ');
  });

  it('falls back to the app name for empty titles', () => {
    expect(formatDocumentTitle(null)).toBe('MindQ');
    expect(formatDocumentTitle('  ')).toBe('MindQ');
  });
});
