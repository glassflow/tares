// The body of GET /api/factory/projects/{id} on a factory cell (tares/screens/factory_project.py). Every
// string is worded for people and shown as it is. `name`, `goal`, ticket and milestone titles, call
// text, decisions and doc titles carry a person's own text.

import { ApiError, request } from "../../api";
import type { HomeItem } from "./home.types";
import type { SecretsDoc } from "./ProjectSecrets";

export type ProjectStage = "spec" | "build" | "review" | "done";
/** The project's own status (TR-1831): an open project has no tag, a finished one says Done. */
export type ProjectPageState = "open" | "draft" | "later" | "finished";

/** A ticket's state in words, as the cell says it. */
export type TicketState = "to do" | "in progress" | "in review" | "changes asked" | "blocked" | "merged" | "canceled";

/** Whose turn a ticket is, by key (tares/status_words.py TURN, factory.turn_of). */
export type TicketTurn = "to_do" | "queued" | "building" | "reviewing" | "changes_asked" | "checks_running"
  | "checks_failing" | "ready_for_you" | "next_to_merge" | "merging" | "stuck" | "merged" | "closed" | "canceled";

/** Who moves the ticket next. */
export type TurnWhose = "crew" | "person" | "github" | "nobody";

/** The turn as every ticket row carries it: the key, its words ("Queued after T4") and whose it is. */
export interface TicketTurnFields {
  turn: TicketTurn;
  turn_label: string;
  whose: TurnWhose;
}

export interface MovingTicket extends TicketTurnFields {
  ref: string;
  title: string;
  state: TicketState;
  who: string | null;
  pr: { number: number; url: string; state_text: string } | null;
  review: string | null;
  blocked_by: string[];
  href: string;
}

export interface ProjectMilestone {
  id: string;
  number: string;
  name: string;
  goal: string;
  done: boolean;
  /** Merged only for a merge, closed for done without one; `label` is the count line
   *  ("1 merged, 1 closed of 2", status_words.count_line). */
  counts: { total: number; merged: number; closed: number; label: string };
  /** Each acceptance check: `for` the crew (it runs and records them) or a person; `result` the latest run, null before one. */
  checks: { n: number; check: string; expect: string; for: "crew" | "person"; result: "pass" | "fail" | null; note: string | null; by: string | null }[];
  /** Accepted: its checks passed, or the person accepted it as it is. */
  accepted: boolean;
  /** Merged and waiting for the person: a check for them, or crew checks never recorded. */
  needs_person: boolean;
  /** The person may accept it as it is (the crew never recorded its checks, none is for them). */
  can_accept: boolean;
  /** Whom the person checks wait for (the project's lead, else the admins); `yours` when the viewer is one. */
  checks_for?: { id: string; name: string }[];
  yours?: boolean;
  tickets_href: string;
}

/** The Overview's line for the current milestone (TR-1839). */
export interface ProjectMilestoneNow {
  id: string;
  number: string;
  name: string;
  done: boolean;
  counts: { total: number; merged: number; closed: number; label: string };
}

/** The body of GET /api/factory/projects/{id}/milestones, the Milestones tab's own read (TR-1839). */
export interface ProjectMilestonesData { id: string; milestones: ProjectMilestone[] }

export interface ProjectCall {
  ref: string;
  question: string;
  choice: string;
  why: string;
  made: string;
  tickets: string[];
}

/** A call the person already kept or changed, with their words when they changed it. */
export interface PastCall extends ProjectCall {
  state: "kept" | "overturned";
  words: string | null;
  decided: string;
}

/** A question the person answered: `answer` is what was chosen; `said` the person's words as typed,
 *  only when they add something ("D85 A"). */
export interface ProjectDecision { question: string; answer: string; said: string | null; when: string; at: string }

/** The body of GET /api/factory/projects/{id}/calls, the Crew questions tab's own read (TR-1844). */
export interface ProjectCallsData {
  id: string;
  name: string;
  decisions: ProjectDecision[];
  calls: ProjectCall[];
  calls_past: PastCall[];
  now: string;
}

export interface ProjectDoc {
  id: string;
  title: string;
  kind_label: string;
  updated: string;
  href: string;
}

/** `joined`: they joined by themselves, so they have no secrets until the lead adds them. */
export interface ProjectPerson { id: string; name: string; picture: string | null; tickets?: number; joined?: boolean }

/** Who is on the project: the lead, the members (added, or holding a ticket), and what the caller may change. */
export interface ProjectPeople {
  lead: ProjectPerson | null;
  members: ProjectPerson[];
  can_set_lead: boolean;
  can_add: boolean;
  /** A team project the caller is not on and may join; a private one they are not on. */
  can_join: boolean;
  ask_lead: boolean;
  you: string | null;
  /** The people the caller may pick from, when they may change something. */
  people: ProjectPerson[];
}

/** "warning" from 80% of the budget, "over" from 100%. The cell decides it (tares/budget.py). */
export type BudgetState = "ok" | "warning" | "over";

/** One calendar month (UTC) against a project's monthly budget, in dollars at API list prices. */
export interface ProjectBudget {
  /** "2026-12" */
  month: string;
  budget_usd: number;
  spent_usd: number;
  left_usd: number;
  state: BudgetState;
  /** replies of the month with no price, which add nothing to the spend */
  unpriced: number;
  /** when the spend was read; null while nothing has been read for the month */
  at: string | null;
}

export interface FactoryProjectData {
  id: string;
  name: string;
  /** One emoji shown beside the name, or none. */
  icon?: string | null;
  /** The caller may change the icon (an edit of the project); a sample leaves it out. */
  can_edit_icon?: boolean;
  goal: string;
  stage: ProjectStage;
  stage_label: string;
  state: ProjectPageState;
  state_label: string;
  /** how many pull requests the project's GitHub page lists */
  prs_total?: number;
  /** the three newest pull requests */
  prs_recent?: ProjectPr[];
  waiting: HomeItem[];
  /** On a team cell, the questions and permission requests on this project addressed to someone
   *  else: labelled for that person, with nothing to press (only they may answer). */
  waiting_others?: HomeItem[];
  counts: {
    total: number; to_do: number; in_progress: number; in_review: number; changes_asked: number;
    /** queued waits on another ticket, stuck a station stopped (tares/factory.py `count_of`) */
    queued: number; stuck: number; merged: number; closed: number; canceled: number;
    /** "5 merged, 2 queued, 1 stuck of 8": canceled ones left out (status_words.count_line) */
    label: string;
  };
  moving: MovingTicket[];
  moving_total: number;
  tickets_href: string;
  next: { ticket: string; title: string; why: string } | null;
  /** The Milestones box (TR-1839): the current milestone, the first not done (else the last), with
   *  its count line; null when there is none. `milestones_total` is how many there are. The tab reads
   *  each milestone's checks and states itself. */
  milestones_now: ProjectMilestoneNow | null;
  milestones_total: number;
  /** Crew questions on the Overview (TR-1844): how many crew answers wait for the person and the first
   *  one's question; how many decisions there are and the newest one's answer. The tab reads the lists itself. */
  calls_open: number;
  calls_first: string | null;
  decisions_total: number;
  decisions_first: string | null;
  docs: ProjectDoc[];
  /** How many documents the project has, working notes and notes too (its docs page lists them). */
  docs_total?: number;
  /** Pull requests by state: open counts drafts too. */
  prs_counts?: { open: number; merged: number; closed: number };
  /** The repos handed over to the crew, by name. */
  repos?: string[];
  linked: { tickets_in: "Linear" | "GitHub" | null; url: string | null };
  /** Kept for later: off the home until someone starts it. `can_later` when it may be kept for later now. */
  later?: boolean;
  can_later?: boolean;
  /** How many people the sidebar counts on the project: its lead and the people added to it
   *  (TR-1843). The People and access page reads who they are itself, with the ticket holders. */
  people_count?: number;
  /** A team project the caller is not on and may join (the Overview's Join button). */
  can_join?: boolean;
  /** This month against the monthly budget; null with none. A sample leaves both out. */
  budget?: ProjectBudget | null;
  /** The caller may set the budget: an admin, or the project's lead. */
  can_edit_budget?: boolean;
  /** The caller may choose who reviews the project's pull requests: the same people. A sample leaves it out. */
  can_edit_review?: boolean;
  now: string;
}

/** Keep the project for later, off the home, or start it again. */
export const setLater = (id: string, later: boolean) =>
  request<unknown>(`/api/projects/${encodeURIComponent(id)}/later`, { method: "POST", body: JSON.stringify({ later }) });

/** The whole project page, in one read. */
export const setProjectLead = (id: string, personId: string) =>
  request<unknown>(`/api/projects/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify({ lead_person_id: personId }) });

export const setProjectIcon = (id: string, icon: string | null) =>
  request<unknown>(`/api/projects/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify({ icon }) });

/** Set the project's monthly budget in dollars, or clear it with null. */
export const setProjectBudget = (id: string, budgetUsd: number | null) =>
  request<unknown>(`/api/projects/${encodeURIComponent(id)}/budget`, { method: "PUT", body: JSON.stringify({ budget_usd: budgetUsd }) });

export const addProjectMember = (id: string, personId: string) =>
  request<unknown>(`/api/projects/${encodeURIComponent(id)}/members`, { method: "POST", body: JSON.stringify({ person_id: personId }) });

/** A person puts themself on a team project. One that turned private since the page was read is
 *  refused with `ask_lead`: the person is shown its sentence, not the JSON around it. */
export const joinProject = (id: string) =>
  request<unknown>(`/api/projects/${encodeURIComponent(id)}/join`, { method: "POST" }).catch((e) => {
    const said = e instanceof ApiError ? askLead(e.message) : null;
    throw said ? new ApiError(said, 403) : e;
  });

function askLead(message: string): string | null {
  try {
    const d = JSON.parse(message);
    return d?.code === "ask_lead" ? String(d.detail) : null;
  } catch {
    return null;
  }
}

export const factoryProject = (id: string) =>
  request<FactoryProjectData>(`/api/factory/projects/${encodeURIComponent(id)}`);

/** The Milestones tab's own read (TR-1839): each milestone with its checks, results and states. */
export const factoryProjectMilestones = (id: string) =>
  request<ProjectMilestonesData>(`/api/factory/projects/${encodeURIComponent(id)}/milestones`);

/** The Crew questions tab's own read (TR-1844): the decisions and the crew answers, open and past. */
export const factoryProjectCalls = (id: string) =>
  request<ProjectCallsData>(`/api/factory/projects/${encodeURIComponent(id)}/calls`);

/** The People and access page's own read (TR-1843): the lead, the members with their ticket counts,
 *  what the caller may change, and the people to pick from. */
export const factoryProjectPeople = (id: string) =>
  request<{ id: string; people: ProjectPeople }>(`/api/factory/projects/${encodeURIComponent(id)}/people`);

/** The project's secrets, names only (TR-775); null for someone who is not a member, whom the cell
 *  answers 403. */
export const projectSecrets = (id: string): Promise<SecretsDoc | null> =>
  request<SecretsDoc>(`/api/projects/${encodeURIComponent(id)}/secrets`).catch((e) => {
    if (e instanceof ApiError && e.status === 403) return null;
    throw e;
  });

/** Keep a call the crew made, or overturn it with the person's own words. */
export const decideCall = (id: string, ref: string, state: "kept" | "overturned", words?: string) =>
  request<unknown>(`/api/projects/${encodeURIComponent(id)}/assumptions/${encodeURIComponent(ref)}/state`, {
    method: "POST",
    body: JSON.stringify(words ? { state, words } : { state }),
  });

/** The person's answer to a milestone check marked for them (TR-1017): it works, or what is wrong. */
export const answerCheck = (id: string, milestone: string, n: number, result: "pass" | "fail", note?: string) =>
  request<unknown>(`/api/projects/${encodeURIComponent(id)}/milestones/${encodeURIComponent(milestone)}/checks/${n}`, {
    method: "POST", body: JSON.stringify({ result, note: note || undefined }),
  });

/** Accept a merged milestone as it is: its crew checks were never recorded (TR-1017). */
export const acceptMilestone = (id: string, milestone: string) =>
  request<unknown>(`/api/projects/${encodeURIComponent(id)}/milestones/${encodeURIComponent(milestone)}/accept`, {
    method: "POST", body: JSON.stringify({}),
  });

/** What an accepted milestone delivered, in a few lines written once from its figures (TR-1645).
 *  `writing` says a text is under way: ask again shortly. */
export interface MilestoneSummaryData {
  milestone: string;
  summary: { text: string; source: string; figures: Record<string, unknown>; written_at: string } | null;
  writing: boolean;
}

const summaryPath = (id: string, milestone: string) =>
  `/api/projects/${encodeURIComponent(id)}/milestones/${encodeURIComponent(milestone)}/summary`;

export const milestoneSummary = (id: string, milestone: string) =>
  request<MilestoneSummaryData>(summaryPath(id, milestone));

export const rewriteMilestoneSummary = (id: string, milestone: string) =>
  request<MilestoneSummaryData>(`${summaryPath(id, milestone)}/rewrite`, { method: "POST", body: JSON.stringify({}) });

// The body of GET /api/factory/projects/{id}/github: the project's pull requests by repo, as GitHub
// said when Tares last read them. `title` and `ticket_title` carry a person's own text.
export type PrState = "open" | "draft" | "merged" | "closed";

export interface ProjectPr {
  number: number | null;
  url: string | null;
  repo: string | null;
  title: string;
  ticket: string;
  ticket_title: string;
  ticket_href: string;
  state: PrState;
  state_label: string;
  /** "Checks passed", "Checks failing", "Checks running" (status_words.CI); null when merged, closed or unknown. */
  ci: string | null;
  /** "round 2: passed", from the crew's reviewer; null before a review. */
  review: string | null;
  branch: string | null;
  base: string | null;
  head: string | null;
  /** "merged 2 days ago by kim", "opened 3 hours ago by tares-bot", "closed 1 day ago". */
  when: string;
  size: { files: number; additions: number; deletions: number; commits: number | null } | null;
  error: string | null;
}

export interface ProjectRepoPrs {
  name: string | null;
  url: string | null;
  counts: { open: number; merged: number; closed: number };
  /** lines added and removed by the merged pull requests */
  added: number;
  removed: number;
  prs: ProjectPr[];
}

export interface ProjectGitHubData {
  id: string;
  name: string;
  icon?: string | null;
  repos: ProjectRepoPrs[];
  counts: { open: number; merged: number; closed: number };
  /** "1 minute ago": when Tares last read GitHub for this project; null before any read. */
  checked: string | null;
  github_error: string | null;
  now: string;
}

export const factoryProjectGitHub = (id: string) =>
  request<ProjectGitHubData>(`/api/factory/projects/${encodeURIComponent(id)}/github`);
