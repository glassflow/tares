import * as React from "react";

import { ApiError } from "../../api";
import { Banner, Button, Collapse, Dialog, ListRow, LoadingBlocks } from "../../components/edition";
import { Switch } from "@paper-kit/ui/switch";
import { cn } from "@/lib/utils";
import { usePagePolling } from "../usePagePolling";
import { changeAutonomy, factoryCrewAutonomy, type Autonomy, type AutonomyChange, type CrewAutonomy } from "./FactoryCrew.api";
import { sampleAutonomy } from "./crewSamples";

// The Autonomy tab of the Crew page (TR-1859), moved from Settings, How it works: who merges, releases,
// builders at once, the second check and pacing, for the person the dropdown above the tabs chose. The
// reader's own are changed here for all their crews, never looser than the team's; another person's are
// read only; All crews is the team's ceiling, which an admin changes. Read only while the tab is open.

const POLL_MS = 30_000;
const SAVE_FAILED = "That change was not saved. Try again in a moment.";
const ROW_TEXT = "min-w-0 flex-[1_1_320px]";
const HEAD = "flex items-center justify-between gap-3 border-b border-border bg-muted px-4 py-3";
const CHOICE = "flex w-full items-start gap-3 border-0 border-b border-border bg-transparent px-4 py-3.5 text-left font-normal text-foreground cursor-pointer disabled:cursor-not-allowed hover:bg-row-hover last:border-b-0";

const CHOICES: { value: Autonomy; title: string; text: string }[] = [
  { value: "L3-review", title: "You approve each merge", text: "The crew builds and reviews, then waits for you." },
  { value: "L4-ship", title: "The crew merges on its own", text: "After the reviewer passes it and CI is green." },
];

function Card({ dim, className, ...props }: { dim?: boolean } & React.HTMLAttributes<HTMLDivElement>) {
  return <div className={cn("border border-border bg-card", dim && "opacity-50", className)} {...props} />;
}

function Row({ title, text, children, ...props }: { title: string; text: string; children?: React.ReactNode } & React.HTMLAttributes<HTMLDivElement>) {
  return (
    <ListRow {...props}>
      <div className={ROW_TEXT}>
        <div className="font-semibold">{title}</div>
        <div className="mt-0.5 text-[13px] text-muted-foreground">{text}</div>
      </div>
      {children && <div className="flex flex-none items-center gap-2">{children}</div>}
    </ListRow>
  );
}

/** The tab, drawn from its read. `onChange` saves one field; `problem` says what was not saved. */
export function AutonomyTabView({ data, error, reload, onChange, problem }: {
  data: CrewAutonomy | undefined; error: string | undefined; reload: () => void;
  onChange: (c: AutonomyChange) => void; problem?: string;
}) {
  const [confirm, setConfirm] = React.useState(false);
  if (!data) {
    return error ? (
      <Banner tone="error" action={<Button variant="secondary" onClick={reload}>Retry</Button>}>
        <b>The autonomy did not load.</b> <span className="text-foreground">The cell did not answer. Try again in a moment.</span>
      </Banner>
    ) : <LoadingBlocks data-testid="crew-autonomy-loading" count={3} widths={["50%", "70%", "40%"]} />;
  }
  const dim = !data.can_change;
  const level = data.how_far.value;
  return (
    <section className="grid min-w-0 max-w-[900px] gap-4" data-testid="crew-autonomy" data-whose={data.whose}>
      <div className="min-w-0">
        <h2 className="m-0 text-xl" data-testid="crew-autonomy-title" data-user-text={data.whose === "person" || undefined}>{data.title}</h2>
        <p className="m-0 mt-1 text-[15px]" data-testid="crew-autonomy-lead" data-user-text={data.whose === "person" || undefined}>{data.lead}</p>
        {data.team_line && <p className="m-0 mt-1 text-[13px] text-muted-foreground" data-testid="crew-autonomy-team">{data.team_line}</p>}
      </div>
      <Collapse>{data.read_only && <Banner tone="warn" data-testid="crew-autonomy-read-only"><span data-user-text={data.whose === "person" || undefined}>{data.read_only}</span></Banner>}</Collapse>
      <Collapse>{problem && <Banner tone="error" data-testid="crew-autonomy-problem">{problem}</Banner>}</Collapse>
      <Card dim={dim}>
        <div className={HEAD}><b className="text-[13px]">Who merges</b></div>
        <div role="radiogroup" aria-label="Who merges">
          {CHOICES.map((c) => (
            <button key={c.value} type="button" role="radio" aria-checked={level === c.value} disabled={dim} data-testid={`how-${c.value}`} data-ctl
                    onClick={() => { if (c.value === level) return; if (c.value === "L4-ship") setConfirm(true); else onChange({ autonomy: c.value }); }}
                    className={CHOICE}>
              <span aria-hidden className={cn("mt-[3px] grid size-4 flex-none place-items-center rounded-full border-[1.5px] border-foreground bg-field", level === c.value && "after:size-2 after:rounded-full after:bg-foreground")} />
              <span className="grid gap-0.5">
                <span className="font-semibold">{c.title}</span>
                <span className="text-[13px] text-muted-foreground">{c.text}</span>
              </span>
            </button>
          ))}
        </div>
        <Row title="Releases" text={data.releases_text} data-testid="row-releases">
          {data.release_profile && (
            <Switch aria-label="Releases" checked={data.how_far.releases} disabled={dim} data-testid="toggle-releases"
                    onCheckedChange={(v) => onChange({ releaser: v })} />
          )}
        </Row>
      </Card>
      <Card dim={dim}>
        <Row title="Builders at once" text={data.builders_text} data-testid="row-builders">
          <div className="flex items-center border border-foreground bg-field">
            <button type="button" aria-label="One builder fewer" disabled={dim || data.builders_max <= 1} data-ctl data-testid="builders-less"
                    onClick={() => onChange({ builders_max: data.builders_max - 1 })}
                    className="size-8 border-0 bg-transparent p-0 text-lg text-foreground cursor-pointer disabled:cursor-not-allowed">{"−"}</button>
            <b className="min-w-9 text-center" data-testid="builders-count" aria-live="polite">{data.builders_max}</b>
            <button type="button" aria-label="One builder more" disabled={dim || data.builders_max >= 20} data-ctl data-testid="builders-more"
                    onClick={() => onChange({ builders_max: data.builders_max + 1 })}
                    className="size-8 border-0 bg-transparent p-0 text-lg text-foreground cursor-pointer disabled:cursor-not-allowed">+</button>
          </div>
        </Row>
        {data.runtime !== "codex" ? (
          <Row title="Second check" data-testid="row-challenger"
               text={data.challenger ? "A second model checks every commit before the review. Findings land on the ticket." : "Off. Only the reviewer checks a pull request."}>
            <Switch aria-label="Second check" checked={data.challenger} disabled={dim} data-testid="toggle-challenger" onCheckedChange={(v) => onChange({ challenger: v })} />
          </Row>
        ) : data.challenger_note && (
          // A Codex crew has no second check (TR-1853): not offered, and said when a setting turns it on
          <Row title="Second check" data-testid="row-challenger" data-codex="true" text={data.challenger_note}>
            {!data.challenger_required && (
              <Switch aria-label="Second check" checked={data.challenger} disabled={dim} data-testid="toggle-challenger" onCheckedChange={(v) => onChange({ challenger: v })} />
            )}
          </Row>
        )}
        <Row title="Pacing" text={data.pace_text} data-testid="row-pace">
          <Switch aria-label="Pacing" checked={data.pace} disabled={dim} data-testid="toggle-pace" onCheckedChange={(v) => onChange({ pace: v })} />
        </Row>
      </Card>
      <Dialog open={confirm} onOpenChange={setConfirm} data-testid="confirm-ship"
              title="Let the crew merge on its own?"
              description="It will merge a pull request once the reviewer passed it and CI is green, without waiting for you."
              footer={<>
                <Button variant="secondary" onClick={() => setConfirm(false)}>Keep approving</Button>
                <Button data-testid="confirm-ship-yes" onClick={() => { setConfirm(false); onChange({ autonomy: "L4-ship" }); }}>Let it merge</Button>
              </>} />
    </section>
  );
}

const PACE_ON = "Pacing is on. The crew slows down before the plan's limits.";
const PACE_OFF = "Pacing is off. The crew keeps starting builders whatever the plan has left.";

/** What was just changed shows at once, in the words the cell would answer; the next read replaces it. */
function withChange(d: CrewAutonomy, c: AutonomyChange): CrewAutonomy {
  const n = c.builders_max ?? d.builders_max;
  const releases = c.releaser ?? d.how_far.releases;
  return {
    ...d,
    how_far: { value: c.autonomy ?? d.how_far.value, releases },
    releases_text: c.releaser === undefined ? d.releases_text
      : releases ? "The crew may ship a finished milestone when you say so." : "The crew does not ship. Merged work waits.",
    builders_max: n, builders_text: `Up to ${n} ${n === 1 ? "builder" : "builders"} at once`,
    challenger: c.challenger ?? d.challenger,
    pace: c.pace ?? d.pace, pace_text: c.pace === undefined ? d.pace_text : c.pace ? PACE_ON : PACE_OFF,
  };
}

/** The tab with its read: `person` is the address's ?person=, empty for the reader. */
export function AutonomyTabLoad({ sample, person }: { sample: string | null; person: string }) {
  const { data, error, reload } = usePagePolling<CrewAutonomy>(
    () => (sample ? sampleAutonomy(sample, person) : factoryCrewAutonomy(person || undefined)), POLL_MS,
  );
  const [over, setOver] = React.useState<AutonomyChange>({});
  const [problem, setProblem] = React.useState("");
  React.useEffect(() => { setOver({}); }, [data]);
  const onChange = async (c: AutonomyChange) => {
    setProblem("");
    if (sample || !data || !data.can_change || data.whose === "person") return;
    setOver((o) => ({ ...o, ...c }));
    try {
      await changeAutonomy(data.whose, c);
    } catch (e) {
      setOver({});
      setProblem(e instanceof ApiError && e.status === 403 ? "Only an admin can change this."
        : e instanceof ApiError && e.status === 400 && e.message ? e.message : SAVE_FAILED);
    }
    reload();
  };
  const shown = data && withChange(data, over);
  return <AutonomyTabView data={shown} error={error} reload={reload} onChange={(c) => void onChange(c)} problem={problem} />;
}
