// NewPostScreen - paste or upload a script, pick a look, and have the Pi draw
// the slides. The script is checked as you type (line numbers, no drawing),
// and Make is pinned to the bottom of a phone so it is always under the thumb.
import { useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, ArrowLeft, ArrowRight, BookOpen, ClipboardPaste, FileUp, LoaderCircle, Mail, Sparkles, Wand2 } from 'lucide-react';
import { api } from '../../services/api';
import type { Project } from '../../services/types';
import { EXAMPLE_SCRIPT, downloadPostFormat, FORMAT_LABELS, MakerStatus, STYLE_LABELS, ScriptCheck, postsApi } from '../../services/posts';
import { useToast } from '../../context/ToastContext';
import { Select } from '../common/Select';
import { StepBar } from '../content/StepBar';
import { ADD_STEPS } from '../content/AddContent';

interface Props {
  status: MakerStatus | null;
  projectId?: string;
  /** Editing a finished post: Make draws it again with the new script. */
  edit?: { id: string; script: string; style: string; format: string } | null;
  onMade: (id: string) => void;
  onCancel: () => void;
}

export function NewPostScreen({ status, projectId = '', edit = null, onMade, onCancel }: Props) {
  const { showToast } = useToast();
  const [script, setScript] = useState(edit?.script || '');
  const [style, setStyle] = useState(edit?.style || '');
  const [format, setFormat] = useState(edit?.format || '');
  // Opened outside a project with exactly one content project: use it (pick "No project" to leave it out).
  const [postAt, setPostAt] = useState('');   // optional: when it should go live; the Pi then draws it ahead of time
  const [project, setProject] = useState(() => {
    if (projectId || edit) return projectId;
    const only = (api.sync.getState().projects.filter(Boolean) as Project[]).filter(p => p.type === 'content' && p.autoContent);
    return only.length === 1 ? only[0].id : '';
  });
  const [check, setCheck] = useState<ScriptCheck | null>(null);
  const [checking, setChecking] = useState(false);
  const [busy, setBusy] = useState(false);
  // New items go step by step: 0 script, 1 look, 2 when. Editing keeps everything on one screen.
  const linear = !edit;
  const [step, setStep] = useState(0);
  const at = (n: number) => !linear || step === n;
  const file = useRef<HTMLInputElement>(null);
  const picInput = useRef<HTMLInputElement>(null);
  const [pics, setPics] = useState<File[]>([]);   // pictures added here (new post); the script names them with image: lines
  const [onPi, setOnPi] = useState<string[]>([]);   // pictures a post being edited already has on the Pi
  const slotInput = useRef<HTMLInputElement>(null);
  const [slot, setSlot] = useState('');             // the script picture a single Add / Replace is for

  const projects = useMemo(
    () => (api.sync.getState().projects.filter(Boolean) as Project[]).filter(p => p.type === 'content' && p.autoContent),
    [],
  );

  // Check a moment after typing stops.
  useEffect(() => {
    if (edit) postsApi.pictures(edit.id).then(setOnPi).catch(() => {});
  }, [edit?.id]);   // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!script.trim()) { setCheck(null); return; }
    setChecking(true);
    const timer = setTimeout(() => {
      postsApi.check(script, edit ? onPi : pics.length ? pics.map(f => f.name) : undefined).then(setCheck).catch(() => setCheck(null)).finally(() => setChecking(false));
    }, 600);
    return () => clearTimeout(timer);
  }, [script, pics, onPi]);   // eslint-disable-line react-hooks/exhaustive-deps

  const paste = async () => {
    try {
      const text = await navigator.clipboard.readText();
      if (text.trim()) setScript(text); else showToast('The clipboard is empty', 'info');
    } catch {
      showToast('Your browser blocked the clipboard. Long-press in the box and paste.', 'info');
    }
  };
  const upload = async (f?: File | null) => {
    if (!f) return;
    if (f.size > 200_000) { showToast('That file is too big for a script.', 'error'); return; }
    setScript(await f.text());
  };

  const commercial = projects.find(p => p.id === project)?.contentKind === 'commercial';
  const effectiveStyle = style || check?.style || (commercial ? 'studio' : 'grid_pill');
  const effectiveFormat = format || check?.format || 'portrait';
  const blocked = !status?.ready || !script.trim() || (check ? !check.ok : false) || busy;
  const errors = check?.issues.filter(i => i.severity === 'ERROR') || [];
  const warnings = check?.issues.filter(i => i.severity !== 'ERROR') || [];

  // Pictures: only as many as the script names. Each one can be removed or replaced on its own.
  const named = check?.pictures || [];
  const have = edit ? onPi : pics.map(f => f.name);
  const stemOf = (x: string) => x.toLowerCase().replace(/\.[^.]+$/, '');
  const sameName = (a: string, b: string) => a.toLowerCase() === b.toLowerCase() || stemOf(a) === stemOf(b);
  const extOf = (x: string) => (x.match(/\.[^.]+$/) || [''])[0];
  const refresh = () => edit && postsApi.pictures(edit.id).then(setOnPi).catch(() => {});
  const store = async (files: File[]) => {
    if (!files.length) return;
    try {
      if (edit) { setOnPi(await postsApi.addPictures(edit.id, files)); }
      else setPics(prev => [...prev.filter(p => !files.some(f => sameName(f.name, p.name))), ...files]);
    } catch (e: any) { showToast(e.message || "Couldn't add the picture", 'error'); refresh(); }
  };
  const addMany = (files: File[]) => {
    if (!named.length) { showToast('The script has no image: lines yet, so it needs no pictures.', 'info'); return; }
    const fits = files.filter(f => named.some(n => sameName(n, f.name)));
    const skipped = files.length - fits.length;
    if (skipped) showToast(`${skipped} picture${skipped > 1 ? 's' : ''} skipped: the script doesn't name ${skipped > 1 ? 'them' : 'it'}.`, 'info');
    store(fits);
  };
  const putOne = (slotName: string, f: File) =>
    store([new File([f], extOf(slotName) ? slotName : slotName + extOf(f.name), { type: f.type })]);
  const removeOne = async (name: string) => {
    if (edit) {
      try { setOnPi(await postsApi.removePicture(edit.id, name)); } catch (e: any) { showToast(e.message || "Couldn't remove it", 'error'); refresh(); }
    } else setPics(prev => prev.filter(p => p.name !== name));
  };

  const make = async () => {
    setBusy(true);
    try {
      if (edit) {
        const post = await postsApi.rerender(edit.id, { script, style: effectiveStyle, format: effectiveFormat });
        onMade(post.id);
      } else {
        const body = { script, style: effectiveStyle, format: effectiveFormat, projectId: project, ...(postAt ? { scheduledFor: new Date(postAt).toISOString() } : {}) };
        const post = pics.length ? await postsApi.createWithPictures(body, pics) : await postsApi.create(body);
        onMade(post.id);
      }
    } catch (e: any) {
      showToast(e.message || "Couldn't start the post", 'error');
      setBusy(false);
    }
  };

  return (
    <div className="max-w-3xl mx-auto pb-28 md:pb-0">
      <div className="flex items-center justify-between gap-3 mb-4">
        <h2 className="text-[20px] font-semibold tracking-tight text-gray-900 dark:text-white">{edit ? 'Edit script' : 'New post'}</h2>
        <button type="button" onClick={onCancel} className="text-[13px] font-semibold text-gray-500 hover:text-gray-900 dark:hover:text-white">Cancel</button>
      </div>

      {linear && <StepBar steps={ADD_STEPS} current={step + 2} />}

      {status && !status.ready && (
        <div className="mb-4 rounded-2xl border border-amber-300/60 bg-amber-50 dark:bg-amber-500/10 dark:border-amber-500/30 p-3.5 text-[13px] text-amber-900 dark:text-amber-200 flex gap-2.5">
          <AlertTriangle size={16} className="shrink-0 mt-0.5" />
          <div><b>The slide maker isn't ready on this Pi.</b> {status.problems.join(' ')}</div>
        </div>
      )}

      <div className="surface rounded-3xl border border-black/5 dark:border-white/5 p-4 md:p-5 space-y-4">
        {at(0) && (<>
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" onClick={paste} className="flex items-center gap-1.5 h-9 px-3.5 rounded-xl bg-purple-600 text-white text-[13px] font-semibold active:scale-95 transition-transform">
            <ClipboardPaste size={15} /> Paste
          </button>
          <button type="button" onClick={() => file.current?.click()} className="flex items-center gap-1.5 h-9 px-3.5 rounded-xl bg-black/[0.05] dark:bg-white/10 text-[13px] font-semibold text-gray-800 dark:text-gray-100">
            <FileUp size={15} /> Upload .md / .txt
          </button>
          {!script.trim() && (
            <button type="button" onClick={() => setScript(EXAMPLE_SCRIPT)} className="flex items-center gap-1.5 h-9 px-3 rounded-xl text-[13px] font-semibold text-gray-500 hover:text-gray-900 dark:hover:text-white">
              <Sparkles size={15} /> Try an example
            </button>
          )}
          <button type="button" title="Download the script format guide (POST_FORMAT.md, or SHOP_FORMAT.md for a shop)"
            onClick={() => downloadPostFormat(commercial).catch(() => showToast("Couldn't download the format guide.", 'error'))}
            className="flex items-center gap-1.5 h-9 px-3 rounded-xl text-[13px] font-semibold text-gray-500 hover:text-gray-900 dark:hover:text-white">
            <BookOpen size={15} /> Format guide
          </button>
          <input ref={file} type="file" accept=".md,.markdown,.txt,text/plain,text/markdown" className="hidden" onChange={e => { upload(e.target.files?.[0]); e.target.value = ''; }} />
        </div>

        <textarea
          value={script}
          onChange={e => setScript(e.target.value)}
          placeholder={'Paste your script here.\n\n## cover\nheadline: Your hook\n\n## point\nheadline: One idea\nbody: Why it matters.'}
          aria-label="Post script"
          spellCheck={false}
          className="field font-mono text-[13px] leading-relaxed min-h-[260px] md:min-h-[340px] resize-y"
        />
        <div className="space-y-1.5">
          <button type="button" onClick={() => picInput.current?.click()} className="flex items-center gap-1.5 h-9 px-3.5 rounded-xl bg-black/[0.05] dark:bg-white/10 text-[13px] font-semibold text-gray-800 dark:text-gray-100">
            Add pictures{have.length ? ` (${have.length}/${named.length})` : ''}
          </button>
          <input ref={picInput} type="file" multiple accept="image/jpeg,image/png,image/webp" className="hidden"
            onChange={e => { addMany(Array.from(e.target.files || [])); e.target.value = ''; }} />
          <input ref={slotInput} type="file" accept="image/jpeg,image/png,image/webp" className="hidden"
            onChange={e => { const f = e.target.files?.[0]; e.target.value = ''; if (f) putOne(slot, f); }} />
          {(named.length > 0 || have.length > 0) && (
            <ul className="text-[12px] space-y-1">
              {named.map(n => {
                const mine = have.find(h => sameName(h, n));
                return (
                  <li key={n} className="flex items-center gap-2">
                    <span className={`flex-1 min-w-0 truncate ${mine ? 'text-green-700 dark:text-green-300' : 'text-amber-700 dark:text-amber-300'}`}>
                      {mine ? 'Added' : have.length ? 'Missing' : 'Needs a picture'}: {n}
                    </span>
                    <button type="button" onClick={() => { setSlot(n); slotInput.current?.click(); }} className="h-6 px-2 rounded-full bg-black/[0.05] dark:bg-white/10 font-semibold">{mine ? 'Replace' : 'Add'}</button>
                    {mine && <button type="button" onClick={() => removeOne(mine)} className="h-6 px-2 rounded-full bg-red-50 dark:bg-red-500/10 text-red-700 dark:text-red-300 font-semibold">Remove</button>}
                  </li>
                );
              })}
              {have.filter(h => !named.some(n => sameName(h, n))).map(h => (
                <li key={h} className="flex items-center gap-2">
                  <span className="flex-1 min-w-0 truncate text-gray-500">Not named in the script: {h}</span>
                  <button type="button" onClick={() => removeOne(h)} className="h-6 px-2 rounded-full bg-red-50 dark:bg-red-500/10 text-red-700 dark:text-red-300 font-semibold">Remove</button>
                </li>
              ))}
            </ul>
          )}
        </div>
        <div className="flex items-center justify-between text-[12px] text-gray-400">
          <span>{script.length.toLocaleString()} / {(status?.maxScript || 60000).toLocaleString()} characters</span>
          {checking && <span className="flex items-center gap-1"><LoaderCircle size={12} className="animate-spin" /> Checking</span>}
        </div>

        {check && (
          <div className="space-y-3" aria-live="polite">
            <div className="flex flex-wrap gap-1.5">
              {check.slides.map(s => (
                <span key={s.n} title={s.title} className="inline-flex items-center gap-1 h-7 px-2.5 rounded-full bg-black/[0.05] dark:bg-white/10 text-[12px] text-gray-700 dark:text-gray-200">
                  <b className="tabular-nums">{s.n}</b> {s.type}
                </span>
              ))}
              {check.slides.length === 0 && <span className="text-[13px] text-gray-500">No slides found yet.</span>}
            </div>
            {errors.length > 0 && (
              <ul className="space-y-1.5">
                {errors.map((i, k) => (
                  <li key={k} className="rounded-xl bg-red-50 dark:bg-red-500/10 text-red-800 dark:text-red-200 px-3 py-2 text-[13px]">
                    {i.line ? <b className="tabular-nums">Line {i.line}: </b> : null}{i.message}
                    {i.hint && <div className="text-[12px] opacity-80 mt-0.5">{i.hint}</div>}
                  </li>
                ))}
              </ul>
            )}
            {warnings.length > 0 && (
              <details className="text-[13px] text-amber-800 dark:text-amber-200">
                <summary className="cursor-pointer font-semibold">{warnings.length} warning{warnings.length > 1 ? 's' : ''}</summary>
                <ul className="mt-1.5 space-y-1">
                  {warnings.map((i, k) => <li key={k}>{i.line ? <b className="tabular-nums">Line {i.line}: </b> : null}{i.message}</li>)}
                </ul>
              </details>
            )}
            {check.ok && errors.length === 0 && <div className="text-[13px] text-emerald-700 dark:text-emerald-400 font-semibold">Script OK: {check.slides.length} slides</div>}
          </div>
        )}
        </>)}

        {at(1) && (<div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1">
          <div>
            <label className="field-label mb-1.5">Style</label>
            <Select value={effectiveStyle} onChange={setStyle} className="field w-full" aria-label="Style">
              {(status?.styles || ['grid_pill', 'beige_grain']).map(s => <option key={s} value={s}>{STYLE_LABELS[s] || s}</option>)}
            </Select>
          </div>
          <div>
            <label className="field-label mb-1.5">Size</label>
            <Select value={effectiveFormat} onChange={setFormat} className="field w-full" aria-label="Size">
              {(status?.formats || ['portrait', 'square']).map(s => <option key={s} value={s}>{FORMAT_LABELS[s] || s}</option>)}
            </Select>
          </div>
        </div>)}
        {at(2) && (<div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1">
          {!edit && (
            <div>
              <label className="field-label mb-1.5" htmlFor="post-at">Post at (optional)</label>
              <input id="post-at" type="datetime-local" value={postAt} onChange={e => setPostAt(e.target.value)} className="field w-full" />
              {postAt && <p className="mt-1 text-[11.5px] text-gray-500">The Pi saves the script and draws it about an hour before. Herald tells you when it is ready.</p>}
            </div>
          )}
          {!edit && !projectId && (
            <div>
              <label className="field-label mb-1.5">Project</label>
              <Select value={project} onChange={setProject} className="field w-full" aria-label="Project">
                <option value="">No project</option>
                {projects.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
              </Select>
            </div>
          )}
        </div>)}
        {at(2) && !edit && projects.length === 0 && (
          <p className="text-[12px] text-gray-400">To keep posts as tasks, edit a Content project and switch on <b>Use Auto Content</b>.</p>
        )}
      </div>

      <div className="fixed md:static bottom-[calc(4rem+env(safe-area-inset-bottom))] inset-x-0 z-20 md:z-auto p-3 md:p-0 md:mt-4 bg-white/90 dark:bg-[#141416]/90 md:bg-transparent backdrop-blur-xl md:backdrop-blur-none border-t md:border-0 border-black/5 dark:border-white/10 pb-3 md:pb-0">
        <div className="max-w-3xl mx-auto flex flex-col md:flex-row md:items-center gap-2 md:gap-4">
          {linear && step > 0 && (
            <button type="button" onClick={() => setStep(step - 1)} className="flex items-center justify-center gap-1.5 h-12 md:h-11 px-4 rounded-2xl bg-black/[0.05] dark:bg-white/10 text-[14px] font-semibold"><ArrowLeft size={16} /> Back</button>
          )}
          {linear && step < 2 ? (
            <button type="button" disabled={step === 0 && (!script.trim() || (check ? !check.ok : false))} onClick={() => setStep(step + 1)}
              className="flex-1 md:flex-none md:min-w-[200px] flex items-center justify-center gap-2 h-12 md:h-11 px-6 rounded-2xl bg-purple-600 hover:bg-purple-700 text-white font-semibold text-[15px] disabled:opacity-40 shadow-sm shadow-purple-600/20 active:scale-[0.98] transition">
              Next <ArrowRight size={18} />
            </button>
          ) : (
          <button type="button" disabled={blocked} onClick={make}
            className="flex-1 md:flex-none md:min-w-[200px] flex items-center justify-center gap-2 h-12 md:h-11 px-6 rounded-2xl bg-purple-600 hover:bg-purple-700 text-white font-semibold text-[15px] disabled:opacity-40 shadow-sm shadow-purple-600/20 active:scale-[0.98] transition">
            {busy ? <LoaderCircle size={18} className="animate-spin" /> : <Wand2 size={18} />} {edit ? 'Make again' : postAt ? 'Save, draw it later' : 'Make slides'}
          </button>
          )}
          {at(2) && <p className="text-[12.5px] text-gray-500 flex items-start gap-1.5">
            <Mail size={14} className="shrink-0 mt-0.5" />
            {status?.emailReady && status.emailOn
              ? <span>About 30 seconds. We'll email {status.emailTo || 'you'} when it's done, so you can close this page.</span>
              : <span>About 30 seconds. Email is off or not set up, so keep this page open (Settings &gt; Notifications).</span>}
          </p>}
        </div>
      </div>
    </div>
  );
}
