import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import Login from './Login';

const { clearStale } = vi.hoisted(() => ({
  clearStale: vi.fn(),
}));

vi.mock('../../api/client', () => ({
  api: {
    candidate: {
      getDashboard: vi.fn(),
      sendCandidateOtp: vi.fn(),
      verifyCandidateOtp: vi.fn(),
      logout: vi.fn(),
    },
  },
}));

vi.mock('../../features/candidate-auth/candidate-otp-api', async (importOriginal) => {
  const actual = await importOriginal();
  return {
    ...actual,
    clearStaleCandidateSessionIfExpired: (...args) => clearStale(...args),
  };
});

vi.mock('../../features/assessment-runner/preview-runner', () => ({
  PreviewRunner: () => <div>preview</div>,
}));

function renderPortalLogin(path = '/portal?code=HM-PKG001-A') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/portal" element={<Login />} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  localStorage.clear();
  clearStale.mockReset();
  clearStale.mockImplementation(async () => {
    localStorage.removeItem('candidateToken');
    localStorage.removeItem('candidateId');
    localStorage.removeItem('candidateName');
    localStorage.removeItem('candidateFirstName');
    localStorage.removeItem('candidateAccessCode');
    return true;
  });
});

describe('portal login expired session', () => {
  it('clears an expired stored JWT and shows OTP login without the token error', async () => {
    localStorage.setItem('candidateToken', 'expired-jwt');
    localStorage.setItem('candidateAccessCode', 'HM-PKG001-A');
    localStorage.setItem('candidateId', 'c1');

    renderPortalLogin('/portal?code=HM-PKG001-A');

    await waitFor(() => {
      expect(clearStale).toHaveBeenCalledTimes(1);
    });

    expect(
      await screen.findByRole('heading', { name: /Welcome to Your Assessment/i }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText(/Access Code/i)).toHaveValue('HM-PKG001-A');
    expect(screen.getByLabelText(/^Email$/i)).toBeInTheDocument();
    expect(screen.queryByText(/Invalid or expired token/i)).not.toBeInTheDocument();
    expect(localStorage.getItem('candidateToken')).toBeNull();
  });
});

const TEMP_TOKEN = 't'.repeat(24);

async function reachCodeStep() {
  api.candidate.sendCandidateOtp.mockResolvedValue({ temp_token: TEMP_TOKEN });
  renderPortalLogin('/portal?code=HM-PKG001-A');
  await screen.findByRole('heading', { name: /Welcome to Your Assessment/i });
  fireEvent.change(screen.getByLabelText(/First Name/i), { target: { value: 'Ada' } });
  fireEvent.change(screen.getByLabelText(/Last Name/i), { target: { value: 'Lovelace' } });
  fireEvent.change(screen.getByLabelText(/^Email$/i), { target: { value: 'ada@example.com' } });
  fireEvent.click(screen.getByRole('checkbox'));
  fireEvent.click(screen.getByRole('button', { name: /send verification code/i }));
  await screen.findByRole('heading', { name: /Check your inbox/i });
}

function digitBoxes() {
  return Array.from({ length: 6 }, (_, i) => screen.getByLabelText(`Digit ${i + 1} of 6`));
}

function pasteCode(text) {
  fireEvent.paste(screen.getByRole('group', { name: 'Verification code' }), {
    clipboardData: { getData: () => text },
  });
}

describe('portal OTP verification step', () => {
  beforeEach(() => {
    api.candidate.sendCandidateOtp.mockReset();
    api.candidate.verifyCandidateOtp.mockReset();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('does not render the one-time code label, helper text, or single wide input', async () => {
    await reachCodeStep();
    expect(screen.queryByText(/one-time code/i)).toBeNull();
    expect(
      screen.queryByText('6-digit code. Check spam if it does not arrive within a minute.'),
    ).toBeNull();
    expect(screen.queryByText(/Check spam/i)).toBeNull();
    expect(screen.queryByPlaceholderText('000000')).toBeNull();
  });

  it('renders six digit boxes that fill as digits are typed and enable Verify', async () => {
    await reachCodeStep();
    const boxes = digitBoxes();
    expect(boxes).toHaveLength(6);
    for (const box of boxes) {
      expect(box.className).toMatch(/\bfont-sans\b/);
      expect(box.className).toMatch(/tabular-nums/);
    }
    const verify = screen.getByRole('button', { name: /verify and continue/i });
    expect(verify).toBeDisabled();
    '123456'.split('').forEach((digit, i) => {
      fireEvent.change(digitBoxes()[i], { target: { value: digit } });
    });
    expect(digitBoxes().map((box) => box.value).join('')).toBe('123456');
    expect(verify).not.toBeDisabled();
  });

  it('accepts a pasted 6-digit code and verifies it', async () => {
    api.candidate.verifyCandidateOtp.mockReturnValue(new Promise(() => undefined));
    await reachCodeStep();
    pasteCode('123456');
    expect(digitBoxes().map((box) => box.value).join('')).toBe('123456');
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /verify and continue/i }));
    });
    expect(api.candidate.verifyCandidateOtp).toHaveBeenCalledWith(
      expect.objectContaining({ otp_code: '123456', temp_token: TEMP_TOKEN }),
      expect.anything(),
    );
  });

  it('starts "Resend OTP" grey and disabled, then turns purple and enabled after the cooldown', async () => {
    // Fake timers must be live before the cooldown interval starts; let real
    // time advance too so findBy* polling during setup still resolves.
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await reachCodeStep();
    const resend = screen.getByRole('button', { name: /^Resend OTP$/ });
    expect(resend.textContent).toBe('Resend OTP');
    expect(resend.querySelector('svg')).toBeNull();
    expect(screen.queryByText(/Resend OTP in/)).toBeNull();
    expect(resend).toBeDisabled();
    expect(resend.getAttribute('data-state')).toBe('cooldown');
    expect(resend.className.split(/\s+/)).toContain('disabled:text-slate-400');

    for (let i = 0; i < 59; i += 1) {
      act(() => {
        vi.advanceTimersByTime(1000);
      });
    }
    expect(resend).toBeDisabled();
    expect(resend.textContent).toBe('Resend OTP');

    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(resend).not.toBeDisabled();
    expect(resend.getAttribute('data-state')).toBe('ready');
    expect(resend.className.split(/\s+/)).toContain('text-primary');
    expect(resend.textContent).toBe('Resend OTP');
  });
});
