import * as React from "react";
import { Link } from "react-router-dom";

import { Banner, Button, EmptyState, Loading, Skeleton } from "../../components/edition";
import { cn } from "../../lib/utils";
import { usePagePolling } from "../usePagePolling";
import { factoryProjectCalls, type FactoryProjectData, type ProjectCallsData } from "./FactoryProject.api";
import { DecisionRow } from "./FactoryProject";
import { PageHead, ProjectShell, type ProjectCtx } from "./ProjectShell";
import { sampleCalls } from "./projectSamples";

// /projects/:id/decisions, Crew questions in the project's frame (TR-1245, named in TR-1444), the
// Answered by you tab: every answer you gave the crew on the project, newest first. The Answered by the
// crew tab is /projects/:id/calls. Both read their own data when they open (TR-1844,
// GET /api/factory/projects/{id}/calls): the project's answer carries only the counts.

const POLL_MS = 30_000;

/** The Crew questions tabs' own read: the decisions and the crew answers, open and past. */
export function useCalls({ id, sample }: Pick<ProjectCtx, "id" | "sample">) {
  return usePagePolling<ProjectCallsData>(() => (sample ? sampleCalls(sample) : factoryProjectCalls(id)), POLL_MS);
}

/** While the tab's own read is on its way, or when it failed. */
export function CallsWait({ error, reload }: { error?: string; reload: () => void }) {
  return error ? (
    <Banner tone="error" action={<Button variant="secondary" onClick={reload}>Retry</Button>}>
      <b>We could not load the crew questions.</b> <span className="text-foreground">Check your connection, then try again.</span>
    </Banner>
  ) : (
    <Loading data-testid="calls-loading" className="grid gap-2.5 border-t border-border pt-3">
      {[80, 60, 70].map((w, i) => <Skeleton key={i} width={`${w}%`} />)}
    </Loading>
  );
}

/** The two tabs of Crew questions, each its own address; the counts from the tab's read once it is there. */
export function DecisionTabs({ d, calls, on }: { d: FactoryProjectData; calls?: ProjectCallsData; on: "decisions" | "calls" }) {
  const base = `/projects/${encodeURIComponent(d.id)}`;
  const tabs = [
    { key: "calls", label: "Answered by the crew", n: calls ? calls.calls.length : d.calls_open, to: `${base}/calls` },
    { key: "decisions", label: "Answered by you", n: calls ? calls.decisions.length : d.decisions_total, to: `${base}/decisions` },
  ] as const;
  return (
    <nav aria-label="Crew questions" className="flex min-w-0 gap-1 border-b border-border" data-testid="decision-tabs">
      {tabs.map((t) => (
        <Link key={t.key} to={t.to} aria-current={on === t.key ? "page" : undefined} data-testid={`tab-${t.key}`}
              className={cn("-mb-px flex items-center gap-2 border-b-2 border-transparent px-3 py-2 text-[14px] text-foreground no-underline hover:bg-row-hover",
                            on === t.key && "border-b-brand font-semibold")}>
          {t.label}
          {t.n > 0 && <span className="font-mono text-xs font-normal text-muted-foreground">{t.key === "calls" ? `${t.n} to confirm` : t.n}</span>}
        </Link>
      ))}
    </nav>
  );
}

function Decisions({ ctx }: { ctx: ProjectCtx }) {
  const { d } = ctx;
  const { data, error, reload } = useCalls(ctx);
  return (
    // the page's test id comes with its own read, so a check never reads it half there
    <div className="grid min-w-0 gap-4" data-testid={data ? "decisions-page" : "decisions-page-wait"}>
      <PageHead title="Crew questions" />
      <DecisionTabs d={d} calls={data} on="decisions" />
      <p className="m-0 text-xs text-muted-foreground">What you told the crew when it asked, newest first.</p>
      {!data ? <CallsWait error={error} reload={reload} /> : data.decisions.length === 0 ? (
        <EmptyState className="border-t border-border py-4" data-testid="decisions-empty">
          No answers yet. When you answer the crew, it is kept here.
        </EmptyState>
      ) : (
        <div className="border-t border-border" data-testid="decisions-list">
          {data.decisions.map((x, i) => <DecisionRow key={i} x={x} wide />)}
        </div>
      )}
    </div>
  );
}

export default function FactoryDecisions() {
  return <ProjectShell page="decisions">{(ctx) => <Decisions ctx={ctx} />}</ProjectShell>;
}
