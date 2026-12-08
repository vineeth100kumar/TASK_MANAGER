import { describe, expect, it } from 'vitest';
import raw from '../../raspberry_pi/tools/talk_eval_cases.json?raw';
import { parseVoice } from '../services/voiceCommands';
import { clientTier } from './talkFlow';

// The alarm and timer phrases in the Pi's eval set (raspberry_pi/tools/talk_eval_cases.json): the
// Talk page parses these itself, so the Python eval only counts them.
const cases = JSON.parse(raw).filter((c: any) => c.layer === 'page');
const now = new Date(2026, 11, 9, 10, 0);

describe('talk eval: page-side alarm and timer phrases', () => {
  it('has cases', () => expect(cases.length).toBeGreaterThan(10));
  for (const c of cases) {
    it(`${c.cat}: ${c.say}`, () => {
      const cmd: any = parseVoice(c.say, now);
      expect(cmd, 'parsed').not.toBeNull();
      expect(cmd.kind).toBe(c.kind);
      expect(clientTier(cmd)).toBe(c.tier);
      for (const k of ['time', 'seconds', 'action', 'all']) if (k in c) expect(cmd[k], k).toEqual(c[k]);
    });
  }
});
