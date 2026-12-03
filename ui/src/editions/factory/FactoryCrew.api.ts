// The bodies of the Crew page's reads on a factory cell (tares/screens/factory_crew.py, TR-1856, TR-1859):
// the person dropdown above the tabs (GET /api/factory/crew/people), the Crew tab (GET /api/factory/crew),
// one opened crew (GET /api/factory/crew/{crew_id}), the Autonomy tab (GET /api/factory/crew/autonomy)
// and the Rules tab (GET /api/factory/crew/rules). Every sentence is worded for people and shown as it is. What a member
// is doing, a project's name and a rule's text carry a person's own words, so the page shows every
// string as text, never as markup. `station` is only the key for the detail call; the page never shows it.

import { request } from "../../api";

export type MemberState = "working" | "idle" | "waiting for you" | "not heard" | "ended";

export interface CrewMember {
  station: string;
  /** "Orchestrator", "Reviewer", "Releaser" or "Builder". */
  role_label: string;
  state: MemberState;
  /** The state in words with its length: "Working", "Idle for 8 minutes", "Not heard from in 2 hours, last seen working". */
  state_text: string;
  /** What it is doing; empty when that would only say what its role does. */
  doing: string;
  /** "12 seconds ago", or null when the station was never heard from. */
  heard: string | null;
  memory_pct: number | null;
  /** "Memory 82% full", or null when there is no reading. */
  memory_text: string | null;
  helpers: number;
  /** The id of the member's crew, for the detail call: crews repeat station names. */
  crew?: string | null;
  /** What it runs on (TR-1600): "claude_code" or "codex". */
  runtime?: string;
  /** The runtime and its model in words: "Codex, gpt-5.6-luna", "Codex, its account's default model", "Claude Code". */
  runtime_text?: string;
  /** A Codex member's use in its current session: "12,300 tokens this session", or "Usage unknown: ...". */
  usage_text?: string | null;
  /** True when the crew stopped it (its guard was off, or a turn could not be compared); `doing` says why. */
  stopped?: boolean;
  /** A quiet member the viewer may mark ended (the crew's own person, or an admin). */
  can_end?: boolean;
  /** A builder's ticket (TR-1899), from the rows the opened crew already reads: null for a builder that holds
   *  none, absent for the other roles. */
  ticket?: HeldTicket | null;
}

/** The ticket a builder holds and where its work is: the ticket's page, the repo and the pull request. */
export interface HeldTicket {
  ref: string;
  title: string;
  stage: "doing" | "review" | "changes";
  href: string;
  repo: string | null;
  /** `url` is null when the builder reported none that is a web address. */
  pr: { number: number; url: string | null } | null;
}

/** One crew's line (TR-1223, TR-1856): from the crews table, no session read. */
export interface CrewLine {
  id: string;
  person: { id: string | null; name: string | null };
  machine: string;
  /** True when the person has more than one crew: then the machine tells them apart. */
  machine_shown: boolean;
  mine: boolean;
  /** The crew's own name (crew_name in its crew.json), "crew" when it was never given one. */
  name: string;
  /** Every station's newest session ended: the page puts it away under "Show N ended crews". */
  ended: boolean;
  /** "Last active 3 hours ago". */
  last_active: string;
  last_seen: string | null;
}

/** A person the page can show the crews of: the viewer first (`you`, no name), then the others by name. */
export interface CrewPerson { id: string; name: string | null; crews: number; you: boolean }

export interface CrewBuilders {
  /** `id` is null for builders that are not on a project the cell knows. */
  project: { id: string | null; name: string; icon?: string | null };
  members: CrewMember[];
}

/** One crew, opened: its members, each from its station's newest session. */
export interface CrewOpened {
  id: string;
  ended: boolean;
  /** "Working, last heard 12 seconds ago", "Not heard from in 2 hours, last seen idle", "Not running" or "Not started". */
  summary: string;
  talk_to: CrewMember | null;
  reviewer: CrewMember | null;
  releaser: CrewMember | null;
  /** The builders on the crew now; no finished builder. */
  builders: CrewBuilders[];
  /** Every member not ended is quiet. */
  all_quiet: boolean;
  /** Every station not ended is quiet, those the viewer does not see and the helpers included, and the
   *  viewer may mark the whole crew ended (POST /api/factory/crew/{id}/end). */
  can_end: boolean;
  now: string;
}

export interface CrewLimit {
  kind: string;
  /** "Current 5 hours" or "This week". */
  label: string;
  pct: number;
  resets: string | null;
  resets_at: string | null;
  /** "11% used, resets Friday". */
  text: string;
}

/** One person's Claude plan (TR-1857): the person whose crews the tab shows. */
export interface CrewPlan {
  person: string;
  /** "Your Claude plan" or "Kim's Claude plan". */
  title: string;
  known: boolean;
  limits: CrewLimit[];
  /** "No Claude plan reading from this crew yet." while that person's crews have sent none, "Nothing to show from
   *  this crew's plan yet." for a reading with no limit shown and no week, else null. */
  empty_text: string | null;
  /** What that person's crews spent over 7 days, the largest first. */
  by_project: { name: string; share_text: string; cost_text: string }[];
}

export interface CrewProposal {
  id: string;
  text: string;
  /** Always "the reviewer" today. */
  from: string;
  when: string;
  /** Where accepting it writes the rule: "For shop" (that project's AGENTS.md) or "For every project". */
  for?: string;
  /** The tickets the finding came back in, as "shop T3". A rule belongs to no crew. */
  tickets?: string[];
  /** The project a rule of one project is for, so the page can link its Docs and memory. */
  project?: { id: string; name: string } | null;
}

/** The person dropdown above the Crew page's tabs: whose crews the Crew, Autonomy and Grants tabs show. */
export interface CrewPeople {
  /** The one chosen: a person's id, or "all". */
  person: string;
  people: CrewPerson[];
  crews_total: number;
  /** How many rule proposals are open, for the Rules tab's name on every tab. */
  rules_open?: number;
  now: string;
}

/** The Crew tab. */
export interface CrewPage {
  /** Whose crews `crews` holds: a person's id, or "all". */
  person: string;
  /** `person` is the reader. */
  mine: boolean;
  crews_total: number;
  crews: CrewLine[];
  /** The crew a link named (`?crew=<id>`), for the page to open; null without one. */
  open_crew?: string | null;
  /** How many rule proposals are open, for the Rules tab's name. */
  rules_open: number;
  /** A sentence while that person's plan presses on their crews, else null. */
  pacing: string | null;
  /** Null under All crews when the crews belong to more than one person, and for a person with no crew. */
  plan: CrewPlan | null;
  now: string;
}

export type Autonomy = "L3-review" | "L4-ship";

/** The Autonomy tab (TR-1859): the chosen person's crew settings, or the team's ceiling. */
export interface CrewAutonomy {
  /** The person shown, or "all" for the team's ceiling. */
  person: string;
  /** "mine" (changed here), "person" (someone else's, read only) or "team" (the team's ceiling). */
  whose: "mine" | "person" | "team";
  /** "Your autonomy", "Kiran Nambiar's autonomy" or "The team's ceiling". */
  title: string;
  lead: string;
  /** "The team allows up to merge. Yours can be stricter, not looser."; null for the team and the cell's own person. */
  team_line: string | null;
  /** Why the controls are off ("Only an admin can change these."), or null. */
  read_only: string | null;
  can_change: boolean;
  /** What the team's ceiling forbids the reader's own settings, each a sentence, or null. */
  locked?: { merge_on_its_own: string | null; second_check_off: string | null };
  /** `value` is null on the team's view while the team set no autonomy: neither choice is picked. */
  how_far: { value: Autonomy | null; releases: boolean };
  release_profile: boolean;
  releases_text: string;
  builders_max: number;
  builders_text: string;
  challenger: boolean;
  pace: boolean;
  pace_text: string;
  /** What a new crew starts on: "claude_code" or "codex". No second check happens on a Codex crew (TR-1853). */
  runtime?: string;
  /** The team's value holds the reader to the second check: their own cannot turn it off. */
  challenger_required?: boolean;
  /** On Codex: what the second check being on means, worded; null when it is off (the row is not shown) and on
   *  Claude Code, where the row says it itself. */
  challenger_note?: string | null;
  now: string;
}

/** The fields the Autonomy tab changes; each call sends only the one given. */
export type AutonomyChange = Partial<{ autonomy: Autonomy; releaser: boolean; challenger: boolean; builders_max: number; pace: boolean }>;

/** The Rules tab. */
export interface CrewRules {
  rule_proposals: CrewProposal[];
  /** The shared rules (AGENTS.md) on Docs and memory, where an accepted rule for every project goes. */
  rules_href: string;
  now: string;
}

/** One line of a member's session, from GET /api/crew/{station}. */
export interface MemberLine {
  at: string | null;
  type: string | null;
  text: string;
}

/** One item of a member's session as a conversation (tares/crew_conversation.py, TR-1177). */
export interface ConvoSaid { kind: "said"; at: string | null; text: string }
export interface ConvoAsked { kind: "asked"; at: string | null; text: string; from: string; quiet: boolean }
export interface ConvoDivider { kind: "divider"; at: string | null; text: string }
export interface ConvoTool {
  kind: "tool"; at: string | null; id: string; name: string; summary: string;
  /** The call's input as JSON text, and its result's text (null while no result came back); both cut
   *  in the list, `more` true when the output was: GET /api/crew/{station}/tool/{id} has it whole. */
  input: string; output: string | null; failed: boolean; ms: number | null; more: boolean;
}
export type ConvoItem = ConvoSaid | ConvoAsked | ConvoDivider | ConvoTool;

/** The part of GET /api/crew/{station} the fold reads. */
export interface MemberDetail {
  /** The command that opens the member's session in a terminal. */
  attach: string;
  recent: MemberLine[];
  /** The session's last lines as a conversation, oldest first, and the line it starts at. */
  conversation?: ConvoItem[];
  conversation_from?: number;
}

/** `?person=` and `?crew=` (a link to one crew), as the page's address holds them. */
const whoseQ = (person?: string, crew?: string) => {
  const q = new URLSearchParams();
  if (person) q.set("person", person);
  if (crew) q.set("crew", crew);
  const qs = q.toString();
  return qs ? `?${qs}` : "";
};

export const factoryCrewPeople = (person?: string, crew?: string) =>
  request<CrewPeople>(`/api/factory/crew/people${whoseQ(person, crew)}`);

export const factoryCrewAutonomy = (person?: string, crew?: string) =>
  request<CrewAutonomy>(`/api/factory/crew/autonomy${whoseQ(person, crew)}`);

/** Saves the reader's own crew settings (all their crews), or, for an admin, the team's ceiling. */
export const changeAutonomy = (whose: "mine" | "team", change: AutonomyChange) =>
  request<unknown>(whose === "team" ? "/api/crew/settings/team" : "/api/crew/settings",
                   { method: "PUT", body: JSON.stringify(change) });

export const factoryCrew = (person?: string, crew?: string) =>
  request<CrewPage>(`/api/factory/crew${whoseQ(person, crew)}`);

/** One crew's members, read when its line is opened. */
export const factoryCrewOpened = (id: string) => request<CrewOpened>(`/api/factory/crew/${encodeURIComponent(id)}`);

export const factoryCrewRules = () => request<CrewRules>("/api/factory/crew/rules");

/** Marks every station of a quiet crew ended, the ones the viewer does not see included. */
export const endCrew = (crew: string) =>
  request<CrewOpened>(`/api/factory/crew/${encodeURIComponent(crew)}/end`, { method: "POST", body: "{}" });

/** Marks a quiet member's session ended (POST /api/crew/{station}/end); its next line turns it back. */
export const markEnded = (station: string, crew: string) =>
  request<unknown>(`/api/crew/${encodeURIComponent(station)}/end?crew=${encodeURIComponent(crew)}`,
                   { method: "POST", body: JSON.stringify({ reason: "marked ended" }) });

/** What a member did lately, read only when its fold is opened. */
const crewQ = (crew?: string | null) => (crew ? `crew=${encodeURIComponent(crew)}` : "");

export const crewMember = (station: string, at?: { before?: number; since?: number }, crew?: string | null) => {
  const extra = at?.before !== undefined ? `&before=${at.before}` : at?.since !== undefined ? `&since=${at.since}` : "";
  return request<MemberDetail>(`/api/crew/${encodeURIComponent(station)}?recent=0&conversation=200${extra}${crew ? `&${crewQ(crew)}` : ""}`);
};

/** One tool call's whole output, for a card whose output the list cut. */
export const crewToolOutput = (station: string, id: string, crew?: string | null) =>
  request<{ output: string; failed: boolean }>(`/api/crew/${encodeURIComponent(station)}/tool/${encodeURIComponent(id)}${crew ? `?${crewQ(crew)}` : ""}`)
    .then((r) => r.output);

/** Asks for a new reading of the member's memory; the crew's machine answers within seconds. */
export const readMemoryAgain = (station: string, crew?: string | null) =>
  request<unknown>(`/api/crew/${encodeURIComponent(station)}/context${crew ? `?${crewQ(crew)}` : ""}`, { method: "POST" });

/** A person decides a rule the reviewer proposed. */
export const decideRule = (id: string, decision: "accept" | "reject") =>
  request<unknown>(`/api/rule-proposals/${encodeURIComponent(id)}/${decision}`, { method: "POST", body: "{}" });
