// Tares enterprise licence, see ee/LICENSE
import { Link } from "react-router-dom";

import type { HomeCrewLimitProps, HomeReposProps } from "./home.types";

// What the side column of a cell with more than one person adds: how far the person's crew may go,
// and the repos the person owns. A cell of one, or one without a licence, keeps today's column (slots
// home.crewLimit, home.reposYouOwn). The team's crews are the Crew page's, through its person dropdown
// (TR-1857).

function Head({ title, link }: { title: string; link?: { to: string; text: string } }) {
  return (
    <div className="mb-2.5 flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 border-t border-border pt-3">
      <h2 className="m-0 text-base">{title}</h2>
      {link && <Link to={link.to} className="text-[13px] text-muted-foreground">{link.text}</Link>}
    </div>
  );
}

/** The foot of the person's own crew card: the link to its settings, the person's limit and the team's. */
export function CrewLimit({ limit }: HomeCrewLimitProps) {
  const mine = limit.mine ? limit.mine[0].toUpperCase() + limit.mine.slice(1) : "";
  return (
    <div data-testid="crew-limit" className="mt-1 border-t border-border pt-3 text-[13px]">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <Link to="/crew?tab=autonomy" className="font-medium text-foreground underline">Autonomy</Link>
        <span className="text-right text-muted-foreground" data-testid="crew-limit-mine">{mine}</span>
      </div>
      <div className="mt-0.5 text-muted-foreground" data-testid="crew-limit-text">{limit.text}</div>
    </div>
  );
}

/** The repos the person owns, with what waits on each. */
export function ReposYouOwn({ areas }: HomeReposProps) {
  if (areas.length === 0) return null;
  return (
    <section aria-label="Repos you own" className="min-w-0" data-testid="repos-you-own">
      <Head title="Repos you own" link={{ to: "/settings?tab=areas", text: "All owners" }} />
      <div>
        {areas.map((a) => (
          <div key={a.repo} data-testid="repo-you-own" className="mt-2 flex justify-between gap-2 text-[13px] first:mt-0">
            <code className="font-mono [overflow-wrap:anywhere]" data-user-text>{a.repo}</code>
            <span className="text-right text-muted-foreground">{a.note}</span>
          </div>
        ))}
      </div>
    </section>
  );
}
