// SpeakerCard - pick a paired soundbar as Sage's speaker: the welcome-home
// greeting, spoken reminders and phone pass-through (raspberry_pi/speaker.py).
// Spotify plays on it too: see SpotifyCard.

import { Select } from '../common/Select';
import { useState } from 'react';
import { Speaker, Loader2, Volume2, Link2, Unplug, Moon, AudioWaveform } from 'lucide-react';
import { useSpeaker, type SpeakerSettings, type SurroundMode, type LatencyMode } from '../../services/speaker';
import type { BluetoothDevice } from '../../services/bluetooth';
import { useToast } from '../../context/ToastContext';
import { PresenceCard } from './PresenceCard';
import { PlansCard } from './PlansCard';
import { useDaySense, DAY_LABEL } from '../../services/daySense';

const card = 'p-5 rounded-2xl bg-gray-50 dark:bg-white/5 border border-black/5 dark:border-white/5 space-y-4';
const smallButton = 'px-3 py-1.5 rounded-xl text-xs font-semibold bg-white dark:bg-white/10 border border-black/10 dark:border-white/10 text-gray-700 dark:text-gray-200 hover:bg-gray-100 dark:hover:bg-white/15 disabled:opacity-50 flex items-center gap-1.5 whitespace-nowrap';
const primaryButton = 'px-3.5 py-2 rounded-xl text-xs font-semibold bg-blue-600 hover:bg-blue-700 text-white disabled:opacity-50 flex items-center gap-1.5 whitespace-nowrap';
const field = 'px-2.5 py-1.5 rounded-lg bg-white dark:bg-white/5 border border-black/10 dark:border-white/10 text-xs text-gray-900 dark:text-white outline-none focus:ring-2 focus:ring-blue-500';

const VOICE_LABEL: Record<string, string> = {
  bm_george: 'George (British, the butler)', bm_lewis: 'Lewis (British)', bm_daniel: 'Daniel (British)',
  am_michael: 'Michael (American)', am_adam: 'Adam (American)', bf_emma: 'Emma (British)',
  bf_isabella: 'Isabella (British)', af_heart: 'Heart (American)', af_bella: 'Bella (American)',
};

const SURROUND_MODES: { mode: Exclude<SurroundMode, 'off'>; label: string; hint: string }[] = [
  { mode: 'music', label: 'Music', hint: 'Wider, with fuller bass, crisper highs and more detail in quiet parts. Loud parts never clip.' },
  { mode: 'movie', label: 'Movie', hint: 'Wide and roomy, with dialogue lifted and quiet scenes brought up so you hear every word.' },
  { mode: 'wide', label: 'Wide', hint: 'The biggest sound. Best for games and concerts; can feel hollow on talk.' },
];

const LATENCY_MODES: { mode: LatencyMode; label: string; hint: string }[] = [
  { mode: 'lowest', label: 'Lowest', hint: 'About 0.1 s of buffer on the Pi. Least lag; may crackle if Bluetooth is busy.' },
  { mode: 'low', label: 'Low', hint: 'About 0.2 s of buffer on the Pi. A good balance for videos.' },
  { mode: 'steady', label: 'Steady', hint: 'About 0.5 s of buffer (the old setting). Most lag, fewest dropouts.' },
];

export function Switch({ on, onChange, label, hint }: { on: boolean; onChange: (on: boolean) => void; label: string; hint: string }) {
  return (
    <label className="flex items-start gap-3 cursor-pointer">
      <button role="switch" aria-checked={on} aria-label={label} onClick={() => onChange(!on)}
        className={`relative mt-0.5 w-10 h-6 rounded-full transition-colors shrink-0 ${on ? 'bg-blue-600' : 'bg-gray-300 dark:bg-white/20'}`}>
        <span className={`absolute top-0.5 left-0.5 w-5 h-5 rounded-full bg-white shadow transition-transform ${on ? 'translate-x-4' : ''}`} />
      </button>
      <span className="min-w-0">
        <span className="block text-sm font-medium text-gray-900 dark:text-white">{label}</span>
        <span className="block text-xs text-gray-400">{hint}</span>
      </span>
    </label>
  );
}

export function SpeakerCard({ devices }: { devices: BluetoothDevice[] }) {
  const sp = useSpeaker();
  const day = useDaySense();
  const { showToast } = useToast();
  const [busy, setBusy] = useState(false);
  const [lastMode, setLastMode] = useState<Exclude<SurroundMode, 'off'>>('movie');
  const s = sp.state;
  if (!s) return null;
  const set = s.settings;

  const attempt = async (job: () => Promise<string | null>, done?: string) => {
    setBusy(true);
    const problem = await job();
    setBusy(false);
    if (problem) showToast(problem, 'error');
    else if (done) showToast(done, 'success');
  };
  const save = (update: Partial<SpeakerSettings>) => attempt(() => sp.save(update));

  const candidates = devices.filter(d => d.paired && d.kind !== 'phone');
  const missing = [!s.tools.bluealsa && 'bluez-alsa', !s.tools.aplay && 'aplay', !s.tools.voice && 'the Kokoro voice'].filter(Boolean);
  const usbOn = !!s.usb?.on;
  const active = usbOn || !!set.address;
  const status = !active ? 'Off'
    : s.speaking ? 'Speaking…'
    : usbOn ? `USB sound card · ${s.usb?.card}` + (s.surroundOn ? ' · surround' : '') + (s.passing ? ' · playing your phone' : '')
    : s.soundbar.connected ? (s.passing ? 'Connected · playing your phone' : 'Connected') + (s.surroundOn ? ' · surround' : '')
    : 'Not connected · connects when you get home';

  return (
    <div className={card}>
      <div className="flex items-center gap-3">
        <div className="w-9 h-9 rounded-xl bg-blue-600/10 text-blue-600 dark:text-blue-400 flex items-center justify-center shrink-0"><Speaker size={17} /></div>
        <div className="min-w-0 flex-1">
          <div className="text-sm font-semibold text-gray-900 dark:text-white">Sage's speaker</div>
          <div className="text-xs text-gray-400 flex items-center gap-1.5">
            {s.speaking && <Loader2 size={11} className="animate-spin" />}
            <span className="truncate">{status}{s.quietNow && active ? ' · quiet hours now' : ''}</span>
          </div>
        </div>
      </div>

      {missing.length > 0 && (
        <div className="px-3 py-2 rounded-xl bg-amber-50 dark:bg-amber-500/10 text-xs text-amber-700 dark:text-amber-300">
          The Pi is missing {missing.join(', ')}. Run once on the Pi: <code>sudo deploy/install_pi.sh --only audio,packages,server,web</code>
        </div>
      )}
      {s.error && <div className="px-3 py-2 rounded-xl bg-red-50 dark:bg-red-500/10 text-xs text-red-700 dark:text-red-300">{s.error.message}</div>}

      {day.data && (
        <div className="px-3 py-2.5 rounded-xl bg-white dark:bg-white/5 border border-black/5 dark:border-white/10 space-y-2">
          <div className="flex items-center gap-2 text-xs">
            <Moon size={12} className="text-gray-400" />
            <span className="font-semibold text-gray-900 dark:text-white">Day Sense: {DAY_LABEL[day.data.state] ?? day.data.state}</span>
            <span className="text-gray-400 truncate">· {day.data.why.slice(0, 3).join(', ')}</span>
          </div>
          <div className="text-[11px] text-gray-400">
            {day.data.learned ? `You usually sleep ${day.data.learned}.` : `Learning your nights: ${day.data.nights} so far, it needs 5.`}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {day.data.state === 'call'
              ? <button className={smallButton} disabled={busy} onClick={() => attempt(day.hushOff)}>Call's over</button>
              : <button className={smallButton} disabled={busy} onClick={() => attempt(() => day.hush(20), 'Herald waits 20 minutes.')}>Hush 20 min</button>}
            {(day.data.state === 'asleep' || day.data.state === 'winding') && (
              <button className={smallButton} disabled={busy} onClick={() => attempt(day.wrong, "Noted: you're awake.")}>That's wrong</button>
            )}
          </div>
        </div>
      )}

      {s.quiet && (
        <div className="px-3 py-2.5 rounded-xl bg-white dark:bg-white/5 border border-black/5 dark:border-white/10 space-y-2">
          <div className="flex items-center gap-2 text-xs">
            <Moon size={12} className="text-gray-400" />
            <span className="font-semibold text-gray-900 dark:text-white">{s.quiet.label}</span>
            {s.quiet.soft && <span className="text-gray-400">· near your bedtime, only calls</span>}
            {s.quiet.held > 0 && <span className="text-gray-400">· {s.quiet.held} held</span>}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button className={smallButton} disabled={busy} onClick={() => attempt(() => sp.setQuiet('quiet', 60))}>Quiet 1h</button>
            <button className={smallButton} disabled={busy} onClick={() => attempt(() => sp.setQuiet('sleep'))}>Sleep</button>
            <button className={smallButton} disabled={busy || s.quiet.mode === 'normal'} onClick={() => attempt(() => sp.setQuiet('off'))}>Resume</button>
          </div>
          <div className="text-[11px] text-gray-400">
            {set.learnedBedtime ? `Your bedtime: ${set.learnedBedtime}.` : 'Learning your bedtime: it needs 5 nights of Sleep.'}
          </div>
          <Switch on={set.learnBedtime !== false} onChange={on => save({ learnBedtime: on })} label="Learn my bedtime"
            hint="From 30 minutes before your usual bedtime Herald holds everything but calls, until you sleep or 2 hours later." />
          <Switch on={set.daySense !== false} onChange={on => save({ daySense: on })} label="Stay quiet when Day Sense says I'm asleep"
            hint="No fixed hours: it works out sleep from the time, how long you've been in the room, your phone charging and what you've done lately." />
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <Select className={`${field} min-w-[12rem]`} value={set.output || 'auto'} disabled={busy} aria-label="Output"
          onChange={v => save({ output: v as 'auto' | 'usb' | 'bluetooth' })}>
          <option value="auto">Output: automatic (USB card if plugged in)</option>
          <option value="usb">Output: USB sound card</option>
          <option value="bluetooth">Output: Bluetooth soundbar</option>
        </Select>
        {!usbOn && set.output === 'usb' && <span className="text-xs text-amber-600">No USB sound card found. Plug it in.</span>}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Select className={`${field} flex-1 min-w-[12rem]`} value={set.address} disabled={busy} aria-label="Speaker"
          onChange={v => {
            const d = candidates.find(c => c.address === v);
            save({ address: v, name: d?.name || '' });
          }}>
          <option value="">No speaker</option>
          {candidates.map(d => <option key={d.address} value={d.address}>{d.name}</option>)}
          {set.address && !candidates.some(d => d.address === set.address) && <option value={set.address}>{set.name || set.address}</option>}
        </Select>
        {set.address && (s.soundbar.connected
          ? <button className={smallButton} disabled={busy} onClick={() => attempt(sp.disconnect)}><Unplug size={13} />Disconnect</button>
          : <button className={smallButton} disabled={busy} onClick={() => attempt(sp.connect)}><Link2 size={13} />Connect</button>)}
        {active && <button className={primaryButton} disabled={busy || !!s.speaking} onClick={() => attempt(sp.sayHello, 'Saying hello on the soundbar…')}><Volume2 size={14} />Say hello now</button>}
      </div>
      {!usbOn && candidates.length === 0 && <p className="text-xs text-gray-400">Pair your soundbar first: put it in Bluetooth pairing mode, tap Scan above, then Pair.</p>}

      {active && (
        <div className="space-y-4 pt-3 border-t border-black/5 dark:border-white/5">
          <Switch on={set.greet} onChange={on => save({ greet: on })} label="Herald: welcome me home"
            hint="When your phone gets home after a long trip, greet you with the time, the weather and what's left today. After a shorter trip, just a quick welcome back." />
          <label className="flex items-center justify-between gap-3 text-sm">
            <span>Full briefing after being away<span className="block text-xs text-gray-400">Shorter trips get only a short welcome back.</span></span>
            <select className="rounded-lg border border-black/10 dark:border-white/10 bg-transparent px-2 py-1 text-sm" value={String(set.briefAfterHours ?? 2.5)}
              onChange={e => save({ briefAfterHours: Number(e.target.value) })}>
              {[1, 2, 2.5, 3, 4, 6].map(h => <option key={h} value={String(h)}>{h} hours</option>)}
            </select>
          </label>
          <Switch on={set.leaveInstantly !== false} onChange={on => save({ leaveInstantly: on })} label="Count me as away quickly"
            hint="On: you count as away after the phone has been off Bluetooth for 30 seconds, so a brief blip is ignored. Off: wait 5 minutes." />
          {!!s.herald?.length && (
            <div className="rounded-xl bg-black/[0.03] dark:bg-white/5 px-3 py-2 text-[11px] text-gray-500 space-y-0.5">
              <span className="block font-semibold text-gray-600 dark:text-gray-300">What Herald did lately</span>
              {[...s.herald].reverse().slice(0, 5).map(h => (
                <span key={h.at} className="block">{new Date(h.at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })} · {h.event}: {h.action}{h.why ? ` (${h.why})` : ''}</span>
              ))}
            </div>
          )}
          <Switch on={set.goodbye !== false} onChange={on => save({ goodbye: on })} label="Herald: say goodbye when I leave"
            hint="Herald plays a soft chime before everything it says. Welcome-back and goodbye lines are made once a day and kept." />
          <Switch on={set.announceWhatsApp !== false} onChange={on => save({ announceWhatsApp: on })} label="Herald: announce WhatsApp messages"
            hint="Only who it's from, never what it says. Only while you're home." />
          <Switch on={set.announceEmail !== false} onChange={on => save({ announceEmail: on })} label="Herald: announce emails"
            hint="Only the sender, never the subject or the email itself." />
          <Switch on={set.announceMessages !== false} onChange={on => save({ announceMessages: on })} label="Herald: announce other messages"
            hint="Instagram, Telegram, iMessage, Messenger and others. Only who, never what." />
          <Switch on={set.planAware !== false} onChange={on => save({ planAware: on })} label="Herald: spot plans in my messages"
            hint="A saved contact's message like 'come at 5pm?' becomes a reminder you can add or dismiss. Names, numbers and amounts are blanked before the AI sees it; only the plain words go." />
          <PlansCard />
          <Switch on={set.announceBattery !== false} onChange={on => save({ announceBattery: on })} label="Herald: tell me when my phone battery is low"
            hint="At 20% or below, again at 10%, then once more after it has charged past 30%." />
          <Switch on={set.callBackTasks !== false} onChange={on => save({ callBackTasks: on })} label="Herald: missed call becomes a call-back task"
            hint="Only people you have saved. One task per caller every 30 minutes." />
          <Switch on={set.announceRegularsOnly === true} onChange={on => save({ announceRegularsOnly: on })} label="Herald: only announce people who message me often"
            hint="Sage learns who that is by counting. Others wait for the recap and are announced at most every 15 minutes." />
          <PresenceCard />
          <Switch on={set.headsUp !== false} onChange={on => save({ headsUp: on })} label="Herald: weather heads-up as I leave"
            hint="A word about rain, a storm or snow right after the goodbye. Traffic isn't included." />
          <Switch on={set.recap !== false} onChange={on => save({ recap: on })} label="Herald: recap when I'm back"
            hint="After a trip of 15 minutes or more: who messaged or rang while you were out (names only, saved contacts only) and which timed reminders slipped by." />
          <Switch on={set.callEtiquette !== false} onChange={on => save({ callEtiquette: on })} label="Herald: stay quiet during calls"
            hint="Message and reminder lines wait while your phone is ringing or on a call, then come back as one line. Press Call's over (Spotify card) when you hang up, or it carries on after the time below." />
          {set.callEtiquette !== false && (
            <label className="flex items-center justify-between gap-3 text-sm">
              <span>Hold lines after a call starts for<span className="block text-xs text-gray-400">Your phone never says a call ended, so Herald waits this long, then says what it held.</span></span>
              <select className="rounded-lg border border-black/10 dark:border-white/10 bg-transparent px-2 py-1 text-sm" value={String(set.callHoldMinutes ?? 5)} onChange={e => save({ callHoldMinutes: Number(e.target.value) })}>
                {[2, 5, 10, 15, 30].map(m => <option key={m} value={m}>{m} min</option>)}
              </select>
            </label>
          )}
          <label className="flex items-center justify-between gap-3 text-sm">
            <span>Evening wind-down<span className="block text-xs text-gray-400">At this time, while you're home: what you closed today and what's first tomorrow.</span></span>
            <span className="flex items-center gap-2">
              <input type="time" className="rounded-lg border border-black/10 dark:border-white/10 bg-transparent px-2 py-1 text-sm" disabled={!set.windDown}
                value={set.windDown || '21:45'} onChange={e => e.target.value && save({ windDown: e.target.value })} />
              <button className={smallButton} onClick={() => save({ windDown: set.windDown ? '' : '21:45' })}>{set.windDown ? 'Turn off' : 'Turn on'}</button>
            </span>
          </label>
          <Switch on={set.witty} onChange={on => save({ witty: on })} label="Butler-style wording"
            hint="Groq writes a fresh line each time, in the voice of an old-school English butler. Without a Groq key, a plain greeting is used." />
          <Switch on={set.chimes !== false} onChange={on => save({ chimes: on })} label="Little responses"
            hint="A few quiet words when things happen: the soundbar connects, you're back home, Spotify picks the Pi. Music fades down under the voice and back up." />
          <Switch on={set.reminders} onChange={on => save({ reminders: on })} label="Speak reminders" hint="While you're home, reminders are also said out loud." />
          {/* "Be a speaker for my phone" is off: the Pi is only the phone's notification companion (SAGE_PHONE_SPEAKER=1 brings it back). */}

          {set.phoneSpeaker && (
            <div className="pl-[3.25rem] space-y-1.5 -mt-2">
              <span className="block text-xs text-gray-500">Phone audio delay</span>
              <div className="inline-flex rounded-xl bg-white dark:bg-white/5 border border-black/10 dark:border-white/10 p-0.5" role="radiogroup" aria-label="Phone audio delay">
                {LATENCY_MODES.map(m => (
                  <button key={m.mode} role="radio" aria-checked={(set.latency || 'low') === m.mode} disabled={busy}
                    onClick={() => save({ latency: m.mode })}
                    className={`px-3 py-1 rounded-lg text-xs font-semibold ${(set.latency || 'low') === m.mode ? 'bg-blue-600 text-white' : 'text-gray-600 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-white/10'}`}>
                    {m.label}
                  </button>
                ))}
              </div>
              <p className="text-[11px] text-gray-400">{LATENCY_MODES.find(m => m.mode === (set.latency || 'low'))?.hint}</p>
            </div>
          )}

          <div className="space-y-2">
            <Switch on={(set.surround || 'off') !== 'off'} onChange={on => save({ surround: on ? lastMode : 'off' })}
              label="Surround sound"
              hint="Makes the sound wider and roomier on either output — the USB sound card or a Bluetooth soundbar — for Spotify, the phone's audio and Sage's voice. Open-source virtual surround, not real Dolby Atmos." />
            {(set.surround || 'off') !== 'off' && (
              <div className="pl-[3.25rem] space-y-1.5">
                <div className="inline-flex rounded-xl bg-white dark:bg-white/5 border border-black/10 dark:border-white/10 p-0.5" role="radiogroup" aria-label="Surround mode">
                  {SURROUND_MODES.map(m => (
                    <button key={m.mode} role="radio" aria-checked={set.surround === m.mode} disabled={busy}
                      onClick={() => { setLastMode(m.mode); save({ surround: m.mode }); }}
                      className={`px-3 py-1 rounded-lg text-xs font-semibold flex items-center gap-1 ${set.surround === m.mode ? 'bg-blue-600 text-white' : 'text-gray-600 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-white/10'}`}>
                      {set.surround === m.mode && <AudioWaveform size={12} />}{m.label}
                    </button>
                  ))}
                </div>
                <p className="text-[11px] text-gray-400">{SURROUND_MODES.find(m => m.mode === set.surround)?.hint}</p>
                {s.tools.surround === false && (
                  <p className="text-[11px] text-amber-600 dark:text-amber-400">The surround plugin isn't on the Pi yet. Run once: <code>sudo deploy/install_pi.sh --only audio,server,web</code></p>
                )}
              </div>
            )}
          </div>

          {s.wifi?.available && (
            <div>
              <Switch on={!!s.wifi.on} onChange={on => attempt(() => sp.setWifi(on))} label="Pi Wi-Fi"
                hint={s.wifi.ethernet
                  ? 'The Pi is on Ethernet, so Wi-Fi can be off. That leaves the radio to Bluetooth for cleaner sound.'
                  : 'No Ethernet cable is connected, so Wi-Fi has to stay on.'} />
              <p className="pl-[3.25rem] text-[11px] text-gray-400">If the cable is unplugged, the Pi turns Wi-Fi back on by itself.</p>
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <label className="text-xs text-gray-500 space-y-1"><span className="block">Voice</span>
              <Select className={`${field} w-full`} value={set.voice} aria-label="Voice" onChange={v => save({ voice: v })}>
                {s.voices.map(v => <option key={v} value={v}>{VOICE_LABEL[v] || v}</option>)}
              </Select>
            </label>
            <label className="text-xs text-gray-500 space-y-1"><span className="block">Call me</span>
              <input className={`${field} w-full`} defaultValue={set.callMe} placeholder="sir, Vineeth, or leave empty" maxLength={30}
                onBlur={e => e.target.value !== set.callMe && save({ callMe: e.target.value })} />
            </label>
            <label className="text-xs text-gray-500 space-y-1"><span className="block">Master volume (everything the Pi plays) · {set.masterVolume ?? 100}%</span>
              <input type="range" min={5} max={100} step={5} defaultValue={set.masterVolume ?? 100} className="w-full"
                onPointerUp={e => save({ masterVolume: Number((e.target as HTMLInputElement).value) })}
                onKeyUp={e => save({ masterVolume: Number((e.target as HTMLInputElement).value) })} />
              {s.master && s.master.ok === false && <span className="block text-[11px] text-amber-600">{s.master.why}</span>}
            </label>
            <label className="text-xs text-gray-500 space-y-1"><span className="block">Volume of the voice · {set.volume}%</span>
              <input type="range" min={10} max={100} step={5} defaultValue={set.volume} className="w-full"
                onPointerUp={e => save({ volume: Number((e.target as HTMLInputElement).value) })}
                onKeyUp={e => save({ volume: Number((e.target as HTMLInputElement).value) })} />
            </label>
            <label className="text-xs text-gray-500 space-y-1"><span className="block flex items-center gap-1"><Moon size={11} />Quiet hours</span>
              <span className="flex items-center gap-2">
                <input type="time" className={field} defaultValue={set.quietStart} onBlur={e => e.target.value && e.target.value !== set.quietStart && save({ quietStart: e.target.value })} />
                <span>to</span>
                <input type="time" className={field} defaultValue={set.quietEnd} onBlur={e => e.target.value && e.target.value !== set.quietEnd && save({ quietEnd: e.target.value })} />
              </span>
            </label>
          </div>
          {s.last && <p className="text-xs text-gray-400">Last said: “{s.last.text}”</p>}
        </div>
      )}
    </div>
  );
}
