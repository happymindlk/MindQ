import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { act } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../lib/api-error';
import AdminLogin from './Login';

const { requestAdminOtp, verifyAdminOtp, establishAdminSession, refreshMembership } = vi.hoisted(() => ({
  requestAdminOtp: vi.fn(),
  verifyAdminOtp: vi.fn(),
  establishAdminSession: vi.fn(),
  refreshMembership: vi.fn(),
}));

vi.mock('../../features/admin-auth/admin-otp-api', () => ({
  requestAdminOtp,
  verifyAdminOtp,
  establishAdminSession,
}));

vi.mock('../../context/useAuth', () => ({
  useAuth: () => ({ refreshMembership }),
}));

vi.mock('../../lib/supabaseClient', () => ({
  isSupabaseConfigured: true,
  supabase: { auth: {} },
}));

function renderLogin() {
  return render(
    <MemoryRouter initialEntries={['/admin/login']}>
      <Routes>
        <Route path="/admin/login" element={<AdminLogin />} />
        <Route path="/admin/dashboard" element={<h1>Ops dashboard</h1>} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  requestAdminOtp.mockReset();
  verifyAdminOtp.mockReset();
  establishAdminSession.mockReset();
  refreshMembership.mockReset();
  requestAdminOtp.mockResolvedValue({ status: 'otp_required', temp_token: 't'.repeat(24) });
  verifyAdminOtp.mockResolvedValue({
    access_token: 'access',
    refresh_token: 'refresh',
    expires_in: 3600,
    user: { id: '1', email: 'ops@mindq.com', full_name: null, role: 'admin', corporate_id: 'c' },
  });
  establishAdminSession.mockResolvedValue(undefined);
  refreshMembership.mockResolvedValue({ corporateId: 'c', role: 'admin' });
});

describe('AdminLogin OTP', () => {
  it('does not link to the candidate or client portals', () => {
    renderLogin();
    expect(screen.queryByRole('link', { name: /candidate access/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /client access/i })).not.toBeInTheDocument();
  });

  it('moves to the code form when the password step requires a code', async () => {
    const user = userEvent.setup();
    renderLogin();
    await user.type(screen.getByLabelText('Email'), 'ops@mindq.com');
    await user.type(screen.getByLabelText('Password'), 'secret');
    await user.click(screen.getByRole('button', { name: 'Sign In' }));

    expect(await screen.findByText('Enter the 6-digit verification code sent to your registered email address.')).toBeInTheDocument();
    expect(screen.queryByText(/Code expires in/)).not.toBeInTheDocument();
    const resend = screen.getByRole('button', { name: /^Resend OTP$/ });
    expect(resend).toBeDisabled();
    expect(resend).toHaveAttribute('data-state', 'cooldown');
    expect(resend.className).not.toMatch(/(^|\s)bg-primary(\s|$)/);
    expect(screen.queryByText('t'.repeat(24))).not.toBeInTheDocument();
  });

  it('verifies a pasted code and opens the admin dashboard', async () => {
    const user = userEvent.setup();
    renderLogin();
    await user.type(screen.getByLabelText('Email'), 'ops@mindq.com');
    await user.type(screen.getByLabelText('Password'), 'secret');
    await user.click(screen.getByRole('button', { name: 'Sign In' }));
    await screen.findByLabelText('Digit 1 of 6');
    await user.click(screen.getByLabelText('Digit 1 of 6'));
    await user.paste('123456');

    await waitFor(() => {
      expect(verifyAdminOtp).toHaveBeenCalledWith('t'.repeat(24), '123456', { signal: expect.any(AbortSignal) });
    });
    expect(await screen.findByRole('heading', { name: 'Ops dashboard' })).toBeInTheDocument();
    expect(establishAdminSession).toHaveBeenCalled();
    expect(refreshMembership).toHaveBeenCalled();
  });

  it('shows the server message for an invalid code', async () => {
    verifyAdminOtp.mockRejectedValue(new ApiError('Invalid or expired verification code', 401));
    const user = userEvent.setup();
    renderLogin();
    await user.type(screen.getByLabelText('Email'), 'ops@mindq.com');
    await user.type(screen.getByLabelText('Password'), 'secret');
    await user.click(screen.getByRole('button', { name: 'Sign In' }));
    await screen.findByLabelText('Digit 1 of 6');
    await user.click(screen.getByLabelText('Digit 1 of 6'));
    await user.paste('000000');

    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid or expired verification code');
    expect(screen.queryByRole('heading', { name: 'Ops dashboard' })).not.toBeInTheDocument();
  });

  it('reports an expired code from the server on the verification card', async () => {
    verifyAdminOtp.mockRejectedValue(new ApiError('OTP expired. Request a new OTP.', 401));
    const user = userEvent.setup();
    renderLogin();
    await user.type(screen.getByLabelText('Email'), 'ops@mindq.com');
    await user.type(screen.getByLabelText('Password'), 'secret');
    await user.click(screen.getByRole('button', { name: 'Sign In' }));
    await screen.findByLabelText('Digit 1 of 6');
    await user.click(screen.getByLabelText('Digit 1 of 6'));
    await user.paste('123456');

    expect(await screen.findByRole('alert')).toHaveTextContent('OTP expired. Request a new OTP.');
    expect(screen.getByRole('heading', { name: 'Verification code' })).toBeInTheDocument();
    expect(screen.queryByLabelText('Email')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Digit 1 of 6')).toBeDisabled();
  });
});

describe('AdminLogin OTP timers', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  async function reachOtp() {
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderLogin();
    await user.type(screen.getByLabelText('Email'), 'ops@mindq.com');
    await user.type(screen.getByLabelText('Password'), 'secret');
    await user.click(screen.getByRole('button', { name: 'Sign In' }));
    await screen.findByLabelText('Digit 1 of 6');
    return user;
  }

  it('enables Resend OTP in primary purple after the 2-minute cooldown, with no timer text', async () => {
    await reachOtp();
    const resend = screen.getByRole('button', { name: /^Resend OTP$/ });
    await act(async () => {
      vi.advanceTimersByTime(119_000);
    });
    expect(resend).toBeDisabled();

    await act(async () => {
      vi.advanceTimersByTime(1_000);
    });
    expect(resend).toBeEnabled();
    expect(resend).toHaveAttribute('data-state', 'ready');
    expect(resend.className).toMatch(/(^|\s)bg-primary(\s|$)/);
    expect(resend).toHaveTextContent(/^Resend OTP$/);
    expect(screen.queryByText(/\d{2}:\d{2}/)).not.toBeInTheDocument();
  });

  it('shows the expired message once the code times out and does not call verify', async () => {
    await reachOtp();
    await act(async () => {
      vi.advanceTimersByTime(5 * 60 * 1000);
    });
    expect(screen.getByRole('alert')).toHaveTextContent('OTP expired. Request a new OTP.');
    expect(screen.getByLabelText('Digit 1 of 6')).toBeDisabled();
    expect(verifyAdminOtp).not.toHaveBeenCalled();
  });
});
