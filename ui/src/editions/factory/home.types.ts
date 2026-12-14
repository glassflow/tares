import type { ReactNode } from "react";
import type { StartBlock } from "../StartChecklist.api";
import type { ProjectBudget } from "./FactoryProject.api";

// The body of GET /api/home on a factory cell (tares/factory_home.py). Every string is worded for
// people and shown as it is.

export type HomeItemKind =
  | "prs_to_review"
  | "ready_to_start"
  | "calls_to_confirm"
  | "question"
  | "permission"
  | "milestone_to_accept"
  | "signoff"
  | "grant"
  | "desk"
  | "rule"
  | "terminal";

// What a button does on the page when it is not a link.
export type HomeVerb =
  | "copy"
  | "keep_assumptions"
  | "keep_batch"
  | "allow"
  | "answer"
  | "choose"
  | "agree"
  | "decline"
  | "close"
  | "later"
  | "approve_merge"
  | "accept_milestone";

// A link (`href`) or something the page does (`do`), never both.
export interface HomeAction {
  label: string;
  primary: boolean;
  href?: string;
  do?: HomeVerb;
  [extra: string]: unknown;
}

export interface HomeRef {
  id: string;
  name: string;
  /** A project's emoji, when the ref is a project and it has one. */
  icon?: string | null;
}

export interface HomeItem {
  id: string;
  /** The people it waits for, by person id (the cell's one rule, factory_owners). */
  for_people?: string[];
  /** Any admin may act on it (a grant that waits for an admin). */
  for_admin?: boolean;
  /** Its project has no lead, so it fell to the admins: the meta says "No lead, set one". */
  no_lead?: boolean;
  /** On a project page's "Waiting for others": the first person it waits for. */
  for_person?: { id: string; name: string } | null;
  kind: HomeItemKind;
  label: string;
  title: string;
  detail: string;
  meta: string;
  project: HomeRef | null;
  repo: string | null;
  // who it comes from; {crew: true, name: "Your crew"} for the crew
  from: (Partial<HomeRef> & { crew?: boolean; name: string; picture?: string | null }) | null;
  since: string | null; // ISO time it began to wait
  waited: string; // "just now", "5 minutes", "6 days"
  actions: HomeAction[];
  /** The tickets the item is about (the pull requests to review); empty for an item about no ticket. */
  tickets?: string[];
  /** Short lines shown one under the other below the detail (the calls in a "crew answers to confirm" item). */
  lines?: string[];
  /** The desk items (D numbers) a grouped item took in: the pull requests to review, the answers to
   *  confirm. A desk item's own row names its number in `id`. */
  desk_labels?: string[];
  /** The decision in one line, verb first ("Merge PR 336"); a question's is the question (TR-1447).
   *  Absent on a cell from before it. */
  ask?: string | null;
  /** What waits on the answer ("T4 and 2 more tickets", "M2: search"); null when nothing does (TR-1448). */
  holds_up?: string | null;
  /** A pull request's CI and drift as Tares last read them (TR-1449); null on every other item.
   *  `ci` and `behind_by` are null until read; `line` says both in one sentence. */
  checks?: { ci: "passing" | "failing" | "running" | "none" | null; behind_by: number | null; line: string } | null;
  /** Holds crew work up until the person answers; such items come first (TR-1021). */
  blocking?: boolean;
  /** Waited more than a week and holds nothing up: folded under "N older things". */
  older?: boolean;
  /** A desk question's options and the crew's recommendation, answered on the row. */
  question?: { desk: string; options: string[]; recommendation: string | null; why?: string | null; blocks: string | null } | null;
}

// A project the person leads with a question open for someone else, so it is not ready to start.
export interface HomeWaitingOn {
  project: HomeRef;
  title: string;
  detail: string;
  open_questions: { id: string; to: HomeRef | null; asked_at: string | null; waited: string }[];
  actions: HomeAction[];
  no_lead?: boolean; // nobody leads the project; it shows here because it falls to the cell's first person
}


// The limit on how far a crew may go, in words: the person's own and the team's.
export interface HomeCrewLimit {
  mine: string;
  team: string;
  text: string;
}

export interface HomeArea {
  repo: string;
  note: string; // "1 question open", "nothing waiting"
}

// "not heard" is a station silent for a while; "waiting" says why in `doing`.
export type HomeCrewState = "working" | "idle" | "waiting" | "not heard" | "ended";

export interface HomeCrewMember {
  station: string;
  role: string;
  name: string;
  state: HomeCrewState;
  since: string;
  doing: string;
  memory_pct: number | null;
  memory: string | null;
}

export interface HomeCrew {
  running: boolean;
  heard_at: string | null;
  heard: string | null;
  where: string | null;
  summary: string;
  members: HomeCrewMember[];
  how_far: { autonomy: string; releases: boolean; text: string };
  desk_open: number;
}

/** One always-on member of the crew as the first-run panel shows it. */
export interface OnboardingMember {
  state: "running" | "quiet" | "stopped" | "starting" | "none";
  last_at: string | null;
}


/** One thing the machine needs for the crew's runtime: a command to copy and what it is for. */
export interface RuntimeNeed { key: string; title: string; command: string; text: string }

/** runtime_guide.block: what new crews start on (`new`), the crew the page named and its pinned runtime
 *  (`crew`, null when none was named: `?crew=<id>`), what the caller's crew last reported on (`reported`,
 *  said apart, never the guidance), and for the one that counts (`runtime`: the named crew's, else a new
 *  crew's) its needs, how to check the machine and how a project is planned. `line` says it in words. */
export interface RuntimeGuide {
  runtime: string;
  title: string;
  new: string;
  new_title: string;
  crew: string | null;
  crew_title: string | null;
  reported: string | null;
  reported_title: string | null;
  preview: boolean;
  line: string;
  needs: RuntimeNeed[];
  also: string;
  check: { command: string; text: string };
  change: { command: string; text: string };
  plan: { command: string; app: string; text: string; hand_over: string };
}

export interface HomeOnboarding {
  choices: {
    chosen: boolean;
    autonomy: "L3-review" | "L4-ship" | null;
    releaser: boolean | null;
    builders_max: number | null;
    /** What the form starts on; the cell's own defaults, saved only when the person confirms. */
    defaults: { autonomy: "L3-review" | "L4-ship"; releaser: boolean; builders_max: number };
  };
  github: { connected: boolean; text: string };
  machine: { name: string; version: string; at: string | null };
  /** This Tares runs on the machine whose browser asks (factory_home.here): no install and no
   *  Tares Cloud sign-in, the crew starts here. The rest is only there when `local`. */
  here?: { local: boolean; address?: string; auth?: boolean; machine?: string; version?: string };
  /** The crew's coding runtime and what it needs on the machine (tares/runtime_guide.py, TR-1963): the
   *  runtime the caller's crew is on, else the one a new crew starts on. Older Tares sends none. */
  runtime?: RuntimeGuide;
  crew: {
    machine: string;
    orchestrator: OnboardingMember;
    reviewer: OnboardingMember;
    builders: { live: number; max: number };
    up: boolean;
    /** The crew has run before, running or not now: setup stays done after `crew down`. */
    ran?: boolean;
  };
}

/** The people and open projects a person joining sees (factory_home.joiner_team). Both lists arrive
 *  ordered, and a private project the person is not on is not in them: `private` stands for each, with
 *  only whom to ask, its lead. */
export interface HomeTeam {
  people: HomeTeamPerson[];
  projects: HomeTeamProject[];
  private?: { lead: { name: string } | null }[];
}

export interface HomeTeamPerson {
  id: string;
  name: string;
  is_admin: boolean;
  you: boolean;
  crew_running: boolean;
  /** When a crew of theirs was last heard from; null when none ever was. */
  last_heard: string | null;
}

export interface HomeTeamProject {
  id: string;
  name: string;
  icon?: string | null;
  goal?: string;
  scope?: "team" | "private";
  lead: { id: string; name: string } | null;
  members: { id: string; name: string }[];
}

/** Whether the person is joining a factory someone else set up (factory_home.joiner_block). */
export interface HomeJoiner {
  /** True for a person other than the owner once the team's choices are saved and another person's crew
   *  has reported. It stays true after the person's own steps are done. */
  joining: boolean;
  team_settings: {
    autonomy: "L3-review" | "L4-ship" | null;
    releaser: boolean | null;
    builders_max: number | null;
    challenger: boolean | null;
  } | null;
  team_crews: number;
  own_crew_up: boolean;
  /** Sent only while `joining`. */
  team?: HomeTeam;
}

/** The Start steps; a person joining also gets what the team already set, in words. Either line may be
 *  empty. */
export interface HomeStart extends StartBlock {
  team?: { settings_text: string; github: string };
}

/** Where an answer was given, as the cell records it (tares/answers.py): Home is `console`; `feed` is
 *  what rows from the old feed page still say. `message` is a reply by message. */
export type HomeVia = "feed" | "console" | "session" | "message";

/** The cell's record of one answer (GET /api/answers), read for a link to an item that no longer waits. */
export interface HomeAnswered {
  id: string;
  ask: string;
  /** Null for an answer that is neither: an option picked or words given to a question. */
  choice: "yes" | "no" | null;
  /** What was pressed or said, in its own words ("Postgres", "Later", "Agree"). */
  said: string;
  by: string;
  at: string;
  via: HomeVia;
}

export interface HomeData {
  edition: "factory";
  headline: string;
  waiting_for_you: HomeItem[];
  waiting_total: number;
  // One sentence on what waits for the person; only a cell with more than one person sends it.
  summary?: string;
  // Only a cell with more than one person sends the keys below.
  you_are_waiting_on?: HomeWaitingOn[];
  // Home lists no project (TR-1275, TR-1831): how many are open, for the first-run hint.
  project_count: number;
  crew_limit?: HomeCrewLimit;
  areas?: HomeArea[];
  finished_count: number;
  later_count?: number; // projects kept for later, off the home
  crew: HomeCrew;
  /** The command that plans a project with the crew (`tares factory spec`), shown while there is none. */
  plan_command?: string;
  // The Start checklist (tares/start_steps.py); absent in older answers and in samples that skip it.
  start?: HomeStart;
  // What the first-run panel shows beside it (tares/crew_onboarding.py); absent in older answers.
  onboarding?: HomeOnboarding;
  // Absent in older answers and in samples.
  joiner?: HomeJoiner;
  /** The open projects at 80% of their monthly budget or more, those over first (tares/budget.py);
   *  absent in older answers and in samples. */
  budgets?: HomeBudget[];
  now: string;
}

/** A project's month against its budget, as Home warns of it. */
export interface HomeBudget extends ProjectBudget { project: HomeRef }

/** What the team's part of the home gives the page: the agree and decline buttons, and sending the
 *  answer to a question a project's spec asked. `act` says whether it took the action. */
export interface TeamHomeHandler {
  act(action: HomeAction, item: HomeItem): boolean;
  answer(project: string, question: string, words: string): Promise<unknown>;
}

/** A sample of the home. */
export type HomeSample = HomeData;

// What the core home gives each slot of the team home (ee/home). The map of slot names to these is
// SlotProps in src/slotProps.ts; the ee components take the same types through ee/home/home.types.ts.

export interface HomeCrewLimitProps { limit: HomeCrewLimit }
export interface HomeReposProps { areas: HomeArea[] }
export interface HomeWaitingProps {
  items: HomeItem[];
  /** The id a link named (`/?item=<id>`, TR-1527): the matching row stands first, marked, outside any fold.
   *  Only a well-formed id is passed; one that matches no row changes nothing. */
  focus?: string;
  /** What a button of a row is; the page decides what a click does. */
  renderAction: (a: HomeAction, item: HomeItem) => ReactNode;
  /** A refusal's sentence by row id, shown under that row. */
  errors?: Record<string, string | undefined>;
  /** A panel open under a row, by row id (the answer box). */
  panels?: Record<string, ReactNode>;
}
export interface HomeWaitingOnProps { entries: HomeWaitingOn[] }
/** The page's one call for a row: work shown, a refusal, the toast. */
export type HomeRun = (
  item: HomeItem, verb: "agree" | "decline", call: () => Promise<unknown>, message: string, finish: () => void,
) => Promise<void>;
export interface HomeTeamActionsProps {
  run: HomeRun;
  clearError: (id: string) => void;
  rows: Record<string, { busy?: HomeVerb; error?: string; copied?: boolean }>;
  onHandler: (h: TeamHomeHandler | null) => void;
  /** The row whose dialog is open, so the page shows its refusal in the dialog and not under the row too. */
  onDialog: (id: string | null) => void;
}
