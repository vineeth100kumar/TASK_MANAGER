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
