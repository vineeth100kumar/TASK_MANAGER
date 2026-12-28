// The LUMO page's lights and their scenes, night mode, haptics, Herald and welcome back message.
import { useCallback, useEffect, useRef, useState } from 'react';
import { AudioLines, ChevronDown, ChevronRight, Home, ImageIcon, Lightbulb, Moon, Plus, Smartphone, Sparkles, Trash2, Vibrate } from 'lucide-react';
import { GalleryMode, LumoHerald, LumoScenes, LumoSettings, LumoSettingsUpdate, lumoApi } from '../../services/lumo';
import { FACES } from './ClockTab';
import { Panel, Row, Segmented, Slider, Toggle, selectCls } from './parts';
import { Select } from '../common/Select';
import { TimePicker } from '../common/TimePicker';

const MODES: { id: string; name: string; hint: string; swatch: string }[] = [
  { id: 'AUTO', name: 'Auto', hint: 'Each face and screen has its own calm light', swatch: 'bg-gradient-to-br from-sky-400 via-amber-300 to-rose-400' },
  { id: 'WARM', name: 'Warm', hint: 'A steady warm white', swatch: 'bg-amber-300' },
  { id: 'BREATHE', name: 'Breathe', hint: 'Slowly brightens and fades', swatch: 'bg-gradient-to-br from-blue-300 to-blue-500' },
  { id: 'AURORA', name: 'Aurora', hint: 'Soft colours drifting along', swatch: 'bg-gradient-to-br from-emerald-300 via-teal-400 to-violet-500' },
  { id: 'PHOTO', name: 'Photo', hint: "The main colour of your depth photo (warm white when there isn't one)", swatch: 'bg-gradient-to-br from-amber-400 via-pink-400 to-sky-400' },
  { id: 'OFF', name: 'Off', hint: 'The lights stay dark', swatch: 'bg-gray-700' },
];

const AWAY_CHOICES = [5, 15, 30, 60, 120, 240];
const awayLabel = (m: number) => (m < 60 ? `${m} minutes` : `${m / 60} hour${m === 60 ? '' : 's'}`);

const pct = (v: number) => `${v}%`;

// The light scenes (firmware 2.25) and a little picture of each on the six lights.
const SCENES: { id: keyof LumoScenes; name: string; hint: string }[] = [
  { id: 'press', name: 'Button presses', hint: 'A light runs the way you move' },
  { id: 'next', name: 'Next event', hint: 'Counts down the last hour, one light for 10 minutes' },
  { id: 'rain', name: 'Rain', hint: 'Soft blue drops before rain, with a screen saying when' },
  { id: 'missed', name: 'Missed messages', hint: 'One light for each app that is waiting, and a list of them' },
  { id: 'voice', name: 'Sage speaking', hint: 'Lights open from the middle while the screen shows the words' },
];

// Six lights as [colour, brightness, delay in seconds, null to hold still]; the
// brightness is also what shows when motion is reduced.
const PREVIEWS: Record<keyof LumoScenes, { move: string; lights: [string, number, number | null][] }> = {
  press: { move: 'run 2.4s ease-out infinite', lights: [0, 1, 2, 3, 4, 5].map(i => ['#f1f5f9', i === 1 ? 1 : 0.25, i * 0.12]) },
  next: { move: 'count 3s ease-in-out infinite', lights: [0, 1, 2, 3, 4, 5].map(i => ['#ff6e2d', i < 3 ? 0.95 : 0.12, i === 2 ? 0 : null]) },
  rain: { move: 'drop 2.4s ease-in-out infinite', lights: [0.9, 0.1, 1.6, 0.5, 2, 1.2].map((d, i) => ['#4696ff', i === 1 || i === 3 ? 0.9 : 0.3, d]) },
  missed: { move: 'bead 4s ease-in-out infinite', lights: ['#25d366', '#e6468c', '#468cff', '', '', ''].map((c, i) => [c || '#94a3b8', c ? 0.9 : 0.12, i * 0.3]) },
  voice: { move: 'say 1.4s ease-in-out infinite', lights: [0, 1, 2, 3, 4, 5].map(i => ['#46beff', 1 - Math.abs(i - 2.5) * 0.3, Math.abs(i - 2.5) * 0.14]) },
};

const PREVIEW_CSS = `
@keyframes lumo-run { 0%, 30%, 100% { opacity: .2 } 8% { opacity: 1 } }
@keyframes lumo-count { 0%, 100% { opacity: .95 } 50% { opacity: .4 } }
@keyframes lumo-drop { 0%, 60%, 100% { opacity: .25 } 20% { opacity: 1 } }
@keyframes lumo-bead { 0% { opacity: .1 } 15%, 85% { opacity: .9 } 100% { opacity: .1 } }
@keyframes lumo-say { 0%, 100% { opacity: .15 } 50% { opacity: 1 } }
@media (prefers-reduced-motion: reduce) { .lumo-light { animation: none !important } }
`;

function ScenePreview({ scene }: { scene: keyof LumoScenes }) {
  const p = PREVIEWS[scene];
  return (
    <div aria-hidden="true" className="flex items-center gap-1.5 px-2.5 py-2 rounded-full bg-[#111216] shrink-0">
      {p.lights.map(([colour, level, delay], i) => (
        <span key={i} className="lumo-light block w-2 h-2 rounded-full"
          style={{ background: colour, boxShadow: `0 0 6px ${colour}`, opacity: level, animation: delay === null ? undefined : `lumo-${p.move}`, animationDelay: delay === null ? undefined : `${delay}s` }} />
      ))}
    </div>
  );
}

function ScenesPanel({ scenes, save, supported }: { scenes: LumoScenes; save: (u: LumoSettingsUpdate) => void; supported: boolean }) {
  return (
    <Panel icon={<Sparkles size={16} className="text-sky-500" />} title="Light scenes" note={supported ? undefined : 'Needs firmware 2.25'}>
      <style>{PREVIEW_CSS}</style>
      <ul className="divide-y divide-black/5 dark:divide-white/5">
        {SCENES.map(s => (
          <li key={s.id} className="flex items-center gap-3 py-2.5">
            <div className="min-w-0 flex-1 flex flex-col sm:flex-row items-start sm:items-center gap-2 sm:gap-3">
              <ScenePreview scene={s.id} />
              <div className="min-w-0">
                <div className="text-[14px] font-medium text-gray-900 dark:text-white">{s.name}</div>
                <div className="text-[12px] text-gray-500 dark:text-gray-400">{s.hint}</div>
              </div>
            </div>
            <Toggle on={scenes[s.id] !== false} onChange={on => save({ lights: { scenes: { [s.id]: on } } })} label={s.name} />
          </li>
        ))}
      </ul>
      {!supported && <p className="text-[12px] text-amber-700 dark:text-amber-400">These need LUMO firmware 2.25.</p>}
    </Panel>
  );
}

// What LUMO and Herald do for each other (desk/together.py on the Pi).
const WITH_HERALD: { id: keyof LumoHerald; name: string; hint: string }[] = [
  { id: 'sleep', name: 'Follow my sleep', hint: "Night look when Sage thinks you're asleep" },
  { id: 'hold', name: 'Hold phone cards', hint: "None while you're on a call or asleep. Calls still show" },
  { id: 'focus', name: 'Quiet focus', hint: 'Herald waits while a focus session runs, then sums up' },
  { id: 'brief', name: 'Today after the briefing', hint: 'Shows your list when Herald finishes' },
];

function HeraldPanel({ herald, save }: { herald: LumoHerald; save: (u: LumoSettingsUpdate) => void }) {
  return (
    <Panel icon={<AudioLines size={16} className="text-emerald-500" />} title="With Herald">
      <ul className="divide-y divide-black/5 dark:divide-white/5">
        {WITH_HERALD.map(h => (
          <li key={h.id} className="flex items-center gap-3 py-2.5">
            <div className="min-w-0 flex-1">
              <div className="text-[14px] font-medium text-gray-900 dark:text-white">{h.name}</div>
              <div className="text-[12px] text-gray-500 dark:text-gray-400">{h.hint}</div>
            </div>
            <Toggle on={herald[h.id] !== false} onChange={on => save({ herald: { [h.id]: on } })} label={h.name} />
          </li>
        ))}
      </ul>
      <p className="text-[12px] text-gray-400">Hold OK on the clock face to keep Herald quiet for an hour. Hold it again to end it.</p>
    </Panel>
  );
}

export function LightsTab({ settings, save, night, toolsSupported, fw225 }: { settings: LumoSettings; save: (u: LumoSettingsUpdate) => void; night: boolean; toolsSupported: boolean; fw225: boolean }) {
  const n = settings.night;
  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 md:gap-6 items-start">
      <Panel icon={<Lightbulb size={16} className="text-amber-500" />} title="Lights" note={night ? 'Night mode is on now' : undefined}>
        <div className="grid grid-cols-3 sm:grid-cols-6 gap-2">
          {MODES.map(m => (
            <button key={m.id} onClick={() => save({ lights: { mode: m.id } })} aria-pressed={settings.lights.mode === m.id}
              className={`rounded-2xl p-3 text-left transition-all ${settings.lights.mode === m.id ? 'ring-2 ring-blue-600 bg-blue-600/5' : 'ring-1 ring-black/5 dark:ring-white/10 hover:bg-black/[0.03] dark:hover:bg-white/5'}`}>
              <span className={`block w-7 h-7 rounded-full ${m.swatch} shadow-inner mb-2`} />
              <span className="block text-[13px] font-semibold text-gray-900 dark:text-white">{m.name}</span>
            </button>
          ))}
        </div>
        <p className="text-[12px] text-gray-400">{MODES.find(m => m.id === settings.lights.mode)?.hint}</p>
        <div className="space-y-2">
          <div className="text-[13px] font-medium text-gray-500">Brightness</div>
          <Slider label="Light brightness" value={Math.min(100, settings.lights.brightness)} min={0} max={100} format={pct} onCommit={v => save({ lights: { brightness: v } })} />
        </div>
      </Panel>

      <Panel icon={<Moon size={16} className="text-indigo-500" />} title="Night mode"
        right={<Toggle on={n.enabled} onChange={on => save({ night: { enabled: on } })} label="Night mode" />}>
        <p className="text-[13px] text-gray-500 dark:text-gray-400">
          Between these times LUMO dims its lights, can switch to a night face, and its knocks get softer. Alarms still ring as loud as you set them.
        </p>
        <div className={`space-y-3 ${n.enabled ? '' : 'opacity-50 pointer-events-none'}`}>
          <div className="grid grid-cols-2 gap-3">
            <label className="space-y-1 block">
              <span className="text-[13px] font-medium text-gray-500">From</span>
              <TimePicker clearable={false} value={n.start} onChange={v => v && save({ night: { start: v } })} className={`${selectCls} w-full tabular-nums`} />
            </label>
            <label className="space-y-1 block">
              <span className="text-[13px] font-medium text-gray-500">Until</span>
              <TimePicker clearable={false} value={n.end} onChange={v => v && save({ night: { end: v } })} className={`${selectCls} w-full tabular-nums`} />
            </label>
          </div>
          <Row title="Face at night">
            <Select className={selectCls} value={n.face} onChange={v => save({ night: { face: v } })}>
              <option value="">Keep the usual face</option>
              {FACES.filter(f => !f.fw225 || settings.lights.scenes).map(f => <option key={f.id} value={f.id}>{f.name}</option>)}
            </Select>
          </Row>
          <div className="space-y-2">
            <div className="text-[13px] font-medium text-gray-500">Lights at night</div>
            <Segmented value={n.lightsMode} onChange={v => save({ night: { lightsMode: v } })} size="sm"
              options={MODES.map(m => ({ id: m.id, label: m.name }))} />
            <Slider label="Night light brightness" value={Math.min(100, n.brightness)} min={0} max={100} format={pct} onCommit={v => save({ night: { brightness: v } })} />
          </div>
          {n.screenBrightness !== undefined && (
            <div className="space-y-2">
              <div className="text-[13px] font-medium text-gray-500">Screen brightness at night</div>
              <Slider label="Screen brightness at night" value={n.screenBrightness} min={10} max={100} format={pct} onCommit={v => save({ night: { screenBrightness: v } })} />
              {!fw225 && <p className="text-[12px] text-amber-700 dark:text-amber-400">This needs LUMO firmware 2.25.</p>}
            </div>
          )}
        </div>
      </Panel>

      {settings.lights.scenes && <ScenesPanel scenes={settings.lights.scenes} save={save} supported={fw225} />}

      {settings.herald && <HeraldPanel herald={settings.herald} save={save} />}

      <Panel icon={<Vibrate size={16} className="text-rose-500" />} title="Haptics" note={toolsSupported ? undefined : 'The switches need firmware 2.8'}>
        <div className="space-y-2">
          <div className="text-[13px] font-medium text-gray-500">Strength</div>
          <Slider label="Haptic strength" value={settings.haptics.strength} min={0} max={100}
            format={v => (v === 0 ? 'Off' : `${v}%`)} onCommit={v => save({ haptics: { strength: v } })} />
        </div>
        <Row title="Knock on every button press" hint="A silent tap you feel">
          <Toggle on={settings.haptics.buttons} onChange={on => save({ haptics: { buttons: on } })} label="Button knocks" />
        </Row>
        <Row title="Knock for notifications and reminders" hint="Two taps when a card comes up">
          <Toggle on={settings.haptics.notifications} onChange={on => save({ haptics: { notifications: on } })} label="Notification knocks" />
        </Row>
        <p className="text-[12px] text-gray-400">Only alarms and timers make a sound; everything else is a silent knock.</p>
      </Panel>

      <WelcomePanel settings={settings} save={save} />
      <GalleryPanel settings={settings} save={save} />
      <AutoBackupGuide />
    </div>
  );
}

const INTERVAL_CHOICES = [10, 15, 20, 30, 45, 60, 90, 120, 180, 300];
const intervalLabel = (s: number) => (s < 60 ? `${s} seconds` : `${s / 60} minute${s === 60 ? '' : 's'}`);

const GALLERY_SOURCES = [
  { id: 'quotes', name: 'Quotes', hint: 'Inspirational quotes' },
  { id: 'memories', name: 'Completed tasks', hint: 'Things you finished recently' },
  { id: 'photos', name: 'Photos', hint: 'Pictures from your library' },
  { id: 'notes', name: 'Notes', hint: 'Short snippets from your notes' },
];

function GalleryPanel({ settings, save }: { settings: LumoSettings; save: (u: LumoSettingsUpdate) => void }) {
  const g = settings.gallery;
  const mode: GalleryMode = g.mode ?? 'away';
  const [photos, setPhotos] = useState<{ name: string; size: number }[]>([]);
  const [uploading, setUploading] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  const loadPhotos = useCallback(() => { lumoApi.galleryPhotos().then(setPhotos).catch(() => {}); }, []);
  useEffect(() => { loadPhotos(); }, [loadPhotos]);

  const toggleSource = (id: string) => {
    const current = g.sources || [];
    const next = current.includes(id) ? current.filter(s => s !== id) : [...current, id];
    if (next.length > 0) save({ gallery: { sources: next } });
  };
  const handleUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = e.target.files;
    if (!files?.length) return;
    setUploading(true);
    try {
      for (const file of Array.from(files)) {
        await lumoApi.galleryUpload(file);
      }
      loadPhotos();
    } catch { /* ignore */ }
    setUploading(false);
    if (fileRef.current) fileRef.current.value = '';
  };
  const handleDelete = async (name: string) => {
    await lumoApi.galleryDeletePhoto(name);
    loadPhotos();
  };
  const intervals = INTERVAL_CHOICES.includes(g.intervalSeconds)
    ? INTERVAL_CHOICES
    : [...INTERVAL_CHOICES, g.intervalSeconds].sort((a, b) => a - b);
  return (
    <Panel icon={<ImageIcon size={16} className="text-violet-500" />} title={mode === 'always' ? 'Photo frame' : 'Away gallery'}
      right={<Toggle on={g.enabled} onChange={on => save({ gallery: { enabled: on } })} label="Away gallery" />}>
      <p className="text-[13px] text-gray-500 dark:text-gray-400">
        {mode === 'always'
          ? 'LUMO is a photo frame: it shows the gallery even while you\'re home. Press any button to see the clock for two minutes.'
          : 'When you leave home, LUMO shows a rotating gallery of quotes, memories and photos instead of the clock.'}
      </p>
      <div className={`space-y-3 ${g.enabled ? '' : 'opacity-50 pointer-events-none'}`}>
        <Row title="Show it">
          <Segmented<GalleryMode> size="sm" value={mode} onChange={v => save({ gallery: { mode: v } })}
            options={[{ id: 'away', label: "When I'm away" }, { id: 'always', label: 'Always (photo frame)' }]} />
        </Row>
        <Row title="Rotate every">
          <Select className={selectCls} value={String(g.intervalSeconds)}
            onChange={v => save({ gallery: { intervalSeconds: Number(v) } })}>
            {intervals.map(s => <option key={s} value={String(s)}>{intervalLabel(s)}</option>)}
          </Select>
        </Row>
        <div className="space-y-2">
          <div className="text-[13px] font-medium text-gray-500">Content sources</div>
          {GALLERY_SOURCES.map(src => (
            <label key={src.id} className="flex items-center gap-3 cursor-pointer group">
              <input type="checkbox" checked={(g.sources || []).includes(src.id)}
                onChange={() => toggleSource(src.id)}
                className="rounded border-gray-300 dark:border-gray-600 text-blue-600 focus:ring-blue-500 w-4 h-4" />
              <div>
                <span className="text-[13px] font-medium text-gray-900 dark:text-white">{src.name}</span>
                <span className="text-[12px] text-gray-400 ml-2">{src.hint}</span>
              </div>
            </label>
          ))}
        </div>
        {(g.sources || []).includes('photos') && (
          <div className="space-y-2 border-t border-gray-100 dark:border-white/5 pt-3">
            <div className="flex items-center justify-between">
              <span className="text-[13px] font-medium text-gray-500">Photos ({photos.length})</span>
              <label className="inline-flex items-center gap-1 text-[12px] text-blue-600 hover:text-blue-700 cursor-pointer">
                <Plus size={14} />
                {uploading ? 'Uploading...' : 'Add'}
                <input ref={fileRef} type="file" accept="image/*" multiple className="hidden" onChange={handleUpload} />
              </label>
            </div>
            {photos.length > 0 && (
              <div className="space-y-1 max-h-40 overflow-y-auto">
                {photos.map(p => (
                  <div key={p.name} className="flex items-center justify-between text-[12px] px-2 py-1 rounded-lg hover:bg-gray-50 dark:hover:bg-white/5">
                    <span className="text-gray-700 dark:text-gray-300 truncate">{p.name}</span>
                    <button onClick={() => handleDelete(p.name)} className="text-gray-400 hover:text-red-500 shrink-0 ml-2" title="Remove">
                      <Trash2 size={13} />
                    </button>
                  </div>
                ))}
              </div>
            )}
            {photos.length === 0 && (
              <p className="text-[12px] text-gray-400 italic">No photos yet. Add some to see them on LUMO when you're away.</p>
            )}
          </div>
        )}
        <button onClick={() => lumoApi.galleryPreview().catch(() => {})}
          className="text-[12px] text-blue-600 hover:text-blue-700 font-medium">
          Preview on LUMO
        </button>
      </div>
    </Panel>
  );
}

// When your phone reconnects to Sage's Bluetooth after you've been out, LUMO
// shows this message with what's on today.
function WelcomePanel({ settings, save }: { settings: LumoSettings; save: (u: LumoSettingsUpdate) => void }) {
  const w = settings.welcome;
  const [message, setMessage] = useState(w.message);
  useEffect(() => setMessage(w.message), [w.message]);
  const commit = () => {
    const text = message.trim();
    if (!text) setMessage(w.message);
    else if (text !== w.message) save({ welcome: { message: text } });
  };
  const away = AWAY_CHOICES.includes(w.awayMinutes) ? AWAY_CHOICES : [...AWAY_CHOICES, w.awayMinutes].sort((a, b) => a - b);
  return (
    <Panel icon={<Home size={16} className="text-emerald-500" />} title="Welcome back"
      right={<Toggle on={w.enabled} onChange={on => save({ welcome: { enabled: on } })} label="Welcome back" />}>
      <p className="text-[13px] text-gray-500 dark:text-gray-400">
        When your phone connects to Sage's Bluetooth after you've been out, LUMO greets you with what's on today and your next alarm.
      </p>
      <div className={`space-y-3 ${w.enabled ? '' : 'opacity-50 pointer-events-none'}`}>
        <label className="space-y-1 block">
          <span className="text-[13px] font-medium text-gray-500">Message</span>
          <input value={message} maxLength={27} onChange={e => setMessage(e.target.value)} onBlur={commit}
            onKeyDown={e => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur(); }}
            className={`${selectCls} w-full`} aria-label="Welcome message" />
        </label>
        <Row title="After you've been out for" hint="Shorter trips don't get a greeting">
          <Select className={selectCls} value={String(w.awayMinutes)} onChange={v => save({ welcome: { awayMinutes: Number(v) } })}>
            {away.map(m => <option key={m} value={String(m)}>{awayLabel(m)}</option>)}
          </Select>
        </Row>
      </div>
    </Panel>
  );
}

function AutoBackupGuide() {
  const [open, setOpen] = useState(false);
  return (
    <Panel icon={<Smartphone size={16} className="text-blue-500" />} title="Auto photo backup">
      <p className="text-[13px] text-gray-500 dark:text-gray-400">
        Automatically send new photos from your iPhone to LUMO's gallery using an iOS Shortcut automation.
      </p>
      <button onClick={() => setOpen(!open)} className="flex items-center gap-1.5 text-[13px] font-medium text-blue-600 hover:text-blue-700">
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        Setup guide
      </button>
      {open && (
        <ol className="text-[13px] text-gray-600 dark:text-gray-300 space-y-2 list-decimal list-inside">
          <li>Open the <strong>Shortcuts</strong> app on your iPhone.</li>
          <li>Go to the <strong>Automation</strong> tab and tap <strong>+</strong>.</li>
          <li>Choose <strong>"Photo saved to album"</strong> (pick the album you want, e.g. Recents or a specific album).</li>
          <li>Set it to <strong>Run Immediately</strong>.</li>
          <li>Add a <strong>"Get Latest Photos"</strong> action (set count to 1).</li>
          <li>Add a <strong>"Get Contents of URL"</strong> action:
            <ul className="list-disc list-inside ml-4 mt-1 space-y-1 text-[12px] text-gray-500 dark:text-gray-400">
              <li>URL: <code className="bg-gray-100 dark:bg-white/10 px-1 rounded text-[11px]">http://sage.local:8000/api/desk/gallery/photos/upload</code></li>
              <li>Method: <strong>POST</strong></li>
              <li>Headers: <code className="bg-gray-100 dark:bg-white/10 px-1 rounded text-[11px]">Authorization: Bearer YOUR_API_KEY</code></li>
              <li>Request body: <strong>Form</strong></li>
              <li>Add a field named <strong>file</strong>, type <strong>File</strong>, value: the photo from step 5.</li>
            </ul>
          </li>
          <li>Save the automation. New photos will sync to LUMO automatically.</li>
        </ol>
      )}
      <p className="text-[12px] text-gray-400">
        Photos are resized to 320×240 on upload. The gallery keeps up to 1 GB.
      </p>
    </Panel>
  );
}
