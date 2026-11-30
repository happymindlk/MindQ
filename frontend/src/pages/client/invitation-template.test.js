import { describe, expect, it } from 'vitest';
import { buildInvitationTemplate } from './invitation-template';

const URL_PIN99 = 'https://mindq.example/portal?code=PIN99';

describe('buildInvitationTemplate', () => {
  describe('dated suite', () => {
    it('injects the exact deadline date and time in Sri Lanka time', () => {
      const text = buildInvitationTemplate(
        {
          title: 'Backend Suite',
          target_role: 'Engineer',
          access_code: 'PIN99',
          close_time: '2026-10-30T23:59:00Z',
        },
        URL_PIN99,
        'Acme',
      );
      expect(text).toContain('Deadline: 31 Oct 2026, 5:29 AM (Sri Lanka Time - GMT+5:30)');
      expect(text).toContain('Please submit before the deadline above');
      expect(text).not.toContain('No fixed deadline');
      expect(text).toContain('Access PIN: PIN99');
      expect(text).toContain('Backend Suite Assessment');
      expect(text).not.toContain('Assessment Package');
      expect(text).toContain('Acme Talent Team');
      expect(text).not.toMatch(/Assess\s*Pulse/i);
    });

    it('keeps the Sri Lanka calendar day for a late-evening deadline', () => {
      const text = buildInvitationTemplate(
        { title: 'Suite', target_role: null, access_code: 'X', close_time: '2026-11-12T18:29:00Z' },
        URL_PIN99,
        'Acme',
      );
      expect(text).toContain('Deadline: 12 Nov 2026, 11:59 PM (Sri Lanka Time - GMT+5:30)');
    });

    it('accepts an explicit +05:30 offset from the API', () => {
      const text = buildInvitationTemplate(
        { title: 'Suite', target_role: null, access_code: 'X', close_time: '2026-11-12T23:59:00+05:30' },
        URL_PIN99,
        'Acme',
      );
      expect(text).toContain('Deadline: 12 Nov 2026, 11:59 PM (Sri Lanka Time - GMT+5:30)');
    });

    it('reads an offset-less timestamp as UTC, independent of device timezone', () => {
      const text = buildInvitationTemplate(
        { title: 'Suite', target_role: null, access_code: 'X', close_time: '2026-10-30T23:59:00' },
        URL_PIN99,
        'Acme',
      );
      expect(text).toContain('Deadline: 31 Oct 2026, 5:29 AM (Sri Lanka Time - GMT+5:30)');
    });
  });

  describe('no-deadline suite', () => {
    it.each([
      ['missing', undefined],
      ['null', null],
      ['empty', ''],
      ['invalid', 'not-a-date'],
    ])('falls back to No fixed deadline when close_time is %s', (_label, closeTime) => {
      const text = buildInvitationTemplate(
        { title: 'Open Suite', target_role: null, access_code: 'ABC', close_time: closeTime },
        'https://mindq.example/portal?code=ABC',
        '',
      );
      expect(text).toContain('Deadline: No fixed deadline');
      expect(text).not.toContain('before the deadline');
      expect(text).not.toMatch(/undefined|null|Invalid Date/);
      expect(text).toContain('The MindQ Team');
      expect(text).toContain('Open Suite Assessment');
    });
  });
});
