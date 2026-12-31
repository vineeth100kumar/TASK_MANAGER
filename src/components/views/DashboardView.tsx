import { useState, useEffect, useCallback } from 'react';
import { AnimatePresence } from 'framer-motion';
import { Sun, Sparkles, Check, CalendarCheck, ChevronDown, Moon, Inbox as InboxIcon } from 'lucide-react';
import { api } from '../../services/api';
import { WorkItem, LifeContext } from '../../services/types';
import { useToast } from '../../context/ToastContext';
import { useDataChanges } from '../../hooks/useDataChanges';
import { useCachedState } from '../../hooks/useCachedState';
import { getTodayString } from '../../utils/dateUtils';
import { isOverdue, pickUpNext, totalMinutes, formatMinutes } from '../../utils/taskLists';
import { UpNextCard } from '../common/UpNextCard';
import { QuickAddLine } from '../common/QuickAddLine';
import { ProjectGroups } from '../common/ProjectGroups';
import { HabitTodayCard } from '../habits/HabitViews';
import { countDoneToday, weekActivity } from '../../utils/progress';
import { WeekStrip } from '../common/WeekStrip';
import { useCompletion } from '../../hooks/useCompletion';
import { ProgressRing } from '../common/ProgressRing';
import { CountUp } from '../common/CountUp';
import { Celebrate } from '../common/Celebrate';
import { Fold } from '../common/Fold';
import { TaskRow } from '../common/TaskRow';
import { ReminderPrompt } from '../common/ReminderPrompt';
import { RADAR_ON } from '../../services/radar';
import { RadarBriefCard } from '../radar/RadarBriefCard';
import { HiddenWorkLine } from '../common/HiddenWorkLine';
import { isBirthday, fireConfetti } from '../../utils/birthday';
import { holidayMap, nextHoliday, holidayLabel, useHolidayPref } from '../../utils/holidays';
import { ContentChip, openChip } from '../../services/contentCalendar';
import { GalleryHorizontal, Clapperboard } from 'lucide-react';

interface DashboardViewProps {
  workspaceId: string;
  onSelectTask: (id: string) => void;
  lifeContext?: LifeContext;
  onNavigateView?: (view: string) => void;
  content?: ContentChip[];
}

interface TodayData {
  items: WorkItem[];
  snoozed: WorkItem[];
  habits: any[];
  doneToday: number;
  week: any[];
}

// Today is one list: everything overdue, due today, starting today or starred,
// overdue first, then by priority, then by time. No buckets.
export function DashboardView({ onSelectTask, lifeContext, onNavigateView, content = [] }: DashboardViewProps) {
  const [data, setData] = useCachedState<TodayData | null>(`today-list:${lifeContext || 'all'}`, null);
  const [time, setTime] = useState(new Date());
  const [showSnoozed, setShowSnoozed] = useState(false);
  const { showToast } = useToast();
  const holidayPref = useHolidayPref();

  const load = useCallback(async () => {
    try {
      const [today, habits] = await Promise.all([api.today.list(lifeContext), api.habits.list()]);
      setData({ ...today, habits, doneToday: countDoneToday(lifeContext), week: weekActivity(lifeContext) });
    } catch (e) {
      console.warn('Failed to load Today:', e);
      setData({ items: [], snoozed: [], habits: [], doneToday: 0, week: [] });
    }
  }, [lifeContext, setData]);

  useEffect(() => {
    let day = getTodayString();
    const timer = setInterval(() => {
      setTime(new Date());
      // Left open overnight, Today was still yesterday's.
      if (getTodayString() !== day) { day = getTodayString(); load(); }
    }, 60_000);
    load();
    return () => clearInterval(timer);
  }, [load]);
  useDataChanges(load);

  const { complete: handleComplete, isCompleting, isSaving } = useCompletion(load);

  const handleStar = async (item: WorkItem) => {
    try {
      await api.focus.toggle(item.id);
      if (!item.isFocus && item.isInbox) await api.inbox.clarify(item.id, {});
      load();
    } catch (err: any) {
      showToast(err.message || 'Could not change the star', 'error');
    }
  };

  const handleToggleHabit = async (habitId: string, day: string) => {
    try {
      await api.habits.toggleDay(habitId, day);
      load();
    } catch (err) {
      console.error(err);
    }
  };

  const handleToggleDose = async (habitId: string, day: string, time: string) => {
    try {
      await api.habits.toggleDose(habitId, day, time);
      load();
    } catch (err) {
      console.error(err);
    }
  };

  if (!data) {
    return (
      <div className="max-w-6xl mx-auto space-y-4 md:space-y-6" aria-busy="true" aria-label="Loading Today">
        <div className="skeleton h-44 md:h-56" />
        <div className="skeleton h-72" />
      </div>
    );
  }

  const todayIso = getTodayString();
  const postingToday = content.filter(c => c.dueDate === todayIso).sort((a, b) => a.dueTime.localeCompare(b.dueTime));
  const items = data.items || [];
  const snoozed = data.snoozed || [];
  const overdueCount = items.filter(i => isOverdue(i, todayIso)).length;
  const upNext = pickUpNext(items);
  const rest = upNext ? items.filter(i => i.id !== upNext.id) : items;
  const { minutes, unknown } = totalMinutes(items);

  const doneToday = data.doneToday || 0;
  const remaining = items.length;
  const total = doneToday + remaining;
  const allDone = total > 0 && remaining === 0;

  const hour = time.getHours();
  const birthday = isBirthday(todayIso);
  const greeting = birthday ? 'Happy birthday, Vineeth' : allDone ? 'All done for today' : hour < 12 ? 'Good morning' : hour < 17 ? 'Good afternoon' : 'Good evening';

  const daySummary = (() => {
    if (birthday) return remaining === 0 ? 'Nothing due today. Sage wishes you a very good year ahead.' : `${remaining} ${remaining === 1 ? 'thing' : 'things'} for today. Sage wishes you a very good year ahead.`;
    if (allDone) return `You finished ${doneToday} ${doneToday === 1 ? 'thing' : 'things'} today. Enjoy the rest of it.`;
    if (remaining === 0) return 'Nothing due today. Pick something from the Inbox when you are ready.';
    if (doneToday > 0) return remaining === 1 ? `${doneToday} done. Just one to go.` : `${doneToday} done, ${remaining} to go.`;
    return `${remaining} ${remaining === 1 ? 'thing' : 'things'} for today${overdueCount ? `, ${overdueCount} overdue` : ''}. Start at the top.`;
  })();


  return (
    <div className="max-w-4xl mx-auto space-y-4 md:space-y-6 pb-20 font-sans stagger">

      {/* Greeting and today's progress */}
      <div className={`hero ${lifeContext === 'personal' ? 'hero-personal' : ''} px-5 py-4 md:p-8 rounded-3xl`}
        style={allDone ? { '--hero-a': 'rgb(16 185 129 / 0.24)', '--hero-b': 'rgb(20 184 166 / 0.12)' } as React.CSSProperties : undefined}>
        <div className="flex items-center justify-between gap-5">
          <div className="flex-1 min-w-0">
            <div className="eyebrow text-gray-500 dark:text-gray-400 mb-1.5 md:mb-3">
              {lifeContext === 'personal' ? <Sun size={14} className="text-orange-500"/> : <Sparkles size={14} className="text-blue-500"/>}
              <span>{time.toLocaleDateString('en-US', { weekday: 'long', month: 'long', day: 'numeric' })}</span>
            </div>
            <h1 className="text-display text-[26px] md:text-[44px] lg:text-[52px] font-semibold leading-[1.05] pb-1">
              {greeting}
              {birthday && (
                <button type="button" onClick={() => fireConfetti(true)} className="ml-2 align-middle hover:scale-110 active:scale-95 transition-transform" aria-label="Celebrate" title="Tap me">🎂</button>
              )}
            </h1>
            <p className="text-[14.5px] md:text-[15px] text-gray-500 dark:text-gray-400 mt-1 md:mt-1.5">{daySummary}</p>
            {/* India holidays: today's, or the next one within two weeks. A note, not a task. */}
            {(() => {
              const todays = holidayMap(holidayPref).get(todayIso) || [];
              const next = todays.length ? null : nextHoliday(todayIso, holidayPref, 14);
              if (!todays.length && !next) return null;
              const days = next ? Math.round((new Date(`${next.date}T00:00`).getTime() - new Date(`${todayIso}T00:00`).getTime()) / 86_400_000) : 0;
              return (
                <p className="mt-2 flex flex-wrap items-center gap-x-1.5 text-[12.5px] md:text-[13px] text-gray-500 dark:text-gray-400" data-testid="holiday-line">
                  <span aria-hidden className="w-1.5 h-1.5 rounded-full bg-rose-500" />
                  {todays.length ? (
                    <><span className="font-semibold text-gray-800 dark:text-gray-200">{todays.map(h => h.name).join(' · ')}</span><span>today, {holidayLabel(todays[0]).toLowerCase()}{todays[0].moonSighting ? ' (subject to moon sighting)' : ''}</span></>
                  ) : next && (
                    <><span className="max-sm:hidden">Next holiday:</span><span className="font-semibold text-gray-800 dark:text-gray-200">{next.name}</span><span>{days === 1 ? 'tomorrow' : `${new Date(`${next.date}T00:00`).toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' })}, in ${days} days`}{next.type === 'restricted' ? ' (restricted)' : ''}</span></>
                  )}
                </p>
              );
            })()}
            {/* Weekend: the weekly review is one tap away. */}
            {(time.getDay() === 0 || time.getDay() === 6) && (
              <button onClick={() => window.dispatchEvent(new CustomEvent('sage:ritual', { detail: 'weekly' }))}
                className="mt-2 max-md:py-2 text-[13px] font-semibold text-blue-600 dark:text-blue-400 hover:underline">
                Do the weekly review
              </button>
            )}
            {data.week?.length > 0 && total > 0 && <div className="mt-3 md:mt-4"><WeekStrip days={data.week} /></div>}
          </div>

          {total > 0 && (
            <div className="relative shrink-0 flex items-center justify-center">
              <div className="md:hidden"><ProgressRing done={doneToday} total={total} size={64} stroke={6} tone={lifeContext === 'personal' ? 'personal' : 'work'} /></div>
              <div className="hidden md:block"><ProgressRing done={doneToday} total={total} size={112} stroke={9} tone={lifeContext === 'personal' ? 'personal' : 'work'} /></div>
              <div className="absolute inset-0 flex flex-col items-center justify-center leading-none">
                {allDone ? (
                  <Celebrate distance={46}><Check className="text-emerald-500 w-6 h-6 md:w-9 md:h-9" strokeWidth={3} /></Celebrate>
                ) : (
                  <>
                    <span className="text-[17px] md:text-[28px] font-semibold tracking-tight tabular-nums text-gray-900 dark:text-white"><CountUp value={doneToday} from={0} /><span className="text-gray-400 font-normal">/{total}</span></span>
                    <span className="hidden md:block text-[11px] font-medium text-gray-400 mt-1">done</span>
                  </>
                )}
              </div>
            </div>
          )}
        </div>

      </div>

      <QuickAddLine lifeContext={lifeContext} onAdded={load} />

      <ReminderPrompt />

      {/* Chill mode: work is out of sight, never lost. */}
      <HiddenWorkLine scope="today" />

      {/* Up next: the one thing to do now. Not shown when nothing is waiting. */}
      {upNext && (
        <UpNextCard
          item={upNext} completing={isCompleting(upNext.id)} saving={isSaving(upNext.id)}
          onComplete={() => handleComplete(upNext)} onOpen={() => onSelectTask(upNext.id)} onChanged={load}
        />
      )}

      {/* The one list */}
      {(rest.length > 0 || snoozed.length > 0 || !upNext) && (
      <section className="relative has-[[aria-expanded=true]]:z-30 surface p-4 md:p-6 rounded-3xl border border-black/5 dark:border-white/5 space-y-3" aria-label="Today's tasks">
        {(rest.length > 0 || upNext) && (
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <CalendarCheck size={18} className="text-blue-500" />
            <h3 className="font-semibold text-[15px] tracking-tight text-gray-900 dark:text-white">{upNext ? 'Then' : 'Today'}</h3>
            <span className="text-[12px] font-semibold text-gray-400 tabular-nums">{rest.length}</span>
          </div>
          {minutes > 0 && (
            <span className="text-[12px] text-gray-400" title={unknown ? `${unknown} without an estimate` : undefined}>
              {unknown ? 'At least' : 'About'} {formatMinutes(minutes)}
            </span>
          )}
        </div>
        )}

        {rest.length === 0 && !upNext ? (
          /* Day finished: the hero celebrates, so this stays one quiet line. */
          <div className={`flex flex-col items-center text-center gap-2 ${allDone ? '' : 'py-6'}`}>
            {!allDone && (
              <>
                <div className="float-soft w-11 h-11 rounded-full bg-gray-100 dark:bg-white/5 text-gray-400 flex items-center justify-center"><CalendarCheck size={20} /></div>
                <p className="text-[14px] font-semibold text-gray-900 dark:text-white">Nothing due today</p>
              </>
            )}
            {onNavigateView && (
              <button onClick={() => onNavigateView('inbox')} className="max-md:min-h-10 text-[13px] text-blue-600 dark:text-blue-400 font-semibold hover:underline flex items-center gap-1.5">
                <InboxIcon size={13} /> See all tasks in the Inbox
              </button>
            )}
          </div>
        ) : (
          <div className="stagger -mb-2">
            <AnimatePresence initial={false}>
              <ProjectGroups items={rest}>
                {(item, grouped) => (
                  <Fold key={item.id}>
                    <TaskRow
                      item={item} today={todayIso} combined={!lifeContext} hideHome={grouped}
                      completing={isCompleting(item.id)} saving={isSaving(item.id)}
                      onComplete={() => handleComplete(item)} onOpen={() => onSelectTask(item.id)}
                      onStar={() => handleStar(item)} onSnoozed={load}
                    />
                  </Fold>
                )}
              </ProjectGroups>
            </AnimatePresence>
          </div>
        )}

        {/* Snoozed items for today stay one tap away instead of vanishing. */}
        {snoozed.length > 0 && (
          <div className="pt-1">
            <button onClick={() => setShowSnoozed(s => !s)} className="flex items-center gap-1.5 max-md:min-h-10 text-[12.5px] font-semibold text-gray-400 hover:text-gray-600 dark:hover:text-gray-300" aria-expanded={showSnoozed}>
              <Moon size={13} /> {snoozed.length} snoozed for later
              <ChevronDown size={13} className={`transition-transform ${showSnoozed ? 'rotate-180' : ''}`} />
            </button>
            {showSnoozed && (
              <div className="mt-2 space-y-2">
                {snoozed.map(item => (
                  <TaskRow
                    key={item.id} item={item} today={todayIso} combined={!lifeContext}
                    completing={isCompleting(item.id)} saving={isSaving(item.id)}
                    onComplete={() => handleComplete(item)} onOpen={() => onSelectTask(item.id)}
                    onStar={() => handleStar(item)} onSnoozed={load}
                  />
                ))}
              </div>
            )}
          </div>
        )}
      </section>
      )}

      {/* Posting today: scheduled posts and reels, so content sits with the day's work. */}
      {postingToday.length > 0 && (
        <section>
          <p className="eyebrow text-gray-400 mb-2 px-1">Posting today</p>
          <div className="space-y-2">
            {postingToday.map(c => {
              const Icon = c.contentKind === 'post' ? GalleryHorizontal : Clapperboard;
              return (
                <button key={c.id} type="button" onClick={() => openChip(c)}
                  className={`w-full surface-item is-interactive rounded-2xl px-4 py-3 flex items-center gap-3 text-left ${c.posted ? 'opacity-50' : ''}`}>
                  <Icon size={16} className={c.contentKind === 'post' ? 'text-pink-500 shrink-0' : 'text-rose-500 shrink-0'} />
                  <span className={`flex-1 min-w-0 truncate text-[14px] font-semibold ${c.posted ? 'line-through text-gray-400' : 'text-gray-900 dark:text-white'}`}>{c.title}</span>
                  <span className="text-[12px] font-medium text-gray-400 tabular-nums shrink-0">{c.posted ? 'posted' : c.dueTime}</span>
                </button>
              );
            })}
          </div>
        </section>
      )}

      {/* Habits: a fresh entry each day, so a missed day shows as missed instead of carrying over. */}
      {lifeContext !== 'work' && data.habits?.length > 0 && (
        <HabitTodayCard habits={data.habits} today={todayIso} onToggle={handleToggleHabit} onToggleDose={handleToggleDose} />
      )}

      {/* Radar brief: opt-in in Settings > Radar, and work only. */}
      {RADAR_ON && lifeContext !== 'personal' && onNavigateView && <RadarBriefCard onOpen={() => onNavigateView('radar')} />}
    </div>
  );
}
