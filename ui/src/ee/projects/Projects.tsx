// Tares enterprise licence, see ee/LICENSE
import { Lock } from "@/components/icons";
import type { SlotProps } from "@/slotProps";
import { Sender } from "../home/Sender";

// The parts of the Projects page that only a cell with more than one person has (TR-1277, TR-1831):
// the lock on a private project, who leads it and who is on it, and the one line about the private
// projects the person is not on. The page shows them through the slots projects.lock, projects.lead
// and projects.hidden (ee/index.ts); without a licence, or on a cell of one, the plain rows stay.

const LOCK = "size-3.5 flex-none text-muted-foreground";

/** The lock before a private project's name. */
export function PrivateLock() {
  return <Lock role="img" aria-label="Private" data-testid="project-lock" className={`${LOCK} mr-1.5 inline align-[-2px]`} />;
}

/** "Led by Lee", and the people on the project besides the lead. */
export function LeadLine({ p, me }: SlotProps["projects.lead"]) {
  const lead = p.lead?.name;
  if (!lead && !p.members?.length) return null;
  return (
    <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
      {lead && (
        <span data-testid="project-lead" className="[overflow-wrap:anywhere]">
          Led by {me && lead === me ? "you" : <span data-user-text>{lead}</span>}
        </span>
      )}
      {(p.members?.length ?? 0) > 0 && (
        <span role="group" aria-label="Members" className="flex gap-[3px]">
          {p.members?.map((m) => <Sender key={m.id} from={m} small />)}
        </span>
      )}
    </div>
  );
}

/** Under the open rows: the one line about the private projects the person is not on, as the cell words
 *  it. No name, no goal, only who leads them. */
export function HiddenLine({ summary }: SlotProps["projects.hidden"]) {
  return (
    <div data-testid="hidden-summary"
         className="flex items-center gap-2.5 border-b border-border px-4 py-3.5 text-muted-foreground last:border-b-0">
      <Lock aria-hidden className={LOCK} />
      <span data-user-text className="[overflow-wrap:anywhere]">{summary}</span>
    </div>
  );
}
