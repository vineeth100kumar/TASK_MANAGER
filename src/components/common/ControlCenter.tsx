// ControlCenter - Sage's own speaker controls, shown at the top of the corner
// panel: the Pi's volume (the sound card's master level, which voice, chimes and
// Spotify all pass through), play/pause for what Sage plays, and shuffle.
// Mounted only while the panel is open, so it polls nothing when closed.

import { useEffect, useRef, useState } from 'react';
import { Play, Pause, SkipForward, SkipBack, Volume1, Volume2, VolumeX, Shuffle, Music2 } from 'lucide-react';
import { useSpeaker } from '../../services/speaker';
import { useSpotify } from '../../services/spotify';

const iconBtn = 'p-1.5 rounded-md hover:bg-gray-900/5 dark:hover:bg-white/10 active:scale-90 transition';

export const ControlCenter = () => {
  const speaker = useSpeaker();
  const spotify = useSpotify();
  const remote = speaker.state?.settings.masterVolume ?? 100;
  const [level, setLevel] = useState(remote);
  const dragging = useRef(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Follow the Pi when it changes elsewhere, but never fight a drag.
  useEffect(() => { if (!dragging.current) setLevel(remote); }, [remote]);
  useEffect(() => () => { if (timer.current) clearTimeout(timer.current); }, []);

  const change = (value: number) => {
    dragging.current = true;
    setLevel(value);
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      speaker.save({ masterVolume: value }).finally(() => { dragging.current = false; });
    }, 250);
  };

  const player = spotify.state?.player;
  const track = player?.track;
  const playing = !!player?.playing;
  const showPlayer = !!track && (player?.active || playing || player?.paused);
  const soundbar = speaker.state?.soundbar;
  const out = speaker.state?.usb?.on ? (speaker.state.usb.cards.find(c => c.id === speaker.state?.usb?.card)?.name || 'USB sound card') : soundbar?.name || 'Soundbar';
  const connected = speaker.state?.usb?.on || soundbar?.connected;
  const VolIcon = level <= 5 ? VolumeX : level < 50 ? Volume1 : Volume2;

  return (
    <div className="mx-2 mb-1 space-y-1.5">
      <div className="px-2.5 py-2 rounded-xl bg-gray-900/[0.04] dark:bg-white/[0.06]">
        <div className="flex items-center gap-2">
          <VolIcon size={16} className="text-gray-500 dark:text-gray-400 shrink-0" />
          <input type="range" min={5} max={100} step={1} value={level} disabled={!speaker.state}
            onChange={e => change(Number(e.target.value))} aria-label="Sage volume"
            className="flex-1 min-w-0 h-6 accent-gray-900 dark:accent-white cursor-pointer disabled:opacity-40" />
          <span className="w-8 text-right text-[12px] tabular-nums text-gray-500 dark:text-gray-400">{level}%</span>
        </div>
        <p className="mt-0.5 pl-6 flex items-center gap-1.5 text-[11px] text-gray-400 dark:text-gray-500 truncate">
          <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${connected ? 'bg-emerald-500' : 'bg-gray-300 dark:bg-gray-600'}`} />
          {out}{connected ? '' : ' · not connected'}
        </p>
      </div>

      {showPlayer && (
        <div className="px-2.5 py-2 rounded-xl bg-gray-900/[0.04] dark:bg-white/[0.06] flex items-center gap-2.5">
          {track!.cover
            ? <img src={track!.cover} alt="" className="w-9 h-9 rounded-lg object-cover shrink-0" />
            : <div className="w-9 h-9 rounded-lg bg-gray-900/[0.06] dark:bg-white/10 flex items-center justify-center text-gray-500 shrink-0"><Music2 size={15} /></div>}
          <div className="min-w-0 flex-1">
            <p className="text-[13px] font-semibold text-gray-900 dark:text-gray-100 truncate">{track!.name}</p>
            <p className="text-[12px] text-gray-500 dark:text-gray-400 truncate">{track!.artists || 'Spotify on Sage'}</p>
          </div>
          <div className="flex items-center text-gray-600 dark:text-gray-300 shrink-0">
            <button onClick={() => spotify.control('prev')} aria-label="Previous track" className={iconBtn}><SkipBack size={14} /></button>
            <button onClick={() => spotify.control('playpause')} aria-label={playing ? 'Pause Sage' : 'Play Sage'} className={iconBtn}>
              {playing ? <Pause size={17} /> : <Play size={17} />}
            </button>
            <button onClick={() => spotify.control('next')} aria-label="Next track" className={iconBtn}><SkipForward size={14} /></button>
            <button onClick={() => spotify.shuffle(!player!.shuffle)} aria-label="Shuffle" aria-pressed={!!player!.shuffle}
              className={`${iconBtn} ${player!.shuffle ? 'text-emerald-600 dark:text-emerald-400' : ''}`}><Shuffle size={14} /></button>
          </div>
        </div>
      )}
    </div>
  );
};
