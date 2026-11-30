import { useEffect, useLayoutEffect } from 'react';
import { useLocation } from 'react-router-dom';
import { formatDocumentTitle, routeTitleFor } from '../lib/route-titles';

/**
 * Sets a data-driven tab title, e.g. a candidate's name. Pass a falsy value
 * while data is loading to keep the route default from `RouteTitle`.
 *
 * Runs as a passive effect so it lands after RouteTitle's layout effect in the
 * same commit and therefore wins on navigation.
 */
export function usePageTitle(title) {
  useEffect(() => {
    if (typeof title === 'string' && title.trim()) {
      document.title = formatDocumentTitle(title);
    }
  }, [title]);
}

/** Applies the per-route default title. Mount once inside the router. */
export function RouteTitle() {
  const { pathname } = useLocation();
  useLayoutEffect(() => {
    document.title = formatDocumentTitle(routeTitleFor(pathname));
  }, [pathname]);
  return null;
}
