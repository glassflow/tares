// One table from every status the console shows to the tone it reads in (TR-1265). A page looks its
// status up here and renders it with StatusLabel or StatusDot; it never picks a colour itself.
//
// Each table is `satisfies Record<TheApiUnion, Tone>`, so a status added to an API type later fails
// tsc until it has a tone here. The gallery (/dev/components) walks every table, in light and dark.
//
// The tones (.impeccable.md, States): working is live work and the only amber; waiting is a person's
// turn or a pause; ready is jade; done is plain; bad is rose; quiet is not started, stale or out of play.
//
// Where a key here is also a key of the shared STATUS table (paper-kit) and STATUS gives the tone this
// console already showed, the entry reads it from STATUS, so the console and the desktop cannot drift on
// it. Where STATUS would change a tone (source.starting, resource.waiting), the console's own stays and
// is marked below: moving a tone is not part of sharing the table.
import { STATUS, type StatusKey, type Tone } from "@paper-kit";
import type { ProjectState } from "../../editions/factory/FactoryProjects.api";
import type { ProjectPageState, PrState, TicketState, TicketTurn } from "../../editions/factory/FactoryProject.api";
import type { StateKey } from "../../editions/factory/FactoryTickets.api";
import type { TicketStateKey } from "../../editions/factory/FactoryTicket.api";
import type { MemberState } from "../../editions/factory/FactoryCrew.api";
import type { HomeCrewState } from "../../editions/factory/home.types";
import type { CiState } from "../../editions/factory/FactoryReviews.api";
import type { HealthState } from "../../editions/factory/FactoryReport.api";
import type { RepoCheckState } from "../../editions/factory/FactorySetup.api";
import type { CrewState, Project, ProjectSession, TicketStatus } from "../../types";

const shared = (key: StatusKey): Tone => STATUS[key].tone;

/** A source's health as tares/runtime.py SourceHealth.status sends it. The API types it as a string. */
export type SourceHealthState = "starting" | "ok" | "error" | "paused" | "push";
type SessionState = NonNullable<ProjectSession["state"]>;
/** A review round, a review finding and a crew call, as tares/screens/factory_ticket.py words them. A fixed
 *  finding is sent as a phrase ("fixed in round 3"), so the page keys it from its own open/fixed flag. */
export type ReviewVerdict = "passed" | "asked for changes" | "blocked";
export type FindingState = "open" | "fixed";
export type CallState = "waiting for you" | "confirmed" | "you changed it";
/** "changes asked" -> "changes_asked": several screens send states in words, and toneOf keys them this way. */
type Keyed<S extends string> = S extends `${infer A} ${infer B}` ? Keyed<`${A}_${B}`> : S;

// A project's own status (TR-1831): an open one shows no tag, so its tone is never drawn.
const project = {
  draft: "quiet",
  open: shared("building"),
  later: "quiet",
  done: shared("done"),
  finished: "done",
} satisfies Record<ProjectState | ProjectPageState, Tone>;

// A ticket's state, by key. The project page sends the same states in words ("in review"); `ticketTone`
// maps both. A merged ticket stays jade: the dot that tells a list "this one landed".
const ticket = {
  to_do: "quiet",
  in_progress: "working",
  in_review: "waiting",
  changes_asked: "waiting",
  blocked: shared("blocked"),
  merged: "ready",
  canceled: "quiet",
} satisfies Record<StateKey | TicketStateKey | Keyed<TicketState>, Tone>;

// Whose turn a ticket is. A person's turn is the one waiting tone (ready for you); stuck is rose; a
// ticket queued behind another is quiet, not an error: nothing is wrong, it is next in line.
const turn = {
  to_do: "quiet",
  queued: "quiet",
  building: shared("building"),
  reviewing: "working",
  changes_asked: "working",
  checks_running: "working",
  checks_failing: "bad",
  ready_for_you: "waiting", next_to_merge: "working",
  merging: "working",
  stuck: "bad",
  merged: "ready",
  closed: "done",
  canceled: "quiet",
} satisfies Record<TicketTurn, Tone>;

const pr = {
  open: "waiting",
  draft: "quiet",
  merged: "ready",
  closed: "quiet",
} satisfies Record<PrState, Tone>;

const ci = {
  ok: "ready",
  bad: "bad",
  go: "working",
  none: "quiet",
} satisfies Record<CiState, Tone>;

// A crew member (Crew page, Home) and a crew session (legacy project and crew pages). "Not heard" and
// a quiet session are stale, not broken: a dashed neutral line. Idle is a turn that ended with
// nobody needed, which is healthy: jade, as Crew and Home always showed it.
const crew = {
  working: "working",
  idle: "ready",
  waiting: shared("waiting"),
  waiting_for_you: shared("waiting_for_you"),
  not_heard: "quiet",
  quiet: "quiet",
  replaced: "done",
  ended: "done",
} satisfies Record<Keyed<MemberState | HomeCrewState> | CrewState | SessionState, Tone>;

// A review round, a finding in it, and a call the crew made that you can confirm or change.
const verdict = {
  passed: "ready",
  asked_for_changes: "waiting",
  blocked: shared("blocked"),
} satisfies Record<Keyed<ReviewVerdict>, Tone>;

const finding = {
  open: "waiting",
  fixed: "ready",
} satisfies Record<FindingState, Tone>;

const call = {
  waiting_for_you: shared("waiting_for_you"),
  confirmed: "ready",
  you_changed_it: "done",
} satisfies Record<Keyed<CallState>, Tone>;

// A push source has no poll loop, so its health is not measured: quiet, not jade. A source that is
// starting reads quiet here, where STATUS.starting is working: the console keeps its own.
const source = {
  starting: "quiet",
  ok: "ready",
  error: "bad",
  paused: "waiting",
  push: "quiet",
} satisfies Record<SourceHealthState, Tone>;

// A part on the All resources page (tares/resources.py): a connection's health, a rule's switch, an
// agent's wiring, a tool's credentials, a key's use. One table, because the page lists them in one grammar.
export type ResourceState =
  | "receiving" | "silent" | "error" | "paused" | "waiting"
  | "active" | "on" | "on_handoff" | "off"
  | "set" | "no_credentials" | "used" | "never_used";
const resource = {
  receiving: "ready",
  silent: "waiting",
  error: "bad",
  paused: "waiting",
  waiting: "quiet", // STATUS.waiting is waiting; a part that waits on a source reads quiet here today
  active: "ready",
  on: "ready",
  on_handoff: "quiet",
  off: "quiet",
  set: "ready",
  no_credentials: "bad",
  used: "ready",
  never_used: "quiet",
} satisfies Record<ResourceState, Tone>;

// A project that is not a factory project, by its own status (types.ts Project.status), on the page a
// factory cell shows for it. A draft never shows there (it opens at its setup), but the table covers it.
const projectRun = {
  active: "ready",
  paused: "waiting",
  error: "bad",
  draft: "quiet",
  done: shared("done"),
} satisfies Record<Project["status"], Tone>;

// The legacy project docs' ticket status.
const docTicket = {
  todo: "quiet",
  in_progress: "working",
  done: shared("done"),
  canceled: "quiet",
} satisfies Record<TicketStatus, Tone>;

// A project's health line on the Report. Slipping needs a person's look, so it reads as their turn.
const health = {
  on_track: "ready",
  slipping: "waiting",
  stuck: "bad",
} satisfies Record<HealthState, Tone>;

// What a review tool's connection test found on one repository (TR-1972). Only a review it finished there lately is
// jade; not known is a person's turn, a refusal is rose.
const repoCheck = {
  reviewed: "ready",
  seen: "waiting",
  unverified: "waiting",
  unreadable: "waiting",
  denied: "bad",
  invalid: "bad",
} satisfies Record<RepoCheckState, Tone>;

/** Every table, by domain. The gallery and its test walk this, so a new domain shows up there too. */
export const STATUS_TONES = { project, ticket, turn, pr, ci, crew, verdict, finding, call, source, resource, projectRun, docTicket, health, repoCheck } as const;
export type StatusDomain = keyof typeof STATUS_TONES;

/** The tone of a status the API sends as a plain string. An unknown one reads quiet and warns once,
 *  so a new backend state is visible in the console log instead of silently borrowing a colour. */
export function toneOf<D extends StatusDomain>(domain: D, status: string | null | undefined): Tone {
  const table = STATUS_TONES[domain] as Record<string, Tone>;
  const key = (status ?? "").toLowerCase().replace(/ /g, "_");
  const tone = table[key];
  if (tone) return tone;
  const seen = `${domain}:${status}`;
  if (status && !warned.has(seen)) {
    warned.add(seen);
    console.warn(`[status] no tone for ${domain} status "${status}"; showing it as quiet`);
  }
  return "quiet";
}
const warned = new Set<string>();
