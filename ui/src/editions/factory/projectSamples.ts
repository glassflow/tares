// Sample data for the project page, shown at /projects/<id>?sample=<name> when the browser has the
// sample flag (see sample.ts). It is invented: project-x, project-y, project-z, example-org/docs-site,
// Alex, Kim, Lee. No sample is real cell data.

import { countLine } from "@/components/ProgressRing";
import type { HomeAction, HomeItem } from "./home.types";
import type {
  FactoryProjectData, MovingTicket, ProjectCall, ProjectCallsData, ProjectDecision, ProjectMilestone, ProjectMilestonesData,
  TicketState, TicketTurn, TurnWhose,
} from "./FactoryProject.api";

const NOW = "2026-11-02T10:00:00+00:00";
const PID = "uc_sample";
const TICKETS = `/projects/${PID}/tickets`;

const COUNT_KEY: Record<TicketState, Exclude<keyof FactoryProjectData["counts"], "label">> = {
  "to do": "to_do", "in progress": "in_progress", "in review": "in_review", "changes asked": "changes_asked",
  blocked: "stuck", merged: "merged", canceled: "canceled",
};

// a sample ticket's turn from its state, as factory.turn_of would read it with no verdict yet
const TURN: Record<TicketState, [TicketTurn, string, TurnWhose]> = {
  "to do": ["to_do", "To do", "crew"], "in progress": ["building", "Building", "crew"],
  "in review": ["reviewing", "Reviewing", "crew"], "changes asked": ["changes_asked", "Changes asked", "crew"],
  blocked: ["queued", "Queued", "nobody"], merged: ["merged", "Merged", "nobody"], canceled: ["canceled", "Canceled", "nobody"],
};

const ticket = (ref: string, title: string, state: TicketState, extra: Partial<MovingTicket> = {}): MovingTicket => {
  const [turn, label, whose] = TURN[state];
  const blocked_by = extra.blocked_by ?? [];
  return {
    ref, title, state, who: null, pr: null, review: null, blocked_by, href: `/projects/${PID}/tickets/${ref}`,
    turn, whose, turn_label: turn === "queued" && blocked_by.length ? `${label} after ${blocked_by.join(", ")}` : label, ...extra,
  };
};

type SampleCheck = { check: string; expect: string } & Partial<ProjectMilestone["checks"][number]>;
const ms = (n: number, name: string, goal: string, total: number, merged: number,
            checks: SampleCheck[] = []): ProjectMilestone => {
  const done = total > 0 && merged === total;
  const full = checks.map((c, i) => ({ n: i + 1, for: "crew" as const, result: done ? "pass" as const : null, note: null, by: done ? "the crew" : null, ...c }));
  const open = full.some((c) => c.for === "person" && !c.result);
  return {
    id: `ms${n}`, number: `M${n}`, name, goal, done, counts: { total, merged, closed: 0, label: countLine({ merged, total }) }, checks: full,
    accepted: done && !open, needs_person: done && open, can_accept: false,
    tickets_href: `${TICKETS}?milestone=ms${n}`,
  };
};

const act = (label: string, primary: boolean, extra: Partial<HomeAction>): HomeAction => ({ label, primary, ...extra });

const item = (kind: HomeItem["kind"], label: string, title: string, detail: string, meta: string,
              actions: HomeAction[]): HomeItem => ({
  id: `${kind}:${label}`, kind, label, title, detail, meta, project: { id: PID, name: "project-y" }, repo: null,
  from: null, since: NOW, waited: "3 hours", actions,
});

const REVIEW = { ...item("prs_to_review", "PR to review", "project-y, Show a last checked date",
  "T6, Show a last checked date, PR 17. It holds up a milestone.",
  "Waiting 3 hours · example-org/docs-site", [act("Review", true, { href: `/reviews?project=${PID}` })]),
  checks: { ci: "passing" as const, behind_by: 0, line: "Checks pass. Up to date with main." } };
// the crew's answers it bundled into one desk question (TR-1832): kept on Home, or changed on the calls page
const CALLS = { ...item("question", "2 crew answers to confirm", "project-y",
  "Keep the date format and the logger the crew chose?", "Asked by the crew, 3 hours ago",
  [act("Change some", false, { href: `/projects/${PID}/calls` }), act("Keep both", true, { do: "keep_batch" })]),
  id: "question:D3", lines: ["ISO dates", "the standard logger"] };
const PERMISSION = item("permission", "Permission", "project-y",
  "The builder wants to use: `gh pr merge 17 --squash`", "Asked by the crew, 3 hours ago",
  [act("Open request", false, { href: `/projects/${PID}#desk-D2` }), act("Allow", true, { do: "allow" })]);
const QUESTION = item("question", "Question for you", "project-y",
  "Which languages first, German or French?", "Asked by the crew, 5 hours ago",
  [act("Answer", true, { href: `/projects/${PID}#desk-D1` })]);
const CHECK = item("milestone_to_check", "Milestone to check", "project-y, M1: Foundations",
  "Every ticket of this milestone merged. Try its 2 checks.", "Merged 1 day ago",
  [act("Accept", true, { do: "accept_milestone", project: PID, milestone: "ms1" }),
   act("Check it", false, { href: `/projects/${PID}#milestone-ms1` })]);

const CALL_LIST: ProjectCall[] = [
  { ref: "A1", question: "Which date format?", choice: "ISO dates", why: "They sort the same as the text.",
    made: "by the builder, 2 days ago", tickets: ["T6", "T7"] },
  { ref: "A2", question: "Which logger?", choice: "The standard one", why: "It adds no new package.",
    made: "by the reviewer, 1 day ago", tickets: [] },
];

const WORDS = [
  "Support owns them. Docs only edits.", "No. Show the date, not the person.",
  "Say what was wrong and what is right. No blame.", "Yes, one short sample, tested.",
  "Only when the screen is hard to describe.", "Lee reads them before they go live.",
];
const QS = ["Which team owns answers?", "Do we show the author?", "How do we word a wrong answer?",
  "Is a code sample allowed?", "Do answers need a screenshot?", "Who reads the German ones?"];
const decisions = (n: number) => Array.from({ length: n }, (_, i) => ({
  question: QS[i % QS.length] + (i >= QS.length ? ` (round ${Math.floor(i / QS.length) + 1})` : ""),
  answer: WORDS[i % WORDS.length], said: i % 3 === 0 ? `D${40 + i} ${"AB"[i % 2]}` : null,
  when: `${i + 1} day${i ? "s" : ""} ago`, at: NOW,
}));

const DOCS = [
  { id: "d1", title: "Spec", kind_label: "Spec", updated: "5 days ago", href: "/docs?doc=d1" },
  { id: "d2", title: "Plan", kind_label: "Plan", updated: "5 days ago", href: "/docs?doc=d2" },
  { id: "d3", title: "Rules", kind_label: "Rules", updated: "4 days ago", href: "/docs?doc=d3" },
  { id: "d4", title: "Memory", kind_label: "Memory", updated: "1 day ago", href: "/docs?doc=d4" },
];


interface Parts {
  name: string; goal: string; stage?: FactoryProjectData["stage"]; state?: FactoryProjectData["state"];
  state_label?: string; waiting?: HomeItem[]; moving?: MovingTicket[]; moving_total?: number;
  merged?: number; canceled?: number; total?: number; next?: FactoryProjectData["next"];
  milestones?: ProjectMilestone[]; decisions?: ProjectDecision[]; calls?: ProjectCall[];
  docs?: typeof DOCS; tracker?: "Linear" | "GitHub" | null;
}

// what each sample's Crew questions tabs read (GET .../calls), by the sample's answer (TR-1844)
const CALLS_OF = new WeakMap<FactoryProjectData, ProjectCallsData>();
// and its Milestones tab (GET .../milestones, TR-1839)
const MILESTONES_OF = new WeakMap<FactoryProjectData, ProjectMilestonesData>();

function make(p: Parts): FactoryProjectData {
  const moving = p.moving ?? [];
  const counts = { total: p.total ?? 0, to_do: 0, in_progress: 0, in_review: 0, changes_asked: 0, queued: 0,
                   stuck: 0, merged: p.merged ?? 0, closed: 0, canceled: p.canceled ?? 0, label: "" };
  for (const t of moving) (counts[COUNT_KEY[t.state]] as number) += 1;
  counts.label = countLine({ ...counts, total: counts.total - counts.canceled });
  const state = p.state ?? "building";
  const decisions = p.decisions ?? [], calls = p.calls ?? [], milestones = p.milestones ?? [];
  const now = milestones.find((m) => !m.done) ?? milestones[milestones.length - 1];
  const d: FactoryProjectData = {
    id: PID, name: p.name, goal: p.goal, stage: p.stage ?? "build",
    stage_label: { spec: "Spec", build: "Build", review: "Review", done: "Done" }[p.stage ?? "build"],
    state, state_label: p.state_label ?? { building: "Building", waiting_on_you: "Waiting for you", not_started: "Not started",
      ready_to_close: "Ready to close", later: "Later", finished: "Done" }[state],
    waiting: p.waiting ?? [], counts, moving, moving_total: p.moving_total ?? moving.length, tickets_href: TICKETS,
    next: p.next ?? null, milestones_now: now ? { id: now.id, number: now.number, name: now.name, done: now.done, counts: now.counts } : null,
    milestones_total: milestones.length,
    calls_open: calls.length, calls_first: calls[0]?.question ?? null,
    decisions_total: decisions.length, decisions_first: decisions[0]?.answer ?? null,
    docs: p.docs ?? DOCS,
    linked: { tickets_in: p.tracker ?? null, url: p.tracker ? "https://example.com/tickets" : null },
    now: NOW,
  };
  CALLS_OF.set(d, { id: PID, name: p.name, decisions, calls, calls_past: [], now: NOW });
  MILESTONES_OF.set(d, { id: PID, milestones });
  return d;
}

const CHECKS_M1 = [
  { check: "Open the docs site and search for a question.", expect: "An answer page with a last checked date." },
  { check: "Publish one article by hand.", expect: "It shows in the sidebar within a minute." },
];

const BUILDING = make({
  name: "project-y", goal: "Publish 1,000 answers to common questions on the docs site.", state: "waiting_on_you",
  waiting: [REVIEW, CALLS, PERMISSION, QUESTION],
  moving: [
    ticket("T14", "Show a last checked date on each answer", "in review", { who: "Reviewer", review: "round 1: waiting for the reviewer",
      pr: { number: 17, url: "https://example.com/pull/17", state_text: "PR #17 open, checks passed" } }),
    ticket("T15", "Add the answers to the docs sidebar", "changes asked", { who: "Builder for M2", review: "round 2: changes asked",
      pr: { number: 18, url: "https://example.com/pull/18", state_text: "PR #18 open, checks failing" } }),
    ticket("T16", "Tag answers by product area", "in progress", { who: "Builder for M2" }),
    ticket("T17", "Search page lists the answers", "in progress", { who: "Builder for M2" }),
    ticket("T18", "Translate the first 50 answers", "blocked", { blocked_by: ["T16"] }),
  ],
  moving_total: 7, total: 21, merged: 13, canceled: 1,
  next: { ticket: "T19", title: "Show the answer count on the docs home page", why: "ready, nothing it depends on is open" },
  milestones: [
    ms(1, "M1: Foundations", "The template and the publishing script work.", 7, 7, CHECKS_M1),
    ms(2, "M2: The first 100 answers", "A first batch of 100 answers is checked and searchable.", 8, 6,
       [{ check: "Search for a question from the batch.", expect: "The answer is the first result." }]),
    ms(3, "M3: 1,000 answers live", "All answers are live and the home page says so.", 5, 0),
  ],
  decisions: decisions(5), calls: CALL_LIST, tracker: "GitHub",
});

const SPEC = make({
  name: "project-x", goal: "Let customers connect their own tools, with a setup page for each.", stage: "spec",
  state: "not_started", total: 0, docs: DOCS.slice(0, 1), decisions: [],
});

const READY = make({
  name: "project-z", goal: "Prepare the workshop for the whole team.", stage: "done", state: "ready_to_close",
  total: 12, merged: 12, tracker: "GitHub",
  milestones: [ms(1, "M1: The export", "A customer can ask for an export and get a zip file.", 6, 6, CHECKS_M1),
               ms(2, "M2: The schedule", "An export can be set to repeat.", 6, 6)],
  decisions: decisions(2),
});

const FINISHED = make({
  name: "project-z", goal: "Prepare the workshop for the whole team.", stage: "done", state: "finished",
  total: 12, merged: 12, tracker: "GitHub", decisions: decisions(2),
  milestones: [ms(1, "M1: The export", "A customer can ask for an export and get a zip file.", 6, 6),
               ms(2, "M2: The schedule", "An export can be set to repeat.", 6, 6)],
});

const EMPTY = make({ name: "project-w", goal: "A project the crew has not planned yet.", stage: "build", state: "not_started",
  docs: [], });

const LONG_TEXT = "Move every answer article off the old docs template, check each against the fact sheet, rewrite the " +
  "ones that fail, and keep the whole library under review so that a new reader finds the same answer in the docs, in " +
  "search and in an assistant, with the dates current and nothing that contradicts the product as it ships today.";
const LONG = make({
  name: "project-with-a-very-long-name-that-goes-on-and-on-without-a-break-1", goal: LONG_TEXT,
  waiting: [{ ...QUESTION, title: "A question with a long title that goes on and on without any break at all to see it wrap",
              detail: LONG_TEXT }],
  moving: [ticket("T1", "A ticket title that is far too long to fit on one line of the list and has to wrap across two lines at most, then be cut",
                  "in progress", { who: "Builder for M1", review: "round 1: passed" })],
  total: 3, merged: 1, next: { ticket: "T2", title: "Another long title that goes on and on without a break to test the next up row",
                               why: "ready, nothing it depends on is open" },
  milestones: [ms(1, "M1: A very long milestone name that should wrap and never push the bar out of its card", LONG_TEXT, 3, 1,
                  [{ check: LONG_TEXT, expect: LONG_TEXT }])],
  decisions: [{ question: LONG_TEXT, answer: LONG_TEXT, said: null, when: "1 day ago", at: NOW }],
  calls: [{ ref: "A1", question: LONG_TEXT, choice: LONG_TEXT, why: LONG_TEXT, made: "by the builder, 2 days ago", tickets: ["T1"] }],
  docs: [{ id: "d1", title: "A document title that is much too long to fit on one line of the list and wraps", kind_label: "Spec",
           updated: "5 days ago", href: "/docs?doc=d1" }],
});

const MANY = make({
  name: "project-y", goal: "Publish 1,000 answers to common questions on the docs site.", state: "waiting_on_you",
  waiting: [REVIEW, CALLS, PERMISSION, QUESTION, CHECK],
  moving: Array.from({ length: 5 }, (_, i) => ticket(`T${30 + i}`, `Ticket number ${30 + i} in motion`, i < 2 ? "in review" : "in progress",
    { who: "Builder for M2" })),
  moving_total: 18, total: 60, merged: 30, canceled: 2,
  next: { ticket: "T48", title: "Show the answer count on the docs home page", why: "ready, nothing it depends on is open" },
  milestones: Array.from({ length: 6 }, (_, i) => ms(i + 1, `M${i + 1}: Step number ${i + 1}`, `The goal of step ${i + 1}.`, 10, i < 3 ? 10 : i === 3 ? 4 : 0,
    i < 2 ? CHECKS_M1 : [])),
  decisions: decisions(40), calls: [CALL_LIST[0], CALL_LIST[1], { ...CALL_LIST[0], ref: "A3" }, { ...CALL_LIST[1], ref: "A4" }],
  tracker: "Linear",
});

// a team cell: a question the crew asked Adam shows apart from the viewer's own (TR-1223 follow-up)
const TEAM: FactoryProjectData = {
  ...BUILDING,
  waiting_others: [{
    id: "question:D91", kind: "question", label: "Question for Adam", title: BUILDING.name,
    detail: "Give the crew Docker and Rust 1.95 so the lore tickets (TR-1187, TR-1188) can build and test?",
    meta: "Asked by the crew, 6 minutes ago", since: "2026-11-02T11:30:00+00:00", project: { id: BUILDING.id, name: BUILDING.name },
    actions: [], blocking: true,
  } as unknown as FactoryProjectData["waiting"][number]],
};

CALLS_OF.set(TEAM, CALLS_OF.get(BUILDING)!);
MILESTONES_OF.set(TEAM, MILESTONES_OF.get(BUILDING)!);

const SAMPLES: Record<string, FactoryProjectData | "load" | "err"> = {
  building: BUILDING, spec: SPEC, ready: READY, dialog: READY, fail: READY, finished: FINISHED, empty: EMPTY,
  long: LONG, many: MANY, team: TEAM, load: "load", err: "err",
};

/** The Close a sample has part way: `dialog` has the confirm open, `fail` has the cell's answer to a
 *  Close already shown under the heading. */
export function sampleClose(name: string): { open: boolean; error: string } {
  if (name === "dialog") return { open: true, error: "" };
  if (name === "fail") return { open: false, error: "Two tickets are still open, so the project cannot close yet." };
  return { open: false, error: "" };
}

/** The sample after its project was closed here: finished, nothing left to close. */
export const sampleClosed = (d: FactoryProjectData): FactoryProjectData => ({
  ...d, stage: "done", stage_label: "Done", state: "finished", state_label: "Done",
});

// The Pull requests page's merge queue samples (`queue-*`, see mergeQueueSamples.ts) borrow the ready project for the frame.
export const isSample = (name: string | null): name is string => !!name && (name in SAMPLES || name.startsWith("queue-"));

/** What the Crew questions tabs read for a sample; `load` never answers and `err` fails, as the page's read. */
export function sampleCalls(name: string): Promise<ProjectCallsData> {
  const s = SAMPLES[name] ?? READY;
  if (s === "load") return new Promise(() => {});
  if (s === "err") return Promise.reject(new Error("The cell did not answer."));
  return Promise.resolve(CALLS_OF.get(s) ?? { id: PID, name: s.name, decisions: [], calls: [], calls_past: [], now: NOW });
}

/** What the Milestones tab reads for a sample, as sampleCalls does. */
export function sampleMilestones(name: string): Promise<ProjectMilestonesData> {
  const s = SAMPLES[name] ?? READY;
  if (s === "load") return new Promise(() => {});
  if (s === "err") return Promise.reject(new Error("The cell did not answer."));
  return Promise.resolve(MILESTONES_OF.get(s) ?? { id: PID, milestones: [] });
}

/** What a read of the page answers for a sample: the data, never an answer (`load`), or an error (`err`). */
export function sampleLoad(name: string): Promise<FactoryProjectData> {
  const s = SAMPLES[name] ?? READY;
  if (s === "load") return new Promise(() => {});
  if (s === "err") return Promise.reject(new Error("The cell did not answer."));
  return Promise.resolve(s);
}
