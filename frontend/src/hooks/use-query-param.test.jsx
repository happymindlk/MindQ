import React from 'react';
import { describe, expect, it } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { useQueryParam } from './use-query-param';

let setter;

function Probe({ paramKey = 'q', defaultValue }) {
  const [value, setValue] = useQueryParam(paramKey, defaultValue);
  const location = useLocation();
  setter = setValue;
  return (
    <>
      <span data-testid="value">{value}</span>
      <span data-testid="search">{location.search}</span>
    </>
  );
}

function renderAt(url, props) {
  return render(
    <MemoryRouter initialEntries={[url]}>
      <Probe {...props} />
    </MemoryRouter>,
  );
}

describe('useQueryParam', () => {
  it('reads the initial value from the URL', () => {
    renderAt('/list?q=acme');
    expect(screen.getByTestId('value').textContent).toBe('acme');
  });

  it('falls back to the default when the param is absent', () => {
    renderAt('/list', { paramKey: 'tab', defaultValue: 'all' });
    expect(screen.getByTestId('value').textContent).toBe('all');
  });

  it('writes the value and preserves unrelated params', () => {
    renderAt('/list?assessment=m1');
    act(() => setter('acme'));
    expect(screen.getByTestId('value').textContent).toBe('acme');
    const params = new URLSearchParams(screen.getByTestId('search').textContent);
    expect(params.get('q')).toBe('acme');
    expect(params.get('assessment')).toBe('m1');
  });

  it('removes the param for empty or default values', () => {
    renderAt('/list?q=acme&tab=technical', { paramKey: 'tab', defaultValue: 'all' });
    act(() => setter('all'));
    expect(screen.getByTestId('search').textContent).toBe('?q=acme');
  });

  it('clears the param when set to an empty string', () => {
    renderAt('/list?q=acme');
    act(() => setter(''));
    expect(screen.getByTestId('search').textContent).toBe('');
  });
});
