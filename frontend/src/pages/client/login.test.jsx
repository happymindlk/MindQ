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
    expect(screen.getByText(/Resend OTP in 30s/)).toBeTruthy();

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
    fireEvent.change(screen.getByPlaceholderText('000000'), { target: { value: '123456' } });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /verify and continue/i }));
    });
    expect(screen.getByText(/Resend OTP in/)).toBeTruthy();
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
