// Tares enterprise licence, see ee/LICENSE
import type { FactoryProjectRow, FactoryProjectsData } from "@/editions/factory/FactoryProjects.api";
import { body, BUSY, LONG, MANY, row } from "@/editions/factory/projectsSamples";

// Sample bodies of the Projects page on a cell with more than one person (the keys
// tares/screens/factory_projects.py adds on a team cell, TR-1277, TR-1831). They show only behind the
// sample flag, never on a live cell. Every name here is invented; the people are the home samples'.

const alex = { id: "alex", name: "Alex" };
const kim = { id: "kim", name: "Kim" };
const lee = { id: "lee", name: "Lee" };
type Person = typeof alex;

interface Team { lead: Person | null; members?: Person[]; scope?: "team" | "private" }

const withTeam = (p: FactoryProjectRow, t: Team): FactoryProjectRow => ({
  ...p, lead: t.lead, members: t.members ?? [], scope: t.scope ?? "team",
});

/** A body with the team part. */
function team(projects: FactoryProjectRow[], hidden_summary?: string): FactoryProjectsData {
  return { ...body(projects), team: hidden_summary ? { hidden_summary } : {} };
}

// The busy list, each row with who leads it, one private.
const TEAM: Record<string, Team> = {
  p0: { lead: alex },
  p1: { lead: kim, members: [alex, lee] },
  p2: { lead: alex, members: [kim], scope: "private" },
  p3: { lead: alex },
  p4: { lead: kim, members: [lee] },
  p5: { lead: lee },
  p6: { lead: kim },
  p7: { lead: alex },
  p8: { lead: null, members: [kim] },
};
const BUSY_TEAM = BUSY.map(row).map((p) => withTeam(p, TEAM[p.id]));

/** Three people, the busy list with its leads. */
const threePeople = team(BUSY_TEAM);

/** The same, and a private project of Lee's the person is not on: one line under the open rows. */
const privateNotOn = team(BUSY_TEAM, "1 private project you are not on, led by Lee");

/** Nothing the person can see, only the private projects of others. */
const privateOnly = team([], "2 private projects you are not on, led by Lee and Kim");

/** A cell of one: no team part, the plain rows. */
const onePerson = body(BUSY.map(row));

/** Long names: the lead and the line about the private projects wrap, never scroll. */
const LONG_LEAD = { id: "long", name: "Maximiliana Alexandrovna Konstantinopolskaya-Wellington" };
const longText = team(
  LONG.map(row).map((p, i) => withTeam(p, { lead: i === 0 ? LONG_LEAD : kim, members: [alex, lee, LONG_LEAD] })),
  `1 private project you are not on, led by ${LONG_LEAD.name}`,
);

/** Sixty projects. */
const manyItems = team(MANY.map(row).map((p, i) => withTeam(p, {
  lead: [alex, kim, lee][i % 3], scope: i % 7 === 0 ? "private" : "team",
})));

/** What ee adds to the Projects page's samples (registered in ee/index.ts). */
export const PROJECTS_SAMPLES_EE: Record<string, FactoryProjectsData> = {
  threePeople, privateNotOn, privateOnly, onePerson, longText, manyItems,
};
