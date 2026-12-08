// BrainCard - what the local AI (SAGE_BRAIN) knows about you: a short description of you and a list of
// facts, kept on the Pi in brain-memory/ (raspberry_pi/memory.py). No phone numbers, emails or links.

import { useCallback, useEffect, useState } from 'react';
import { Trash2 } from 'lucide-react';
import { piBackendUrl, piHeaders } from '../../services/piBackend';
import { useToast } from '../../context/ToastContext';

interface Fact { index: number; date: string; text: string }
interface BrainMemory { enabled: boolean; user: string; facts: Fact[] }

const field = 'w-full px-2.5 py-1.5 rounded-lg bg-white dark:bg-white/5 border border-black/10 dark:border-white/10 text-xs text-gray-900 dark:text-white outline-none focus:ring-2 focus:ring-blue-500';
const button = 'px-3 py-1.5 rounded-xl text-xs font-semibold bg-blue-600 hover:bg-blue-700 text-white disabled:opacity-50 whitespace-nowrap';

export function BrainCard() {
  const { showToast } = useToast();
  const [mem, setMem] = useState<BrainMemory | null>(null);
  const [user, setUser] = useState('');
  const [fact, setFact] = useState('');

  const apply = useCallback((d: BrainMemory) => { setMem(d); setUser(d.user || ''); }, []);
  const call = useCallback(async (path: string, method: string, body?: unknown) => {
    const res = await fetch(`${piBackendUrl()}/api/brain/memory${path}`, {
      method, headers: piHeaders({ 'Content-Type': 'application/json' }), body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || 'The Pi could not do that.');
    return data as BrainMemory;
  }, []);
  const run = (p: Promise<BrainMemory>, then?: () => void) =>
    p.then(d => { apply(d); then?.(); }).catch(e => showToast(e.message, 'error'));

  useEffect(() => {
    if (!piBackendUrl()) return;
    call('', 'GET').then(apply).catch(() => { /* the card just stays hidden */ });
  }, [call, apply]);
  if (!mem) return null;

  return (
    <div className="p-5 rounded-2xl bg-gray-50 dark:bg-white/5 border border-black/5 dark:border-white/5 space-y-3">
      <div>
        <h4 className="text-sm font-semibold text-gray-900 dark:text-white">Brain</h4>
        <p className="text-xs text-gray-400">
          {mem.enabled ? 'The local AI is on.' : 'The local AI is off (SAGE_BRAIN is not set on the Pi).'} It reads this when it words a line or tidies a title. No phone numbers, emails or links.
        </p>
      </div>
      <textarea aria-label="About you" className={`${field} h-20 resize-none`} maxLength={1500} value={user}
        placeholder="About you: what to call you, your routine" onChange={e => setUser(e.target.value)} />
      <button type="button" className={button} disabled={user.trim() === mem.user.trim()}
        onClick={() => run(call('/user', 'PUT', { text: user }))}>Save</button>
      <ul className="space-y-1">
        {mem.facts.map(f => (
          <li key={f.index} className="flex items-center gap-2 text-xs text-gray-600 dark:text-gray-300">
            <span className="flex-1 min-w-0 break-words">{f.text} <span className="text-gray-400">{f.date}</span></span>
            <button type="button" aria-label={`Forget: ${f.text}`} onClick={() => run(call(`/${f.index}`, 'DELETE'))}
              className="p-1 text-gray-400 hover:text-red-500"><Trash2 className="w-3.5 h-3.5" /></button>
          </li>
        ))}
        {!mem.facts.length && <li className="text-xs text-gray-400">No facts yet.</li>}
      </ul>
      <form className="flex gap-2" onSubmit={e => { e.preventDefault(); if (fact.trim()) run(call('', 'POST', { fact }), () => setFact('')); }}>
        <input aria-label="Add a fact" className={field} maxLength={160} value={fact} placeholder="Add a fact" onChange={e => setFact(e.target.value)} />
        <button type="submit" className={button} disabled={!fact.trim()}>Add</button>
      </form>
    </div>
  );
}
