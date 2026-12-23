// speaker.ts - Sage's voice on a Bluetooth soundbar (raspberry_pi/speaker.py):
// the welcome-home greeting, spoken reminders and phone pass-through.

import { useCallback, useEffect, useState } from 'react';
import { piBackendUrl, piHeaders } from './piBackend';
import { SPEAKER_EVENT } from './liveStream';

export type SurroundMode = 'off' | 'music' | 'movie' | 'wide';
export type LatencyMode = 'lowest' | 'low' | 'steady';

export interface SpeakerSettings {
  address: string; name: string; greet: boolean; goodbye?: boolean; announceWhatsApp?: boolean; announceEmail?: boolean; announceMessages?: boolean; planAware?: boolean; announceBattery?: boolean; callBackTasks?: boolean; announceRegularsOnly?: boolean; recap?: boolean; headsUp?: boolean; callEtiquette?: boolean; callHoldMinutes?: number; windDown?: string; masterVolume?: number; leaveInstantly?: boolean; briefAfterHours?: number; reminders: boolean; phoneSpeaker: boolean; witty: boolean; chimes?: boolean;
  callMe: string; voice: string; speed: number; volume: number; quietStart: string; quietEnd: string; leaveAfterMinutes: number;
  surround?: SurroundMode;
  latency?: LatencyMode;
  output?: 'auto' | 'usb' | 'bluetooth';
  usbCard?: string;
  learnBedtime?: boolean;
  daySense?: boolean;
  learnedBedtime?: string;   // read-only: "23:15 on weeknights, 00:10 on weekends", "" before 5 nights
}

export interface QuietState {
  mode: 'normal' | 'quiet' | 'sleep';
  label: string;     // "Quiet until 1:45", "Sleeping" or "Normal"
  until: number;     // epoch ms while quiet, else 0
  soft: boolean;     // the learned bedtime window: only calls speak
  held: number;      // lines held for the catch-up line
  learned: string;
}

export interface SpeakerState {
  settings: SpeakerSettings;
  quiet?: QuietState;
  tools: { aplay: boolean; bluealsa: boolean; passthrough: boolean; surround?: boolean; voice: boolean };
  voiceProblem: string;
  voices: string[];
  soundbar: { known: boolean; paired: boolean; connected: boolean; audio: boolean; name: string };
  phoneAudio: boolean;
  passing: boolean;
  surroundOn?: boolean;
  herald?: { at: number; event: string; action: string; why: string }[];
  master?: { ok: boolean | null; control: string; why: string };
  usb?: { on: boolean; card: string; cards: { id: string; name: string }[] };
  speaking: string;
  last: { text: string; kind: string; at: number } | null;
  error: { message: string } | null;
  wifi: { available: boolean; on: boolean | null; ethernet: boolean };
  quietNow: boolean;
}

const call = async (path: string, body?: unknown) => {
  const res = await fetch(`${piBackendUrl()}/api/speaker${path}`, {
    method: body === undefined ? 'GET' : 'POST',
    headers: piHeaders({ 'Content-Type': 'application/json' }),
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || 'The Pi could not do that.');
  return data;
};

export function useSpeaker() {
  const [state, setState] = useState<SpeakerState | null>(null);
  const load = useCallback(async () => {
    if (!piBackendUrl()) return;
    try { setState(await call('')); } catch { /* the Bluetooth page shows the reach problem */ }
  }, []);

  useEffect(() => {
    load();
    const onEvent = (e: Event) => setState((e as CustomEvent).detail);
    window.addEventListener(SPEAKER_EVENT, onEvent);
    const timer = setInterval(load, 15000);
    return () => { window.removeEventListener(SPEAKER_EVENT, onEvent); clearInterval(timer); };
  }, [load]);

  const run = async (path: string, body: unknown = {}): Promise<string | null> => {
    try {
      const data = await call(path, body);
      if (data.settings) setState(data);
      return null;
    } catch (e: any) {
      return e?.message || 'The Pi could not do that.';
    }
  };

  return {
    state,
    save: (update: Partial<SpeakerSettings>) => run('/settings', update),
    sayHello: () => run('/say', {}),
    say: (text: string) => run('/say', { text }),
    connect: () => run('/connect'),
    disconnect: () => run('/disconnect'),
    setWifi: (on: boolean) => run('/wifi', { on }),
    setQuiet: async (mode: 'quiet' | 'sleep' | 'off', minutes?: number): Promise<string | null> => {
      try {
        const quiet = await call('/quiet', { mode, minutes });
        setState(prev => (prev ? { ...prev, quiet } : prev));
        return null;
      } catch (e: any) {
        return e?.message || 'The Pi could not do that.';
      }
    },
  };
}
