import { describe, expect, it, vi } from 'vitest';
import { adoptToken, parsePastedToken, talkLink, tokenFromHash } from './talkToken';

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
  it('keeps the token in the address in Safari, stores it only when installed', () => {
    const save = vi.fn();
    expect(adoptToken('#t=abc', false, save)).toBe('pending');
    expect(save).not.toHaveBeenCalled();
    expect(adoptToken('#t=abc', true, save)).toBe('adopted');
    expect(save).toHaveBeenCalledWith('abc');
    expect(adoptToken('', true, save)).toBe('none');
  });
  it('reads a pasted link or a bare token', () => {
    const tok = 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4';
    expect(parsePastedToken(`https://sage.example/talk/#t=${tok}`)).toBe(tok);
    expect(parsePastedToken(`  ${tok} `)).toBe(tok);
    expect(parsePastedToken('https://sage.example/talk/')).toBeNull();
    expect(parsePastedToken('short')).toBeNull();
    expect(parsePastedToken('')).toBeNull();
  });
});
