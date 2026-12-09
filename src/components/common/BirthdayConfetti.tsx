import { useEffect, useState } from 'react';
import { CONFETTI_EVENT, isBirthday } from '../../utils/birthday';
import { getTodayString } from '../../utils/dateUtils';

const COLORS = ['#f43f5e', '#f59e0b', '#10b981', '#3b82f6', '#8b5cf6', '#14b8a6', '#eab308'];
const SEEN_KEY = 'sage:bday-confetti';

// Falling confetti over everything. A burst on the first open of 9 December, again
// whenever fireConfetti() is called (the cake on Today, finishing a task that day).
export function BirthdayConfetti() {
  const [burst, setBurst] = useState<{ id: number; n: number } | null>(null);

  useEffect(() => {
    const go = (big: boolean) => setBurst({ id: Date.now(), n: big ? 90 : 48 });
    const today = getTodayString();
    if (isBirthday(today) && localStorage.getItem(SEEN_KEY) !== today) {
      localStorage.setItem(SEEN_KEY, today);
      setTimeout(() => go(true), 600);
    }
    const onFire = (e: Event) => go(Boolean((e as CustomEvent).detail?.big));
    window.addEventListener(CONFETTI_EVENT, onFire);
    return () => window.removeEventListener(CONFETTI_EVENT, onFire);
  }, []);

  useEffect(() => {
    if (!burst) return;
    const t = setTimeout(() => setBurst(null), 4200);
    return () => clearTimeout(t);
  }, [burst]);

  if (!burst) return null;
  return (
    <div key={burst.id} className="confetti-layer" aria-hidden>
      {Array.from({ length: burst.n }, (_, i) => (
        <i key={i} style={{
          left: `${(i * 37) % 100}%`,
          background: COLORS[i % COLORS.length],
          '--fall': `${2.4 + (i % 5) * 0.35}s`,
          '--delay': `${(i % 9) * 0.07}s`,
          '--drift': `${((i % 7) - 3) * 22}px`,
          '--spin': `${(i % 2 ? 1 : -1) * (360 + (i % 4) * 120)}deg`,
        } as React.CSSProperties} />
      ))}
    </div>
  );
}
