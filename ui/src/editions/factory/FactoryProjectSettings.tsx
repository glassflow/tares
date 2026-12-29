import * as React from "react";
import { Link } from "react-router-dom";

import { ApiError } from "../../api";
import { Button, Input, useToast } from "../../components/edition";
import { formatUSD } from "../../lib/number";
import { cn } from "../../lib/utils";
import { CloseProject, DeleteProject } from "./FactoryProject";
import type { FactoryProjectData } from "./FactoryProject.api";
import { ProjectIconHeader } from "./ProjectIcon";
import { PageHead, ProjectShell, type ProjectActions } from "./ProjectShell";
import { ProjectReviewer } from "./ProjectReviewer";
import { sampleClose } from "./projectSamples";

// /projects/:id/settings (TR-1245): the project's icon, its plan, where its tickets live, the repos
// handed over to the crew, who reviews its pull requests (TR-1972), its monthly budget (TR-1684), keeping it for later, then Close (TR-1832)
// and Delete, last.

const NOT_SAVED = "That was not saved. Try again in a moment.";
const NOT_REACHED = "Could not reach the workspace. Try again in a moment.";
const LINK = "text-foreground underline";
/** "250", "99.50", "$1,250": dollars to the cent at most, commas only between thousands. */
const AMOUNT = /^\$?\s*((\d{1,3}(,\d{3})+|\d+)(\.\d{1,2})?|\.\d{1,2})$/;
const NOT_AN_AMOUNT = "Enter a number of dollars above 0, like 250 or 99.50.";

function Part({ title, testid, children }: { title: string; testid: string; children: React.ReactNode }) {
  return (
    <section aria-label={title} className="grid min-w-0 gap-1.5 border-b border-border py-4 first:pt-0 md:grid-cols-[200px_minmax(0,1fr)] md:gap-6" data-testid={testid}>
      <h2 className="m-0 text-[15px] font-semibold">{title}</h2>
      <div className="grid min-w-0 gap-2 text-[14px]">{children}</div>
    </section>
  );
}

function Icon({ d, act }: { d: FactoryProjectData; act: ProjectActions }) {
  const { toast } = useToast();
  // what the person just picked, shown at once and until the page's data has caught up with it
  const [picked, setPicked] = React.useState<string | null | undefined>(undefined);
  const save = React.useRef(0);
  const icon = picked === undefined ? d.icon ?? null : picked;
  React.useEffect(() => {
    if (picked !== undefined && picked === (d.icon ?? null)) setPicked(undefined);
  }, [picked, d.icon]);
  const change = (next: string | null) => {
    if (!act.icon) return;
    const n = ++save.current;
    setPicked(next);
    act.icon(next).catch(() => {
      if (n === save.current) { setPicked(undefined); toast(NOT_SAVED); }
    });
  };
  const canEdit = Boolean(d.can_edit_icon && act.icon);
  return (
    <ProjectIconHeader icon={icon} canEdit={canEdit} onChange={change} shown className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2">
      {!icon && !canEdit && <span className="text-muted-foreground" data-testid="icon-none-set">No icon.</span>}
      <span className="text-[13px] text-muted-foreground">Shown beside the project's name everywhere it is listed.</span>
    </ProjectIconHeader>
  );
}

/** The typed amount as a number of dollars above 0, or null when it is not one. An endless number
 *  would reach the cell as null, which clears the budget, so it is refused here. */
function amountOf(typed: string): number | null {
  const text = typed.trim();
  if (!AMOUNT.test(text)) return null;
  const n = Number(text.replace(/[$,\s]/g, ""));
  return Number.isFinite(n) && n > 0 ? n : null;
}

function Budget({ d, act }: { d: FactoryProjectData; act: ProjectActions }) {
  const { toast } = useToast();
  const now = d.budget?.budget_usd ?? null;
  // what was just saved, shown at once and until the page's data has caught up with it
  const [saved, setSaved] = React.useState<number | null | undefined>(undefined);
  React.useEffect(() => setSaved(undefined), [now]);
  const budget = saved === undefined ? now : saved;
  // what is typed and not saved yet; null shows the budget as it is
  const [typed, setTyped] = React.useState<string | null>(null);
  const [error, setError] = React.useState("");
  const [busy, setBusy] = React.useState<"save" | "remove" | null>(null);
  const text = typed ?? (budget === null ? "" : formatUSD(budget).slice(1));

  const send = async (next: number | null) => {
    if (!act.budget) return;
    setBusy(next === null ? "remove" : "save");
    setError("");
    try {
      await act.budget(next);
      setSaved(next);
      setTyped(null);
      toast(next === null ? "Budget removed." : "Budget saved.");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : NOT_REACHED);
    } finally {
      setBusy(null);
    }
  };
  const save = (e: React.FormEvent) => {
    e.preventDefault();
    const next = amountOf(text);
    if (next === null) setError(NOT_AN_AMOUNT);
    else void send(next);
  };

  return (
    <>
      <p className="m-0">
        A monthly budget in dollars, API-equivalent: what the replies would cost at API list prices, not what a
        subscription charges. It counts by calendar month in UTC. From 80% a warning shows on Home and on the
        project's Overview. Nothing stops at 100%.
      </p>
      {d.can_edit_budget && act.budget ? (
        <form className="grid min-w-0 gap-2" noValidate onSubmit={save} data-testid="budget-form">
          <div className="min-w-0 max-w-[320px]">
            <Input label="Monthly budget in US dollars (API-equivalent)" inputMode="decimal" autoComplete="off"
                   value={text} error={error || undefined} data-testid="budget-input"
                   onChange={(e) => { setTyped(e.target.value); setError(""); }} />
          </div>
          <div className="flex flex-wrap gap-2">
            <Button type="submit" busy={busy === "save"} disabled={busy !== null} data-testid="budget-save">Save budget</Button>
            {budget !== null && (
              <Button variant="secondary" busy={busy === "remove"} disabled={busy !== null} onClick={() => void send(null)}
                      data-testid="budget-remove">Remove budget</Button>
            )}
          </div>
        </form>
      ) : (
        <>
          <p className="m-0" data-testid="budget-now">{budget === null ? "No budget set." : `Budget: ${formatUSD(budget)} a month.`}</p>
          <p className="m-0 text-muted-foreground" data-testid="budget-who">The project's lead or an admin can change it.</p>
        </>
      )}
    </>
  );
}

function Later({ d, act }: { d: FactoryProjectData; act: ProjectActions }) {
  const { toast } = useToast();
  const [busy, setBusy] = React.useState(false);
  const go = async (on: boolean) => {
    setBusy(true);
    try {
      await act.later(on);
      toast(on ? `${d.name} is kept for later. It is off your home until you start it.` : `${d.name} is started again. It is back on your home.`);
    } catch (err) {
      toast(err instanceof ApiError ? err.message : NOT_REACHED);
    } finally {
      setBusy(false);
    }
  };
  if (d.later) {
    return (
      <>
        <p className="m-0">Kept for later. It is off your home until someone starts it.</p>
        <div><Button busy={busy} onClick={() => void go(false)} data-testid="project-start-now">Start now</Button></div>
      </>
    );
  }
  if (!d.can_later) return <p className="m-0 text-muted-foreground" data-testid="later-not-now">A project the crew is working on, or a closed one, cannot be kept for later.</p>;
  return (
    <>
      <p className="m-0">Takes the project off your home until someone starts it again. Nothing is lost.</p>
      <div><Button variant="secondary" busy={busy} onClick={() => void go(true)} data-testid="project-later">Keep for later</Button></div>
    </>
  );
}

export default function FactoryProjectSettings() {
  return (
    <ProjectShell page="settings">
      {({ d, act, sample }) => {
        const repos = d.repos ?? [];
        return (
          <div className="grid min-w-0 max-w-[920px] gap-6" data-testid="settings-page">
            <PageHead title="Settings" />
            <div className="grid min-w-0">
              <Part title="Icon" testid="settings-icon"><Icon d={d} act={act} /></Part>
              <Part title="Plan" testid="settings-plan">
                <p className="m-0">The goal, the milestones and how the crew builds them.</p>
                <div><Link to={`/projects/${encodeURIComponent(d.id)}/docs`} className={LINK} data-testid="read-plan">Read the plan</Link></div>
              </Part>
              <Part title="Tickets" testid="settings-tickets">
                {d.linked.tickets_in ? (
                  <p className="m-0">
                    The tickets live in {d.linked.tickets_in}.{" "}
                    {d.linked.url && <a href={d.linked.url} target="_blank" rel="noopener noreferrer" className={LINK} data-testid="settings-tracker-link">Open in {d.linked.tickets_in} {"↗"}</a>}
                  </p>
                ) : <p className="m-0">The tickets live in Tares.</p>}
              </Part>
              <Part title="Repos" testid="settings-repos">
                {repos.length === 0 ? (
                  <p className="m-0 text-muted-foreground" data-testid="repos-none">No repos handed over yet. They show here once the project is handed to the crew.</p>
                ) : (
                  <ul className="m-0 grid list-none gap-1 p-0" data-testid="repos-list">
                    {repos.map((r) => <li key={r} className="m-0 font-mono text-[13px]" data-user-text data-testid="repo-name">{r}</li>)}
                  </ul>
                )}
              </Part>
              {d.can_edit_review !== undefined && (
                <Part title="Review" testid="settings-review"><ProjectReviewer key={d.id} id={d.id} canEdit={d.can_edit_review} /></Part>
              )}
              {d.can_edit_budget !== undefined && (
                <Part title="Budget" testid="settings-budget"><Budget key={d.id} d={d} act={act} /></Part>
              )}
              <Part title="Later" testid="settings-later"><Later d={d} act={act} /></Part>
            </div>
            <div className={cn("grid min-w-0 gap-5")}>
              <CloseProject name={d.name} finished={d.state === "finished"} onClose={act.close}
                            start={sample ? sampleClose(sample) : undefined} />
              <DeleteProject name={d.name} onDelete={act.remove} />
            </div>
          </div>
        );
      }}
    </ProjectShell>
  );
}
