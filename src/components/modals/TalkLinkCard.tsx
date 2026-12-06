import { useEffect, useState } from 'react';
import { Mic, Trash2, Copy } from 'lucide-react';
import { useToast } from '../../context/ToastContext';
import { piBackendUrl, piHeaders } from '../../services/piBackend';
import { talkLink } from '../../talk/talkToken';

// Sage Talk (the /talk/ phone app) signs in with its own token, which opens only
// Talk and speech-to-text, never your tasks (raspberry_pi/talk_api.py). The link
// is shown once, here; the Pi keeps only a hash of it.
interface TalkToken { id: string; label: string; createdAt: number }

async function call(path: string, method = 'GET', body?: unknown): Promise<any> {
  const res = await fetch(`${piBackendUrl()}${path}`, {
    method, credentials: 'include',
    headers: piHeaders(body ? { 'Content-Type': 'application/json' } : {}),
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || 'Request failed.');
  return data;
}

export function TalkLinkCard() {
  const { showToast } = useToast();
  const [tokens, setTokens] = useState<TalkToken[]>([]);
  const [link, setLink] = useState('');
  const [llm, setLlm] = useState('');
  useEffect(() => { call('/api/talk/llm-status').then(d => setLlm(d.enabled ? d.llm : '')).catch(() => {}); }, []);
  const load = () => call('/api/talk/tokens').then(d => setTokens(d.tokens || [])).catch(() => {});
  useEffect(() => { load(); }, []);

  const create = async () => {
    try {
      const made = await call('/api/talk/token', 'POST', { label: 'iPhone' });
      setLink(talkLink(window.location.origin, made.token));
      load();
    } catch (e: any) { showToast(e?.message || "Couldn't create the link.", 'error'); }
  };
  const revoke = async (t: TalkToken) => {
    try { await call(`/api/talk/tokens/${t.id}`, 'DELETE'); setTokens(list => list.filter(x => x.id !== t.id)); }
    catch (e: any) { showToast(e?.message || "Couldn't remove it.", 'error'); }
  };

  return (
    <div className="space-y-3">
      <h3 className="px-1 text-[12px] font-semibold uppercase tracking-wide text-gray-400 flex items-center gap-1.5"><Mic size={13} />Talk app</h3>
      <p className="px-1 text-[13px] leading-snug text-gray-500 dark:text-gray-400">
        Sage Talk is a voice app for your phone. Its link signs it in without the password and opens only Talk, not your tasks. Treat the link like a password.
      </p>
      {llm && (
        <p className="px-1 text-[12px] text-gray-400">
          Talk model: {({ ready: 'ready', loading: 'loading', low_memory: 'off for now, low memory', busy: 'off for now, drawing a post', missing: 'not installed', failed: 'paused after errors', off: 'sleeping, starts when you talk' } as Record<string, string>)[llm] || llm}
        </p>
      )}
      <button onClick={create}
        className="w-full h-11 rounded-2xl text-[14px] font-semibold bg-gray-100 dark:bg-white/10 text-gray-900 dark:text-white hover:bg-gray-200 dark:hover:bg-white/15 transition-colors active:scale-[0.98]">
        Create Talk link
      </button>
      {link && (
        <div className="rounded-2xl bg-gray-50 dark:bg-white/[0.03] ring-1 ring-black/5 dark:ring-white/10 p-3 space-y-2">
          <code className="block break-all text-[12px] text-gray-800 dark:text-gray-200">{link}</code>
          <button onClick={() => navigator.clipboard?.writeText(link).then(() => showToast('Link copied', 'success'))}
            className="text-[12px] font-medium text-blue-600 dark:text-blue-400 flex items-center gap-1"><Copy size={12} />Copy</button>
          <p className="text-[12px] text-gray-500 dark:text-gray-400">
            Shown once. Open it on your iPhone in Safari, then tap Share, then Add to Home Screen. Open the Home Screen icon to talk. If the icon asks for a link, copy this link and paste it there.
          </p>
        </div>
      )}
      {tokens.length > 0 && (
        <ul className="rounded-2xl bg-white dark:bg-white/[0.03] ring-1 ring-black/5 dark:ring-white/10 divide-y divide-black/5 dark:divide-white/5 overflow-hidden">
          {tokens.map(t => (
            <li key={t.id} className="flex items-center gap-3 px-4 py-2.5">
              <div className="min-w-0 flex-1">
                <div className="text-[14px] font-medium text-gray-900 dark:text-white truncate">{t.label}</div>
                <div className="text-[12px] text-gray-400">Made {new Date(t.createdAt * 1000).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}</div>
              </div>
              <button onClick={() => revoke(t)} aria-label={`Remove ${t.label}`}
                className="shrink-0 h-8 w-8 rounded-lg flex items-center justify-center text-gray-400 hover:text-red-600 hover:bg-red-50 dark:hover:bg-red-400/10">
                <Trash2 size={15} />
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
