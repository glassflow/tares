// Tares enterprise licence, see ee/LICENSE
import type { HomeArea, HomeData, HomeItem, HomeRef, HomeSample, HomeTeamCrew, HomeWaitingOn } from "./home.types";
import { busy } from "@/editions/factory/homeSamples";

// Sample bodies of the factory home on a cell with more than one person (the keys tares/factory_team.py
// adds). They show only behind the sample flag, never on a live cell. Every name here is invented.

const crew = { crew: true, name: "Your crew" };
const alex = { id: "alex", name: "Alex" };
const kim = { id: "kim", name: "Kim" };
const lee = { id: "lee", name: "Lee" };
const projectX = { id: "project-x", name: "project-x" };
const projectY = { id: "project-y", name: "project-y" };
const projectZ = { id: "project-z", name: "project-z" };

function item(id: string, over: Partial<HomeItem> & Pick<HomeItem, "kind" | "label" | "title" | "detail" | "meta">): HomeItem {
  return { id, project: null, repo: null, from: crew, since: null, waited: "2 days", actions: [], ...over };
}

const asked: HomeItem[] = [
  item("question:q1", {
    kind: "question", label: "Question for you", title: "project-x, Q2", from: kim, project: projectX,
    detail: "Kim's spec asks about example-org/service-a, which you own: should seat counts live on the team or on each project?",
    meta: "Asked 40 minutes ago · project-x", waited: "40 minutes",
    actions: [{ label: "Answer", primary: true, do: "answer" }],
  }),
  item("grant:g1", {
    kind: "grant", label: "Permission", title: "Try migrations on staging", from: kim, project: projectX,
    detail: "Kim's builder wants a standing permission that covers example-org/service-a. It starts once you agree.",
    meta: "Waiting 1 day · project grant on project-x, given by Kim", waited: "1 day",
    actions: [
      { label: "Decline", primary: false, do: "decline", grant: "g1" },
      { label: "Agree", primary: true, do: "agree", grant: "g1" },
    ],
  }),
  item("desk:d1", {
    kind: "desk", label: "Permission", title: "Allow the builder to try `make check`", project: projectY,
    detail: "The builder wants to use `make check` in project-y.", meta: "Waiting 5 minutes · project-y", waited: "5 minutes",
    actions: [{ label: "Allow", primary: true, do: "allow" }],
  }),
  item("milestone:project-y:m1", {
    kind: "milestone_to_check", label: "Milestone to check", title: "project-y, M1: API returns nicknames", project: projectY,
    detail: "Your builder merged the API ticket. Check it before Kim's web ticket starts.",
    meta: "Your crew · example-org/service-a", waited: "3 hours",
    actions: [
      { label: "Accept", primary: true, do: "accept_milestone", project: "project-y", milestone: "m1" },
      { label: "Check it", primary: false, href: "/projects/project-y" },
    ],
  }),
  item("prs_to_review:project-y:T3", {
    kind: "prs_to_review", label: "PR to review", title: "project-y, Show nicknames", project: projectY,
    detail: "T3, Show nicknames, PR 88. It holds up a milestone.", meta: "Waiting 6 days · example-org/service-a", waited: "6 days",
    tickets: ["T3"], ask: "Merge PR 88",
    checks: { ci: "failing", behind_by: 1, line: "Checks fail. main has 1 commit this branch lacks." },
    actions: [{ label: "Review", primary: true, href: "/reviews?project=project-y" }],
  }),
];

/** Two projects the person leads, each with a question open for someone else. */
const waitingOn: HomeWaitingOn[] = [
  {
    project: projectY, title: "project-y", detail: "1 question open for Kim.",
    open_questions: [{ id: "q1", to: kim, asked_at: null, waited: "3 hours" }],
    actions: [],
  },
  {
    project: projectZ, title: "project-z", detail: "2 questions open for Kim and Lee.",
    open_questions: [{ id: "q1", to: kim, asked_at: null, waited: "1 day" }, { id: "q2", to: lee, asked_at: null, waited: "2 hours" }],
    actions: [],
  },
];

// ── the side column: the crews as the cell lists them (the person's own first), the limit, the repos owned ──

function crewRow(who: HomeRef | null, name: string, machine: string, heard: string, doing: string, working = 0): HomeTeamCrew {
  return { id: `crew-${machine}`, name, machine, person: who, last_seen: "2026-11-02T08:58:00Z", heard, working, doing };
}

const OWN_CREW = crewRow(alex, "Your crew", "alex-mbp", "17 seconds ago", "Building project-z.", 1);
const KIM_CREW = crewRow(kim, "Kim's crew", "kim-mbp", "1 minute ago", "Building project-x and project-w.", 2);
const CREW_LIMIT = {
  mine: "you approve each merge", team: "you approve each merge",
  text: "The team allows up to merge. Yours can be stricter, not looser.",
};
const AREAS: HomeArea[] = [
  { repo: "example-org/service-a", note: "1 question open" },
  { repo: "example-org/service-d", note: "nothing waiting" },
];
const MORE_CREWS: HomeTeamCrew[] = [
  ["Sam", "sam-mbp", "4 minutes ago", "Building project-w."], ["Robin", "robin-mbp", "9 minutes ago", "Idle."],
  ["Jo", "jo-mbp", "20 minutes ago", "Building project-c."], ["Max", "max-mbp", "3 hours ago", "Idle."],
  ["Ana", "ana-mbp", "5 hours ago", "Waiting for an answer."],
].map(([n, m, h, d]) => crewRow({ id: n.toLowerCase(), name: n }, `${n}'s crew`, m, h, d));

const TEAM_KEYS = {
  summary: "5 things wait for you. You are waiting on Kim for 2 and Lee for 1.",
  you_are_waiting_on: waitingOn,
  crews: [OWN_CREW, KIM_CREW],
  crews_quiet: ["Lee's crew"],
  crew_limit: CREW_LIMIT,
  areas: AREAS,
  plan: { ...busy.plan, title: "Kim's Claude plan" },
};

function team(items: HomeItem[], headline: string, over: Partial<HomeData> = {}): HomeData {
  return { ...busy, ...TEAM_KEYS, ...over, headline, waiting_for_you: items, waiting_total: items.length };
}

/** Three people: items from Kim, from the crew and one from Lee, each with its actions. */
export const threePeople: HomeData = team(
  [...asked, item("question:q2", {
    kind: "question", label: "Question for you", title: "project-y, Q1", from: lee, project: projectY,
    detail: "Which of the two sign-in pages should the web ticket start from?", meta: "Asked 3 days ago · project-y", waited: "3 days",
    actions: [{ label: "Answer", primary: true, do: "answer" }],
  })],
  "7 things wait for you, the oldest for 6 days.",
);

/** Nothing addressed to the person. */
export const nothingWaiting: HomeData = {
  ...team([], "The crew is working on 5 tickets. Nothing waits for you.", { you_are_waiting_on: [] }),
  summary: "Nothing waits for you.",
  areas: AREAS.map((a) => ({ ...a, note: "nothing waiting" })),
};

/** A question of about 600 characters, which wraps and never pushes the row wider than the card. */
const LONG_QUESTION =
  "Kim's spec asks how seat counts should work across the whole team, and the answer changes three tickets: should the "
  + "number of seats live on the team, so every project draws from one pool, or on each project, so a lead can give a "
  + "project more people without asking anyone? If it lives on the team, the billing page needs one number and the "
  + "projects page needs a way to show who holds a seat. If it lives on each project, the billing page adds the projects "
  + "up, a lead needs a place to change the number, and a project that goes over its seats needs a message that says "
  + "what to do next. Please name the one you want and say why, so the tickets can be written once.";

/** A project name of 90 characters, which wraps and never pushes the row wider than the card. */
const LONG_NAME = "project-for-the-enterprise-edition-with-a-name-that-keeps-going-on-and-on-and-on-2026-v2-b";

export const longText: HomeData = team(
  [item("question:long", {
    kind: "question", label: "Question for you", title: "project-with-a-very-long-name-for-the-enterprise-edition-2026",
    from: kim, project: projectX, detail: LONG_QUESTION, meta: "Asked 40 minutes ago · project-x", waited: "40 minutes",
    actions: [{ label: "Answer", primary: true, do: "answer" }],
  })],
  "1 thing waits for you.",
  {
    summary: "1 thing waits for you. You are waiting on Kim for 1.",
    crews: [OWN_CREW, crewRow({ ...kim, name: "Alexandria Kimberley-Lee-Hargreaves-Montgomery" }, "Alexandria Kimberley-Lee-Hargreaves-Montgomery's crew",
                              "a-laptop-with-a-long-machine-name-2026", "1 minute ago", `Building ${LONG_NAME}.`, 1)],
    crews_quiet: ["Lee's crew with a name that is long enough to wrap onto a second line on a phone"],
    areas: [{ repo: "example-org/a-repository-with-a-very-long-name-service-b", note: "2 questions open, nothing else waits there" }],
    you_are_waiting_on: [{ ...waitingOn[0], project: { ...projectY, name: LONG_NAME }, title: LONG_NAME }],
  },
);

/** Thirty items: eight rows, then Show all 30. */
export const manyItems: HomeData = team(
  Array.from({ length: 30 }, (_, i) => item(`question:n${i}`, {
    kind: "question", label: "Question for you", title: `project-x, Q${i + 1}`, from: i % 2 ? kim : lee, project: projectX,
    detail: `Should ticket ${i + 1} wait for the change on example-org/service-a?`,
    meta: `Asked ${i + 2} hours ago · project-x`, waited: `${i + 2} hours`,
    actions: [{ label: "Answer", primary: true, do: "answer" }],
  })),
  "30 things wait for you, the oldest for 31 hours.",
  { summary: "30 things wait for you.", you_are_waiting_on: [], project_count: 12,
    crews: [OWN_CREW, KIM_CREW, ...MORE_CREWS] },
);

/** A private project the person is not on: Home says nothing of it (the Projects list has its line). */
export const privateNotOn: HomeData = team(asked.slice(0, 2), "2 things wait for you.", { summary: "2 things wait for you." });

/** The person owns no repo: the side column has no "Repos you own" block at all. */
export const noOwnedRepos: HomeData = team(asked.slice(0, 2), "2 things wait for you.", { summary: "2 things wait for you.", areas: [] });

/** The person's own crew went quiet too: the cell names it, the page never lists it among the team's. */
export const ownCrewQuiet: HomeData = team(
  asked.slice(0, 2), "2 things wait for you.",
  { summary: "2 things wait for you.", crews: [KIM_CREW], crews_quiet: ["Your crew", "Lee's crew"] },
);

/** A team cell where the person sees no open project: Home counts none. */
export const privateOnly: HomeData = team(asked.slice(0, 2), "2 things wait for you.",
  { summary: "2 things wait for you.", project_count: 0 });

/** A cell of one person: no team keys, so the page keeps the v2 list. */
export const onePerson: HomeData = busy;

const HOME_SAMPLES_TEAM: Record<string, HomeData> = {
  onePerson, threePeople, nothingWaitingTeam: nothingWaiting, longText, manyItems, privateNotOn, privateOnly, noOwnedRepos, ownCrewQuiet,
};

/** What ee adds to the home's samples (registered in ee/index.ts). */
export const HOME_SAMPLES_EE: Record<string, HomeSample> = HOME_SAMPLES_TEAM;
