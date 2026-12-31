import { Star } from 'lucide-react';
import { api } from '../../services/api';
import { normalizeDoses } from '../../utils/doses';
import { DoseChips } from './DoseChips';
import { WorkItem } from '../../services/types';
import { formatDateRange } from '../../utils/dateUtils';
import { withTime, formatClock } from '../../utils/reminders';
import { formatMinutes, isOverdue, isSnoozedNow, planDay } from '../../utils/taskLists';
import { CompleteButton } from './CompleteButton';
import { ContextTag } from './ContextTag';
import { SnoozeMenu } from './SnoozeMenu';

const PRIORITY_STYLE: Record<string, { bar: string; label: string; text: string }> = {
  urgent: { bar: 'bg-red-500', label: 'Urgent', text: 'text-red-600 dark:text-red-400' },
  high: { bar: 'bg-orange-500', label: 'High', text: 'text-gray-600 dark:text-gray-300' },
  medium: { bar: 'bg-gray-200 dark:bg-white/10', label: '', text: '' },
  low: { bar: 'bg-gray-200 dark:bg-white/10', label: 'Low', text: 'text-gray-400' }
};

const KIND: Record<string, string> = { reminder: 'Reminder', event: 'Event', milestone: 'Milestone' };

function whenLabel(item: WorkItem, today: string): string | null {
  if (item.startAt && planDay(item) === today) return formatClock(item.startAt);
  if (item.dueDate) return withTime(formatDateRange(null, item.dueDate, item.status === 'done'), item.dueTime);
  if (item.startAt) return formatDateRange(item.startAt, null);
  if (item.startDate) return formatDateRange(item.startDate, null);
  return null;
}

function snoozeLabel(iso: string): string {
  const d = new Date(iso);
  const sameDay = d.toDateString() === new Date().toDateString();
  const day = sameDay ? '' : d.toLocaleDateString('en-US', { weekday: 'short' }) + ' ';
  return `Snoozed till ${day}${d.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' }).toLowerCase()}`;
}

interface TaskRowProps {
  item: WorkItem;
  today: string;
  combined: boolean;          // show the Personal tag (All view)
  completing: boolean;
  saving: boolean;
  onComplete: () => void;
  onOpen: () => void;
  onStar: () => void;
  onSnoozed: () => void;
  extra?: React.ReactNode;    // e.g. a Clarify button in the Inbox
  hideHome?: boolean;         // under a project header, the project name is already shown
}

// One task, the same everywhere: tick, priority stripe, title, then where it
// belongs and when it's due on one quiet line.
export function TaskRow({ item, today, combined, completing, saving, onComplete, onOpen, onStar, onSnoozed, extra, hideHome }: TaskRowProps) {
  const p = PRIORITY_STYLE[item.priority] || PRIORITY_STYLE.medium;
  const overdue = isOverdue(item, today);
  const when = whenLabel(item, today);
  const home = hideHome ? null : (item.project?.name || item.area?.name || null);
  const mins = item.estimatedMinutes ? formatMinutes(item.estimatedMinutes) : null;
  const snoozed = isSnoozedNow(item);
  const doses = normalizeDoses(item.doseTimes);

  return (
    <div className={`relative has-[[aria-expanded=true]]:z-30 pl-4 pr-3 py-3 rounded-2xl surface-item is-interactive flex items-center gap-3 group ${completing ? 'is-completing' : ''} ${snoozed ? 'opacity-70' : ''}`}>
      <span className={`absolute left-1.5 top-3 bottom-3 w-1 rounded-full ${p.bar}`} aria-hidden />
      <CompleteButton checked={completing} saving={saving} onComplete={onComplete} />
      <div className="min-w-0 flex-1 cursor-pointer" onClick={onOpen}>
        <p className="row-title font-semibold text-[13.5px] max-md:text-[15px] max-md:leading-snug text-gray-900 dark:text-white max-md:line-clamp-2 md:truncate">{item.title || 'Untitled'}</p>
        <div className="meta-line flex items-center flex-wrap gap-y-0.5 mt-0.5 text-[11.5px] font-medium text-gray-500 dark:text-gray-400">
          {/* One quiet line: colour is kept for urgent and late; a status is a small dot and a word. */}
          {p.label && <span className={`meta-part font-semibold ${p.text}`}>{p.label}</span>}
          {when && <span className={`meta-part ${overdue ? 'text-red-500 font-semibold' : ''}`}>{when}</span>}
          {home && <span className="meta-part">{home}</span>}
          {mins && <span className="meta-part">{mins}</span>}
          {KIND[item.entityType] && <span className="meta-part">{KIND[item.entityType]}</span>}
          {item.status === 'in_progress' && <span className="meta-part meta-status text-gray-600 dark:text-gray-300"><i className="bg-blue-500" aria-hidden />In progress</span>}
          {item.waitingFor?.who ? <span className="meta-part meta-status text-gray-600 dark:text-gray-300"><i className="bg-purple-500" aria-hidden />Waiting on {item.waitingFor.who}</span>
            : item.status === 'blocked' && <span className="meta-part meta-status text-gray-600 dark:text-gray-300"><i className="bg-purple-500" aria-hidden />Blocked</span>}
          {snoozed && item.snoozedUntil && <span className="meta-part meta-status text-gray-600 dark:text-gray-300"><i className="bg-amber-500" aria-hidden />{snoozeLabel(item.snoozedUntil)}</span>}
          <ContextTag item={item} combined={combined} />
        </div>
        {doses.length > 1 && (
          <DoseChips className="mt-1.5" times={doses} ticked={item.dosesDone} label={item.title || 'Task'}
            onToggle={async t => { await api.workItems.toggleDose(item.id, t); onSnoozed(); }} />
        )}
      </div>
      {extra}
      <button
        onClick={(e) => { e.stopPropagation(); onStar(); }}
        className={`tap p-1.5 max-md:-mr-1 rounded-lg shrink-0 transition-colors ${item.isFocus ? 'text-amber-500' : 'text-gray-400 dark:text-gray-500 hover:text-amber-500 md:opacity-0 md:group-hover:opacity-100 focus-visible:opacity-100'}`}
        title={item.isFocus ? 'Starred (Focus). Tap to unstar' : 'Star to keep it on Today'}
        aria-label={item.isFocus ? 'Unstar' : 'Star'}
        aria-pressed={!!item.isFocus}
      >
        <Star key={String(!!item.isFocus)} size={16} className={item.isFocus ? 'fill-current count-badge' : ''} />
      </button>
      {/* Always there (a hover-only clock was invisible on phones), but faint on desktop until the row is pointed at. */}
      <SnoozeMenu itemId={item.id} onSnoozed={onSnoozed} className="shrink-0 transition-opacity md:opacity-40 md:group-hover:opacity-100 focus-within:opacity-100 has-[[aria-expanded=true]]:opacity-100" />
    </div>
  );
}
