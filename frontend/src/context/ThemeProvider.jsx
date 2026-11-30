import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { ThemeContext } from './theme-context';

const THEME_STORAGE_KEY = 'theme';
const DARK_QUERY = '(prefers-color-scheme: dark)';

/**
 * Normalises a raw stored value into a manual theme override.
 *
 * @param {unknown} value
 * @returns {'light' | 'dark' | null} The override, or `null` when the value is not a valid theme.
 */
function toOverride(value) {
  return value === 'light' || value === 'dark' ? value : null;
}

/**
 * Reads the persisted manual theme override.
 *
 * @returns {'light' | 'dark' | null} Stored override, or `null` when unset or storage is unavailable.
 */
function readStoredOverride() {
  try {
    return toOverride(localStorage.getItem(THEME_STORAGE_KEY));
  } catch {
    return null;
  }
}

/**
 * Returns the OS color-scheme media query list, when the browser supports it.
 *
 * @returns {MediaQueryList | null}
 */
function getDarkQuery() {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return null;
  return window.matchMedia(DARK_QUERY);
}

/**
 * Reads the OS color scheme.
 *
 * @returns {'light' | 'dark'} `dark` when the OS prefers dark or the preference cannot be read.
 */
function readSystemTheme() {
  const query = getDarkQuery();
  if (!query) return 'dark';
  return query.matches ? 'dark' : 'light';
}

function applyThemeClass(theme) {
  const root = document.documentElement;
  root.classList.toggle('dark', theme === 'dark');
  root.style.colorScheme = theme;
}

/**
 * Resolves the active light/dark theme and toggles the `dark` class on `<html>`.
 *
 * The OS color scheme is the default and is followed live. A manual toggle stores
 * an override in localStorage, which then wins until it is cleared; overrides made
 * in other tabs are mirrored through the `storage` event.
 */
export function ThemeProvider({ children }) {
  const [override, setOverride] = useState(readStoredOverride);
  const [systemTheme, setSystemTheme] = useState(readSystemTheme);
  const theme = override ?? systemTheme;

  useEffect(() => {
    applyThemeClass(theme);
  }, [theme]);

  useEffect(() => {
    const query = getDarkQuery();
    if (!query) return undefined;
    const onChange = (event) => setSystemTheme(event.matches ? 'dark' : 'light');
    // Safari < 14 only implements the deprecated addListener API.
    if (typeof query.addEventListener === 'function') {
      query.addEventListener('change', onChange);
      return () => query.removeEventListener('change', onChange);
    }
    query.addListener(onChange);
    return () => query.removeListener(onChange);
  }, []);

  useEffect(() => {
    const onStorage = (event) => {
      // `key === null` means another tab called localStorage.clear(); a null
      // `newValue` means the override was removed. Garbage values are ignored.
      if (event.key !== THEME_STORAGE_KEY && event.key !== null) return;
      if (event.key === null || event.newValue === null) {
        setOverride(null);
        return;
      }
      const next = toOverride(event.newValue);
      if (next) setOverride(next);
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, []);

  const persistOverride = useCallback((next) => {
    setOverride(next);
    try {
      if (next) localStorage.setItem(THEME_STORAGE_KEY, next);
      else localStorage.removeItem(THEME_STORAGE_KEY);
    } catch (err) {
      console.warn('Theme preference could not be persisted:', err);
    }
  }, []);

  const setTheme = useCallback(
    (next) => persistOverride(next === 'light' ? 'light' : 'dark'),
    [persistOverride],
  );

  const toggleTheme = useCallback(() => {
    persistOverride(theme === 'dark' ? 'light' : 'dark');
  }, [persistOverride, theme]);

  const resetToSystemTheme = useCallback(() => persistOverride(null), [persistOverride]);

  const value = useMemo(
    () => ({
      theme,
      setTheme,
      toggleTheme,
      resetToSystemTheme,
      isDark: theme === 'dark',
      followsSystem: override === null,
    }),
    [theme, setTheme, toggleTheme, resetToSystemTheme, override],
  );

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}
