import React from 'react';
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import ClientStatusBadge from './client-status-badge';

describe('ClientStatusBadge', () => {
  it.each([
    ['invited', 'Invited'],
    ['in_progress', 'In Progress'],
    ['completed', 'Completed'],
    ['incomplete', 'Incomplete'],
  ])('renders %s as %s', (status, label) => {
    render(<ClientStatusBadge status={status} />);
    expect(screen.getByText(label)).toBeInTheDocument();
  });

  it('falls back to Invited for unknown statuses', () => {
    render(<ClientStatusBadge status="mystery" />);
    expect(screen.getByText('Invited')).toBeInTheDocument();
  });
});
