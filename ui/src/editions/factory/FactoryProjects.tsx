import * as React from "react";
import { Link, useSearchParams } from "react-router-dom";

import { Banner, Button, EmptyState, LoadingBlocks, ProgressBar, STATUS_TONES, StatusLabel } from "../../components/edition";
import { Input } from "@paper-kit/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@paper-kit/ui/tabs";
import { Slot, useEeLoaded, useEePending, useEeSamples } from "../../eeSlots";
import { cn } from "../../lib/utils";
import { useWho } from "../who";
import { usePagePolling } from "../usePagePolling";
import { useSample } from "../sample";
import { factoryProjects, type FactoryProjectRow, type FactoryProjectsData, type ProjectState } from "./FactoryProjects.api";
import { InlineIcon } from "./ProjectIcon";
import { isSample, sampleLoad } from "./projectsSamples";

// Projects: every software factory project as one row, from one read (GET /api/factory/projects).
// A row says what the project's own rows hold (TR-1831): its status, repos, when it last moved, who
// leads it and its tickets. The filter lives in the address (?state=) and the search box filters the
// rows already read, so neither makes another call. Closing a project is on its page. Every string
// from the cell is a React text node; a name, goal and repo are the person's own text and marked
// data-user-text.
//
// On a cell with more than one person the body carries `team`, and ee fills three slots: the lock on a
// private project, who leads each row and who is on it, and the one line about the private projects the
// person is not on. Without the ee chunk loaded the page shows the plain rows.

const POLL_MS = 15_000;

type Filter = "all" | ProjectState;
const TABS: { key: Filter; label: string }[] = [
  { key: "draft", label: "Draft" },
  { key: "open", label: "Open" },
  { key: "later", label: "Later" },
  { key: "done", label: "Done" },
  { key: "all", label: "All" },
];
const isFilter = (v: string | null): v is Filter => TABS.some((t) => t.key === v);
// a row being specced or worked on: the private projects' line stands after these
const isLive = (p: FactoryProjectRow) => p.state === "draft" || p.state === "open";

const pct = (n: number, of: number) => (of > 0 ? Math.round((n / of) * 100) : 0);

function Row({ p, team, me }: { p: FactoryProjectRow; team: boolean; me?: string }) {
  const { merged, closed, total } = p.tickets;
  const repos = p.repo_names.join(", ");
  return (
    <div className="border-b border-border px-4 py-3.5 last:border-b-0 hover:bg-row-hover" data-testid="project-row" data-state={p.state} data-project={p.id}>
      <div className="min-w-0">
        <InlineIcon icon={p.icon} />
        {team && p.scope === "private" && <Slot name="projects.lock" />}
        <Link to={`/projects/${encodeURIComponent(p.id)}`} data-user-text data-testid="project-name"
              className="font-bold [overflow-wrap:anywhere] text-foreground underline decoration-border underline-offset-[3px]">
          {p.name}
        </Link>
        {p.state !== "open" && (
          <StatusLabel data-testid="project-state" tone={STATUS_TONES.project[p.state]} className="ml-2 align-[1px]">
            {p.state_label}
          </StatusLabel>
        )}
      </div>
      <div data-user-text data-testid="project-goal" title={p.goal} className="mt-1 line-clamp-2 [overflow-wrap:anywhere]">{p.goal}</div>
      {(repos || p.meta) && (
        <div className="mt-0.5 text-xs text-muted-foreground [overflow-wrap:anywhere]" data-testid="project-meta">
          {repos && <span data-user-text>{repos}</span>}
          {repos && p.meta && " · "}
          {p.meta}
        </div>
      )}
      {team && <Slot name="projects.lead" p={p} me={me} />}
      <ProgressBar value={pct(merged + closed, total)} aria-label={p.tickets.label}
                   className={cn("my-2 [&>div:first-child]:bg-foreground", p.state === "done" && "[&>div:first-child]:bg-faint")} />
      <div className="text-xs text-muted-foreground" data-testid="project-tickets">{p.tickets.label}</div>
    </div>
  );
}


const NewProject = ({ amber = true }: { amber?: boolean }) => (
  <Button asChild variant={amber ? "primary" : "secondary"}>
    <Link to="/projects/new" data-testid="new-project">New project</Link>
  </Button>
);

export function FactoryProjectsView({ data }: { data: FactoryProjectsData }) {
  const [params, setParams] = useSearchParams();
  const asked = params.get("state");
  const tab: Filter = isFilter(asked) ? asked : "open";
  const [query, setQuery] = React.useState("");
  const me = useMe();
  // the team's parts show only once ee can draw them
  const team = useEeLoaded() ? data.team : undefined;

  const setTab = (k: string) => setParams((q) => {
    const n = new URLSearchParams(q);
    if (k === "open") n.delete("state"); else n.set("state", k);
    return n;
  });
  const count = (k: Filter) => k === "all" ? data.counts.all : (data.counts[k] ?? 0);
  const finished = data.counts.done;

  const needle = query.trim().toLowerCase();
  const shown = data.projects.filter((p) =>
    (tab === "all" || p.state === tab) && (!needle || `${p.name} ${p.goal}`.toLowerCase().includes(needle)));
  // the private projects the person is not on are open work: their line stands under the open rows
  const summary = !!team?.hidden_summary && !needle && (tab === "open" || tab === "all") ? team.hidden_summary : undefined;
  const live = shown.filter(isLive);
  const rest = shown.filter((p) => !isLive(p));

  const empty = data.projects.length === 0 && !team?.hidden_summary;
  const none = needle ? "No project matches your search." : "No project is in this state.";
  const row = (p: FactoryProjectRow) => <Row key={p.id} p={p} team={!!team} me={me} />;
  return (
    <ProjectsHead>
      {empty ? (
        <EmptyState title="No projects yet" action={<NewProject />} className="border border-border bg-card" data-testid="projects-empty">
          Start one and hand it to the crew.
        </EmptyState>
      ) : (
        <div className="grid gap-4">
          <Input aria-label="Search projects" placeholder="Search by name or goal" value={query} data-testid="projects-search"
                 onChange={(e) => setQuery(e.target.value)} className="h-9 w-full max-w-[320px] bg-field" />
          <Tabs value={tab} onValueChange={setTab}>
            <TabsList aria-label="Projects by state" className="h-auto flex-wrap">
              {TABS.map((t) => (
                <TabsTrigger key={t.key} value={t.key} data-testid={`tab-${t.key}`}
                             className="data-[state=active]:border-b-brand data-[state=active]:hover:border-b-brand">
                  {t.label}
                  <b className="ml-1 font-mono text-xs font-medium" data-testid="tab-count">{count(t.key)}</b>
                </TabsTrigger>
              ))}
            </TabsList>
            <TabsContent value={tab} className="mt-4">
              <div className="border border-border bg-card" data-testid="projects-list">
                {shown.length === 0 && !summary && (
                  <div className="border-b border-border px-4 py-7 text-muted-foreground last:border-b-0" data-testid="projects-none">
                    {none}
                  </div>
                )}
                {live.map(row)}
                {summary && <Slot name="projects.hidden" summary={summary} />}
                {rest.map(row)}
                {tab === "open" && finished > 0 && (
                  <Link to="?state=done" data-testid="show-finished"
                        className="block border-t border-border px-4 py-3 text-[13px] text-foreground underline">
                    Show {finished} finished
                  </Link>
                )}
              </div>
            </TabsContent>
          </Tabs>
        </div>
      )}
    </ProjectsHead>
  );
}

/** The person's name as the cell has it, for "Led by you". */
function useMe(): string | undefined {
  const { personName } = useWho();
  return personName && personName !== "You" ? personName : undefined;
}

export default function FactoryProjects() {
  const named = useSample();
  const ee = useEeSamples("projects");
  const eePending = useEePending();
  const eeSample = named && !isSample(named) && Object.prototype.hasOwnProperty.call(ee, named) ? ee[named] : null;
  // a team sample is ee's: while the chunk loads, wait for it instead of showing the live list and swapping
  if (named && !isSample(named) && !eeSample && eePending) {
    return <ProjectsHead><LoadingBlocks data-testid="projects-loading" /></ProjectsHead>;
  }
  return <ProjectsPage key={named ?? ""} named={named} eeSample={eeSample} />;
}

function ProjectsPage({ named, eeSample }: { named: string | null; eeSample: FactoryProjectsData | null }) {
  const sample = isSample(named) ? named : null;
  const { data, error, reload } = usePagePolling<FactoryProjectsData>(
    () => (eeSample ? Promise.resolve(eeSample) : sample ? sampleLoad(sample) : factoryProjects()), POLL_MS);

  const banner = error && (
    <Banner tone="error" action={<Button variant="secondary" onClick={reload}>Retry</Button>}>
      <b>Projects did not load.</b> <span className="text-foreground">The cell did not answer. Try again in a moment.</span>
    </Banner>
  );
  if (!data) return <ProjectsHead>{banner || <LoadingBlocks data-testid="projects-loading" />}</ProjectsHead>;
  return (
    <>
      {banner && <div className="mb-6">{banner}</div>}
      <FactoryProjectsView data={data} />
    </>
  );
}

/** The title and New project, over what the page has to show. */
function ProjectsHead({ children }: { children?: React.ReactNode }) {
  return (
    <div className="grid gap-6 md:gap-8" data-testid="factory-projects">
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
        <div>
          <h1 className="m-0 mb-1.5 text-[22px] md:text-[28px]">Projects</h1>
          <p className="m-0 max-w-[640px] text-[15px] text-muted-foreground">Every project you handed to the crew.</p>
        </div>
        <NewProject />
      </div>
      {children}
    </div>
  );
}
