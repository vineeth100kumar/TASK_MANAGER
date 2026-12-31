import { useState } from 'react';
import { Plus } from 'lucide-react';
import { api } from '../../services/api';
import { LifeContext } from '../../services/types';
import { parseQuickAdd, formatShortDate } from '../../utils/quickAddParser';
import { useToast } from '../../context/ToastContext';

interface Props { lifeContext?: LifeContext; onAdded: () => void }

// Add in one line: "call mum tomorrow 6pm !high" saves straight to the Inbox.
// The full form is still one keypress away (N).
export function QuickAddLine({ lifeContext, onAdded }: Props) {
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const { showToast } = useToast();
  const parsed = text.trim() ? parseQuickAdd(text) : null;
  const hint = parsed && [parsed.date && (parsed.dateLabel || formatShortDate(parsed.date)), parsed.time, parsed.priority, parsed.durationMinutes && `${parsed.durationMinutes}m`].filter(Boolean).join(' · ');

  const save = async () => {
    if (!parsed || busy) return;
    setBusy(true);
    try {
      await api.workItems.create({
        title: parsed.title,
        entityType: parsed.entityType as any,
        priority: (parsed.priority || 'medium') as any,
        dueDate: parsed.date,
        dueTime: parsed.date ? parsed.time : null,
        labels: parsed.tags,
        location: parsed.location,
        repeatRule: parsed.repeatRule,
        estimatedMinutes: parsed.durationMinutes,
        lifeContext: lifeContext === 'personal' ? 'personal' : 'work',
        isInbox: true,
        status: 'todo',
      } as any);
      setText('');
      showToast(`Added "${parsed.title}"`);
      onAdded();
    } catch (e: any) {
      showToast(e.message || 'Could not add', 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={e => { e.preventDefault(); save(); }} className="group surface-item rounded-2xl flex flex-wrap items-center gap-x-2 gap-y-1 px-4 py-3 focus-within:border-blue-500/50 focus-within:ring-4 focus-within:ring-blue-500/10">
      <Plus size={16} className="text-gray-400 group-focus-within:text-blue-600 dark:group-focus-within:text-blue-400 group-focus-within:rotate-90 transition-[color,transform] duration-300 shrink-0" />
      <input value={text} onChange={e => setText(e.target.value)} disabled={busy}
        placeholder="Add a task, like “call mum 6pm”"
        aria-label="Add a task in one line"
        onKeyDown={e => e.stopPropagation()}
        className="flex-1 min-w-0 bg-transparent outline-none text-[14px] max-md:text-[16px] text-gray-900 dark:text-white placeholder:text-gray-400" />
      {/* What Sage understood, on its own line on a phone. */}
      {hint && <span key={hint} className="count-badge max-sm:order-last max-sm:basis-full max-sm:pl-6 text-[12px] font-medium text-blue-600 dark:text-blue-400 shrink-0">{hint}</span>}
      {parsed && <button type="submit" disabled={busy} className="tap shrink-0 text-[12px] font-semibold px-2.5 py-1 rounded-lg bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-60">Add</button>}
    </form>
  );
}
