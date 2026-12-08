import { afterEach, describe, expect, it, vi } from 'vitest';
import { OFFLINE, understand } from './talkApi';

afterEach(() => vi.unstubAllGlobals());

describe('talkApi when the Pi is not reachable', () => {
  it('says so in words, never a bare "Failed to fetch"', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')));
    await expect(understand('buy milk')).rejects.toThrow(OFFLINE);
    expect(OFFLINE).toMatch(/home Wi-Fi/);
  });
  it('keeps the Pi\'s own words when it answers with an error', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 413, json: async () => ({ detail: 'That clip is too long.' }) }));
    await expect(understand('x')).rejects.toThrow('That clip is too long.');
  });
});
