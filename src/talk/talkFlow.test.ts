import { describe, expect, it } from 'vitest';
import { parseVoice } from '../services/voiceCommands';
import { hideReplyText, MODEL_WAIT_MAX_MS, modelWait, chipsFor, clientConfirm, clientTier, listenDelayMs, listenLimits, parseKeepListening, Requests, shouldAutoListen, stepFor, undoable } from './talkFlow';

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

describe('Requests', () => {
  it('a second tap while one is running does nothing, until it ends', () => {
    const r = new Requests();
    const first = r.tap();
    expect(first).not.toBeNull();
    expect(r.tap()).toBeNull();
    r.end(first!);
    expect(r.tap()).not.toBeNull();
  });
  it('only the latest request is current', () => {
    const r = new Requests();
    const a = r.begin();
    const b = r.begin();
    expect(r.isLatest(a)).toBe(false);
    expect(r.isLatest(b)).toBe(true);
  });
  it('a new request frees a tap that was stuck, and a stale end does not re-open it', () => {
    const r = new Requests();
    const tapped = r.tap()!;
    const b = r.begin();
    expect(r.isLatest(tapped)).toBe(false);
    const c = r.tap()!;
    r.end(tapped);                       // the old one finishing late
    expect(r.tap()).toBeNull();
    r.end(c);
    expect(r.tap()).not.toBeNull();
    expect(b).toBeLessThan(c);
  });
  it('a question Sage asks back becomes chips', () => {
    expect(chipsFor({ options: ['Yes', 'No'] })).toEqual(['Yes', 'No']);
    expect(chipsFor({ options: [] })).toBeUndefined();
    expect(chipsFor(undefined)).toBeUndefined();
  });
  it('auto-listens once per question, only when on', () => {
    const ask = { kind: 'remind', options: ['Yes', 'No'] };
    expect(shouldAutoListen({ ask, enabled: true, wasAuto: false })).toBe(true);
    expect(shouldAutoListen({ ask, enabled: false, wasAuto: false })).toBe(false);
    expect(shouldAutoListen({ ask: null, enabled: true, wasAuto: false })).toBe(false);
    expect(shouldAutoListen({ ask, enabled: true, wasAuto: true })).toBe(false);
    expect(shouldAutoListen({ ask, enabled: true, wasAuto: false, lastKind: 'remind' })).toBe(false);
    expect(shouldAutoListen({ ask: { kind: 'remind_time' }, enabled: true, wasAuto: false, lastKind: 'remind' })).toBe(true);
  });
  it('waits for Herald only when something was spoken', () => {
    expect(listenDelayMs('Want a reminder?', false)).toBe(0);
    expect(listenDelayMs('Yes', true)).toBe(1500);
    expect(listenDelayMs('Added it. Want a reminder for it?', true)).toBe(1000 + 7 * 400);
    expect(listenDelayMs('word '.repeat(100), true)).toBe(9000);
  });
  it('auto turns are 6 s with a 1.2 s hush', () => {
    expect(listenLimits(true, 20000)).toEqual({ endSilenceMs: 1200, maxMs: 6000 });
    expect(listenLimits(false, 20000)).toEqual({ endSilenceMs: 1200, maxMs: 20000 });
  });
  it('keep listening is on unless stored as off', () => {
    expect(parseKeepListening(null)).toBe(true);
    expect(parseKeepListening('on')).toBe(true);
    expect(parseKeepListening('off')).toBe(false);
  });

  it('a spoken reply hides its text unless something needs a tap', () => {
    expect(hideReplyText({ spoken: true })).toBe(true);
    expect(hideReplyText({ spoken: false })).toBe(false);
    expect(hideReplyText({})).toBe(false);
    expect(hideReplyText({ spoken: true, actions: true })).toBe(false);
    expect(hideReplyText({ spoken: true, chips: true })).toBe(false);
    expect(hideReplyText({ spoken: true, undo: true })).toBe(false);
    expect(hideReplyText({ spoken: true, ok: false })).toBe(false);
  });
  it('waits for a loading model, up to 20 s', () => {
    expect(modelWait('loading', true, 0)).toEqual({ wait: true });
    expect(modelWait('off', true, 500)).toEqual({ wait: true });
    expect(modelWait('loading', true, MODEL_WAIT_MAX_MS - 1).wait).toBe(true);
    const late = modelWait('loading', true, MODEL_WAIT_MAX_MS);
    expect(late.wait).toBe(false);
    expect(late.note).toBeTruthy();
  });
  it('records at once when ready or disabled, with a note when the model cannot help', () => {
    expect(modelWait('ready', true, 0)).toEqual({ wait: false });
    expect(modelWait('off', false, 0)).toEqual({ wait: false });
    expect(modelWait('loading', false, 0)).toEqual({ wait: false });
    for (const s of ['missing', 'failed', 'low_memory', undefined]) {
      const d = modelWait(s, true, 0);
      expect(d.wait).toBe(false);
      expect(d.note).toBeTruthy();
    }
    expect(modelWait('off', undefined, 0).wait).toBe(false);
  });
});
