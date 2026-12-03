// Sample data for the Projects list, shown at /projects?sample=<name> when the browser has the
// sample flag (see sample.ts). It is invented: project-x, project-y, example-org/service-a, Alex, Kim.

import { countLine } from "@/components/ProgressRing";
import type { FactoryProjectRow, FactoryProjectsData, ProjectState } from "./FactoryProjects.api";

const NOW = "2026-11-02T10:00:00+00:00";
const LABEL: Record<ProjectState, string> = { draft: "Draft", open: "", later: "Later", done: "Done" };
const A = "example-org/service-a";
const B = "example-org/service-b";
const C = "example-org/docs";

export interface Spec {
  id: string; name: string; state: ProjectState; goal: string; merged: number; total: number;
  closed?: number; repos?: string[]; meta?: string;
}

/** The row's ticket counts and their line, as tares/status_words.py `count_line` writes it. */
function countsOf(s: Spec): FactoryProjectRow["tickets"] {
  const c = { merged: s.merged, closed: s.closed ?? 0, total: s.total };
  return { ...c, label: countLine(c) };
}

export const row = (s: Spec): FactoryProjectRow => ({
  id: s.id, name: s.name, goal: s.goal, state: s.state, state_label: LABEL[s.state], tickets: countsOf(s),
  repo_names: s.repos ?? [A], last_activity_at: NOW,
  meta: s.meta ?? (s.state === "done" ? "Done 20 Oct" : "Active 1 day ago"),
});

export const BUSY: Spec[] = [
  { id: "p0", name: "project-s", state: "draft", goal: "Let a person pick the crew's model per project.", merged: 0, total: 0,
    repos: [], meta: "Active 2 hours ago" },
  { id: "p1", name: "project-x", state: "open", goal: "Publish 1,000 answer articles on the docs site.",
    merged: 15, closed: 2, total: 21, repos: [C] },
  { id: "p2", name: "project-y", state: "open", goal: "Give the console an edition for each kind of team.",
    merged: 34, total: 61, repos: [A, B, C], meta: "Active 1 minute ago" },
  { id: "p3", name: "project-z", state: "open", goal: "Let customers connect their own tools, with a setup page for each.",
    merged: 0, total: 15, repos: [], meta: "Active 5 days ago" },
  { id: "p4", name: "project-v", state: "later", goal: "Let a team share one crew.", merged: 2, total: 27, repos: [A, B, C],
    meta: "Active 3 weeks ago" },
  { id: "p5", name: "project-a", state: "done", goal: "Track how often AI assistants name the product.", merged: 15, total: 15 },
  { id: "p6", name: "project-b", state: "done", goal: "Let the crew take its tickets from a shared issue list.", merged: 6, closed: 2, total: 8 },
  { id: "p7", name: "project-c", state: "done", goal: "Install the product with one command.", merged: 6, total: 6, meta: "Done 14 Oct" },
  { id: "p8", name: "project-d", state: "done", goal: "Make the docs easy for AI assistants to quote.", merged: 9, total: 9, meta: "Done 14 Oct" },
];

const STATES: ProjectState[] = ["open", "open", "draft", "later", "done", "open"];
export const MANY: Spec[] = Array.from({ length: 60 }, (_, i) => {
  const state = STATES[i % 6];
  const total = 20;
  const merged = state === "done" ? total : state === "draft" ? 0 : (i * 3) % 20;
  return {
    id: `m${i}`, name: `project-${i + 1}`, state, goal: `Short goal sentence for project ${i + 1}.`, merged, total,
    meta: state === "done" ? "Done 20 Oct" : `Active ${i + 1} hours ago`,
  };
});

const LONG_GOAL =
  "Move every answer article off the old docs template, check each against the fact sheet, rewrite the ones that fail, " +
  "and keep the whole library under review so that a new reader finds the same answer in the docs, in search and in an " +
  "assistant, with the dates current and nothing that contradicts the product as it ships today, for all 1,000 articles, " +
  "and then do the same for the how-to guides, one section at a time until the last one is done.";   // 300+ characters
export const LONG: Spec[] = [
  { id: "l1", name: "project-with-a-very-long-name-that-goes-on-and-on-without-a-break-1",
    state: "open", goal: LONG_GOAL, merged: 3, closed: 1, total: 15,
    repos: [A, B, C, "example-org/another-service-with-a-long-name"], meta: "Active 12 minutes ago" },
  ...BUSY.slice(1, 3),
];

/** A body for these rows, its counts read from them. ee's team samples build theirs on it. */
export const body = (projects: FactoryProjectRow[]): FactoryProjectsData => {
  const n = (s: ProjectState) => projects.filter((p) => p.state === s).length;
  return {
    projects,
    counts: { all: projects.length, draft: n("draft"), open: n("open"), later: n("later"), done: n("done") },
    now: NOW,
  };
};

const SAMPLES: Record<string, Spec[] | "load" | "err"> = {
  busy: BUSY, empty: [], many: MANY, long: LONG, load: "load", err: "err",
};

export const isSample = (name: string | null): name is string => !!name && name in SAMPLES;

/** What a read of the page answers for a sample: the data, never an answer (`load`), or an error (`err`). */
export function sampleLoad(name: string): Promise<FactoryProjectsData> {
  const s = SAMPLES[name];
  if (s === "load") return new Promise(() => {});
  if (s === "err") return Promise.reject(new Error("The workspace did not answer."));
  return Promise.resolve(body(s.map(row)));
}
