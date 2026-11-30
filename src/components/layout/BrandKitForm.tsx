// Brand kit of a commercial project: logo, four colours, a font pair, footer line, WhatsApp text, handle.
// The logo is uploaded once and kept exactly as uploaded; it only changes when a new one is uploaded here.
import { useEffect, useRef, useState } from 'react';
import type { BrandKit } from '../../services/types';
import { DEFAULT_BRAND, FONT_PAIRS, fetchLogoUrl, isHex, removeLogo, uploadLogo } from '../../services/brandKit';
import { useToast } from '../../context/ToastContext';

interface Props {
  projectId: string | null;
  value: BrandKit;
  onChange: (next: BrandKit) => void;
}

const COLOURS: { key: 'bg' | 'ink' | 'accent' | 'soft'; label: string }[] = [
  { key: 'bg', label: 'Background' }, { key: 'ink', label: 'Text' }, { key: 'accent', label: 'Accent' }, { key: 'soft', label: 'Soft' },
];

export function BrandKitForm({ projectId, value, onChange }: Props) {
  const { showToast } = useToast();
  const [open, setOpen] = useState(false);
  const [logoUrl, setLogoUrl] = useState('');
  const [busy, setBusy] = useState(false);
  const [askReplace, setAskReplace] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const logoV = value.logo?.v || 0;

  useEffect(() => {
    let url = '';
    let gone = false;
    if (projectId && logoV) fetchLogoUrl(projectId, logoV).then(u => { url = u; if (gone) URL.revokeObjectURL(u); else setLogoUrl(u); }).catch(() => setLogoUrl(''));
    else setLogoUrl('');
    return () => { gone = true; if (url) URL.revokeObjectURL(url); };
  }, [projectId, logoV]);

  const set = (patch: Partial<BrandKit>) => onChange({ ...value, ...patch });

  const pick = async (file?: File | null) => {
    if (!file || !projectId) return;
    setBusy(true);
    try {
      const logo = await uploadLogo(projectId, file);
      onChange({ ...value, logo });
      showToast('Logo saved. Save the project to keep it.');
    } catch (e: any) {
      showToast(e.message || "Couldn't save the logo", 'error');
    } finally { setBusy(false); setAskReplace(false); }
  };
  const remove = async () => {
    if (!projectId) return;
    setBusy(true);
    try {
      await removeLogo(projectId);
      const { logo: _gone, ...rest } = value;
      onChange(rest as BrandKit);
    } catch (e: any) { showToast(e.message || "Couldn't remove the logo", 'error'); }
    finally { setBusy(false); }
  };

  const ratio = value.logo && value.logo.w && value.logo.h ? value.logo.w / value.logo.h : 3;

  return (
    <div className="rounded-2xl bg-black/[0.03] dark:bg-white/5 p-3 space-y-3">
      <button type="button" onClick={() => setOpen(!open)} className="w-full flex items-center justify-between text-[13px] font-semibold text-gray-900 dark:text-white" aria-expanded={open}>
        <span>Brand (logo, colours, fonts)</span><span className="text-gray-400">{open ? 'Hide' : 'Show'}</span>
      </button>
      {open && (<>
        <div>
          <label className="field-label mb-1.5">Logo</label>
          {!projectId ? <p className="text-[12px] text-gray-500">Save the project first, then add the logo here.</p> : (<>
            <div className="flex items-center gap-3">
              <div className="rounded-xl bg-white dark:bg-[#2c2c2e] p-2 flex items-center justify-center" style={{ width: 150, height: 64 }}>
                {logoUrl ? <img src={logoUrl} alt="Logo" style={{ maxHeight: 48, maxWidth: 134, aspectRatio: String(ratio) }} className="object-contain" /> : <span className="text-[12px] text-gray-400">No logo</span>}
              </div>
              <button type="button" disabled={busy} onClick={() => (logoUrl ? setAskReplace(true) : input.current?.click())}
                className="h-9 px-3 rounded-xl bg-purple-600 text-white text-[13px] font-semibold disabled:opacity-50">{logoUrl ? 'Replace logo' : 'Upload logo'}</button>
              {logoUrl && <button type="button" disabled={busy} onClick={remove} className="h-9 px-3 rounded-xl text-[13px] font-semibold text-red-600 disabled:opacity-50">Remove</button>}
              <input ref={input} type="file" accept="image/png,image/jpeg,image/webp,image/svg+xml" className="hidden" onChange={e => { pick(e.target.files?.[0]); e.target.value = ''; }} />
            </div>
            {askReplace && (
              <div className="mt-2 rounded-xl bg-amber-50 dark:bg-amber-500/10 p-3 text-[13px] flex items-center gap-3">
                <span className="flex-1">Replace the current logo?</span>
                <button type="button" onClick={() => input.current?.click()} className="h-8 px-3 rounded-lg bg-purple-600 text-white font-semibold">Choose new logo</button>
                <button type="button" onClick={() => setAskReplace(false)} className="h-8 px-3 rounded-lg font-semibold text-gray-600">Keep</button>
              </div>
            )}
            <p className="text-[12px] text-gray-500 mt-1.5">PNG, JPG, WEBP or SVG, up to 5 MB. It is used exactly as uploaded.</p>
          </>)}
        </div>
        <div>
          <label className="field-label mb-1.5">Colours</label>
          <div className="grid grid-cols-4 gap-2">
            {COLOURS.map(c => (
              <label key={c.key} className="text-[12px] text-gray-600 dark:text-gray-300 flex flex-col gap-1">
                {c.label}
                <input type="color" value={isHex(value[c.key]) ? value[c.key] : DEFAULT_BRAND[c.key]} onChange={e => set({ [c.key]: e.target.value } as Partial<BrandKit>)} className="w-full h-9 rounded-lg" aria-label={c.label} />
              </label>
            ))}
          </div>
          <div className="mt-2 rounded-2xl p-3 flex items-center gap-3" style={{ background: value.bg, color: value.ink }} aria-hidden>
            <b style={{ fontFamily: FONT_PAIRS.find(f => f.id === value.fontPair)?.family, fontSize: 22 }}>Fresh in today</b>
            <span className="rounded-full px-3 py-1 text-[12px] font-bold" style={{ background: value.accent, color: '#fff' }}>₹1,499</span>
            <span className="rounded-full px-3 py-1 text-[12px] font-bold" style={{ background: value.soft, color: value.ink }}>New</span>
          </div>
        </div>
        <div>
          <label className="field-label mb-1.5">Font</label>
          <div className="grid grid-cols-3 gap-2">
            {FONT_PAIRS.map(f => (
              <button key={f.id} type="button" onClick={() => set({ fontPair: f.id })} aria-pressed={value.fontPair === f.id}
                className={`rounded-xl px-2 py-2 text-left border ${value.fontPair === f.id ? 'border-purple-600 bg-white dark:bg-[#2c2c2e]' : 'border-transparent bg-black/[0.04] dark:bg-white/10'}`}>
                <span style={{ fontFamily: f.family, fontSize: 24 }}>Aa</span>
                <span className="block text-[11px] text-gray-500">{f.label} · {f.for}</span>
              </button>
            ))}
          </div>
        </div>
        <div className="space-y-2">
          <label className="block"><span className="field-label mb-1 block">Footer line</span>
            <input value={value.footer || ''} onChange={e => set({ footer: e.target.value })} maxLength={90} placeholder="Dodda Banaswadi · open 10–9:30" className="field w-full" /></label>
          <label className="block"><span className="field-label mb-1 block">WhatsApp button text</span>
            <input value={value.whatsapp || ''} onChange={e => set({ whatsapp: e.target.value })} maxLength={40} placeholder="WhatsApp to reserve" className="field w-full" /></label>
          <label className="block"><span className="field-label mb-1 block">Instagram handle</span>
            <input value={value.handle || ''} onChange={e => set({ handle: e.target.value })} maxLength={40} placeholder="@yourshop" className="field w-full" /></label>
        </div>
      </>)}
    </div>
  );
}
