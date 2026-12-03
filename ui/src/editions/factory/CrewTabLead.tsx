import * as React from "react";

import { cn } from "@/lib/utils";

// The one line every tab of the Crew page opens with, at the same height on each (a button's height, so a tab
// with an action beside its line, such as Grants' Add a grant, starts its content where the others do): the
// page does not move when the reader changes tab.

export function TabLead({ children, action, className, ...props }: {
  children: React.ReactNode;
  /** A button on the line's right. */
  action?: React.ReactNode;
} & React.HTMLAttributes<HTMLDivElement>) {
  return (
    <div className={cn("mb-3 flex min-h-9 flex-wrap items-center justify-between gap-x-4 gap-y-2", className)} {...props}>
      <p className="m-0 min-w-0 text-[15px] text-muted-foreground">{children}</p>
      {action}
    </div>
  );
}
