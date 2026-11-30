// ContentDashboard - the front of the Content section: the numbers and the calendar in one view,
// for whatever the project dropdown says (every project, one project, or none).
import { NO_PROJECT, type ContentSide } from '../../services/contentPieces';
import { AllPagesStats, ContentStats } from './ContentStats';
import { ContentCalendar } from './ContentCalendar';

export function ContentDashboard({ scope, onScope, side }: { scope: string; onScope: (scope: string) => void; side?: ContentSide }) {
  return (
    <div className="space-y-5">
      {scope === '' && <AllPagesStats onPick={onScope} side={side} />}
      {scope !== '' && scope !== NO_PROJECT && <ContentStats key={scope} projectId={scope} />}
      <ContentCalendar projectId={scope} side={side} />
    </div>
  );
}
