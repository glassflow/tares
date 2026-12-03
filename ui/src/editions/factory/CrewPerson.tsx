import * as React from "react";

import { Banner, Button, Select, Skeleton } from "../../components/edition";
import { usePagePolling } from "../usePagePolling";
import { factoryCrewPeople, type CrewPeople } from "./FactoryCrew.api";
import { samplePeople } from "./crewSamples";

// The person dropdown beside the Crew page's heading (TR-1859): whose crews the Crew, Autonomy and Grants tabs
// show. One small read of its own (GET /api/factory/crew/people, the crews and people tables), made on
// whichever of those tabs is open. It opens on the reader; the choice is in the address as ?person=.

const POLL_MS = 30_000;

/** The dropdown, drawn from its read. */
export function PersonFilter({ data, onPerson }: { data: CrewPeople; onPerson: (p: string) => void }) {
  const options = [
    ...data.people.map((p) => ({ value: p.id, label: p.you ? `Your crews (${p.crews})` : `${p.name ?? "A person with no name"} (${p.crews})` })),
    { value: "all", label: `All crews (${data.crews_total})` },
  ];
  return (
    <div data-testid="crew-person-filter">
      <Select label="Whose crews" options={options} value={data.person} onValueChange={onPerson} data-testid="crew-person" />
    </div>
  );
}

/** The dropdown with its read: `person` is the address's ?person=, empty for the reader, and `crew` its
 *  ?crew= (a link to one crew, whose person it then shows when no person is named). */
export function CrewPersonPicker({ sample, person, crew = "", onPerson, onCount }: {
  sample: string | null; person: string; crew?: string; onPerson: (p: string) => void;
  /** Given the open rule proposals' count, for the Rules tab's name on every tab. */
  onCount?: (n: number) => void;
}) {
  const { data, error, reload } = usePagePolling<CrewPeople>(
    () => (sample ? samplePeople(sample, person) : factoryCrewPeople(person || undefined, crew || undefined)), POLL_MS,
  );
  // a new choice reads again at once; the dropdown keeps showing the last answer meanwhile
  const asked = React.useRef(`${person}/${crew}`);
  React.useEffect(() => {
    if (asked.current === `${person}/${crew}`) return;
    asked.current = `${person}/${crew}`;
    reload();
  }, [person, crew, reload]);
  React.useEffect(() => { if (data && typeof data.rules_open === "number") onCount?.(data.rules_open); }, [data, onCount]);
  if (data) return <PersonFilter data={data} onPerson={onPerson} />;
  if (error) {
    return (
      <Banner tone="error" action={<Button variant="secondary" onClick={reload}>Retry</Button>} data-testid="crew-person-failed">
        <b>The list of people did not load.</b> <span className="text-foreground">Try again in a moment.</span>
      </Banner>
    );
  }
  // as tall as the dropdown with its label, so nothing moves when it comes
  return <Skeleton data-testid="crew-person-loading" className="h-[58px]" width="100%" />;
}
