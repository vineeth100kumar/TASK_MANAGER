// TalkApp - Sage Talk, the phone app: one big mic ring. Tap (or it starts on
// its own when the phone allows) and speak; it stops after a pause or 20 s,
// the Pi turns the clip into text (raspberry_pi/local_stt.py), and the words
// are shown (tap them to fix and Send). Alarms and timers run here (parseVoice,
// runVoice, as the main app does); everything else goes to the Pi's rules
// (talkApi.ts), which say how risky it is: reading and creating just happen
// (creating can be undone for 10 s), changing asks first, deleting is refused.

import { useCallback, useEffect, useRef, useState } from 'react';
import { Mic, Loader2, Check, AlertTriangle } from 'lucide-react';
import { VoiceListener, micAvailable } from '../services/voiceListener';
import { parseVoice, runVoice, transcribeClip, VoiceCommand } from '../services/voiceCommands';
import { piBackendUrl } from '../services/piBackend';
import { commit, talkVoiceApi, undo, understand } from './talkApi';
import { clientConfirm, clientTier, stepFor, Tier, UNDO_MS, undoable } from './talkFlow';
import { adoptTokenFromAddress, isStandalone, parsePastedToken, saveTalkToken, talkHeaders } from './talkToken';

type Phase = 'idle' | 'listening' | 'working' | 'result' | 'error';
// What is under the words: an answer (maybe with Undo) or a question with buttons.
interface Panel { say: string; ok?: boolean; actions?: { label: string; run: () => void }[]; undo?: () => Promise<unknown> }

const MAX_SECONDS = 20;
const NO_TOKEN = 'This Talk link is missing or no longer works. In Sage, open Settings, then Sign-in, and create a new Talk link.';

async function tokenWorks(): Promise<boolean> {
  try { return (await fetch(`${piBackendUrl()}/api/talk/status`, { headers: talkHeaders() })).ok; } catch { return true; }   // offline is not a bad token
}

export function TalkApp() {
  const [phase, setPhase] = useState<Phase>('idle');
  const [heard, setHeard] = useState('');
  const [message, setMessage] = useState('');
  const [speaking, setSpeaking] = useState(false);
  const listener = useRef<VoiceListener | null>(null);
  const cap = useRef<number | undefined>(undefined);
  const discard = useRef(false);        // a clip cut off because the screen went away is not sent
  const seq = useRef(0);                // numbers each listening round, so a late answer for an old clip is ignored
  const phaseRef = useRef<Phase>('idle');
  const [pending, setPending] = useState(false);   // in Safari with the link's token in the address: waiting for Add to Home Screen
  const [needToken, setNeedToken] = useState(false);
  const [pasted, setPasted] = useState('');
  const clipped = useRef(false);        // stopping the mic sent a clip (so the phase is "working", not idle)
  const [panel, setPanel] = useState<Panel | null>(null);
  const [editing, setEditing] = useState<string | null>(null);   // the transcript being fixed

  phaseRef.current = phase;
  const fail = (text: string) => { setMessage(text); setPhase('error'); };

  const answer = (say: string, ok = true, undoFn?: () => Promise<unknown>) => setPanel({ say, ok, undo: undoFn });
  const ask = (say: string, actions: { label: string; run: () => void }[]) =>
    setPanel({ say, actions: [...actions, { label: 'Cancel', run: () => setPanel(null) }] });
  const attempt = async (run: () => Promise<void>) => {
    try { await run(); } catch (e: any) { answer(e?.message || "Couldn't reach the Pi.", false); }
  };

  // An alarm or timer, run here. Cancel/off/all ask first; a new one can be undone.
  const runClient = async (cmd: VoiceCommand, confirmed: boolean): Promise<boolean> => {
    if (clientTier(cmd) === 'change' && !confirmed) { ask(clientConfirm(cmd), [{ label: 'Yes', run: () => attempt(async () => { await runClient(cmd, true); }) }]); return true; }
    const r = await runVoice(cmd, false, talkVoiceApi);
    if (r.nothingRinging) return false;
    const undoFn = !r.ok ? undefined : cmd.kind === 'alarm_set' && r.alarmId ? () => talkVoiceApi.deleteAlarm(r.alarmId!)
      : cmd.kind === 'timer_start' ? () => talkVoiceApi.timer('cancel') : undefined;
    answer(r.say, r.ok, undoFn);
    return true;
  };

  const finish = (say: string, ok: boolean, tier: Tier, created?: { table: string; id: string }) =>
    answer(say, ok, ok && created && undoable(tier) ? () => undo(created.table, created.id) : undefined);

  const run = async (id: string, tier: Tier, choice?: number) => {
    setPhase('working');
    await attempt(async () => { const r = await commit(id, choice); finish(r.say, r.ok, tier, r.created); });
    setPhase('result');
  };

  // The words to an action: this page's alarm and timer rules first, then the Pi's.
  const submit = async (text: string) => {
    setPhase('working'); setPanel(null); setEditing(null);
    await attempt(async () => {
      const local = parseVoice(text);
      if (local && await runClient(local, false)) return;
      const u = await understand(text);
      if (u.client) { await runClient(u.client as VoiceCommand, false); return; }
      const step = stepFor(u.tier, u.card);
      if (step === 'stop' || !u.id) answer(u.say, u.tier !== 'blocked' && !!u.id);
      else if (step === 'run') await run(u.id, u.tier);
      else if (step === 'confirm') ask(u.say, [{ label: 'Yes', run: () => run(u.id!, u.tier) }]);
      else ask(u.say, u.card!.options.map(o => ({ label: o.label, run: () => run(u.id!, u.tier, o.choice) })));
    });
    setPhase('result');
  };

  useEffect(() => {          // Undo stays for 10 s
    if (!panel?.undo) return;
    const t = window.setTimeout(() => setPanel(p => (p ? { ...p, undo: undefined } : p)), UNDO_MS);
    return () => window.clearTimeout(t);
  }, [panel]);

  const stop = useCallback(() => {
    window.clearTimeout(cap.current);
    listener.current?.stop();
    listener.current = null;
    setSpeaking(false);
  }, []);

  const start = useCallback(async () => {
    if (listener.current) return;
    if (!window.isSecureContext || !micAvailable()) { fail('The microphone needs a secure (https) address. Open the Talk link Sage gave you.'); return; }
    discard.current = false; clipped.current = false;
    const round = ++seq.current;
    setHeard(''); setMessage(''); setPanel(null); setEditing(null);
    const l = new VoiceListener({
      level: setSpeaking,
      error: text => { listener.current = null; fail(text); },
      clip: async (wav, seconds) => {
        if (discard.current) return;
        clipped.current = true;
        stop();
        setPhase('working');
        try {
          const text = await transcribeClip(wav, seconds, false, talkHeaders());
          if (round !== seq.current) return;           // a newer listener has opened since
          setHeard(text);
          setMessage(text ? '' : "I didn't catch that. Tap and try again.");
          if (text) await submit(text); else setPhase('result');
        } catch (e: any) {
          if (round !== seq.current) return;
          if (await tokenWorks()) fail(e?.message || "Couldn't reach the Pi.");
          else { setNeedToken(true); fail(NO_TOKEN); }
        }
      },
    }, { endSilenceMs: 1200, maxMs: MAX_SECONDS * 1000 });
    listener.current = l;
    setPhase('listening');
    await l.start();
    if (listener.current !== l) return;                // it failed (the error handler ran) or was stopped meanwhile
    cap.current = window.setTimeout(() => {            // the cap, also when nobody speaks
      stop();
      if (!clipped.current) { setMessage("I didn't hear anything. Tap to try again."); setPhase('idle'); }
    }, MAX_SECONDS * 1000);
  }, [stop]);

  const tap = () => {
    if (phase === 'listening') { stop(); if (!clipped.current) setPhase('idle'); }   // stop() sends what was said so far
    else if (phase !== 'working') start();
  };

  useEffect(() => {
    let alive = true;
    if (adoptTokenFromAddress().pending) { setPending(true); return () => { alive = false; }; }
    tokenWorks().then(ok => { if (!alive) return; if (ok) start(); else { setNeedToken(true); fail(NO_TOKEN); } });
    const onVisible = () => {
      if (document.hidden) { discard.current = true; stop(); setPhase(p => (p === 'listening' ? 'idle' : p)); }   // the mic must not stay on behind a locked screen
      else if (!listener.current && phaseRef.current === 'idle') start();   // not from working, error or a missing token
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => { alive = false; document.removeEventListener('visibilitychange', onVisible); stop(); };
  }, [start, stop]);

  const savePasted = () => {
    const t = parsePastedToken(pasted);
    if (!t) { setMessage("That doesn't look like a Talk link. Copy the whole link from Sage."); return; }
    saveTalkToken(t);
    setPasted(''); setNeedToken(false); setMessage('');
    setPhase('idle');
    start();
  };

  if (pending) {
    return (
      <main className="min-h-dvh flex flex-col items-center justify-center gap-4 px-8 text-center bg-white dark:bg-[#0a0a0b] text-gray-900 dark:text-gray-100">
        <p className="text-xl font-semibold">Now tap Share, then Add to Home Screen.</p>
        <p className="text-sm max-w-xs text-gray-500 dark:text-gray-400">Then open Sage Talk from your Home Screen. If it asks for a link, paste the Talk link from Sage.</p>
      </main>
    );
  }

  const ring = {
    idle: 'bg-gray-100 dark:bg-white/10 text-gray-500 dark:text-gray-300',
    listening: `bg-blue-600 text-white ${speaking ? 'scale-110' : 'animate-pulse'}`,
    working: 'bg-gray-100 dark:bg-white/10 text-gray-500 dark:text-gray-300',
    result: 'bg-emerald-600 text-white',
    error: 'bg-red-50 dark:bg-red-500/10 text-red-600 dark:text-red-400',
  }[phase];
  const Icon = { idle: Mic, listening: Mic, working: Loader2, result: Check, error: AlertTriangle }[phase];
  const label = { idle: 'Tap to talk', listening: 'Listening', working: 'Working on it', result: 'Tap to talk again', error: 'Tap to try again' }[phase];

  return (
    <main onClick={tap} className="min-h-dvh flex flex-col items-center justify-center gap-6 px-6 text-center select-none bg-white dark:bg-[#0a0a0b] text-gray-900 dark:text-gray-100"
      style={{ paddingTop: 'env(safe-area-inset-top)', paddingBottom: 'env(safe-area-inset-bottom)' }}>
      <button aria-label={label} className={`w-48 h-48 rounded-full flex items-center justify-center transition-transform duration-300 ${ring}`}>
        <Icon size={72} className={phase === 'working' ? 'animate-spin' : ''} />
      </button>
      <p className="text-sm font-medium text-gray-500 dark:text-gray-400" role="status">{label}</p>
      {heard && editing === null && (
        <p className="text-2xl font-semibold tracking-tight max-w-md" onClick={e => { if (phase === 'result') { e.stopPropagation(); setEditing(heard); } }}>{heard}</p>
      )}
      {editing !== null && (
        <form className="flex gap-2 max-w-sm w-full" onClick={e => e.stopPropagation()}
          onSubmit={e => { e.preventDefault(); if (editing.trim()) { setHeard(editing.trim()); submit(editing.trim()); } }}>
          <input autoFocus value={editing} onChange={e => setEditing(e.target.value)} aria-label="What I heard"
            className="flex-1 min-w-0 rounded-lg border border-gray-300 dark:border-white/20 bg-transparent px-3 py-2 text-lg" />
          <button className="rounded-lg bg-blue-600 text-white px-3 py-2 text-sm font-medium">Send</button>
        </form>
      )}
      {panel && (
        <div className="max-w-sm w-full flex flex-col items-center gap-3" onClick={e => e.stopPropagation()} role="group" aria-label="Result">
          <p className={`text-lg ${panel.ok === false ? 'text-red-600 dark:text-red-400' : ''}`}>{panel.say}</p>
          <div className="flex flex-wrap justify-center gap-2">
            {panel.actions?.map(a => (
              <button key={a.label} onClick={a.run} className={`rounded-lg px-4 py-2 text-sm font-medium ${a.label === 'Cancel' ? 'border border-gray-300 dark:border-white/20' : 'bg-blue-600 text-white'}`}>{a.label}</button>
            ))}
            {panel.undo && (
              <button onClick={() => attempt(async () => { await panel.undo!(); answer('Undone.'); })}
                className="rounded-lg border border-gray-300 dark:border-white/20 px-4 py-2 text-sm font-medium">Undo</button>
            )}
          </div>
        </div>
      )}
      {needToken && isStandalone() && (
        <div className="flex gap-2 max-w-xs w-full" onClick={e => e.stopPropagation()}>
          <input value={pasted} onChange={e => setPasted(e.target.value)} placeholder="Paste the Talk link"
            aria-label="Talk link" className="flex-1 min-w-0 rounded-lg border border-gray-300 dark:border-white/20 bg-transparent px-3 py-2 text-sm" />
          <button onClick={savePasted} className="rounded-lg bg-blue-600 text-white px-3 py-2 text-sm font-medium">Save</button>
        </div>
      )}
      {message && <p className={`text-sm max-w-xs ${phase === 'error' ? 'text-red-600 dark:text-red-400' : 'text-gray-500 dark:text-gray-400'}`}>{message}</p>}
    </main>
  );
}
