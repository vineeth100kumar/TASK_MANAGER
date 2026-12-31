import { useEffect, useRef } from 'react';
import { Flag, Calendar as CalendarIcon, CheckCircle2, Circle, Clock, MapPin, Bell, ChevronRight, Target } from 'lucide-react';
import { PRIORITIES } from '../../services/constants';
import { parseDateString, getTodayString } from '../../utils/dateUtils';
import { formatClock } from '../../utils/reminders';
import { dayOf } from '../../services/items';
import { holidayMap, useHolidayPref } from '../../utils/holidays';
import { HolidayTag } from '../common/HolidayTag';

interface TimelineViewProps {
  tasks: any[];
  onSelect: (id: string) => void;
}

export function TimelineView({ tasks, onSelect }: TimelineViewProps) {
  const milestones = tasks.filter(t => t.entityType === 'milestone');
  
  // Group all items with dates chronologically
  const todayStr = getTodayString();

  // The same day Calendar uses (items.ts), so the two never disagree.
  const getItemDate = (t: any): string | null => dayOf(t);

  // Group items by date
  const dateMap = new Map<string, any[]>();
  const undatedItems: any[] = [];

  tasks.forEach(t => {
    const d = getItemDate(t);
    if (d) {
      if (!dateMap.has(d)) dateMap.set(d, []);
      dateMap.get(d)!.push(t);
    } else {
      undatedItems.push(t);
    }
  });

  const sortedDates = Array.from(dateMap.keys()).sort();
  // India holidays label the days that already have items (read-only, utils/holidays.ts).
  const holidays = holidayMap(useHolidayPref());

  // Open at today (or the next day with something on it), not at the oldest
  // finished work. Older days stay above, one scroll away.
  const anchorDate = sortedDates.find(d => d >= todayStr) || null;
  const anchorRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (anchorDate && anchorDate !== sortedDates[0]) anchorRef.current?.scrollIntoView({ block: 'start' });
    // Only when the view opens: later edits must not move the page.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const formatDateHeader = (dStr: string) => {
    const d = parseDateString(dStr) || new Date();
    const isToday = dStr === todayStr;
    const isPast = dStr < todayStr;
    const dayName = isToday ? 'Today' : d.toLocaleDateString('en-US', { weekday: 'short' });
    const fullDate = d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: d.getFullYear() !== new Date().getFullYear() ? 'numeric' : undefined });
    
    return { dayName, fullDate, isToday, isPast };
  };

  return (
    <div className="max-w-5xl mx-auto space-y-8 pb-32">
      
      {/* Key Milestones Ribbon */}
      {milestones.length > 0 && (
        <div className="hero p-6 rounded-3xl">
          <div className="flex items-center gap-2 mb-4">
            <Target size={18} className="text-blue-600 dark:text-blue-400" />
            <h3 className="font-bold text-[15px] text-gray-900 dark:text-white">Milestones & Key Checkpoints</h3>
            <span className="text-xs bg-blue-100 dark:bg-blue-900/40 text-blue-700 dark:text-blue-300 font-bold px-2.5 py-0.5 rounded-full ml-auto">
              {milestones.filter(m => m.status === 'done').length}/{milestones.length} Reached
            </span>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-3.5">
            {milestones.map(m => {
              const isReached = m.status === 'done';
              const targetDate = m.dueDate || m.startDate;
              return (
                <div key={m.id} onClick={() => onSelect(m.id)}
                  className={`p-4 rounded-2xl border transition-all cursor-pointer ${isReached ? 'bg-emerald-50 dark:bg-emerald-950/20 border-emerald-200 dark:border-emerald-800/40' : 'bg-white dark:bg-[#2c2c2e] border-black/5 dark:border-white/5 hover:border-blue-300 dark:hover:border-blue-500/40 shadow-sm'}`}>
                  <div className="flex items-start justify-between gap-2 mb-1.5">
                    <span className="text-[11px] font-semibold text-gray-400 uppercase">{m.key}</span>
                    <span className={`text-[11px] font-semibold px-2 py-0.5 rounded-md ${isReached ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-900/40 dark:text-emerald-300' : 'bg-blue-100 text-blue-700 dark:bg-blue-900/40 dark:text-blue-300'}`}>
                      {isReached ? 'Achieved ✓' : targetDate ? new Date(targetDate + 'T00:00:00').toLocaleDateString('en-US', { month: 'short', day: 'numeric' }) : 'Upcoming'}
                    </span>
                  </div>
                  <h4 className={`font-semibold text-[14px] leading-snug ${isReached ? 'text-emerald-900 dark:text-emerald-200 line-through' : 'text-gray-900 dark:text-white'}`}>
                    {m.title}
                  </h4>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Chronological Stream */}
      <div className="space-y-6">
        <h3 className="text-xl font-bold flex items-center gap-2 px-2 text-gray-900 dark:text-white">
          <Clock size={20} className="text-blue-500" />
          Timeline
        </h3>

        <div className="stagger relative pl-6 sm:pl-8 border-l-2 border-gray-200 dark:border-gray-800 space-y-8 ml-3 sm:ml-4">
          {sortedDates.map(dateStr => {
            const { dayName, fullDate, isToday, isPast } = formatDateHeader(dateStr);
            const items = dateMap.get(dateStr) || [];

            return (
              <div key={dateStr} ref={dateStr === anchorDate ? anchorRef : undefined} className="relative group scroll-mt-24">
                {/* Date Node */}
                <div className={`absolute -left-[31px] sm:-left-[39px] top-0 w-6 h-6 rounded-full border-4 border-white dark:border-[#0a0a0b] flex items-center justify-center ${isToday ? 'today-pulse bg-blue-600 ring-4 ring-blue-500/20' : isPast ? 'bg-gray-300 dark:bg-gray-700' : 'bg-gray-400 dark:bg-gray-600'}`} />

                <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 mb-3">
                  <span className={`text-[15px] font-bold ${isToday ? 'text-blue-600 dark:text-blue-400' : 'text-gray-900 dark:text-white'}`}>
                    {dayName}
                  </span>
                  <span className="text-[13px] font-semibold text-gray-400">
                    {fullDate}
                  </span>
                  {(holidays.get(dateStr) || []).map(h => <HolidayTag key={h.name} holiday={h} size="xs" className="self-center" />)}
                  {isToday && (
                    <span className="bg-blue-600 text-white text-[11px] font-semibold px-2 py-0.5 rounded-full uppercase tracking-wider">
                      Today
                    </span>
                  )}
                </div>

                <div className="space-y-2.5">
                  {items.map(item => {
                    const isDone = item.status === 'done';
                    return (
                      <div key={item.id} onClick={() => onSelect(item.id)}
                        className={`p-4 max-md:p-3 rounded-2xl bg-white dark:bg-[#1c1c1e] border border-black/5 dark:border-white/5 hover:border-blue-200 dark:hover:border-white/20 shadow-sm cursor-pointer transition-all flex items-center justify-between gap-4 max-md:gap-2 group/card`}>
                        
                        <div className="flex items-center gap-3.5 min-w-0">
                          <div className="shrink-0 text-gray-400">
                            {item.entityType === 'event' ? (
                              <div className="w-8 h-8 rounded-xl bg-purple-100 dark:bg-purple-900/30 text-purple-600 dark:text-purple-400 flex items-center justify-center">
                                <CalendarIcon size={16} />
                              </div>
                            ) : item.entityType === 'reminder' ? (
                              <div className="w-8 h-8 rounded-xl bg-emerald-100 dark:bg-emerald-900/30 text-emerald-600 dark:text-emerald-400 flex items-center justify-center">
                                <Bell size={16} />
                              </div>
                            ) : item.entityType === 'milestone' ? (
                              <div className="w-8 h-8 rounded-xl bg-blue-100 dark:bg-blue-900/30 text-blue-600 dark:text-blue-400 flex items-center justify-center">
                                <Flag size={16} />
                              </div>
                            ) : (
                              <div className={`w-8 h-8 rounded-xl flex items-center justify-center ${isDone ? 'bg-emerald-100 text-emerald-600 dark:bg-emerald-900/30 dark:text-emerald-400' : 'bg-gray-100 dark:bg-white/5 text-gray-400'}`}>
                                {isDone ? <CheckCircle2 size={18} /> : <Circle size={18} />}
                              </div>
                            )}
                          </div>

                          <div className="min-w-0">
                            <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 mb-0.5">
                              <span className="text-[11px] font-semibold text-gray-400 uppercase">{item.key}</span>
                              {item.project?.name && <span className="text-[11px] font-semibold text-gray-400 bg-gray-100 dark:bg-white/5 px-2 py-0.2 rounded">{item.project.name}</span>}
                              {item.area?.name && <span className="text-[11px] font-semibold text-orange-600 dark:text-orange-400 bg-orange-50 dark:bg-orange-950/30 px-2 py-0.2 rounded">{item.area.name}</span>}
                            </div>
                            <h4 className={`text-[15px] max-md:text-[14px] leading-snug font-semibold break-words line-clamp-2 md:line-clamp-1 ${isDone ? 'text-gray-400 line-through' : 'text-gray-900 dark:text-white'}`}>
                              {item.title}
                            </h4>
                          </div>
                        </div>

                        <div className="flex items-center gap-3 shrink-0">
                          {item.location && (
                            <span className="hidden md:flex items-center gap-1 text-xs text-gray-400 font-medium">
                              <MapPin size={12} /> {item.location}
                            </span>
                          )}
                          {item.startAt && (
                            <span className="text-xs font-semibold text-purple-600 dark:text-purple-400">
                              {formatClock(item.startAt)}
                            </span>
                          )}
                          {item.remindAt && (
                            <span className="text-xs font-semibold text-emerald-600 dark:text-emerald-400">
                              {formatClock(item.remindAt)}
                            </span>
                          )}
                          {item.priority && item.entityType === 'task' && (
                            <Flag size={14} className={(PRIORITIES as any)[item.priority]?.color} />
                          )}
                          <ChevronRight size={16} className="max-md:hidden text-gray-300 dark:text-gray-600 group-hover/card:translate-x-0.5 transition-transform" />
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            );
          })}

          {sortedDates.length === 0 && (
            <div className="py-10 px-6 flex flex-col items-center text-center">
              <div className="float-soft w-14 h-14 mb-3 rounded-full bg-gray-100 dark:bg-white/5 flex items-center justify-center text-gray-400"><Clock size={24} /></div>
              <p className="font-semibold text-[15px] text-gray-900 dark:text-white">Nothing scheduled yet</p>
              <p className="mt-1 max-w-[18rem] text-[13px] text-gray-500">Give a task a due date to see it here.</p>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
