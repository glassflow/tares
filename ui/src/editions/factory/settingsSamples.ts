// Sample data for the Settings page, shown at /settings?sample=<name> when the browser has the
// sample flag (see sample.ts). It is invented: project-x, example-org, Alex, Kim, Lee.

import type { Person } from "../../types";
import type { MorningStatus, SettingsPage, SettingsTool } from "./FactorySettings.api";

const PACE_OFF = "Pacing is off. The crew keeps starting builders whatever the plan has left.";
const INT = "/integrations";

const tool = (key: SettingsTool["key"], name: string, detail: string | null, href: string): SettingsTool =>
  ({ key, name, connected: detail !== null, detail: detail ?? "Not connected", href,
     covers: detail === null ? null : COVERS[key] });
const COVERS: Record<SettingsTool["key"], string> = {
  github: "The open projects build in example-org/service-a and example-org/docs",
  linear: "1 open project keeps its tickets in Linear: project-x",
  slack: "No agent posts to a channel yet; the standup asks where to post each time",
  claude_code: "Your sessions and the crew's report here, so their work shows on each ticket",
};
const tools = (gh: string | null, li: string | null, sl: string | null, cc: string | null): SettingsTool[] => [
  tool("github", "GitHub", gh, `${INT}?step=github`),
  tool("linear", "Linear", li, `${INT}?step=tickets`),
  tool("slack", "Slack", sl, `${INT}?step=notifications`),
  { ...tool("claude_code", "Claude Code", cc, `${INT}?step=runtime`),
    detail: cc ?? "Not connected. Nothing has reported in 7 days." },
];

const BASE: SettingsPage = {
  can_change: true,
  tools: tools("Connected as the GitHub App on example-org", "Connected to the example-org workspace", null,
               "Reporting: last session 2 minutes ago"),
  crew: {
    how_far: { value: "L4-ship", releases: false, text: "Merges on its own after the crew's review and green checks" },
    release_profile: false,
    builders_max: 4, builders_text: "Up to 4 builders at once",
    challenger: false, runtime: "claude_code", challenger_required: false, challenger_note: null,
    pace: false, pace_text: PACE_OFF,
  },
  models: { default_provider: "Anthropic", chosen: true },
  people: { keys: { count: 2, text: "2 access keys" }, cloud_team_href: "https://example-org.example.com/team" },
};

const LONG = "customer-connectors-for-the-enterprise-edition-2026-organisation";
const MORNING: MorningStatus = {
  enabled: true, to_slack: true, to_email: true, channel: "factory-status", recipients: ["alex@example.com", "kim@example.com"],
  time: "09:00", timezone: "Europe/Berlin", email_available: true,
  last_result: "Last sent Tuesday 09:00 to Slack and 2 people.",
};
const SLACK_ON = tools("Connected as the GitHub App on example-org", "Connected to the example-org workspace", "Connected to the example-org Slack", "Reporting: last session 2 minutes ago");
const SLACK_OFF = tools("Connected as the GitHub App on example-org", "Connected to the example-org workspace", null, "Reporting: last session 2 minutes ago");

const person = (id: string, name: string, email: string | null): Person =>
  ({ id, name, email, emails: email ? [email] : [], github: null, is_admin: false, created_via: "console" });

/** The workspace's people, for the samples of the Morning status page. Lee has no email. */
export const SAMPLE_PEOPLE: Person[] = [
  person("p1", "Alex", "alex@example.com"), person("p2", "Kim", "kim@example.com"),
  person("p3", "Lee", null), person("p4", "Sam", "sam@example.com"),
];

const SAMPLES: Record<string, SettingsPage> = {
  busy: { ...BASE, morning: MORNING },
  morning: { ...BASE, tools: SLACK_ON, morning: MORNING },
  morningoff: { ...BASE, tools: SLACK_ON, morning: { ...MORNING, enabled: false, to_slack: false, to_email: false, channel: "", recipients: [], last_result: "" } },
  morningemail: { ...BASE, tools: SLACK_OFF, morning: { ...MORNING, to_slack: false, channel: "", last_result: "" } },
  morningself: { ...BASE, tools: SLACK_ON, morning: { ...MORNING, to_email: false, recipients: [], email_available: false, last_result: "" } },
  morningblocked: { ...BASE, tools: SLACK_ON, morning: { ...MORNING, to_slack: false, channel: "", to_email: true, recipients: [], last_result: "" } },
  newc: {
    ...BASE,
    tools: tools(null, null, null, null),
    crew: { ...BASE.crew, how_far: { value: "L3-review", releases: false, text: "Up to merge" }, builders_max: 3,
            builders_text: "Up to 3 builders at once" },
    models: { default_provider: "Not chosen yet", chosen: false },
    people: { keys: { count: 0, text: "No access keys yet" }, cloud_team_href: null },
  },
  ro: { ...BASE, can_change: false },
  rel: {
    ...BASE,
    crew: { ...BASE.crew, how_far: { value: "L3-review", releases: true, text: "Up to merge" }, release_profile: true,
            challenger: true, pace: true,
            pace_text: "Pacing is on, and the 5-hour window is at 91%, so no new builder starts." },
  },
  long: {
    ...BASE,
    tools: tools(`Connected as the GitHub App on ${LONG}`, `Connected to the ${LONG} workspace`, null, "Reporting: last session 2 minutes ago"),
  },
  load: BASE,
  err: BASE,
};

export const isSample = (name: string | null): name is string => !!name && name in SAMPLES;

/** `load` never answers (the page shows its loading state); `err` fails as a cell that is down. */
export function sampleLoad(name: string): Promise<SettingsPage> {
  if (name === "load") return new Promise(() => {});
  if (name === "err") return Promise.reject(new Error("The cell did not answer."));
  return Promise.resolve(SAMPLES[name]);
}
