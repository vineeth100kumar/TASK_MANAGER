// ContentHub - one home for content: a project filter and the one Add button over a tab bar
// (Dashboard, Posts, Reels). The Dashboard is the numbers and the calendar in one view; Posts
// and Reels stay for opening and editing what was made. Everything below follows the filter.
import { useMemo } from 'react';
import { LayoutDashboard, GalleryHorizontal, Clapperboard, Plus } from 'lucide-react';
import { api } from '../../services/api';
import type { Project } from '../../services/types';
import { NO_PROJECT, scopeProjectId, sideOfProject, type ContentSide } from '../../services/contentPieces';
import { openAddContent } from '../content/AddContent';
import { Select } from '../common/Select';
import { PostsView, ReelsView } from './lazyViews';
import { ContentDashboard } from './ContentDashboard';

type Tab = 'contentweek' | 'posts' | 'reels';

const ALL_TABS: { id: Tab; label: string; icon: typeof LayoutDashboard }[] = [
  { id: 'contentweek', label: 'Dashboard', icon: LayoutDashboard },
  { id: 'posts', label: 'Posts', icon: GalleryHorizontal },
  { id: 'reels', label: 'Reels', icon: Clapperboard },
];

interface Props {
  tab: Tab;
  onTab: (t: Tab) => void;
  /** '' is every project, NO_PROJECT is none, otherwise a project id. */
  scope: string;
  onScope: (scope: string) => void;
  /** Personal or commercial content. Commercial makes posts only. */
  side: ContentSide;
  onSide: (side: ContentSide) => void;
  postsFocus: { postId?: string; newPost?: boolean; nonce: number } | null;
  reelsFocus: { reelId?: string; newReel?: boolean; nonce: number } | null;
}

export function ContentHub({ tab, onTab, scope, onScope, side, onSide, postsFocus, reelsFocus }: Props) {
  // The same projects New post lists: content projects with Use Auto Content on.
  const projects = (api.sync.getState().projects.filter(Boolean) as Project[]).filter(p => p.type === 'content' && p.autoContent && sideOfProject(p) === side);
  const shownTab: Tab = side === 'commercial' && tab === 'reels' ? 'posts' : tab;  // commercial has no Reels
  const tabs = side === 'commercial' ? ALL_TABS.filter(t => t.id !== 'reels') : ALL_TABS;
  const options = useMemo(() => projects.map(p => ({ id: p.id, name: p.name })), [projects.map(p => p.id + p.name).join('|')]);

  return (
    <div className="max-w-6xl mx-auto max-md:flex max-md:flex-wrap max-md:items-start max-md:content-start max-md:gap-x-2">
      <div className="flex items-center gap-1 p-0.5 rounded-xl bg-black/[0.05] dark:bg-white/10 w-fit mb-3 max-md:mb-2" role="tablist" aria-label="Personal or commercial">
        {(['personal', 'commercial'] as const).map(s => (
          <button key={s} type="button" role="tab" aria-selected={side === s} onClick={() => onSide(s)}
            className={`h-9 px-4 max-md:px-3 rounded-[10px] text-[13px] font-semibold capitalize ${side === s ? 'bg-white dark:bg-[#2c2c2e] shadow-sm text-gray-900 dark:text-white' : 'text-gray-500'}`}>
            {s}
          </button>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-2 mb-4 max-md:contents">
        <div className="flex items-center gap-1 p-0.5 rounded-xl bg-black/[0.05] dark:bg-white/10 w-fit max-md:order-2 max-md:mb-3" role="tablist" aria-label="Content">
          {tabs.map(t => (
            <button key={t.id} type="button" role="tab" aria-selected={shownTab === t.id} onClick={() => onTab(t.id)}
              className={`flex items-center gap-1.5 h-9 px-3.5 max-md:px-3 rounded-[10px] text-[13px] font-semibold ${shownTab === t.id ? 'bg-white dark:bg-[#2c2c2e] shadow-sm text-gray-900 dark:text-white' : 'text-gray-500'}`}>
              <t.icon size={15} className="max-sm:hidden" /> {t.label}
            </button>
          ))}
        </div>
        <div className="flex items-center gap-2 ml-auto max-md:contents">
          <Select value={scope} onChange={onScope} className="field !h-9 !py-0 text-[13px] max-md:order-1 max-md:ml-auto max-md:max-w-[40%] max-md:!h-[38px]" aria-label="Project">
            <option value="">All projects</option>
            {options.map(o => <option key={o.id} value={o.id}>{o.name}</option>)}
            {side === 'personal' && <option value={NO_PROJECT}>No project</option>}
          </Select>
          <button type="button" onClick={() => openAddContent(scopeProjectId(scope), side === 'commercial' ? 'post' : undefined)}
            className="flex items-center gap-1.5 h-9 max-md:h-10 max-md:order-3 max-md:ml-auto max-md:mb-3 px-4 rounded-xl bg-purple-600 hover:bg-purple-700 text-white text-[13.5px] font-semibold active:scale-95 transition">
            <Plus size={15} /> Add
          </button>
        </div>
      </div>
      <div className="w-full order-4">
      {shownTab === 'contentweek' && <ContentDashboard scope={scope} onScope={onScope} side={side} />}
      {shownTab === 'posts' && <PostsView projectId={scope} side={side} focus={postsFocus} />}
      {shownTab === 'reels' && <ReelsView projectId={scope} side={side} focus={reelsFocus} />}
      </div>
    </div>
  );
}
