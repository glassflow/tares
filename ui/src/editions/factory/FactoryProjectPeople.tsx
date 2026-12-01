import * as React from "react";

import { Banner, Button, EmptyState, Loading, Skeleton } from "../../components/edition";
import { usePagePolling } from "../usePagePolling";
import { People } from "./FactoryProject";
import { factoryProjectPeople, projectSecrets, type ProjectPeople } from "./FactoryProject.api";
import { PageHead, ProjectShell, type ProjectCtx } from "./ProjectShell";
import { ProjectSecrets, type SecretsDoc } from "./ProjectSecrets";

// /projects/:id/people (TR-1245): who is on the project and the secrets its crew may use, side by
// side. #people and #secrets still land on each part. The page reads its own data when it opens
// (TR-1843): the people from GET /api/factory/projects/{id}/people and the secrets from
// GET /api/projects/{id}/secrets, which answers 403 for someone who is not a member (no secrets shown).
// The project's answer carries only the sidebar's count.

const POLL_MS = 30_000;

interface PeopleRead { people: ProjectPeople | null; secrets: SecretsDoc | null }

function PeoplePage({ ctx }: { ctx: ProjectCtx }) {
  const { id, act, sample } = ctx;
  const { data, error, reload } = usePagePolling<PeopleRead>(async () => {
    // a sample has no cell: nobody to list, and no secrets
    if (sample) return { people: null, secrets: null };
    const [people, secrets] = await Promise.all([factoryProjectPeople(id), projectSecrets(id)]);
    return { people: people.people, secrets };
  }, POLL_MS);
  // a change made here reads the page again, and the project's answer for the sidebar's count
  const then = (fn?: (x: string) => Promise<void>) => fn && (async (x: string) => { await fn(x); reload(); });
  const join = async () => { await act.join(); reload(); };
  return (
    <div className="grid min-w-0 gap-5" data-testid="people-page">
      <PageHead title="People and access" sub="Who leads the project, who works on it, and the secrets its crew may use." />
      {error && !data && (
        <Banner tone="error" action={<Button variant="secondary" onClick={reload}>Retry</Button>}>
          <b>We could not load who is on this project.</b> <span className="text-foreground">Check your connection, then try again.</span>
        </Banner>
      )}
      {!data && !error && (
        <Loading data-testid="people-loading" className="grid gap-2.5 border-t border-border pt-3">
          {[60, 80, 70].map((w, i) => <Skeleton key={i} width={`${w}%`} />)}
        </Loading>
      )}
      {data && (
        <div className="grid items-start gap-6 xl:grid-cols-2">
          {data.people ? <People people={data.people} onLead={sample ? undefined : then(act.lead)} onAdd={sample ? undefined : then(act.add)}
                                 onJoin={sample ? undefined : join} />
            : <EmptyState className="border-t border-border py-4" data-testid="people-none">Only the people on this project see who is on it.</EmptyState>}
          {!sample && data.secrets && <ProjectSecrets project={id} initial={data.secrets} />}
        </div>
      )}
    </div>
  );
}

export default function FactoryProjectPeople() {
  return <ProjectShell page="people">{(ctx) => <PeoplePage ctx={ctx} />}</ProjectShell>;
}
