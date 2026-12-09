// talkApi.ts - The Talk page's calls to the Pi. Every one carries the Talk token
// (X-Talk-Token), the only sign-in this app has. The alarm and timer calls are
// the same shape as lumoApi's, on the narrow /api/talk/* routes the token opens.

import { piBackendUrl } from '../services/piBackend';
import type { VoiceApi } from '../services/voiceCommands';
import { talkHeaders } from './talkToken';

export interface TalkOption { label: string; choice: number }
export interface TalkCard { kind: 'confirm' | 'pick' | 'unsure'; options: TalkOption[] }
export interface TalkAsk { kind: string; say: string; options: string[] }
export interface Understood {
  id: string | null;
  heard: string;
  say: string;
  tier: 'read' | 'create' | 'change' | 'blocked';
  card: TalkCard | null;
  ask?: TalkAsk;     // a question Sage asks back (the page listens for the answer)
  client?: any;      // an alarm or timer command for this page to run (VoiceCommand)
}
export interface Committed { ok: boolean; say: string; created?: { table: string; id: string }; spoken?: boolean; ask?: TalkAsk }

export const OFFLINE = "Can't reach Sage. Check you're on home Wi-Fi or Tailscale, then try again.";

async function call<T = any>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const res = await fetch(`${piBackendUrl()}${path}`, {
    method,
    headers: { ...(body === undefined ? {} : { 'Content-Type': 'application/json' }), ...talkHeaders() },
    body: body === undefined ? undefined : JSON.stringify(body),
  }).catch(() => { throw new Error(OFFLINE); });       // fetch itself failed: never a silent "Failed to fetch"
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.success === false) throw new Error(data.say || data.detail || data.error || `The Pi answered ${res.status}`);
  return data as T;
}

export const understand = (text: string) => call<Understood>('/api/talk/understand', 'POST', { text });
export const commit = (id: string, choice?: number) => call<Committed>('/api/talk/commit', 'POST', choice === undefined ? { id } : { id, choice });
export const llmStatus = () => call<{ llm: string; enabled?: boolean }>('/api/talk/llm-status', 'GET');
export const warm = () => call<{ llm: string; enabled: boolean }>('/api/talk/warm', 'POST', {});
export const undo = (table: string, id: string) => call('/api/talk/undo', 'POST', { table, id });

export const talkVoiceApi = {
  alarms: () => call('/api/talk/alarm').then(d => d.alarms),
  createAlarm: (draft: any) => call('/api/talk/alarm', 'POST', draft).then(d => d.alarm),
  updateAlarm: (id: string, change: any) => call(`/api/talk/alarm/${encodeURIComponent(id)}`, 'PUT', change).then(d => d.alarm),
  deleteAlarm: (id: string) => call(`/api/talk/alarm/${encodeURIComponent(id)}`, 'DELETE'),
  ringing: (action: 'snooze' | 'stop') => call('/api/talk/ring', 'POST', { action }),
  status: () => call('/api/talk/ring').then(d => ({ state: { ringing: d.ringing } })),
  timer: (action: string, seconds = 0, label = '') => call('/api/talk/timer', 'POST', { action, seconds, label }),
} as unknown as VoiceApi;
