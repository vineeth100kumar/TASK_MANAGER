// PlansCard - plans Herald spotted in your messages, waiting for you to add or dismiss them
// (raspberry_pi/plan_watch.py). Nothing is made until you press Add.

import { useCallback, useEffect, useState } from 'react';
import { piBackendUrl, piHeaders } from '../../services/piBackend';

interface Plan { id: string; sender: string; title: string; date: string; time: string; say: string }

export function PlansCard() {
  const [plans, setPlans] = useState<Plan[]>([]);
  const load = useCallback(() => {
    if (!piBackendUrl()) return;
    fetch(`${piBackendUrl()}/api/plans`, { headers: piHeaders() })
      .then(r => r.json()).then(d => setPlans(d.plans || [])).catch(() => { /* the card just stays hidden */ });
  }, []);
  useEffect(load, [load]);
  const act = (id: string, what: 'accept' | 'dismiss') =>
    fetch(`${piBackendUrl()}/api/plans/${id}/${what}`, { method: 'POST', headers: piHeaders() }).then(load).catch(() => load());
  if (!plans.length) return null;

  return (
    <div className="rounded-xl bg-black/[0.03] dark:bg-white/5 px-3 py-2.5 space-y-2">
      <span className="block text-[11px] font-semibold text-gray-600 dark:text-gray-300">Plans Herald spotted</span>
      {plans.map(p => (
        <div key={p.id} className="space-y-1">
          <p className="text-xs text-gray-600 dark:text-gray-300">{p.say}</p>
          <p className="text-[11px] text-gray-400">{p.title}{p.date ? ` · ${p.date}` : ''}{p.time ? ` · ${p.time}` : ''}</p>
          <div className="flex gap-2">
            <button type="button" onClick={() => act(p.id, 'accept')} className="rounded-lg bg-blue-500 px-2.5 py-1 text-[11px] font-semibold text-white">Add</button>
            <button type="button" onClick={() => act(p.id, 'dismiss')} className="rounded-lg border border-black/10 dark:border-white/10 px-2.5 py-1 text-[11px]">Dismiss</button>
          </div>
        </div>
      ))}
    </div>
  );
}
