import * as React from "react";

import { EmptyState } from "../../../components/edition";
import { formatCount, formatUSD } from "../../../lib/number";
import { formatDistance, formatMonthUTC, formatStampUTC } from "../../../lib/time";
import { BUDGET_STATE, usedPercent } from "../budget";
import type { BudgetData, ReportData } from "../FactoryReport.api";
import { CELL, Figure, HEAD, NOTE, percent, SUB, TABLE } from "./shared";

// Budget (TR-1684): each budgeted project's spend by calendar month in UTC against the budget set now.
// The state of a month is the cell's (tares/budget.py), as is the spend, read on its last pass.

const TITLE = "Spend against budget per project and month";
const noPrice = (n: number) => `${formatCount(n)} ${n === 1 ? "reply" : "replies"} with no price, not counted`;

export function Budget({ data }: { data: ReportData }) {
  const d = data.sections.budget as BudgetData | undefined;
  const rows = d?.rows ?? [];
  const now = Date.now();
  const running = new Date(now).toISOString().slice(0, 7);
  return (
    <div className="grid min-w-0 grid-cols-1 gap-3 pt-3 [overflow-wrap:anywhere]">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <p className="m-0 max-w-[640px] text-[13px]" data-testid="budget-label">
          Spend against each project's monthly budget, API-equivalent, by calendar month in UTC.
        </p>
        {d?.at && (
          <p className="m-0 text-xs text-muted-foreground" data-testid="budget-as-of" title={formatDistance(Date.parse(d.at), now)}>
            As of {formatStampUTC(d.at)}
          </p>
        )}
      </div>
      {rows.length === 0 ? (
        <EmptyState className="py-0" data-testid="budget-empty">
          No project here has a budget with spend kept for these months. A project's budget is set in its Settings.
        </EmptyState>
      ) : (
        <>
          <Figure title={TITLE} data-testid="budget-months">
            <table aria-label={TITLE} className={TABLE}>
              <thead>
                <tr>{["Project", "Month", "Budget", "Spent", "Used", "State"].map((h) => <th key={h} scope="col" className={HEAD}>{h}</th>)}</tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={`${r.project} ${r.month}`} data-project={r.project} data-month={r.month} data-state={r.state}>
                    <th scope="row" className={`${CELL} min-w-32 [overflow-wrap:anywhere]`}><span data-user-text>{r.name}</span></th>
                    <td className={CELL}>
                      <span className="whitespace-nowrap">{formatMonthUTC(r.month)}</span>
                      {r.month === running && <span className={SUB}>so far</span>}
                    </td>
                    <td className={CELL}>{formatUSD(r.budget_usd)}</td>
                    <td className={CELL}>
                      <span className="whitespace-nowrap">{formatUSD(r.spent_usd)}</span>
                      {r.unpriced > 0 && <span className={SUB}>{noPrice(r.unpriced)}</span>}
                    </td>
                    <td className={CELL}>{percent(usedPercent(r.spent_usd, r.budget_usd))}</td>
                    <td className={CELL}>{BUDGET_STATE[r.state]}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Figure>
          <p className={NOTE} data-note>
            Each month is compared with the budget set now, not the budget it had then. A month is counted in full, also
            when the range starts or ends inside it. A month with no spend kept has no row. Nothing stops at 100%.
          </p>
        </>
      )}
    </div>
  );
}
