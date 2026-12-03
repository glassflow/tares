import { Link } from "react-router-dom";

import { ListRow, ListSection } from "../../components/edition";
import { useCloud } from "../../cloud";
import { CopyCommand } from "../StartChecklist";
import { onThisMachine, taresAddress } from "./crewCommand";

// Commands: the terminal commands of the factory on one page, so a person who started in the console
// or the desktop app finds them without the docs. Nothing is read: the list is fixed. A Tares on this
// machine at another port than 8787 is named once, above the list, by the line that sets TARESD_URL.

type Row = { command: string; does: string };
type Group = { title: string; rows: Row[] };

export function commandGroups(local: boolean): Group[] {
  return [
    {
      title: "Start and stop",
      rows: [
        { command: "tares factory crew up",
          does: "Starts the crew: the orchestrator, the reviewer and the watch that keeps them running. The first time, it asks to trust the crew's folder." },
        { command: "tares factory crew down",
          does: "Stops the watch and every crew member. Tares keeps the projects, the tickets and your answers; crew up brings the crew back." },
        { command: 'tares factory crew halt "why"',
          does: "Stops risky actions across the crew at once, for example while you check something." },
        { command: "tares factory crew resume", does: "Lifts the halt." },
      ],
    },
    {
      title: "See what the crew is doing",
      rows: [
        { command: "tares factory crew status",
          does: "One line per crew member: what it is doing or waiting for, the questions for you, and one line per project." },
        { command: "tares factory projects", does: "Every project handed to the crew, with its progress." },
        { command: "tares factory crew desk", does: "The questions waiting for you, each in full." },
        { command: "tares factory crew logs orchestrator",
          does: "A crew member's recent output. Use reviewer, or a builder's name from crew status." },
        { command: "tares factory crew attach orchestrator",
          does: "Opens a crew member in this terminal. To leave it running, press the left arrow and then Esc." },
      ],
    },
    {
      title: "Plan and check",
      rows: [
        { command: "tares factory spec",
          does: "Plans a new project with Claude, in the repo it builds on. It ends with the hand-over to the crew." },
        { command: "tares factory doctor", does: "Checks everything the crew needs and says how to fix what is missing." },
      ],
    },
    local
      ? {
          title: "Tares on this machine",
          rows: [
            { command: "tares up",
              does: "Starts Tares and this console. Stop it with Ctrl+C. Stop the crew first, and start it again after Tares." },
          ],
        }
      : {
          title: "A new machine",
          rows: [
            { command: "uv tool install tares", does: "Installs the command line that starts and watches the crew." },
            { command: "tares login", does: "Signs this machine in, so the crew on it reports here." },
          ],
        },
  ];
}

function CommandRow({ r }: { r: Row }) {
  return (
    <ListRow className="grid grid-cols-1 items-start gap-y-2 md:grid-cols-[minmax(0,360px)_1fr] md:gap-x-6" data-testid="command-row">
      <div className="min-w-0"><CopyCommand command={r.command} /></div>
      <p className="m-0 text-sm text-muted-foreground">{r.does}</p>
    </ListRow>
  );
}

export function FactoryCommandsView({ local, address }: { local: boolean; address?: string | null }) {
  return (
    <div className="grid min-w-0 max-w-[1100px] grid-cols-[minmax(0,1fr)] gap-5 md:gap-6" data-testid="factory-commands">
      <div>
        <h1 className="m-0 mb-1.5 text-[22px] md:text-[28px]">Commands</h1>
        <p className="m-0 max-w-[640px] text-[15px] text-muted-foreground">
          The commands you type in a terminal to start, stop and follow your crew. To change how it works,
          go to <Link to="/setup" className="text-foreground underline underline-offset-2">Set up your factory</Link>.
        </p>
      </div>
      {address && (
        <div className="grid min-w-0 grid-cols-[minmax(0,1fr)] gap-2 text-sm" data-testid="commands-address">
          <p className="m-0 text-muted-foreground">This Tares is not on the usual port, so first tell each new terminal where it is:</p>
          <div className="min-w-0"><CopyCommand command={`export TARESD_URL=${address}`} /></div>
        </div>
      )}
      {commandGroups(local).map((g) => (
        <ListSection key={g.title} title={g.title} data-testid="command-group">
          {g.rows.map((r) => <CommandRow key={r.command} r={r} />)}
        </ListSection>
      ))}
    </div>
  );
}

export default function FactoryCommands() {
  const cloud = useCloud();
  const local = onThisMachine(cloud.hosted);
  return <FactoryCommandsView local={local} address={taresAddress(local)} />;
}
