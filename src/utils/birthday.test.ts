import { describe, expect, it } from 'vitest';
import { isBirthday } from './birthday';

describe('isBirthday', () => {
  it('is true only on 9 December', () => {
    expect(isBirthday('2026-12-09')).toBe(true);
    expect(isBirthday('2027-12-09')).toBe(true);
    expect(isBirthday('2026-12-10')).toBe(false);
    expect(isBirthday('2026-09-12')).toBe(false);
  });
});
