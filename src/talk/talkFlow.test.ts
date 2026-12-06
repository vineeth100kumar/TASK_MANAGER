import { describe, expect, it } from 'vitest';
import { parseVoice } from '../services/voiceCommands';
import { clientConfirm, clientTier, stepFor, undoable } from './talkFlow';

const now = new Date(2026, 9, 26, 10, 0);
const tier = (s: string) => clientTier(parseVoice(s, now)!);

describe('talkFlow', () => {
  it('new alarms and timers are created with an undo', () => {
    expect(tier('set an alarm for 6:30 am')).toBe('create');
    expect(tier('timer for ten minutes')).toBe('create');
    expect(undoable('create')).toBe(true);
    expect(undoable('change')).toBe(false);
  });
  it('cancel, off and all-alarm commands ask first', () => {
    expect(tier('cancel the 6 pm alarm')).toBe('change');
    expect(tier('turn off the 7 am alarm')).toBe('change');
    expect(tier('turn on all alarms')).toBe('change');
    expect(tier('cancel the timer')).toBe('change');
    expect(clientConfirm(parseVoice('cancel all alarms', now)!)).toBe('Cancel all alarms?');
  });
  it('stopping, pausing and one alarm on just run', () => {
    expect(tier('turn on the 6:30 alarm')).toBe('read');
    expect(tier('pause the timer')).toBe('read');
    expect(tier('snooze')).toBe('read');
  });
  it('the server tier decides the next step', () => {
    expect(stepFor('read', null)).toBe('run');
    expect(stepFor('create', null)).toBe('run');
    expect(stepFor('change', { kind: 'confirm' })).toBe('confirm');
    expect(stepFor('change', null)).toBe('confirm');
    expect(stepFor('change', { kind: 'pick' })).toBe('choose');
    expect(stepFor('change', { kind: 'unsure' })).toBe('choose');
    expect(stepFor('blocked', null)).toBe('stop');
  });
});
