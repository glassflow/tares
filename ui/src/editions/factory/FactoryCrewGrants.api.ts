// The Crew page's Grants tab (tares/screens/factory_crew.py, TR-1860): GET /api/factory/crew/grants, one
// page of what the crew may do without asking again. A grant's words, a project's name and a person's
// name are their own words, so the page shows every string as text, never as markup. Adding and revoking
// go through the routes that exist: POST /api/grants and POST /api/grants/{gid}/revoke.

import { request } from "../../api";

/** One grant. `question` is set when the words only answer a desk question ("D79 A"). */
export interface CrewGrant {
  id: string;
  text: string;
  kind: "team" | "project" | "personal";
  project: string | null;
  /** "For every project", "In project-x", "Only on your machine". */
  scope_text: string;
  /** The day it was given, YYYY-MM-DD. */
  given: string | null;
  state: "active" | "waiting";
  /** "given 3 days ago", "given today", "waiting for Kiran Nambiar". */
  state_text: string;
  question?: string;
  /** The viewer may revoke it here. */
  can_revoke: boolean;
}

export interface CrewGrants {
  /** Whose grants: the viewer's person id, another person's, or "all". */
  person: string;
  /** "What you allowed", "What Kiran Nambiar allowed", "What the team allowed". */
  title: string;
  /** The viewer adds and revokes here; false for another person's grants. */
  editable: boolean;
  can_add: boolean;
  grants: CrewGrant[];
  /** How many there are in all, across every page. */
  total: number;
  /** Passed as `before` to read the next page; null on the last. */
  next_before: string | null;
}

export const factoryCrewGrants = (person?: string, before?: string, crew?: string) => {
  const q = new URLSearchParams();
  if (person) q.set("person", person);
  if (crew) q.set("crew", crew);
  if (before) q.set("before", before);
  const s = q.toString();
  return request<CrewGrants>(`/api/factory/crew/grants${s ? `?${s}` : ""}`);
};

/** A grant for every project, as Settings added it before (TR-1860 moved it here). */
export const addGrant = (words: string) =>
  request<unknown>("/api/grants", { method: "POST", body: JSON.stringify({ words, scope: "all" }) });

export const revokeGrant = (id: string) =>
  request<unknown>(`/api/grants/${encodeURIComponent(id)}/revoke`, { method: "POST" });
