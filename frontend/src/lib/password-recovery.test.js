import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  captureRecoveryFromUrl,
  clearRecovery,
  isRecoveryPending,
  parseRecoveryUrl,
  subscribeRecovery,
} from './password-recovery';

const UUID = '0b7c6a1e-5f4d-4c2b-9a8e-123456789abc';

describe('parseRecoveryUrl', () => {
  it('detects implicit-flow recovery tokens on the Site URL', () => {
    expect(
      parseRecoveryUrl({ pathname: '/', hash: '#access_token=x&refresh_token=y&type=recovery' }),
    ).toEqual({ code: null, error: null });
  });

  it('detects a PKCE code on / and the reset route', () => {
    expect(parseRecoveryUrl({ pathname: '/', search: `?code=${UUID}` })).toEqual({
      code: UUID,
      error: null,
    });
    expect(
      parseRecoveryUrl({ pathname: '/admin/reset-password', search: `?code=${UUID}` }),
    ).toEqual({ code: UUID, error: null });
  });

  it('ignores candidate access codes and codes on other routes', () => {
    expect(parseRecoveryUrl({ pathname: '/', search: '?code=HM-ABCDEF-1' })).toBeNull();
    expect(parseRecoveryUrl({ pathname: '/portal', search: `?code=${UUID}` })).toBeNull();
    expect(parseRecoveryUrl({ pathname: '/', hash: '#access_token=x&type=signup' })).toBeNull();
  });

  it('surfaces a GoTrue error on the reset route', () => {
    expect(
      parseRecoveryUrl({
        pathname: '/admin/reset-password',
        hash: '#error=access_denied&error_code=otp_expired&error_description=Link+expired',
      }),
    ).toEqual({ code: null, error: 'Link expired' });
  });
});

describe('recovery flag', () => {
  afterEach(() => clearRecovery());

  it('captures, notifies, and clears', () => {
    const listener = vi.fn();
    const unsubscribe = subscribeRecovery(listener);
    captureRecoveryFromUrl({ pathname: '/', hash: '#access_token=x&type=recovery', search: '' });
    expect(isRecoveryPending()).toBe(true);
    clearRecovery();
    expect(isRecoveryPending()).toBe(false);
    expect(listener).toHaveBeenCalledTimes(2);
    unsubscribe();
  });
});
