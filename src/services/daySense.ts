// daySense.ts - what Day Sense makes of the moment (raspberry_pi/day_sense.py), plus Hush for
// calls Sage can't see and "That's wrong" when it guessed asleep and you are awake.

import { useCallback, useEffect, useState } from 'react';
import { piBackendUrl, piHeaders } from './piBackend';

export type DayState = 'out' | 'settling' | 'active' | 'winding' | 'asleep' | 'waking' | 'call';

export interface DaySense {
  state: DayState;
  since: number;        // epoch ms
  why: string[];
  learned: string;      // "01:10 to 09:30", "" before 5 nights
  nights: number;
}

export const DAY_LABEL: Record<DayState, string> = {
  out: 'Out', settling: 'Settling in', active: 'Active', winding: 'Winding down', asleep: 'Asleep', waking: 'Waking up', call: 'On a call',
};

const call = async (path: string, body?: unknown): Promise<any> => {
  const res = await fetch(`${piBackendUrl()}${path}`, {
    method: body === undefined ? 'GET' : 'POST',
    headers: piHeaders({ 'Content-Type': 'application/json' }),
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || 'The Pi could not do that.');
  return data;
};

export function useDaySense() {
  const [data, setData] = useState<DaySense | null>(null);
  const load = useCallback(async () => {
    try { setData(await call('/api/day-sense')); } catch { setData(null); }
  }, []);
  useEffect(() => {
    load();
    const id = window.setInterval(load, 30000);
    return () => window.clearInterval(id);
  }, [load]);
  const run = async (path: string, body?: unknown): Promise<string | null> => {
    try { const r = await call(path, body); if (r.state) setData(r); else await load(); return null; }
    catch (e) { return e instanceof Error ? e.message : 'The Pi could not do that.'; }
  };
  return {
    data,
    hush: (minutes = 20) => run('/api/herald/hush', { minutes }),
    hushOff: () => run('/api/herald/hush', { minutes: 0, off: true }),
    wrong: () => run('/api/day-sense/wrong', {}),
  };
}
