import { describe, expect, it } from 'vitest';
import { talkLink, tokenFromHash } from './talkToken';

describe('talkToken', () => {
  it('reads the token from the address hash', () => {
    expect(tokenFromHash('#t=abc_-9')).toBe('abc_-9');
    expect(tokenFromHash('t=abc')).toBe('abc');
  });
  it('ignores a hash without one', () => {
    expect(tokenFromHash('')).toBeNull();
    expect(tokenFromHash('#x=1')).toBeNull();
    expect(tokenFromHash('#t=')).toBeNull();
  });
  it('makes the setup link', () => {
    expect(talkLink('https://sage.example', 'abc')).toBe('https://sage.example/talk/#t=abc');
  });
});
