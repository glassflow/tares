import * as React from "react";
import { useLocation } from "react-router-dom";

import { Banner, Button, EmptyState, Loading, Skeleton } from "../../components/edition";
import { usePagePolling } from "../usePagePolling";
import { MilestoneRow } from "./FactoryProject";
import { factoryProjectMilestones, type ProjectMilestone, type ProjectMilestonesData } from "./FactoryProject.api";
import { PageHead, ProjectShell, type ProjectCtx } from "./ProjectShell";
import { sampleMilestones } from "./projectSamples";

// /projects/:id/milestones (TR-1245): each milestone of the project with its checks, what holds it
// up, and Accept when its tickets have merged. The page reads its own data when it opens (TR-1839,
// GET /api/factory/projects/{id}/milestones); the project's answer carries only the current
// milestone for the Overview's box and how many there are.

const POLL_MS = 30_000;

function Milestones({ ctx }: { ctx: ProjectCtx }) {
  const { id, act, sample } = ctx;
  const { data, error, reload } = usePagePolling<ProjectMilestonesData>(
    () => (sample ? sampleMilestones(sample) : factoryProjectMilestones(id)), POLL_MS);
  // an answer or an Accept reads the page again, and the project's answer for the box
  const answer = async (m: ProjectMilestone, n: number, result: "pass" | "fail", note?: string) => { await act.answer(m, n, result, note); reload(); };
  const accept = async (m: ProjectMilestone) => { await act.accept(m); reload(); };
  // a #milestone-<id> address lands on its row once the page's own read is there (the frame
  // scrolls before it is)
  const { hash } = useLocation();
  const ready = Boolean(data);
  React.useEffect(() => {
    if (!ready || !hash) return;
    let at = hash.slice(1);
    try { at = decodeURIComponent(at); } catch { /* a malformed address keeps its raw text */ }
    document.getElementById(at)?.scrollIntoView({ block: "start" });
  }, [ready, hash]);
  return (
    // the page's test id comes with its own read, so a check never reads it half there
    <section aria-label="Milestones" className="grid min-w-0 gap-5" data-testid={data ? "milestones" : "milestones-wait"}>
      <PageHead title="Milestones" sub="Each milestone with its checks. Try the checks that are for you, or accept a milestone once its tickets have merged." />
      {!data ? (error ? (
        <Banner tone="error" action={<Button variant="secondary" onClick={reload}>Retry</Button>}>
          <b>We could not load the milestones.</b> <span className="text-foreground">Check your connection, then try again.</span>
        </Banner>
      ) : (
        <Loading data-testid="milestones-loading" className="grid gap-2.5 border-t border-border pt-3">
          {[80, 60, 70].map((w, i) => <Skeleton key={i} width={`${w}%`} />)}
        </Loading>
      )) : data.milestones.length === 0 ? (
        <EmptyState className="border-t border-border py-4" data-testid="milestones-empty">
          No milestones yet. The crew adds them when it plans the build.
        </EmptyState>
      ) : (
        <div className="border-t border-border">
          {data.milestones.map((m) => <MilestoneRow key={m.id} m={m} projectId={sample ? undefined : id} onAnswer={sample ? undefined : answer} onAccept={sample ? undefined : accept} />)}
        </div>
      )}
    </section>
  );
}

export default function FactoryProjectMilestones() {
  return <ProjectShell page="milestones">{(ctx) => <Milestones ctx={ctx} />}</ProjectShell>;
}
