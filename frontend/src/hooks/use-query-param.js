import { useCallback } from 'react';
import { useSearchParams } from 'react-router-dom';

/**
 * A single string URL query param exposed like `useState`, so list filters
 * survive refresh, Back, and shared links.
 *
 * - Empty values and `defaultValue` are removed from the URL (clean links).
 * - Other params (e.g. the builder's open-module id) are preserved.
 * - Updates use `replace`, so typing does not push one history entry per key.
 *
 * @param {string} key query param name
 * @param {string} [defaultValue='']
 * @returns {[string, (value: string | null | undefined) => void]}
 */
export function useQueryParam(key, defaultValue = '') {
  const [searchParams, setSearchParams] = useSearchParams();
  const value = searchParams.get(key) ?? defaultValue;

  const setValue = useCallback(
    (nextValue) => {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          if (nextValue == null || nextValue === '' || nextValue === defaultValue) {
            next.delete(key);
          } else {
            next.set(key, String(nextValue));
          }
          return next;
        },
        { replace: true },
      );
    },
    [key, defaultValue, setSearchParams],
  );

  return [value, setValue];
}
