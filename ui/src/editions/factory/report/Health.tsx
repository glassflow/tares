import * as React from "react";
import { Link } from "react-router-dom";

import { EmptyState, STATUS_TONES, StatusLabel } from "../../../components/edition";
import { formatCount } from "../../../lib/number";
import { usePrintedAt } from "../../../lib/print";
import { formatDayUTC, formatDistance, formatStampUTC } from "../../../lib/time";
import type { HealthData, HealthRow, ReportData } from "../FactoryReport.api";
import { Amount } from "./Cost";
import { CELL, HEAD, LINK, NOTE, NoValue, SUB, TABLE } from "./shared";

// Project health (TR-1676): one line for each software factory project of the scope, those that need
// attention first, with why. The lines, their order and their words are the cell's, as of its last pass
// (tares/report_health.py has the rule); the section is the same whatever range is picked.

const HEADS = ["Project", "State", "Why", "Merged this week", "Next milestone", "API-equivalent spend this week"];

/** The rule as `judge` reads it. A change to the rule changes these lines. */
const RULE = [
  "Stuck: a blocking question has been open for more than 24 hours, or no ticket moved stage for more than 48 hours of Monday to Friday time (UTC) while tickets are open. With no move recorded, the count starts when the project was made.",
  "Slipping: the next milestone is past its target date, or it has a target date and either no ticket merged in the last 7 days, or at the pace of those 7 days its open tickets would land after that date. Or the first-round pass rate this week fell by a third or more against the 4 weeks before, with at least 3 first reviews on each side. The next milestone is the first one not done that has an open ticket.",
  "Otherwise on track. A finished project and one kept for later read on track. A project whose every ticket is done, merged or canceled, with at least one done or merged, reads on track and asks for the project to be closed; closing it reads Finished. A project with no ticket merged, closed or in progress reads Not started, unless a blocking question is old or a target date has passed.",
  "A line gives one reason: the first that holds, in the order above.",
  "In Linear or GitHub Issues, moving a ticket by hand counts as a move only when it closes or cancels a ticket that Tares has in a stage. A merged pull request linked to a ticket counts too. A team that moves tickets by hand may read stuck.",
];

/** The rule, folded under one line on screen and open on a printed page, which has no way to open it. */
function Rule() {
  const printing = usePrintedAt() !== null;
  const ref = React.useRef<HTMLDetailsElement>(null);
  React.useLayoutEffect(() => {
    const details = ref.current;
    if (!printing || !details || details.open) return;
    details.open = true;
    return () => { details.open = false; };
  }, [printing]);
  return (
    <details ref={ref} className="group min-w-0" data-testid="health-rule">
      <summary className="inline-flex cursor-pointer list-none items-center gap-1.5 py-0.5 text-[13px] text-muted-foreground underline [&::-webkit-details-marker]:hidden"
               data-testid="health-rule-toggle">
        <span aria-hidden className="text-[11px] transition-transform group-open:rotate-90">{"▸"}</span>
        How the state is worked out
      </summary>
      <div className="mt-1 grid min-w-0 gap-1">
        {RULE.map((line) => <p key={line} className={NOTE}>{line}</p>)}
      </div>
    </details>
  );
}

function Milestone({ of }: { of: HealthRow["milestone"] }) {
  if (!of) return <>No open milestone</>;
  return (
    <>
      <span className="[overflow-wrap:anywhere]" data-user-text>{of.name}</span>
      <span className={SUB} data-target>{of.target ? `Target ${formatDayUTC(of.target)}` : "No target date"}</span>
    </>
  );
}

function Row({ row }: { row: HealthRow }) {
  return (
    <tr data-testid="health-row" data-project={row.project.id}>
      <th scope="row" className={`${CELL} min-w-32 [overflow-wrap:anywhere]`}>
        <Link to={`/projects/${encodeURIComponent(row.project.id)}`} className={LINK} data-user-text>{row.project.name}</Link>
      </th>
      <td className={`${CELL} whitespace-nowrap`} data-state={row.state ?? ""}>
        {row.state ? <StatusLabel tone={STATUS_TONES.health[row.state]}>{row.state_words}</StatusLabel> : <NoValue />}
      </td>
      <td className={`${CELL} min-w-44`} data-reason>{row.reason}</td>
      <td className={`${CELL} text-right`} data-merged>{row.merged === null ? <NoValue /> : formatCount(row.merged)}</td>
      <td className={`${CELL} min-w-36`} data-milestone>{row.state ? <Milestone of={row.milestone} /> : <NoValue />}</td>
      <td className={`${CELL} text-right`} data-spend>{row.spend ? <Amount money={row.spend} /> : <NoValue />}</td>
    </tr>
  );
}

function Table({ at, rows }: { at: string; rows: HealthRow[] }) {
  return (
    <>
      <p className={NOTE} data-testid="health-as-of" title={formatDistance(Date.parse(at), Date.now())}>
        As of {formatStampUTC(at)}, whatever range is picked.
      </p>
      {rows.length === 0 ? <EmptyState className="py-1" data-testid="health-empty">No software factory project is in this scope.</EmptyState> : (
        <div role="region" aria-label="Project health" tabIndex={0} data-testid="health-table"
             className="relative min-w-0 overflow-x-auto focus-visible:outline-2 focus-visible:outline-ring">
          <table aria-label="Project health" className={TABLE}>
            <thead>
              <tr>{HEADS.map((h) => <th key={h} scope="col" className={HEAD}>{h}</th>)}</tr>
            </thead>
            <tbody>{rows.map((row) => <Row key={row.project.id} row={row} />)}</tbody>
          </table>
        </div>
      )}
    </>
  );
}

export function Health({ data }: { data: ReportData }) {
  const { at, rows } = data.sections.health as HealthData;
  return (
    <div className="grid min-w-0 grid-cols-1 gap-3 pt-3 [overflow-wrap:anywhere]">
      {at ? <Table at={at} rows={rows} />
        : <EmptyState className="py-1" data-testid="health-not-yet">Project health is not worked out yet.</EmptyState>}
      <Rule />
    </div>
  );
}
