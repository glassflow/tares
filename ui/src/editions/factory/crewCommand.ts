// How a crew command is written for this console: every tares command looks for Tares at port 8787
// when nothing names it (tares/start_steps.py crew_command), so a Tares on this machine at another port
// is named in the command itself.

const LOCAL_PORT = "8787";
const LOOPBACK = new Set(["127.0.0.1", "localhost", "::1", "[::1]"]);

/** The console is served by a Tares on the machine whose browser opened it (not a Tares Cloud cell). */
export function onThisMachine(hosted: boolean, loc: Pick<Location, "hostname"> = window.location): boolean {
  return !hosted && LOOPBACK.has(loc.hostname.toLowerCase());
}

/** This Tares's address when the crew commands must be told it: on this machine, off port 8787. */
export function taresAddress(local: boolean, loc: Pick<Location, "port" | "origin"> = window.location): string | null {
  return local && (loc.port || LOCAL_PORT) !== LOCAL_PORT ? loc.origin : null;
}

/** `words` as typed in a terminal here: with TARESD_URL in front for a local Tares off port 8787. */
export function crewCommand(words: string, local: boolean, loc: Pick<Location, "port" | "origin"> = window.location): string {
  const address = taresAddress(local, loc);
  return address ? `TARESD_URL=${address} ${words}` : words;
}
