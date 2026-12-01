// The Standup tab in the Crew page's samples (?sample=, crewSamples.ts names them, TR-1858): a sample reads no
// cell and writes nothing. Each Crew sample shows the morning status on, sent to Slack and email, with the
// standups sent; "none" has it off and nothing sent, "many" a second page of sends, "long" a long failure
// and text with markup, "load" never answers and "err" fails. The morning samples are the setting's cases:
// "morningoff", "morningemail" (no Slack), "morningself" (no email on this cell), "morningblocked" (on, with
// nobody to email).

import type { Person } from "../../types";
import type { MorningStatus, StandupSend, StandupSends, StandupTab } from "./CrewStandup.api";

const person = (id: string, name: string, email: string | null): Person =>
  ({ id, name, email, emails: email ? [email] : [], github: null, is_admin: false, created_via: "console" });

/** The workspace's people, for the morning status's email. Lee has no email. */
export const SAMPLE_PEOPLE: Person[] = [
  person("p1", "Alex", "alex@example.com"), person("p2", "Kim", "kim@example.com"),
  person("p3", "Lee", null), person("p4", "Sam", "sam@example.com"),
];

const MORNING: MorningStatus = {
  enabled: true, to_slack: true, to_email: true, channel: "factory-status", recipients: ["alex@example.com", "kim@example.com"],
  time: "09:00", timezone: "Europe/Berlin", email_available: true,
  last_result: "Last sent Tuesday 09:00 to Slack and 2 people.",
};

const TEXT = `2 things are waiting on people.

# Crew standup, Tuesday

**Done**
- project-x T12, the footer links
- project-y T4, the search box

**Waiting on people**
- Which colour for the header? (for Kim)
- Can the crew merge the docs page? (for Alex)`;

const send = (i: number, over: Partial<StandupSend> = {}): StandupSend => ({
  id: `s${i}`, sent_at: `2026-11-${String(10 - i).padStart(2, "0")}T08:00:00+00:00`, started_by: "timer",
  how: "The morning timer", where: ["Slack, channel factory-status", "Email to alex@example.com, kim@example.com"],
  failed: [], ok: true, text: TEXT, ...over,
});

const SENDS: StandupSend[] = [
  send(0),
  send(1, { started_by: "now", how: "Send one now, by Alex", sent_at: "2026-11-09T13:42:00+00:00" }),
  send(2, { failed: ["Slack failed: channel_not_found"], where: ["Slack, channel factory-status", "Email to alex@example.com, kim@example.com"] }),
  send(3, { ok: false, text: null, where: ["Nowhere"], failed: ["The report could not be put together."] }),
];

const LONG = "customer-connectors-for-the-enterprise-edition-2026-organisation";

const MORNINGS: Record<string, MorningStatus> = {
  morningoff: { ...MORNING, enabled: false, to_slack: false, to_email: false, channel: "", recipients: [], last_result: "" },
  morningemail: { ...MORNING, to_slack: false, channel: "", last_result: "" },
  morningself: { ...MORNING, to_email: false, recipients: [], email_available: false, last_result: "" },
  morningblocked: { ...MORNING, to_slack: false, channel: "", to_email: true, recipients: [], last_result: "" },
  none: { ...MORNING, enabled: false, to_slack: false, to_email: false, channel: "", recipients: [], last_result: "" },
};

export function sampleStandup(name: string): Promise<StandupTab> {
  if (name === "load") return new Promise(() => undefined);
  if (name === "err") return Promise.reject(new Error("sample failure"));
  return Promise.resolve({ morning: MORNINGS[name] ?? MORNING, slack_connected: name !== "morningemail" });
}

export function sampleSends(name: string, before?: string): Promise<StandupSends> {
  if (name === "load") return new Promise(() => undefined);
  if (name === "err") return Promise.reject(new Error("sample failure"));
  if (name === "none" || name in MORNINGS) return Promise.resolve({ sends: [], next_before: null });
  if (name === "long") {
    return Promise.resolve({ next_before: null, sends: [
      send(0, { ok: false, where: [`Slack, channel ${LONG}`], failed: [`Slack failed: ${LONG} ${LONG} <b>bold</b>`],
                text: `${TEXT}\n\n<img src=x onerror=alert(1)> ${LONG} ${LONG}` }),
      ...SENDS.slice(1, 3),
    ] });
  }
  if (name === "many") {
    if (before) return Promise.resolve({ sends: [4, 5, 6].map((i) => send(i)), next_before: null });
    return Promise.resolve({ sends: SENDS, next_before: "sample" });
  }
  return Promise.resolve({ sends: SENDS, next_before: null });
}
