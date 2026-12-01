// InstagramBoard - the numbers of one connected Instagram page, laid out as a dashboard:
// a strip of key numbers, a trend line, the best posts, and a side panel (interactions, formats, hashtags).
// Everything here is read from what the Pi has saved (see ContentStats for the connect flow and header).
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { ArrowDownRight, ArrowUpRight, Film, Image as ImageIcon } from 'lucide-react';
import { POST_KIND_LABELS, SocialOverview, SocialPost, SocialPosts, compact, metricLabel, metricValue } from '../../services/social';
import { openPosts } from '../../services/posts';
import { openReels } from '../../services/reels';

// Pills: a bigger tap target on a phone, compact on a PC. Rows of them scroll sideways instead of wrapping.
const pill = (on: boolean) => `shrink-0 h-9 sm:h-7 px-3 sm:px-2.5 rounded-full text-[13px] sm:text-[12px] font-semibold ${on ? 'bg-sky-600 text-white' : 'bg-black/[0.05] dark:bg-white/10 text-gray-600 dark:text-gray-300'}`;
const PILL_ROW = 'flex gap-1.5 overflow-x-auto -mx-4 px-4 sm:mx-0 sm:px-0 sm:flex-wrap [scrollbar-width:none] [&::-webkit-scrollbar]:hidden';
const PILL_ROW_IN = 'flex gap-1.5 overflow-x-auto px-4 sm:flex-wrap [scrollbar-width:none] [&::-webkit-scrollbar]:hidden';
const CARD = 'surface rounded-3xl border border-black/5 dark:border-white/5';
const TREND_KEYS = ['followers', 'views', 'reach', 'total_interactions', 'likes', 'comments', 'saves', 'shares', 'accounts_engaged'];
const SORTS: Array<[string, string]> = [['views', 'Views'], ['likes', 'Likes'], ['comments', 'Comments'], ['saved', 'Saves'], ['shares', 'Shares'], ['reach', 'Reach']];

function Delta({ pct, abs }: { pct?: number; abs?: number }) {
  const value = abs !== undefined ? abs : pct;
  if (value === undefined || value === null) return null;
  const up = value >= 0;
  const Icon = up ? ArrowUpRight : ArrowDownRight;
  return (
    <span className={`inline-flex items-center text-[12px] font-semibold tabular-nums ${up ? 'text-emerald-600' : 'text-red-600'}`}>
      <Icon size={13} />{up ? '+' : ''}{abs !== undefined ? compact(abs) : `${pct}%`}
    </span>
  );
}

function Kpis({ data, days }: { data: SocialOverview; days: number }) {
  const t = data.totals;
  const items: Array<{ label: string; value: string; delta: ReactNode }> = [
    { label: 'Followers', value: compact(data.followers), delta: <Delta abs={data.followersChange} /> },
    { label: 'Views', value: typeof t.views === 'number' ? compact(t.views) : '-', delta: <Delta pct={data.changes?.views} /> },
    { label: 'Reach', value: typeof t.reach === 'number' ? compact(t.reach) : '-', delta: <Delta pct={data.changes?.reach} /> },
    { label: 'Interactions', value: typeof t.total_interactions === 'number' ? compact(t.total_interactions) : '-', delta: <Delta pct={data.changes?.total_interactions} /> },
    { label: 'Engagement', value: data.engagementRate !== null ? `${data.engagementRate}%` : '-', delta: null },
    { label: 'Posts', value: compact(data.mediaCount || 0), delta: null },
  ];
  return (
    <div className={`${CARD} grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 [&>*]:border-black/5 dark:[&>*]:border-white/5 [&>*]:border-b [&>*:nth-last-child(-n+2)]:border-b-0 md:[&>*:nth-last-child(-n+3)]:border-b-0 md:[&>*:nth-last-child(3)]:border-b-0 xl:[&>*]:border-b-0 [&>*:nth-child(odd)]:border-r md:[&>*]:border-r md:[&>*:nth-child(3n)]:border-r-0 xl:[&>*:nth-child(3n)]:border-r xl:[&>*:last-child]:border-r-0`}>
      {items.map(i => (
        <div key={i.label} className="px-4 py-3 min-w-0">
          <p className="text-[12px] font-semibold text-gray-500 truncate">{i.label}</p>
          <p className="text-[22px] font-semibold tabular-nums leading-tight">{i.value}</p>
          <p className="text-[11px] text-gray-400 h-4">{i.delta || <>last {days}d</>}</p>
        </div>
      ))}
    </div>
  );
}

// Width of an element, kept up to date, so a chart can draw at its real size (text stays 11px on any screen).
function useWidth(dep: unknown): [React.RefObject<HTMLDivElement | null>, number] {
  const box = useRef<HTMLDivElement>(null);
  const [W, setW] = useState(640);
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const read = () => setW(Math.max(260, Math.round(el.clientWidth)));
    read();
    const ro = new ResizeObserver(read);
    ro.observe(el);
    return () => ro.disconnect();
  }, [dep]);
  return [box, W];
}

const SERIES_COLORS: Record<string, string> = {
  followers: '#6366f1', views: '#0ea5e9', reach: '#10b981', total_interactions: '#f59e0b', likes: '#ef4444',
  comments: '#a855f7', saves: '#14b8a6', shares: '#ec4899', accounts_engaged: '#64748b',
};

// Every metric on one chart. They differ a lot in size (followers in thousands, comments in tens),
// so each line is drawn against its own peak; hover shows the real numbers. PC only.
function Overview({ daily }: { daily: SocialOverview['daily'] }) {
  const keys = TREND_KEYS.filter(k => daily.some(d => typeof d[k] === 'number'));
  const [off, setOff] = useState<string[]>([]);
  const [hover, setHover] = useState<number | null>(null);
  const [box, W] = useWidth(keys.length);
  if (daily.length < 2 || keys.length < 2) return null;
  const H = 260, L = 8, R = 8, T = 14, B = 26;
  const shown = keys.filter(k => !off.includes(k));
  const x = (i: number) => L + (i / (daily.length - 1)) * (W - L - R);
  const lines = shown.map(k => {
    const vals = daily.map(d => Number(d[k]) || 0);
    const lo = k === 'followers' ? Math.min(...vals) : 0;
    const hi = Math.max(...vals, lo + 1);
    const y = (v: number) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
    return { k, vals, d: vals.map((v, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ') };
  });
  const fmt = (day: string) => new Date(`${day}T00:00:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
  const move = (e: React.PointerEvent<SVGSVGElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    const frac = (e.clientX - r.left) / r.width;
    setHover(Math.max(0, Math.min(daily.length - 1, Math.round(((frac * W - L) / (W - L - R)) * (daily.length - 1)))));
  };
  const toggle = (k: string) => setOff(o => (o.includes(k) ? o.filter(v => v !== k) : [...o, k]));
  return (
    <div className={`${CARD} p-4 hidden lg:block`}>
      <h3 className="text-[15px] font-semibold mb-2">Everything together</h3>
      <div className="flex flex-wrap gap-x-4 gap-y-1.5 mb-3" role="group" aria-label="Legend: click a name to show or hide its line">
        {keys.map(k => (
          <button key={k} type="button" onClick={() => toggle(k)} aria-pressed={!off.includes(k)}
            className={`flex items-center gap-1.5 text-[12.5px] font-semibold ${off.includes(k) ? 'opacity-40' : ''}`}>
            <span className="w-3 h-3 rounded-full" style={{ background: SERIES_COLORS[k] }} />{metricLabel(k)}
          </button>
        ))}
      </div>
      <div className="relative" ref={box}>
        <svg viewBox={`0 0 ${W} ${H}`} width={W} height={H} className="block w-full" role="img"
          aria-label={`${shown.map(metricLabel).join(', ')} over ${daily.length} days`}
          onPointerMove={move} onPointerLeave={() => setHover(null)}>
          {[0, 0.5, 1].map(f => (
            <line key={f} x1={L} x2={W - R} y1={T + f * (H - T - B)} y2={T + f * (H - T - B)} stroke="currentColor" className="text-black/10 dark:text-white/10" />
          ))}
          {lines.map(l => <path key={l.k} d={l.d} fill="none" stroke={SERIES_COLORS[l.k]} strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />)}
          {hover !== null && <line x1={x(hover)} x2={x(hover)} y1={T} y2={H - B} stroke="currentColor" strokeDasharray="3 3" opacity="0.4" />}
          {[0, Math.floor((daily.length - 1) / 2), daily.length - 1].map((i, n) => (
            <text key={i} x={x(i)} y={H - 7} textAnchor={n === 0 ? 'start' : n === 2 ? 'end' : 'middle'} className="fill-gray-400" fontSize="11">{fmt(String(daily[i].day))}</text>
          ))}
        </svg>
        {hover !== null && (
          <div className="absolute top-0 pointer-events-none rounded-xl bg-white dark:bg-neutral-800 shadow-lg border border-black/5 dark:border-white/10 px-3 py-2 text-[12px] tabular-nums"
            style={{ left: `${(x(hover) / W) * 100}%`, transform: `translateX(${hover > daily.length / 2 ? '-105%' : '5%'})` }}>
            <p className="text-gray-400 mb-0.5">{fmt(String(daily[hover].day))}</p>
            {lines.map(l => (
              <p key={l.k} className="flex items-center gap-1.5">
                <span className="w-2 h-2 rounded-full" style={{ background: SERIES_COLORS[l.k] }} />{metricLabel(l.k)} <b className="ml-auto pl-3">{metricValue(l.k, l.vals[hover])}</b>
              </p>
            ))}
          </div>
        )}
      </div>
      <p className="text-[11.5px] text-gray-400">Each line is drawn against its own highest point so small numbers (comments) stay visible next to big ones (followers). Hover for the real values. Click a name above to hide it.</p>
    </div>
  );
}

function Trend({ daily }: { daily: SocialOverview['daily'] }) {
  const keys = TREND_KEYS.filter(k => daily.some(d => typeof d[k] === 'number'));
  const [picked, setPicked] = useState('');
  const key = keys.includes(picked) ? picked : (keys.includes('views') && daily.some(d => Number(d.views) > 0) ? 'views' : keys[0]);
  const [hover, setHover] = useState<number | null>(null);
  const [box, W] = useWidth(key);
  if (!key) return null;
  const pts = daily.map(d => Number(d[key]) || 0);
  const H = W < 480 ? 170 : 220, L = 8, R = 8, T = 14, B = 26;
  const lo = key === 'followers' ? Math.min(...pts) : 0;
  const hi = Math.max(...pts, lo + 1);
  const x = (i: number) => (pts.length < 2 ? W / 2 : L + (i / (pts.length - 1)) * (W - L - R));
  const y = (v: number) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
  const line = pts.map((v, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ');
  const area = pts.length > 1 ? `${line} L${x(pts.length - 1)},${H - B} L${x(0)},${H - B} Z` : '';
  const ticks = pts.length < 2 ? [0] : [0, Math.floor((pts.length - 1) / 2), pts.length - 1];
  const fmt = (day: string) => new Date(`${day}T00:00:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
  const move = (e: React.PointerEvent<SVGSVGElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    const frac = (e.clientX - r.left) / r.width;
    setHover(Math.max(0, Math.min(pts.length - 1, Math.round(((frac * W - L) / (W - L - R)) * (pts.length - 1)))));
  };
  const at = hover !== null ? hover : null;
  return (
    <div className={`${CARD} p-4`}>
      <h3 className="text-[15px] font-semibold mb-2">Trends</h3>
      <div className={`${PILL_ROW} mb-2`}>
        {keys.map(k => (
          <button key={k} type="button" onClick={() => setPicked(k)} aria-pressed={k === key}
            className={pill(k === key)}>
            {metricLabel(k)}
          </button>
        ))}
      </div>
      <div className="relative" ref={box}>
        <svg viewBox={`0 0 ${W} ${H}`} width={W} height={H} className="block w-full text-sky-500 touch-pan-y" role="img"
          aria-label={`${metricLabel(key)} over ${pts.length} days`}
          onPointerMove={move} onPointerLeave={() => setHover(null)}>
          {[0, 0.5, 1].map(f => (
            <line key={f} x1={L} x2={W - R} y1={T + f * (H - T - B)} y2={T + f * (H - T - B)} stroke="currentColor" className="text-black/10 dark:text-white/10" strokeWidth="1" />
          ))}
          {area && <path d={area} fill="currentColor" opacity="0.10" />}
          {pts.length > 1 && <path d={line} fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" />}
          {pts.length < 40 && pts.map((v, i) => <circle key={i} cx={x(i)} cy={y(v)} r="2.6" fill="currentColor" />)}
          {at !== null && (<>
            <line x1={x(at)} x2={x(at)} y1={T} y2={H - B} stroke="currentColor" strokeDasharray="3 3" opacity="0.5" />
            <circle cx={x(at)} cy={y(pts[at])} r="5" fill="currentColor" stroke="white" strokeWidth="2" />
          </>)}
          {ticks.map(i => (
            <text key={i} x={x(i)} y={H - 7} textAnchor={i === 0 && pts.length > 1 ? 'start' : i === pts.length - 1 && pts.length > 1 ? 'end' : 'middle'}
              className="fill-gray-400" fontSize="11">{fmt(String(daily[i].day))}</text>
          ))}
        </svg>
        {at !== null && (
          <div className="absolute top-0 pointer-events-none rounded-xl bg-white dark:bg-neutral-800 shadow-lg border border-black/5 dark:border-white/10 px-2.5 py-1.5 text-[12px] tabular-nums"
            style={{ left: `${(x(at) / W) * 100}%`, transform: `translateX(${at > pts.length / 2 ? '-105%' : '5%'})` }}>
            <p className="text-gray-400">{fmt(String(daily[at].day))}</p>
            <p className="font-semibold">{metricLabel(key)} {metricValue(key, pts[at])}</p>
          </div>
        )}
      </div>
      <p className="text-[11.5px] text-gray-400">
        {pts.length < 7 ? `${pts.length} day${pts.length === 1 ? '' : 's'} saved so far. The line grows by one point every morning, and Sage keeps every day for good.` : `${pts.length} days saved by Sage. Instagram itself forgets after about 90.`}
      </p>
    </div>
  );
}

function TopPosts({ posts, days }: { posts: SocialPost[]; days: number }) {
  const [sort, setSort] = useState('views');
  const cutoff = Date.now() - days * 86400_000;
  const inRange = posts.filter(p => !p.postedAt || new Date(p.postedAt).getTime() >= cutoff);
  const list = useMemo(() => [...inRange].sort((a, b) => (b.metrics[sort] ?? -1) - (a.metrics[sort] ?? -1)).slice(0, 8), [inRange, sort]);
  return (
    <div className={`${CARD} overflow-hidden`}>
      <h3 className="text-[15px] font-semibold px-4 pt-4 pb-2">Top posts</h3>
      <div className={`${PILL_ROW_IN} mb-1`}>
        {SORTS.map(([k, label]) => (
          <button key={k} type="button" onClick={() => setSort(k)} aria-pressed={sort === k}
            className={pill(sort === k)}>{label}</button>
        ))}
      </div>
      {!list.length ? (
        <p className="px-4 pb-4 text-[13px] text-gray-500">No posts in the last {days} days yet. Press <b>Pull now</b>, or wait for the morning pull.</p>
      ) : (
        <ul className="divide-y divide-black/5 dark:divide-white/5">
          {list.map((p, i) => {
            const mainValue = p.metrics[sort];
            const open = () => p.permalink && window.open(p.permalink, '_blank', 'noreferrer');
            return (
              <li key={p.id} className="px-4 py-3 flex items-center gap-3 active:bg-black/[0.03] dark:active:bg-white/[0.04] cursor-pointer" onClick={open}>
                <span className="hidden sm:block w-4 text-[12px] font-semibold text-gray-400 tabular-nums">{i + 1}</span>
                {p.thumbnail ? <img src={p.thumbnail} alt="" loading="lazy" className="w-12 h-12 rounded-xl object-cover shrink-0" />
                  : <div className="w-12 h-12 rounded-xl bg-black/[0.05] dark:bg-white/10 shrink-0" />}
                <div className="min-w-0 flex-1">
                  <p className="text-[14px] sm:text-[13.5px] font-semibold leading-snug line-clamp-2 sm:line-clamp-1">{p.caption.split('\n')[0] || 'No caption'}</p>
                  <p className="text-[12px] sm:text-[11.5px] text-gray-400 flex items-center gap-1 flex-wrap">
                    {p.kind === 'REELS' ? <Film size={11} /> : <ImageIcon size={11} />}{POST_KIND_LABELS[p.kind] || p.kind}
                    {p.postedAt ? ` · ${new Date(p.postedAt).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}` : ''}
                    {p.sageId && (
                      <button type="button" onClick={e => { e.stopPropagation(); p.sageKind === 'reel' ? openReels({ reelId: p.sageId! }) : openPosts({ postId: p.sageId! }); }}
                        className="font-semibold text-sky-600 dark:text-sky-400 -my-2 py-2 px-1">· Script</button>
                    )}
                  </p>
                  {/* The other numbers only fit beside a title on a wide screen. */}
                  <p className="hidden sm:flex flex-wrap gap-x-3 mt-0.5 text-[11.5px] text-gray-500 tabular-nums">
                    {Object.entries(p.metrics).filter(([k]) => ['views', 'reach', 'likes', 'comments', 'saved', 'shares'].includes(k) && k !== sort).map(([k, v]) => (
                      <span key={k}>{metricLabel(k)} <b>{metricValue(k, v)}</b></span>
                    ))}
                  </p>
                </div>
                <div className="shrink-0 text-right tabular-nums">
                  <p className="text-[17px] font-semibold leading-tight">{typeof mainValue === 'number' ? metricValue(sort, mainValue) : '-'}</p>
                  <p className="text-[11px] text-gray-400">{metricLabel(sort)}</p>
                  {p.vsAverage !== null && (
                    <span className={`inline-block mt-0.5 text-[11.5px] font-semibold px-1.5 rounded-full ${p.vsAverage >= 0 ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300' : 'bg-black/[0.05] dark:bg-white/10 text-gray-500'}`}>
                      {p.vsAverage >= 0 ? '+' : ''}{p.vsAverage}%
                    </span>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

const FROM_FILTERS: Array<['all' | 'sage' | 'other', string]> = [['all', 'All'], ['sage', 'Made in Sage'], ['other', 'Not made in Sage']];

// Every post Instagram has given Sage, newest first, whether or not Sage made it. Nothing is cut by
// date range or count: this is the full list with all the details.
function AllPosts({ posts }: { posts: SocialPost[] }) {
  const [from, setFrom] = useState<'all' | 'sage' | 'other'>('all');
  const [open, setOpen] = useState<string | null>(null);
  const sage = posts.filter(p => p.sageId).length;
  const counts = { all: posts.length, sage, other: posts.length - sage };
  const list = posts.filter(p => from === 'all' || (from === 'sage') === Boolean(p.sageId));
  return (
    <div className={`${CARD} overflow-hidden`}>
      <h3 className="text-[15px] font-semibold px-4 pt-4 pb-2">All posts <span className="text-[12px] font-normal text-gray-400">{posts.length} saved</span></h3>
      <div className={`${PILL_ROW_IN} mb-1`}>
        {FROM_FILTERS.map(([k, label]) => (
          <button key={k} type="button" onClick={() => setFrom(k)} aria-pressed={from === k} className={pill(from === k)}>{label} {counts[k]}</button>
        ))}
      </div>
      {!list.length ? (
        <p className="px-4 pb-4 text-[13px] text-gray-500">Nothing here yet. Press <b>Pull now</b>.</p>
      ) : (
        <ul className="divide-y divide-black/5 dark:divide-white/5">
          {list.map(p => {
            const isOpen = open === p.id;
            const entries = Object.entries(p.metrics).filter(([, v]) => typeof v === 'number');
            return (
              <li key={p.id} className="px-4 py-3">
                <button type="button" onClick={() => setOpen(isOpen ? null : p.id)} aria-expanded={isOpen} className="w-full flex items-start gap-3 text-left">
                  {p.thumbnail ? <img src={p.thumbnail} alt="" loading="lazy" className="w-14 h-14 rounded-xl object-cover shrink-0" />
                    : <div className="w-14 h-14 rounded-xl bg-black/[0.05] dark:bg-white/10 shrink-0" />}
                  <div className="min-w-0 flex-1">
                    <p className={`text-[14px] font-semibold leading-snug ${isOpen ? '' : 'line-clamp-2'}`}>{p.caption.split('\n')[0] || 'No caption'}</p>
                    <p className="text-[12px] text-gray-400 flex items-center gap-1 flex-wrap">
                      {p.kind === 'REELS' ? <Film size={11} /> : <ImageIcon size={11} />}{POST_KIND_LABELS[p.kind] || p.kind}
                      {p.postedAt ? ` · ${new Date(p.postedAt).toLocaleString(undefined, { month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit' })}` : ''}
                    </p>
                    <span className={`inline-block mt-0.5 px-2 rounded-full text-[11px] font-semibold ${p.sageId ? 'bg-sky-100 text-sky-700 dark:bg-sky-500/15 dark:text-sky-300' : 'bg-black/[0.06] dark:bg-white/10 text-gray-500'}`}>
                      {p.sageId ? (p.sageKind === 'reel' ? 'Made in Sage · reel' : 'Made in Sage · post') : 'Posted outside Sage'}
                    </span>
                  </div>
                  <div className="shrink-0 text-right tabular-nums">
                    <p className="text-[16px] font-semibold leading-tight">{typeof p.metrics.views === 'number' ? compact(p.metrics.views) : '-'}</p>
                    <p className="text-[11px] text-gray-400">Views</p>
                  </div>
                </button>
                {isOpen && (
                  <div className="mt-3 sm:pl-[68px] space-y-3">
                    <p className="text-[13px] text-gray-600 dark:text-gray-300 whitespace-pre-wrap break-words">{p.caption || 'No caption.'}</p>
                    {p.hashtags && p.hashtags.length > 0 && (
                      <div className="flex flex-wrap gap-1.5">
                        {p.hashtags.map(h => <span key={h} className="px-2 py-0.5 rounded-full text-[12px] bg-black/[0.05] dark:bg-white/10 text-gray-600 dark:text-gray-300">#{h}</span>)}
                      </div>
                    )}
                    <dl className="grid grid-cols-2 sm:grid-cols-3 gap-x-4 gap-y-1.5 text-[13px]">
                      {entries.map(([k, v]) => (
                        <div key={k} className="flex justify-between gap-2"><dt className="text-gray-500">{metricLabel(k)}</dt><dd className="font-semibold tabular-nums">{metricValue(k, v)}</dd></div>
                      ))}
                      {p.vsAverage !== null && <div className="flex justify-between gap-2"><dt className="text-gray-500">Reach vs your average</dt><dd className="font-semibold tabular-nums">{p.vsAverage >= 0 ? '+' : ''}{p.vsAverage}%</dd></div>}
                      {typeof p.holdPct === 'number' && <div className="flex justify-between gap-2"><dt className="text-gray-500">Watched of the reel</dt><dd className="font-semibold tabular-nums">{p.holdPct}%</dd></div>}
                    </dl>
                    <div className="flex gap-4 text-[13px] font-semibold">
                      {p.sageId && (
                        <button type="button" onClick={() => (p.sageKind === 'reel' ? openReels({ reelId: p.sageId! }) : openPosts({ postId: p.sageId! }))}
                          className="py-2 text-sky-600 dark:text-sky-400">Open Sage script</button>
                      )}
                      {p.permalink && <a href={p.permalink} target="_blank" rel="noreferrer" className="py-2 text-gray-500 hover:text-gray-900 dark:hover:text-white">Open on Instagram</a>}
                    </div>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

function Side({ data, media, days }: { data: SocialOverview; media: SocialPosts | null; days: number }) {
  const t = data.totals;
  const rows = ['likes', 'comments', 'saves', 'shares', 'replies'].filter(k => typeof t[k] === 'number');
  const big = Math.max(1, ...rows.map(k => t[k]));
  const posts = media?.posts || [];
  const kinds = Object.entries(posts.reduce<Record<string, { n: number; reach: number }>>((acc, p) => {
    const e = acc[p.kind] || (acc[p.kind] = { n: 0, reach: 0 });
    e.n += 1; e.reach += p.metrics.reach || 0;
    return acc;
  }, {}));
  const tags = media?.hashtagStats;
  return (
    <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-1 items-start">
      <div className={`${CARD} p-4`}>
        <h3 className="text-[15px] font-semibold mb-1">Interactions <span className="text-[12px] font-normal text-gray-400">last {days}d</span></h3>
        <p className="text-[26px] font-semibold tabular-nums leading-tight">{typeof t.total_interactions === 'number' ? compact(t.total_interactions) : '-'}</p>
        <div className="mt-3 space-y-2.5">
          {rows.length === 0 && <p className="text-[12.5px] text-gray-400">Instagram shares these once the page has some activity.</p>}
          {rows.map(k => (
            <div key={k}>
              <div className="flex justify-between text-[13px]"><span>{metricLabel(k)}</span><b className="tabular-nums">{compact(t[k])}</b></div>
              <div className="h-1.5 rounded-full bg-black/[0.06] dark:bg-white/10 overflow-hidden">
                <div className="h-full rounded-full bg-sky-500" style={{ width: `${Math.max(3, (t[k] / big) * 100)}%` }} />
              </div>
            </div>
          ))}
        </div>
      </div>
      {(typeof t.profile_visits === 'number' || typeof t.accounts_engaged === 'number') && (
        <div className={`${CARD} p-4 space-y-1.5 text-[13px]`}>
          <h3 className="text-[15px] font-semibold mb-1">Audience</h3>
          {typeof t.accounts_engaged === 'number' && <div className="flex justify-between"><span>Accounts engaged</span><b className="tabular-nums">{compact(t.accounts_engaged)}</b></div>}
          {typeof t.profile_visits === 'number' && <div className="flex justify-between"><span>Profile visits</span><b className="tabular-nums">{compact(t.profile_visits)}</b></div>}
          <div className="flex justify-between"><span>Following</span><b className="tabular-nums">{compact(data.following || 0)}</b></div>
        </div>
      )}
      {kinds.length > 0 && (
        <div className={`${CARD} p-4`}>
          <h3 className="text-[15px] font-semibold mb-2">What you post</h3>
          <div className="space-y-1.5 text-[13px]">
            {kinds.map(([kind, e]) => (
              <div key={kind} className="flex justify-between">
                <span>{POST_KIND_LABELS[kind] || kind} <span className="text-gray-400">× {e.n}</span></span>
                <span className="tabular-nums text-gray-500">avg reach <b className="text-gray-900 dark:text-white">{compact(e.reach / e.n)}</b></span>
              </div>
            ))}
          </div>
        </div>
      )}
      {tags && tags.length > 0 && (
        <div className={`${CARD} p-4`}>
          <h3 className="text-[15px] font-semibold mb-2">Hashtags</h3>
          <div className="flex flex-wrap gap-1.5">
            {tags.slice(0, 10).map(h => (
              <span key={h.tag} className="px-2 py-0.5 rounded-full text-[12px] bg-black/[0.05] dark:bg-white/10 text-gray-600 dark:text-gray-300">
                #{h.tag} <b className="tabular-nums">{h.posts}</b>
              </span>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

export function InstagramBoard({ data, media, days }: { data: SocialOverview; media: SocialPosts | null; days: number }) {
  return (
    <div className="space-y-4">
      <Kpis data={data} days={days} />
      <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_320px] items-start">
        <div className="space-y-4 min-w-0">
          <Trend daily={data.daily} />
          <Overview daily={data.daily} />
          <TopPosts posts={media?.posts || []} days={days} />
          <AllPosts posts={media?.posts || []} />
        </div>
        <Side data={data} media={media} days={days} />
      </div>
    </div>
  );
}
