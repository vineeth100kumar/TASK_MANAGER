
import { useEffect, useState } from 'react';
import { Search } from 'lucide-react';
import { api } from '../../services/api';
import { useDataChanges } from '../../hooks/useDataChanges';
import { Select } from './Select';

interface FilterBarProps {
  filters: any;
  setFilters: (filters: any) => void;
  entityTypeCounts?: Record<string, number>;
}

export function FilterBar({ filters, setFilters, entityTypeCounts = {} }: FilterBarProps) {
  const [tags, setTags] = useState<{ tag: string; count: number }[]>([]);
  const loadTags = () => { api.workItems.allTags().then(setTags).catch(() => {}); };
  useEffect(loadTags, []);
  useDataChanges(loadTags);
  const currentTag = filters.tag || '';
  const currentType = filters.entityType || 'all';
  const currentPriority = filters.priority || 'all';
  const currentStatus = filters.status || 'all';

  const types = [
    { id: 'all', label: 'All Items' },
    { id: 'task', label: 'Tasks' },
    { id: 'event', label: 'Events' },
    { id: 'reminder', label: 'Reminders' },
    { id: 'milestone', label: 'Milestones' }
  ];

  const priorities = [
    { id: 'all', label: 'All Priorities' },
    { id: 'urgent', label: 'Urgent 🔥' },
    { id: 'high', label: 'High' },
    { id: 'medium', label: 'Medium' },
    { id: 'low', label: 'Low' }
  ];

  const statuses = [
    { id: 'all', label: 'All Status' },
    { id: 'open', label: 'Open' },
    { id: 'done', label: 'Completed' }
  ];

  // A filter that is narrowing the list is tinted, so a short list explains itself.
  const pick = (on: boolean) => `px-3 py-2 max-md:min-h-10 rounded-xl border outline-none cursor-pointer focus:ring-2 focus:ring-blue-500 font-semibold transition-colors ${on
    ? 'bg-blue-50 dark:bg-blue-500/15 border-blue-200 dark:border-blue-400/25 text-blue-700 dark:text-blue-300'
    : 'bg-gray-100 dark:bg-white/5 border-transparent dark:border-white/5 text-gray-700 dark:text-gray-300'}`;

  return (
    <div className="flex flex-wrap items-center gap-2 mb-6 text-xs font-semibold">
      {/* The search box in the top bar is hidden on phones, so it sits here instead. */}
      <div className="md:hidden basis-full"><label className="field !flex items-center gap-2 !min-h-11">
        <Search size={16} className="text-gray-400 shrink-0" />
        <input type="search" value={filters.search || ''} onChange={e => setFilters({ ...filters, search: e.target.value })}
          placeholder="Search items" aria-label="Search items" className="flex-1 min-w-0 bg-transparent outline-none text-[16px] font-medium" />
      </label></div>

      {/* Type Selector Pills */}
      <div className="flex items-center gap-1 bg-gray-100 dark:bg-white/5 p-1 rounded-xl max-w-full overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
        {types.map(t => (
          <button key={t.id} onClick={() => setFilters({ ...filters, entityType: t.id })}
            className={`px-3 py-1.5 max-md:min-h-9 rounded-lg whitespace-nowrap shrink-0 transition-all ${currentType === t.id ? 'bg-white dark:bg-[#2c2c2e] text-gray-900 dark:text-white shadow-sm font-bold' : 'text-gray-500 hover:text-gray-900 dark:hover:text-white'}`}>
            {t.label}
            {entityTypeCounts.all != null && <span className="ml-1.5 tabular-nums opacity-60">{entityTypeCounts[t.id] || 0}</span>}
          </button>
        ))}
      </div>

      {/* Priority Dropdown Filter */}
      <Select value={currentPriority} onChange={v => setFilters({ ...filters, priority: v })}
        className={pick(currentPriority !== 'all')}>
        {priorities.map(p => <option key={p.id} value={p.id} className="text-gray-900">{p.label}</option>)}
      </Select>

      {/* Status Dropdown Filter */}
      <Select value={currentStatus} onChange={v => setFilters({ ...filters, status: v })}
        className={pick(currentStatus !== 'all')}>
        {statuses.map(s => <option key={s.id} value={s.id} className="text-gray-900">{s.label}</option>)}
      </Select>

      {/* Tag filter: only once some item has a tag */}
      {(tags.length > 0 || currentTag) && (
        <Select value={currentTag} onChange={v => setFilters({ ...filters, tag: v })} aria-label="Filter by tag"
          className={pick(!!currentTag)}>
          <option value="" className="text-gray-900">All tags</option>
          {currentTag && !tags.some(t => t.tag === currentTag) && <option value={currentTag} className="text-gray-900">#{currentTag}</option>}
          {tags.map(t => <option key={t.tag} value={t.tag} className="text-gray-900">#{t.tag} ({t.count})</option>)}
        </Select>
      )}

      {/* Reset filters if any active */}
      {(currentType !== 'all' || currentPriority !== 'all' || currentStatus !== 'all' || currentTag || filters.search) && (
        <button onClick={() => setFilters({ search: '', entityType: 'all', priority: 'all', status: 'all', tag: '' })}
          className="text-blue-600 dark:text-blue-400 font-bold px-2 py-1 hover:underline">
          Reset Filters
        </button>
      )}
    </div>
  );
}
