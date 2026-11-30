// The body of GET /api/factory/projects on a factory cell (tares/screens/factory_projects.py). The
// words (`state_label`, `meta`, the count line) are worded for people and shown as they are. `name`,
// `goal` and `repo_names` carry a person's own text, and so do the names of the people (`lead`,
// `members`) and the line about the private projects.

import { request } from "../../api";

/** The project's own status (projects.status): draft is being specced, open is active. */
export type ProjectState = "draft" | "open" | "later" | "done";

export interface FactoryProjectRow {
  id: string;
  name: string;
  icon?: string | null;
  goal: string;
  state: ProjectState;
  /** The tag: "Draft", "Later" or "Done"; empty for an open project, which has none. */
  state_label: string;
  /** Tickets: merged only for a merge, closed for done without one; canceled ones are out of the
   *  total. `label` is the line ("85 merged, 28 closed of 160", status_words.count_line). */
  tickets: { merged: number; closed: number; total: number; label: string };
  /** The repos from the hand-over, in full. */
  repo_names: string[];
  /** When it last moved, or for a finished project when it was closed. */
  last_activity_at: string | null;
  /** "Active 3 days ago", or "Done 20 Oct" for a finished project. */
  meta: string;
  // A cell with more than one person adds these.
  lead?: { id: string; name: string } | null;
  /** The people on the project besides the lead. */
  members?: { id: string; name: string; picture?: string | null }[];
  scope?: "team" | "private";
}

/** What a cell with more than one person adds to the body. */
export interface ProjectsTeam {
  /** "2 private projects you are not on, led by Lee and Kiran". */
  hidden_summary?: string;
}

export interface FactoryProjectsData {
  projects: FactoryProjectRow[];
  counts: { all: number } & Record<ProjectState, number>;
  now: string;
  team?: ProjectsTeam;
}

/** Every factory project, in one read. */
export const factoryProjects = () => request<FactoryProjectsData>("/api/factory/projects");
