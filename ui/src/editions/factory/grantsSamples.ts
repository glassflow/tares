// The Grants tab in the Crew page's samples (?sample=, crewSamples.ts names them, TR-1860): a sample reads no
// cell. "none" has nothing allowed, "long" a grant with markup and a long project name, "many" a second page,
// "load" never answers and "err" fails.

import type { CrewGrant, CrewGrants } from "./FactoryCrewGrants.api";
import type { GrantActions } from "./FactoryCrewGrants";

const grant = (i: number, text: string, scope_text: string, state_text: string, extra: Partial<CrewGrant> = {}): CrewGrant => ({
  id: `G${i}`, text, kind: scope_text.startsWith("For every") ? "team" : scope_text.startsWith("Only on") ? "personal" : "project",
  project: scope_text.startsWith("In ") ? scope_text.slice(3) : null, scope_text, given: "2026-10-30", state: "active",
  state_text, can_revoke: true, ...extra,
});

const GRANTS: CrewGrant[] = [
  grant(9, "Builders may squash-merge any factory/* pull request onto the project-x branch once its checks are green and the reviewer passed the head commit; no approval is needed.", "In project-x", "given today"),
  grant(8, "may touch example-org/web", "In project-x", "waiting for Kim", { state: "waiting" }),
  grant(7, "Alex's builders may run `gh pr merge 52 --squash --delete-branch` in project-x", "In project-x", "given today"), // words-ok
  grant(6, "may use the docker on this laptop", "Only on your machine", "given 1 day ago"),
  grant(5, "Kim's builders may read the two access keys from the keychain inside their GET calls", "In project-x", "given 2 days ago", { can_revoke: false }),
  grant(4, "D79 A", "For every project", "given 4 days ago", { question: "Which branch should the next wave of pull requests target?", can_revoke: false }),
  grant(3, "Lee may delete merged branches in example-org/service-a", "For every project", "given 6 days ago", { can_revoke: false }),
];
const LONG = "customer-connectors-for-the-enterprise-edition-2026-organisation";

const page = (grants: CrewGrant[], over: Partial<CrewGrants> = {}): CrewGrants => ({
  person: "p_you", title: "What you allowed", editable: true, can_add: true, grants, total: grants.length,
  next_before: null, ...over,
});

function sampleGrants(name: string, before?: string): Promise<CrewGrants> {
  if (name === "load") return new Promise(() => undefined);
  if (name === "err") return Promise.reject(new Error("sample failure"));
  if (name === "none") return Promise.resolve(page([]));
  if (name === "long") {
    return Promise.resolve(page([grant(9, `${GRANTS[0].text} ${GRANTS[0].text} <b>bold</b> <img src=x onerror=alert(1)>`, `In ${LONG}`, "given today"),
                                 ...GRANTS.slice(1, 3)]));
  }
  if (name === "many") {
    const more = [1, 2, 3, 4, 5].map((i) => grant(20 - i, "Builders may squash-merge factory/* pull requests once checks are green and the reviewer passed them", "In project-x", `given ${i + 6} days ago`));
    return Promise.resolve(before ? page(more, { total: GRANTS.length + more.length }) : page(GRANTS, { total: GRANTS.length + more.length, next_before: "sample" }));
  }
  return Promise.resolve(page(GRANTS));
}

/** The tab's actions in a sample: reads the sample, writes nothing. */
export const sampleGrantActions = (name: string): GrantActions => ({
  load: (_person?: string, before?: string) => sampleGrants(name, before),
  add: () => Promise.resolve(),
  revoke: () => Promise.resolve(),
});
