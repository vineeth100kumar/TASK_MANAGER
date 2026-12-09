// talkFlow.ts - What the Talk page does with a command, by how risky it is.
// Pure helpers (no network, no React) so the rules are tested on their own.
// The server decides the tier of everything it understands (raspberry_pi/talk_api.py);
// the alarm and timer commands the page runs itself are placed here.

import type { VoiceCommand } from '../services/voiceCommands';

export type Tier = 'read' | 'create' | 'change' | 'blocked';
export type Step = 'run' | 'confirm' | 'choose' | 'stop';

export const UNDO_MS = 10000;

// A new alarm or timer is "create"; cancel, off, and anything on all alarms is
// "change" (asks first); the rest (pause, stop ringing, one alarm on) just run.
export function clientTier(cmd: VoiceCommand): Tier {
  switch (cmd.kind) {
    case 'alarm_set': case 'timer_start': case 'timer_add': return 'create';
    case 'alarm_cancel': case 'alarm_off': return 'change';
    case 'alarm_on': return cmd.all ? 'change' : 'read';
    case 'timer': return cmd.action === 'cancel' ? 'change' : 'read';
    default: return 'read';
  }
}

export function clientConfirm(cmd: VoiceCommand): string {
  switch (cmd.kind) {
    case 'alarm_cancel': return cmd.all ? 'Cancel all alarms?' : cmd.time ? `Cancel the ${cmd.time} alarm?` : 'Cancel the alarm?';
    case 'alarm_off': return cmd.all ? 'Turn off all alarms?' : cmd.time ? `Turn off the ${cmd.time} alarm?` : 'Turn off the alarm?';
    case 'alarm_on': return 'Turn on all alarms?';
    case 'timer': return 'Cancel the timer?';
    default: return 'Do this?';
  }
}

// What the page does next with a server answer: a card of choices wins, then the tier.
export function stepFor(tier: Tier, card: { kind: string } | null | undefined): Step {
  if (tier === 'blocked') return 'stop';
  if (card && (card.kind === 'pick' || card.kind === 'unsure')) return 'choose';
  return tier === 'change' ? 'confirm' : 'run';
}

// Only a new thing can be undone, and only for a few seconds.
export const undoable = (tier: Tier): boolean => tier === 'create';

// A question Sage asked back ("Want a reminder for it?") shows its options as chips; a tap sends the
// option's words through understand like speech.
export const chipsFor = (ask?: { options?: string[] } | null): string[] | undefined =>
  ask?.options?.length ? ask.options : undefined;

// Hands-free turn: after a reply that asks a question, the page listens once more by itself.
export const AUTO_LISTEN_MS = 6000;      // the extra turn is cut here
export const AUTO_SILENCE_MS = 1200;     // and ends this long after speech stops
export const KEEP_LISTENING_KEY = 'sageTalkKeepListening';

// On unless the person turned it off.
export const parseKeepListening = (raw: string | null | undefined): boolean => raw !== 'off';

// One auto-listen per question: not when the setting is off, when this turn was already an auto turn
// (nothing loops), or when this kind of question was already listened for.
export function shouldAutoListen(o: { ask?: { kind: string; options?: string[] } | null; enabled: boolean; wasAuto: boolean; lastKind?: string }): boolean {
  return !!o.ask && o.enabled && !o.wasAuto && o.ask.kind !== o.lastKind;
}

// Herald speaks on the Pi's speaker and the page can't hear when it ends, so wait about as long as
// the words take (0.4 s a word, 1 s to start, 1.5 to 9 s). Nothing spoken: listen at once.
export function listenDelayMs(say: string, spoken: boolean): number {
  if (!spoken) return 0;
  const words = say.trim().split(/\s+/).filter(Boolean).length;
  return Math.min(9000, Math.max(1500, 1000 + words * 400));
}

// Recorder limits: a normal turn runs to 20 s, an auto turn to 6 s with the shorter 1.2 s hush.
export function listenLimits(auto: boolean, normalMaxMs: number): { endSilenceMs: number; maxMs: number } {
  return { endSilenceMs: AUTO_SILENCE_MS, maxMs: auto ? AUTO_LISTEN_MS : normalMaxMs };
}

// When Herald said the reply out loud (the person is home), the page doesn't repeat the words: only a
// small "Herald said it" shows. Anything that needs a tap (card buttons, chips, Undo) keeps its text.
export function hideReplyText(o: { spoken?: boolean; ok?: boolean; actions?: boolean; chips?: boolean; undo?: boolean }): boolean {
  return !!o.spoken && o.ok !== false && !o.actions && !o.chips && !o.undo;
}

// Opening Talk or tapping the mic while the on-Pi model is still loading: wait for it (rules answer
// without it, but the model understands far more), then record. Polled every 500 ms, 20 s at most.
export const MODEL_POLL_MS = 500;
export const MODEL_WAIT_MAX_MS = 20000;
export const MODEL_SLOW_NOTE = 'Sage is still waking up, so this answer uses the quick mode.';
export const MODEL_OFF_NOTE = 'The smart model is not available, so this answer uses the quick mode.';

export function modelWait(llm: string | undefined, enabled: boolean | undefined, elapsedMs: number): { wait: boolean; note?: string } {
  if (enabled === false || llm === 'ready') return { wait: false };            // disabled: nothing to wait for
  if (llm === 'loading' || (llm === 'off' && enabled)) {                        // off but enabled: it was just asked to start
    return elapsedMs >= MODEL_WAIT_MAX_MS ? { wait: false, note: MODEL_SLOW_NOTE } : { wait: true };
  }
  return { wait: false, note: MODEL_OFF_NOTE };                                 // missing, failed, low_memory, busy or no answer
}

// Numbers each request so only the latest one may touch the screen, and lets a
// button tap start work only once (a second tap while it runs does nothing).
export class Requests {
  private n = 0;
  private busy = false;
  // A new recording or Send: it supersedes anything still waiting.
  begin(): number { this.busy = false; return ++this.n; }
  // A button tap: a request number, or null when a tap is already being handled.
  tap(): number | null { if (this.busy) return null; this.busy = true; return ++this.n; }
  isLatest(id: number): boolean { return id === this.n; }
  end(id: number): void { if (id === this.n) this.busy = false; }
}
