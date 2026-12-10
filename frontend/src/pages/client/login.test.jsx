import React from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ClientLogin from './login';

const { requestOtp, verifyOtp, signIn } = vi.hoisted(() => ({
  requestOtp: vi.fn(),
  verifyOtp: vi.fn(),
  signIn: vi.fn(),
}));

vi.mock('../../lib/clientApi', () => ({
  clientApi: { requestOtp, verifyOtp, getDashboard: vi.fn() },
}));

vi.mock('./use-client-session', () => ({
  useClientSession: () => ({ isAuthenticated: false, signIn }),
}));

function renderLogin() {
  return render(
    <MemoryRouter initialEntries={['/client/login']}>
      <ClientLogin />
    </MemoryRouter>,
  );
}

async function submitEmail() {
  fireEvent.change(screen.getByPlaceholderText('hr@company.com'), {
    target: { value: 'hr@acme.test' },
  });
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: /send code/i }));
  });
}

function digitBoxes() {
  return Array.from({ length: 6 }, (_, i) => screen.getByLabelText(`Digit ${i + 1} of 6`));
}

function pasteCode(text) {
  fireEvent.paste(screen.getByRole('group', { name: 'Verification code' }), {
    clipboardData: { getData: () => text },
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  requestOtp.mockReset();
  verifyOtp.mockReset();
  signIn.mockReset();
  requestOtp.mockResolvedValue('t'.repeat(24));
});

afterEach(() => {
  vi.useRealTimers();
});

describe('ClientLogin OTP timers', () => {
  it('runs one interval for the whole resend cooldown and none after it', async () => {
    const setIntervalSpy = vi.spyOn(window, 'setInterval');
    renderLogin();
    await submitEmail();
    const resend = screen.getByRole('button', { name: /^Resend OTP$/ });
    expect(resend.hasAttribute('disabled')).toBe(true);
    expect(resend.getAttribute('data-state')).toBe('cooldown');

    for (let i = 0; i < 30; i += 1) {
      act(() => {
        vi.advanceTimersByTime(1000);
      });
    }
    expect(screen.getByRole('button', { name: /^Resend OTP$/ })).toBeTruthy();
    expect(setIntervalSpy).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
    setIntervalSpy.mockRestore();
  });

  it('clears the countdown and aborts the request on unmount', async () => {
    const setIntervalSpy = vi.spyOn(window, 'setInterval');
    const clearIntervalSpy = vi.spyOn(window, 'clearInterval');
    const { unmount } = renderLogin();
    await submitEmail();
    let signal;
    verifyOtp.mockImplementation((_e, _c, _t, options) => {
      signal = options.signal;
      return new Promise(() => undefined);
    });
    pasteCode('123456');
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /verify and continue/i }));
    });
    expect(screen.getByRole('button', { name: /^Resend OTP$/ }).getAttribute('data-state')).toBe('cooldown');
    expect(setIntervalSpy).toHaveBeenCalledTimes(1);
    const intervalId = setIntervalSpy.mock.results[0].value;
    unmount();
    expect(signal?.aborted).toBe(true);
    expect(clearIntervalSpy).toHaveBeenCalledWith(intervalId);
    setIntervalSpy.mockRestore();
    clearIntervalSpy.mockRestore();
  });

  it('clears loading and shows the error when sending fails', async () => {
    requestOtp.mockRejectedValue(
      Object.assign(new Error('The server took too long to respond. Try again.'), {
        status: 0,
        code: 'TIMEOUT',
      }),
    );
    renderLogin();
    await submitEmail();
    expect(screen.getByRole('alert').textContent).toMatch(/took too long/);
    expect(screen.getByRole('button', { name: /send code/i }).hasAttribute('disabled')).toBe(false);
  });
});

describe('ClientLogin OTP verification step', () => {
  it('renders six digit boxes and no "One-time code" label', async () => {
    renderLogin();
    await submitEmail();
    expect(screen.queryByText('One-time code')).toBeNull();
    expect(screen.queryByPlaceholderText('000000')).toBeNull();
    const boxes = digitBoxes();
    expect(boxes).toHaveLength(6);
    for (const box of boxes) {
      expect(box.className).toMatch(/\bfont-sans\b/);
      expect(box.className).toMatch(/tabular-nums/);
    }
  });

  it('fills the boxes digit by digit and enables Verify after six digits', async () => {
    renderLogin();
    await submitEmail();
    const verifyButton = screen.getByRole('button', { name: /verify and continue/i });
    expect(verifyButton.hasAttribute('disabled')).toBe(true);
    '123456'.split('').forEach((digit, i) => {
      fireEvent.change(digitBoxes()[i], { target: { value: digit } });
    });
    expect(digitBoxes().map((box) => box.value).join('')).toBe('123456');
    expect(verifyButton.hasAttribute('disabled')).toBe(false);
  });

  it('accepts a pasted 6-digit code and verifies it', async () => {
    verifyOtp.mockResolvedValue({ access_token: 'a' });
    renderLogin();
    await submitEmail();
    pasteCode('123456');
    expect(digitBoxes().map((box) => box.value).join('')).toBe('123456');
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /verify and continue/i }));
    });
    expect(verifyOtp).toHaveBeenCalledWith('hr@acme.test', '123456', 't'.repeat(24), {
      signal: expect.any(AbortSignal),
    });
  });

  it('styles "Verify and continue" in theme purple with white text and a purple hover', async () => {
    renderLogin();
    await submitEmail();
    const cls = screen.getByRole('button', { name: /verify and continue/i }).className.split(/\s+/);
    expect(cls).toEqual(
      expect.arrayContaining(['bg-primary', 'text-white', 'hover:bg-primary-hover', 'active:bg-primary-active']),
    );
    expect(cls).not.toContain('bg-indigo-600');
  });

  it('shows "Resend OTP" with no timer and turns enabled purple when the cooldown ends', async () => {
    renderLogin();
    await submitEmail();
    const resend = screen.getByRole('button', { name: /^Resend OTP$/ });
    expect(resend.textContent).toBe('Resend OTP');
    expect(resend.querySelector('svg')).toBeNull();
    expect(resend.hasAttribute('disabled')).toBe(true);
    expect(screen.queryByText(/Resend OTP in/)).toBeNull();

    for (let i = 0; i < 29; i += 1) {
      act(() => {
        vi.advanceTimersByTime(1000);
      });
    }
    expect(resend.hasAttribute('disabled')).toBe(true);
    expect(resend.textContent).toBe('Resend OTP');

    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(resend.hasAttribute('disabled')).toBe(false);
    expect(resend.getAttribute('data-state')).toBe('ready');
    expect(resend.className.split(/\s+/)).toEqual(
      expect.arrayContaining(['text-primary', 'hover:text-primary-hover']),
    );
    expect(resend.textContent).toBe('Resend OTP');
  });
});
