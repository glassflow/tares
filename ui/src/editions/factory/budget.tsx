import * as React from "react";
import { Link } from "react-router-dom";

import { Banner } from "../../components/edition";
import { formatCount, formatUSD } from "../../lib/number";
import { formatDistance, formatMonthUTC, formatStampUTC } from "../../lib/time";
import type { BudgetState, ProjectBudget } from "./FactoryProject.api";
import type { HomeBudget } from "./home.types";
import { InlineIcon } from "./ProjectIcon";

// A project's monthly budget in words (TR-1684), said one way on the Overview and on Home, and in the
// Report's table. The money is API-equivalent: what the replies would cost at API list prices. The
// state is the cell's (tares/budget.py) and is never worked out here.

export const BUDGET_STATE: Record<BudgetState, string> = { ok: "Within budget", warning: "Warning", over: "Budget reached" };

const LEAD: Record<BudgetState, string> = { ok: "Budget", warning: "Budget warning", over: "Budget reached" };

/** The share of the budget spent, in whole percent, rounded down so it reaches 80 and 100 when the
 *  state does. Eight replies of $0.10 add up to a hair under $0.80, which is still $0.80. */
export const usedPercent = (spent: number, budget: number) => Math.floor((100 * spent) / budget + 1e-6);

export const unpricedWords = (n: number) =>
  n === 1 ? "1 reply has no price and is not counted." : `${formatCount(n)} replies have no price and are not counted.`;

type Month = Omit<ProjectBudget, "at" | "left_usd">;

/** "Budget warning on <project>: $82.00 spent of $100.00 in Dec 2026 (82% used), API-equivalent." */
function Spent({ budget: b, project }: { budget: Month; project?: React.ReactNode }) {
  return (
    <>
      {LEAD[b.state]}{project && <> on {project}</>}: {formatUSD(b.spent_usd)} spent of {formatUSD(b.budget_usd)} in{" "}
      {formatMonthUTC(b.month)} ({formatCount(usedPercent(b.spent_usd, b.budget_usd))}% used), API-equivalent.
      {b.unpriced > 0 && ` ${unpricedWords(b.unpriced)}`}
    </>
  );
}

/** A month at 80% of the budget or more: a warning, and the error tone from 100%. */
export function BudgetBanner({ budget, project, ...props }: {
  budget: Month; project?: React.ReactNode; "data-testid": string; "data-project"?: string;
}) {
  return (
    <Banner tone={budget.state === "over" ? "error" : "warn"} data-state={budget.state} {...props}>
      <Spent budget={budget} project={project} />
    </Banner>
  );
}

/** Home: one banner per project at 80% of its monthly budget or more, in the cell's order (those over
 *  first), with a link to the project. Nothing when there is none. */
export function HomeBudgets({ budgets }: { budgets?: HomeBudget[] }) {
  if (!budgets?.length) return null;
  return (
    <div className="grid min-w-0 gap-2 [overflow-wrap:anywhere]" data-testid="home-budgets">
      {budgets.map((b) => (
        <BudgetBanner key={b.project.id} budget={b} data-testid="home-budget" data-project={b.project.id}
          project={(
            <Link to={`/projects/${encodeURIComponent(b.project.id)}`} className="text-foreground underline"
                  data-testid="home-budget-project">
              <InlineIcon icon={b.project.icon} /><span data-user-text>{b.project.name}</span>
            </Link>
          )} />
      ))}
    </div>
  );
}

/** The Overview's budget: a plain line under 80%, else the banner, and when the spend was read. */
export function BudgetStatus({ budget }: { budget: ProjectBudget }) {
  return (
    <div className="grid min-w-0 gap-1 [overflow-wrap:anywhere]" data-testid="project-budget" data-state={budget.state}>
      {budget.at === null ? (
        <p className="m-0 text-[13px]">
          Budget: {formatUSD(budget.budget_usd)} for {formatMonthUTC(budget.month)}, API-equivalent. This month's spend
          is not worked out yet.
        </p>
      ) : (
        <>
          {budget.state === "ok" ? <p className="m-0 text-[13px]"><Spent budget={budget} /></p>
            : <BudgetBanner budget={budget} data-testid="project-budget-banner" />}
          <p className="m-0 text-xs text-muted-foreground" data-testid="project-budget-as-of"
             title={formatDistance(Date.parse(budget.at), Date.now())}>
            Spend as of {formatStampUTC(budget.at)}
          </p>
        </>
      )}
    </div>
  );
}
