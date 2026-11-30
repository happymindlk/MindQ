import { describe, expect, it } from 'vitest';
import { friendlyErrorMessage } from './friendly-error';
import { ApiError, toApiError } from './api-error';

const FALLBACK = 'Could not save.';

function jsonResponse(body, status) {
  return { status, json: async () => body };
}

describe('friendlyErrorMessage', () => {
  it('passes clean 4xx messages through', () => {
    expect(friendlyErrorMessage(new ApiError('That email is already invited.', 409), FALLBACK)).toBe(
      'That email is already invited.',
    );
  });

  it('hides 5xx bodies', () => {
    expect(friendlyErrorMessage(new ApiError('KeyError: company_id', 500), FALLBACK)).toBe(FALLBACK);
    const legacy = Object.assign(new Error('upstream exploded'), { status: 503 });
    expect(friendlyErrorMessage(legacy, FALLBACK)).toBe(FALLBACK);
  });

  it('hides raw Pydantic messages but keeps custom validator text', () => {
    expect(friendlyErrorMessage(new Error('Field required'), FALLBACK)).toBe(FALLBACK);
    expect(friendlyErrorMessage(new Error('Input should be a valid integer'), FALLBACK)).toBe(FALLBACK);
    expect(friendlyErrorMessage(new Error('Value error, Deadline must be in the future'), FALLBACK)).toBe(
      'Deadline must be in the future',
    );
  });

  it('hides technical and HTML bodies', () => {
    expect(friendlyErrorMessage(new TypeError('Failed to fetch'), FALLBACK)).toBe(FALLBACK);
    expect(friendlyErrorMessage(new Error('<html><body>502 Bad Gateway</body></html>'), FALLBACK)).toBe(FALLBACK);
    expect(friendlyErrorMessage(null, FALLBACK)).toBe(FALLBACK);
  });
});

describe('toApiError validation bodies', () => {
  it('replaces built-in Pydantic messages with the fallback', async () => {
    const err = await toApiError(
      jsonResponse({ detail: [{ type: 'missing', loc: ['body', 'email'], msg: 'Field required' }] }, 422),
      FALLBACK,
    );
    expect(err.message).toBe(FALLBACK);
    expect(err.code).toBe('VALIDATION');
    expect(Array.isArray(err.detail)).toBe(true);
  });

  it('keeps messages from custom validators', async () => {
    const err = await toApiError(
      jsonResponse({ detail: [{ type: 'value_error', msg: 'Value error, Pick at least one module.' }] }, 422),
      FALLBACK,
    );
    expect(err.message).toBe('Pick at least one module.');
  });
});
