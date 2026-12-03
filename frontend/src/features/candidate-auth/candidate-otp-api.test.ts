import { beforeEach, describe, expect, it, vi } from 'vitest';

const {
  sendCandidateOtp: sendCandidateOtpMock,
  verifyCandidateOtp: verifyCandidateOtpMock,
  logout: logoutMock,
  getDashboard: getDashboardMock,
} = vi.hoisted(() => ({
  sendCandidateOtp: vi.fn(),
  verifyCandidateOtp: vi.fn(),
  logout: vi.fn(),
  getDashboard: vi.fn(),
}));

vi.mock('../../api/client', () => ({
  api: {
    candidate: {
      sendCandidateOtp: sendCandidateOtpMock,
      verifyCandidateOtp: verifyCandidateOtpMock,
      logout: logoutMock,
      getDashboard: getDashboardMock,
    },
  },
}));

import { ApiError } from '../../lib/api-error';
import {
  clearCandidateSession,
  clearLocalCandidateSession,
  clearStaleCandidateSessionIfExpired,
  persistCandidateSession,
  sendCandidateOtp,
  verifyCandidateOtp,
} from './candidate-otp-api';

const identity = {
  accessCode: ' HM-ABCDEF-1 ',
  firstName: ' Ada ',
  lastName: ' Lovelace ',
  email: ' Ada@Example.com ',
};

beforeEach(() => {
  vi.clearAllMocks();
});

describe('sendCandidateOtp', () => {
  it('requests a backend code with trimmed identity and normalized email', async () => {
    sendCandidateOtpMock.mockResolvedValue({ status: 'otp_required', temp_token: 'temp-token-value' });
    await expect(sendCandidateOtp(identity)).resolves.toBe('temp-token-value');
    expect(sendCandidateOtpMock).toHaveBeenCalledWith({
      access_code: 'HM-ABCDEF-1',
      email: 'ada@example.com',
      first_name: 'Ada',
      full_name: 'Ada Lovelace',
      terms_accepted: true,
    }, {});
  });

  it('surfaces backend rate-limit errors verbatim', async () => {
    sendCandidateOtpMock.mockRejectedValue(
      new Error('A verification code was just sent. Wait 47 seconds before requesting another.'),
    );
    await expect(sendCandidateOtp(identity)).rejects.toThrow('Wait 47 seconds');
  });

  it('fails fast when the challenge response has no temp token', async () => {
    sendCandidateOtpMock.mockResolvedValue({ status: 'otp_required' });
    await expect(sendCandidateOtp(identity)).rejects.toThrow(/did not return a session/);
    expect(verifyCandidateOtpMock).not.toHaveBeenCalled();
  });
});

describe('verifyCandidateOtp', () => {
  it('completes verification with the temp token and derived full name, without any Supabase token', async () => {
    verifyCandidateOtpMock.mockResolvedValue({
      token: 'cand-jwt',
      id: 'c1',
      first_name: 'Ada',
      full_name: 'Ada Lovelace',
      access_code: 'HM-ABCDEF-1',
    });

    const session = await verifyCandidateOtp(identity, '123456', 'temp-token-value');

    expect(verifyCandidateOtpMock).toHaveBeenCalledWith({
      access_code: 'HM-ABCDEF-1',
      first_name: 'Ada',
      full_name: 'Ada Lovelace',
      email: 'ada@example.com',
      temp_token: 'temp-token-value',
      otp_code: '123456',
      terms_accepted: true,
    }, {});
    expect(session).toEqual({
      token: 'cand-jwt',
      id: 'c1',
      firstName: 'Ada',
      fullName: 'Ada Lovelace',
      accessCode: 'HM-ABCDEF-1',
    });
  });

  it('propagates backend rejection of an invalid code', async () => {
    verifyCandidateOtpMock.mockRejectedValue(new Error('Invalid or expired verification code'));
    await expect(verifyCandidateOtp(identity, '000000', 'temp-token-value')).rejects.toThrow(
      'Invalid or expired verification code',
    );
  });

  it('maps omitted optional response fields to empty strings', async () => {
    verifyCandidateOtpMock.mockResolvedValue({ token: 't', id: 'c1', first_name: null, full_name: 'Ada Lovelace' });
    const session = await verifyCandidateOtp(identity, '123456', 'temp-token-value');
    expect(session.firstName).toBe('');
    expect(session.accessCode).toBe('');
  });
});

describe('persistCandidateSession', () => {
  it('writes every key the portal reads', () => {
    persistCandidateSession({
      token: 't',
      id: 'c1',
      firstName: 'Ada',
      fullName: 'Ada Lovelace',
      accessCode: 'HM-ABCDEF-1',
    });
    expect(localStorage.getItem('candidateAccessCode')).toBe('HM-ABCDEF-1');
    expect(localStorage.getItem('candidateToken')).toBe('t');
    expect(localStorage.getItem('candidateId')).toBe('c1');
    expect(localStorage.getItem('candidateName')).toBe('Ada Lovelace');
    expect(localStorage.getItem('candidateFirstName')).toBe('Ada');
  });
});

describe('clearLocalCandidateSession', () => {
  it('drops every portal session key without calling logout', () => {
    persistCandidateSession({
      token: 't',
      id: 'c1',
      firstName: 'Ada',
      fullName: 'Ada Lovelace',
      accessCode: 'HM-ABCDEF-1',
    });
    clearLocalCandidateSession();
    expect(logoutMock).not.toHaveBeenCalled();
    expect(localStorage.getItem('candidateToken')).toBeNull();
    expect(localStorage.getItem('candidateAccessCode')).toBeNull();
  });
});

describe('clearStaleCandidateSessionIfExpired', () => {
  it('clears local session when the stored JWT returns 401', async () => {
    persistCandidateSession({
      token: 'expired',
      id: 'c1',
      firstName: 'Ada',
      fullName: 'Ada Lovelace',
      accessCode: 'HM-ABCDEF-1',
    });
    getDashboardMock.mockRejectedValue(new ApiError('Invalid or expired token', 401));

    await expect(clearStaleCandidateSessionIfExpired()).resolves.toBe(true);
    expect(localStorage.getItem('candidateToken')).toBeNull();
    expect(localStorage.getItem('candidateAccessCode')).toBeNull();
  });

  it('keeps a still-valid session', async () => {
    persistCandidateSession({
      token: 'ok',
      id: 'c1',
      firstName: 'Ada',
      fullName: 'Ada Lovelace',
      accessCode: 'HM-ABCDEF-1',
    });
    getDashboardMock.mockResolvedValue({ tests: [] });

    await expect(clearStaleCandidateSessionIfExpired()).resolves.toBe(false);
    expect(localStorage.getItem('candidateToken')).toBe('ok');
  });

  it('is a no-op when no token is stored', async () => {
    localStorage.clear();
    await expect(clearStaleCandidateSessionIfExpired()).resolves.toBe(false);
    expect(getDashboardMock).not.toHaveBeenCalled();
  });
});

describe('clearCandidateSession', () => {
  it('calls server logout then clears every portal session key', async () => {
    logoutMock.mockResolvedValue({ ok: true });
    persistCandidateSession({
      token: 't',
      id: 'c1',
      firstName: 'Ada',
      fullName: 'Ada Lovelace',
      accessCode: 'HM-ABCDEF-1',
    });

    await clearCandidateSession();

    expect(logoutMock).toHaveBeenCalledTimes(1);
    expect(localStorage.getItem('candidateToken')).toBeNull();
    expect(localStorage.getItem('candidateId')).toBeNull();
    expect(localStorage.getItem('candidateName')).toBeNull();
    expect(localStorage.getItem('candidateFirstName')).toBeNull();
    expect(localStorage.getItem('candidateAccessCode')).toBeNull();
  });

  it('still clears local keys when server logout fails', async () => {
    logoutMock.mockRejectedValue(new Error('network'));
    localStorage.setItem('candidateToken', 't');
    localStorage.setItem('candidateAccessCode', 'HM-ABCDEF-1');

    await clearCandidateSession();

    expect(localStorage.getItem('candidateToken')).toBeNull();
    expect(localStorage.getItem('candidateAccessCode')).toBeNull();
  });
});
