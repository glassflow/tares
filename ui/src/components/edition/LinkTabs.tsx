import * as React from "react";
import { Link } from "react-router-dom";

import { cn } from "@/lib/utils";

// Tabs that are links: each tab has its own address, so the row is navigation (a `nav` of links with the
// current one marked `aria-current="page"`) and the browser gives every tab what a link has: a new tab on
// cmd-click, Copy link, the address on hover, back and forward. The page reads which tab is open from its
// address; nothing here keeps state. The row wraps on a narrow screen instead of scrolling sideways, and the
// current tab's line sits inside its link, so nothing spills out of the row.

export interface LinkTab {
  /** Which tab this is; `current` names one. */
  key: string;
  label: React.ReactNode;
  /** Its address. */
  to: string;
  /** A count after the label, in the quiet mono of counts. */
  count?: React.ReactNode;
  /** A badge after the count, for something that waits on the reader. */
  badge?: React.ReactNode;
  "data-testid"?: string;
}

export interface LinkTabsProps {
  items: LinkTab[];
  /** The key of the tab the address names. */
  current: string;
  /** What the row is, for a screen reader: "Crew", "Pull requests page". */
  label: string;
  /** Something at the row's right, on the tabs' line, such as a filter the tabs follow. */
  aside?: React.ReactNode;
  /** Swap the address instead of adding a step to the history (a tab inside one page). */
  replace?: boolean;
  className?: string;
  "data-testid"?: string;
}

export function LinkTabs({ items, current, label, aside, replace, className, "data-testid": testid }: LinkTabsProps) {
  return (
    <div className={cn("flex min-w-0 flex-wrap items-end justify-between gap-x-6 gap-y-2 border-b border-border", className)}
         data-testid={testid}>
      <nav aria-label={label} className="min-w-0">
        <ul className="m-0 flex list-none flex-wrap gap-x-1 p-0">
          {items.map((t) => {
            const on = t.key === current;
            return (
              <li key={t.key} className="min-w-0">
                <Link to={t.to} replace={replace} aria-current={on ? "page" : undefined} data-testid={t["data-testid"]}
                      data-tab={t.key}
                      className={cn("relative flex items-center gap-2 whitespace-nowrap px-3 py-2 text-sm text-muted-foreground no-underline",
                                    "hover:bg-row-hover hover:text-foreground",
                                    on && "font-semibold text-foreground")}>
                  {t.label}
                  {t.count !== undefined && t.count !== null && (
                    <span className="font-mono text-xs font-normal text-muted-foreground" data-testid="link-tab-count">{t.count}</span>
                  )}
                  {t.badge}
                  {on && <span aria-hidden className="absolute inset-x-0 -bottom-px h-[2px] bg-brand" />}
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>
      {aside && <div className="min-w-0 pb-1.5">{aside}</div>}
    </div>
  );
}

/** The address of a tab kept as `?<param>=<value>` on the current address: the other parameters stay, and
 *  the default tab drops the parameter. `drop` names parameters a tab change lets go of. */
export function tabAddress(search: string, value: string, opts: { param?: string; byDefault?: string; drop?: string[] } = {}): string {
  const { param = "tab", byDefault, drop = [] } = opts;
  const q = new URLSearchParams(search);
  for (const k of drop) q.delete(k);
  if (value === byDefault) q.delete(param); else q.set(param, value);
  const s = q.toString();
  return s ? `?${s}` : "?";
}
