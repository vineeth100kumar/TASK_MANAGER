import { describe, expect, it } from 'vitest';
import { VOICE_PICKS, withVoice } from './reels';

describe('VOICE_PICKS', () => {
  it('offers two women and two men', () => {
    expect(VOICE_PICKS).toHaveLength(4);
    const women = VOICE_PICKS.filter(v => v.label.includes('woman'));
    const men = VOICE_PICKS.filter(v => v.label.includes('man') && !v.label.includes('woman'));
    expect(women).toHaveLength(2);
    expect(men).toHaveLength(2);
    // every id is a real Kokoro voice slug
    for (const v of VOICE_PICKS) expect(v.id).toMatch(/^(a|b)(f|m)_[a-z]+$/);
  });
});

describe('withVoice', () => {
  const base = '---\nautocontent: reel\ntitle: Test\nvoice: af_heart\n---\n\n## cover\nsay: hi\n';

  it("leaves the script alone for 'script' and ''", () => {
    expect(withVoice(base, 'script')).toBe(base);
    expect(withVoice(base, '')).toBe(base);
  });

  it('replaces an existing voice line', () => {
    const out = withVoice(base, 'am_michael');
    expect(out).toContain('voice: am_michael');
    expect(out).not.toContain('voice: af_heart');
    expect(out).toContain('## cover\nsay: hi');          // body untouched
  });

  it('adds a voice line when the script has none', () => {
    const noVoice = '---\nautocontent: reel\ntitle: Test\n---\n\n## cover\nsay: hi\n';
    const out = withVoice(noVoice, 'bm_george');
    expect(out).toMatch(/title: Test\nvoice: bm_george\n---/);
  });

  it("'mine' turns a Kokoro script into your-own-recording", () => {
    const out = withVoice(base, 'mine');
    expect(out).toContain('voice: mine');
    expect(out).not.toContain('voice: af_heart');
  });

  it("leaves a script with no frontmatter alone", () => {
    const noFront = '## cover\nsay: hi\n';
    expect(withVoice(noFront, 'am_michael')).toBe(noFront);
  });

  it("keeps the indentation of the voice line", () => {
    const indented = '---\n  voice: af_heart\n---\n';
    expect(withVoice(indented, 'am_michael')).toContain('  voice: am_michael');
  });
});

describe('fetchVideoChunked', () => {
  const data = new Uint8Array(5 * 1024 * 1024).map((_, i) => (i * 31) % 251);
  const total = data.length;
  const rangeOf = (init?: RequestInit) => {
    const m = /bytes=(\d+)-(\d+)/.exec(String((init?.headers as Record<string, string>)?.Range));
    return { s: Number(m![1]), e: Math.min(Number(m![2]), total - 1) };
  };
  const slice = (s: number, e: number) =>
    new Response(data.slice(s, e + 1), { status: 206, headers: { 'Content-Range': `bytes ${s}-${e}/${total}` } });
  const same = async (blob: Blob) => new Uint8Array(await blob.arrayBuffer()).every((b, i) => b === data[i]) && blob.size === total;

  it('rejects a cached slice that is not the one asked for, and asks again past the cache', async () => {
    const { fetchVideoChunked } = await import('./reels');
    let stale = 0;
    // A browser/relay cache that hands back the first slice for every Range unless told not to cache.
    globalThis.fetch = (async (_u: any, init?: RequestInit) => {
      const { s, e } = rangeOf(init);
      if (init?.cache !== 'no-store' && s > 0) { stale++; return slice(0, 1023); }
      return slice(s, e);
    }) as typeof fetch;
    const blob = await fetchVideoChunked('x', undefined, () => true);
    expect(await same(blob)).toBe(true);
    expect(stale).toBe(0);
  });

  it('shrinks the slice on a slow link instead of timing out on the same big one', async () => {
    const { fetchVideoChunked } = await import('./reels');
    globalThis.fetch = (async (_u: any, init?: RequestInit) => {
      const { s, e } = rangeOf(init);
      if (e - s + 1 > 600 * 1024) throw new DOMException('timed out', 'AbortError');   // a big slice never finishes
      return slice(s, e);
    }) as typeof fetch;
    expect(await same(await fetchVideoChunked('x', undefined, () => true))).toBe(true);
  });

  it('refuses a 206 whose Content-Range starts somewhere else even when it cannot retry past it', async () => {
    const { fetchVideoChunked } = await import('./reels');
    globalThis.fetch = (async () => slice(0, 1023)) as typeof fetch;
    await expect(fetchVideoChunked('x', undefined, () => true)).rejects.toThrow();
  }, 20000);
});
