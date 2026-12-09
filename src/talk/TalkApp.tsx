// TalkApp - Sage Talk, the phone app: one big mic ring. Tap (or it starts on
// its own when the phone allows) and speak; it stops after a pause or 20 s,
// the Pi turns the clip into text (raspberry_pi/local_stt.py), and the words
// are shown (tap them to fix and Send). Alarms and timers run here (parseVoice,
// runVoice, as the main app does); everything else goes to the Pi's rules
// (talkApi.ts), which say how risky it is: reading and creating just happen
// (creating can be undone for 10 s), changing asks first, deleting is refused.
// Hands-free: when a reply asks a question, the page listens once more by itself (6 s, ends 1.2 s
// after you stop talking) once Herald has had time to say it; tap to stop. A header switch turns it off.

import { useCallback, useEffect, useRef, useState } from 'react';
import { Mic, Loader2, Check, AlertTriangle, Volume2 } from 'lucide-react';
import { VoiceListener, micAvailable } from '../services/voiceListener';
import { parseVoice, runVoice, transcribeClip, VoiceCommand } from '../services/voiceCommands';
import { piBackendUrl } from '../services/piBackend';
import { commit, OFFLINE, talkVoiceApi, TalkAsk, llmStatus, undo, understand, warm } from './talkApi';
import { chipsFor, clientConfirm, clientTier, hideReplyText, KEEP_LISTENING_KEY, listenDelayMs, listenLimits, MODEL_POLL_MS, modelWait, parseKeepListening, Requests, shouldAutoListen, stepFor, Tier, UNDO_MS, undoable } from './talkFlow';
import { adoptTokenFromAddress, isStandalone, parsePastedToken, saveTalkToken, talkHeaders } from './talkToken';

type Phase = 'idle' | 'listening' | 'working' | 'result' | 'error';
// What is under the words: an answer (maybe with Undo) or a question with buttons.
interface Panel { say: string; ok?: boolean; spoken?: boolean; actions?: { label: string; run: () => void }[]; chips?: string[]; undo?: () => Promise<unknown> }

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
  const [waking, setWaking] = useState(false);   // waiting for the on-Pi model before the mic opens
  const wakingRef = useRef(false);
  const wakeSeq = useRef(0);            // a newer wait (or the screen going away) cancels this one
  const [keepListening, setKeepListening] = useState(() => { try { return parseKeepListening(localStorage.getItem(KEEP_LISTENING_KEY)); } catch { return true; } });
  const keepRef = useRef(keepListening);
  const autoTurn = useRef(false);       // this round was started by the page after a question
  const [auto, setAuto] = useState(false);
  const autoTimer = useRef<number | undefined>(undefined);
  const lastAutoKind = useRef('');      // the kind of question already listened for
  const startRef = useRef<(auto?: boolean) => void>(() => {});
  const [editing, setEditing] = useState<string | null>(null);   // the transcript being fixed

  phaseRef.current = phase;
  keepRef.current = keepListening;
  const fail = (text: string) => { setMessage(text); setPhase('error'); };

  // Only the latest request may touch the screen (a newer recording, Send or tap supersedes it).
  const reqs = useRef(new Requests());
  const answer = (say: string, ok = true, undoFn?: () => Promise<unknown>, spoken = false, chips?: string[]) => setPanel({ say, ok, undo: undoFn, spoken, chips });
  const ask = (say: string, actions: { label: string; run: () => void }[]) =>
    setPanel({ say, actions: [...actions, { label: 'Cancel', run: () => setPanel(null) }] });
  const attempt = async (id: number, run: () => Promise<void>) => {
    try { await run(); } catch (e: any) { if (reqs.current.isLatest(id)) answer(e?.message || OFFLINE, false); }
  };
  // A button: it starts once (the panel's buttons go away at once) and only its own answer is shown.
  const tapped = (work: (id: number) => Promise<void>) => {
    const id = reqs.current.tap();
    if (id === null) return;
    window.clearTimeout(autoTimer.current); autoTurn.current = false;   // a tap answers the question: no extra listen from the old reply
    setPanel(p => (p ? { ...p, actions: undefined, undo: undefined } : p));
    setPhase('working');
    work(id).finally(() => { reqs.current.end(id); if (reqs.current.isLatest(id)) setPhase(p => (p === 'working' ? 'result' : p)); });
  };

  // An alarm or timer, run here. Cancel/off/all ask first; a new one can be undone.
  // Returns false only when nothing was ringing and the words were not confirmed (so the Pi may take them).
  const runClient = async (cmd: VoiceCommand, confirmed: boolean, id: number): Promise<boolean> => {
    if (clientTier(cmd) === 'change' && !confirmed) {
      ask(clientConfirm(cmd), [{ label: 'Yes', run: () => tapped(i => attempt(i, async () => { await runClient(cmd, true, i); })) }]);
      return true;
    }
    const r = await runVoice(cmd, false, talkVoiceApi);
    if (!reqs.current.isLatest(id)) return true;
    if (r.nothingRinging && !confirmed) return false;
    const undoFn = !r.ok ? undefined : cmd.kind === 'alarm_set' && r.alarmId ? () => talkVoiceApi.deleteAlarm(r.alarmId!)
      : cmd.kind === 'timer_start' ? () => talkVoiceApi.timer('cancel') : undefined;
    answer(r.say, r.ok, undoFn);
    return true;
  };

  const finish = (id: number, say: string, ok: boolean, tier: Tier, created?: { table: string; id: string }, spoken?: boolean, asked?: TalkAsk) => {
    if (!reqs.current.isLatest(id)) return;
    window.clearTimeout(autoTimer.current);
    answer(say, ok, ok && created && undoable(tier) ? () => undo(created.table, created.id) : undefined, !!spoken, chipsFor(asked));
    // The chips stay on screen; if the person is silent, nothing more happens.
    if (ok && asked && shouldAutoListen({ ask: asked, enabled: keepRef.current, wasAuto: autoTurn.current, lastKind: lastAutoKind.current })) {
      lastAutoKind.current = asked.kind;
      window.clearTimeout(autoTimer.current);
      autoTimer.current = window.setTimeout(() => startRef.current(true), listenDelayMs(say, !!spoken));
    }
  };

  const run = (tier: Tier, commitId: string, choice?: number) => tapped(i => attempt(i, async () => {
    const r = await commit(commitId, choice);
    finish(i, r.say, r.ok, tier, r.created, r.spoken, r.ask);
  }));

  // The words to an action: this page's alarm and timer rules first, then the Pi's.
  const submit = async (text: string) => {
    const id = reqs.current.begin();
    setPhase('working'); setPanel(null); setEditing(null);
    await attempt(id, async () => {
      const local = parseVoice(text);
      if (local && await runClient(local, false, id)) return;
      const u = await understand(text);
      if (!reqs.current.isLatest(id)) return;
      if (u.client) { await runClient(u.client as VoiceCommand, false, id); return; }
      const step = stepFor(u.tier, u.card);
      if (u.ask) finish(id, u.say, true, u.tier, undefined, false, u.ask);
      else if (step === 'stop' || !u.id) answer(u.say, u.tier !== 'blocked' && !!u.id);
      else if (step === 'run') {
        const r = await commit(u.id, undefined);
        finish(id, r.say, r.ok, u.tier, r.created, r.spoken, r.ask);
      }
      else if (step === 'confirm') ask(u.say, [{ label: 'Yes', run: () => run(u.tier, u.id!) }]);
      else ask(u.say, u.card!.options.map(o => ({ label: o.label, run: () => run(u.tier, u.id!, o.choice) })));
    });
    if (reqs.current.isLatest(id)) setPhase('result');
  };

  useEffect(() => {          // Undo stays for 10 s
    if (!panel?.undo) return;
    const t = window.setTimeout(() => setPanel(p => (p ? { ...p, undo: undefined } : p)), UNDO_MS);
    return () => window.clearTimeout(t);
  }, [panel]);

  const stop = useCallback(() => {
    window.clearTimeout(cap.current);
    window.clearTimeout(autoTimer.current);
    listener.current?.stop();
    listener.current = null;
    setSpeaking(false);
  }, []);

  // Wake the on-Pi model before the mic opens (rules answer without it, but it understands far more).
  // False when this wait was cancelled (screen went away); true to go on and record, with a small note
  // when the model could not be used. Polls every 500 ms, 20 s at most; a disabled model is not waited for.
  const waitForModel = async (): Promise<boolean> => {
    const mine = ++wakeSeq.current;
    const t0 = Date.now();
    let st: { llm?: string; enabled?: boolean } = {};
    try { st = await warm(); } catch { /* unreachable: the recording reports it */ }
    if (mine !== wakeSeq.current) return false;
    let d = modelWait(st.llm, st.enabled, 0);
    if (d.wait) { wakingRef.current = true; setWaking(true); }
    try {
      while (d.wait) {
        await new Promise(r => setTimeout(r, MODEL_POLL_MS));
        if (mine !== wakeSeq.current) return false;
        try { const r = await llmStatus(); st = { llm: r.llm, enabled: r.enabled ?? st.enabled }; } catch { st = { enabled: st.enabled }; }
        d = modelWait(st.llm, st.enabled, Date.now() - t0);
      }
    } finally { if (mine === wakeSeq.current) { wakingRef.current = false; setWaking(false); } }
    if (mine !== wakeSeq.current) return false;
    setMessage(d.note || '');
    return true;
  };

  const start = useCallback(async (isAuto = false) => {
    window.clearTimeout(autoTimer.current);
    if (listener.current) return;
    if (isAuto && (phaseRef.current !== 'result' || !keepRef.current)) return;   // the person moved on or turned it off meanwhile
    if (!isAuto) lastAutoKind.current = '';   // a new manual turn: the next question may be listened for again
    if (!window.isSecureContext || !micAvailable()) { if (!isAuto) fail('The microphone needs a secure (https) address. Open the Talk link Sage gave you.'); return; }
    if (wakingRef.current) return;
    setMessage('');
    if (isAuto) warm().catch(() => {});  // the model is already up from the first turn; this only keeps it from idling out
    else if (!await waitForModel()) return;
    if (listener.current) return;
    discard.current = false; clipped.current = false;
    autoTurn.current = isAuto; setAuto(isAuto);
    const round = ++seq.current;
    reqs.current.begin();                 // a new recording supersedes any request still waiting
    if (!isAuto) { setHeard(''); setPanel(null); setEditing(null); }   // an auto turn keeps the question and its chips on screen
    const l = new VoiceListener({
      level: setSpeaking,
      error: text => { listener.current = null; if (isAuto) { setAuto(false); setPhase('result'); } else fail(text); },   // no mic for the extra turn: just show the chips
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
          if (await tokenWorks()) fail(e instanceof TypeError ? OFFLINE : e?.message || OFFLINE);
          else { setNeedToken(true); fail(NO_TOKEN); }
        }
      },
    }, listenLimits(isAuto, MAX_SECONDS * 1000));
    listener.current = l;
    setPhase('listening');
    await l.start();
    if (listener.current !== l) return;                // it failed (the error handler ran) or was stopped meanwhile
    cap.current = window.setTimeout(() => {            // the cap, also when nobody speaks
      stop();
      if (!clipped.current) {
        if (isAuto) { setAuto(false); setPhase('result'); }   // heard nothing: stop, the chips are still there
        else { setMessage("I didn't hear anything. Tap to try again."); setPhase('idle'); }
      }
    }, isAuto ? listenLimits(true, 0).maxMs : MAX_SECONDS * 1000);
  }, [stop]);
  startRef.current = start;

  const tap = () => {
    window.clearTimeout(autoTimer.current);
    if (phase === 'listening') { stop(); if (!clipped.current) { setAuto(false); setPhase(auto ? 'result' : 'idle'); } }   // stop() sends what was said so far
    else if (phase !== 'working' && !wakingRef.current) start();
  };

  useEffect(() => {
    let alive = true;
    if (adoptTokenFromAddress().pending) { setPending(true); return () => { alive = false; }; }
    tokenWorks().then(ok => { if (!alive) return; if (ok) start(); else { setNeedToken(true); fail(NO_TOKEN); } });
    const onVisible = () => {
      if (document.hidden) { wakeSeq.current++; wakingRef.current = false; setWaking(false); discard.current = true; setAuto(false); stop(); setPhase(p => (p === 'listening' ? 'idle' : p)); }   // the mic must not stay on behind a locked screen
      else if (!listener.current && phaseRef.current === 'idle') start();   // not from working, error or a missing token
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => { alive = false; wakeSeq.current++; document.removeEventListener('visibilitychange', onVisible); stop(); };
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
  const label = waking ? 'Waking up Sage…' : { idle: 'Tap to talk', listening: auto ? 'Listening…' : 'Listening', working: 'Working on it', result: 'Tap to talk again', error: 'Tap to try again' }[phase];

  return (
    <main onClick={tap} className="min-h-dvh flex flex-col items-center justify-center gap-6 px-6 text-center select-none bg-white dark:bg-[#0a0a0b] text-gray-900 dark:text-gray-100"
      style={{ paddingTop: 'env(safe-area-inset-top)', paddingBottom: 'env(safe-area-inset-bottom)' }}>
      {waking ? (
        <div className="relative w-48 h-48 flex items-center justify-center" aria-label={label}>
          <span className="absolute inset-0 rounded-full bg-blue-600/20 animate-ping" />
          <span className="absolute inset-6 rounded-full bg-blue-600/30 animate-pulse" />
          <span className="relative w-24 h-24 rounded-full bg-blue-600 text-white flex items-center justify-center animate-pulse"><Mic size={40} /></span>
        </div>
      ) : (
        <button aria-label={label} className={`w-48 h-48 rounded-full flex items-center justify-center transition-transform duration-300 ${ring}`}>
          <Icon size={72} className={phase === 'working' ? 'animate-spin' : ''} />
        </button>
      )}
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
          {!hideReplyText({ spoken: panel.spoken, ok: panel.ok, actions: !!panel.actions?.length, chips: !!panel.chips?.length, undo: !!panel.undo }) &&
            <p className={`text-lg ${panel.ok === false ? 'text-red-600 dark:text-red-400' : ''}`}>{panel.say}</p>}
          {panel.spoken && <p className="flex items-center gap-1 text-xs text-gray-400" role="status"><Volume2 size={14} aria-hidden /> Herald said it</p>}
          <div className="flex flex-wrap justify-center gap-2">
            {panel.actions?.map(a => (
              <button key={a.label} onClick={() => a.run()} className={`rounded-lg px-4 py-2 text-sm font-medium ${a.label === 'Cancel' ? 'border border-gray-300 dark:border-white/20' : 'bg-blue-600 text-white'}`}>{a.label}</button>
            ))}
            {panel.chips?.map(c => (
              <button key={c} onClick={() => { setHeard(c); submit(c); }} className="rounded-full border border-blue-600 text-blue-600 dark:text-blue-400 px-4 py-2 text-sm font-medium">{c}</button>
            ))}
            {panel.undo && (
              <button onClick={() => { const undoFn = panel.undo!; tapped(i => attempt(i, async () => { await undoFn(); if (reqs.current.isLatest(i)) answer('Undone.'); })); }}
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
      <label className="flex items-center gap-2 text-xs text-gray-400" onClick={e => e.stopPropagation()}>
        <input type="checkbox" role="switch" checked={keepListening}
          onChange={e => { setKeepListening(e.target.checked); try { localStorage.setItem(KEEP_LISTENING_KEY, e.target.checked ? 'on' : 'off'); } catch { /* storage unavailable */ } }} />
        Keep listening after a question
      </label>
      {message && <p className={`text-sm max-w-xs ${phase === 'error' ? 'text-red-600 dark:text-red-400' : 'text-gray-500 dark:text-gray-400'}`}>{message}</p>}
    </main>
  );
}
