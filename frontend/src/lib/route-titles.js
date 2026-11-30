import { matchPath } from 'react-router-dom';

export const APP_NAME = 'MindQ';

/**
 * Default tab title per route. First match wins, so list specific paths before
 * broader ones. Pages with data-driven titles (a candidate's name, a company)
 * refine these with `usePageTitle`.
 */
const ROUTE_TITLES = [
  ['/admin/login', 'Admin sign in'],
  ['/admin/forgot-password', 'Forgot password'],
  ['/admin/reset-password', 'Reset password'],
  ['/pending-approval', 'Pending approval'],
  ['/public/track/:secret', 'Assessment progress'],

  ['/admin', 'Manage Corporates'],
  ['/admin/dashboard', 'Manage Corporates'],
  ['/admin/corporates', 'Corporates'],
  ['/admin/corporates/:corporateId', 'Corporate'],
  ['/admin/library', 'Standard Library'],
  ['/admin/packages/create', 'Suite Builder'],
  ['/admin/packages/edit/:packageId', 'Suite Builder'],
  ['/admin/packages/:packageId', 'Suite Builder'],
  ['/admin/history/*', 'Assessment History'],
  ['/admin/candidates/:candidateId/report', 'Assessment Report'],
  ['/admin/candidates/:candidateId', 'Candidate report'],
  ['/admin/settings', 'Account Settings'],

  ['/client/login', 'HR sign in'],
  ['/client/review/:packageToken', 'Technical review'],
  ['/client/dashboard', 'Candidate Pipeline'],
  ['/client/candidates/:candidateId', 'Assessment Report'],

  ['/candidate/login', 'Candidate sign in'],
  ['/portal', 'Candidate sign in'],
  ['/portal/guidelines', 'Assessment Guidelines'],
  ['/portal/dashboard', 'My assessments'],
  ['/portal/test/:testId', 'Assessment in progress'],
];

export function formatDocumentTitle(title) {
  const trimmed = typeof title === 'string' ? title.trim() : '';
  return trimmed ? `${trimmed} · ${APP_NAME}` : APP_NAME;
}

export function routeTitleFor(pathname) {
  const match = ROUTE_TITLES.find(([pattern]) => matchPath({ path: pattern, end: true }, pathname));
  return match ? match[1] : null;
}
