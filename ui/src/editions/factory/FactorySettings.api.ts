// The body of GET /api/factory/settings on a factory cell (tares/screens/factory_settings.py).
// Every string is worded for people and shown as it is. The words of a grant are the person's own.
// A change goes through the routes that already exist, one field at a time.

import { request } from "../../api";

export interface SettingsTool {
  key: "github" | "linear" | "slack" | "claude_code";
  name: string;
  connected: boolean;
  detail: string;
  /** What it is used for here: "The open projects build in glassflow/tares and glassflow/docs"; null when not connected. */
  covers: string | null;
  href: string;
}

/** One thing the crew was allowed. `question` is set when the words only answer a desk question. */
export interface SettingsGrant {
  id: string;
  text: string;
  project: string | null;
  scope_text: string;
  given: string;
  state_text: string;
  question?: string;
}

export type Autonomy = "L3-review" | "L4-ship";

export interface SettingsCrew {
  how_far: { value: Autonomy; releases: boolean; text: string };
  release_profile: boolean;
  builders_max: number;
  builders_text: string;
  challenger: boolean;
  /** What a new crew starts on: "claude_code" or "codex". No second check happens on a Codex crew (TR-1853). */
  runtime: string;
  /** The team's value holds the caller to the second check: their own cannot turn it off. */
  challenger_required: boolean;
  /** On Codex: what the second check being on means, worded; null when it is off (the row is not shown) and on
   *  Claude Code, where the row says it itself. */
  challenger_note: string | null;
  pace: boolean;
  pace_text: string;
  grants: SettingsGrant[];
  grants_total: number;
}

export interface SettingsEdition {
  value: string;
  label: string;
  can_switch: boolean;
  options: { value: string; label: string }[];
  other: { value: string; label: string };
  note: string;
}

export interface MorningStatus {
  enabled: boolean;
  to_slack: boolean;
  to_email: boolean;
  /** The Slack channel it is posted to; empty until one is picked. */
  channel: string;
  /** Workspace members, by email. */
  recipients: string[];
  /** "09:00", in `timezone`. */
  time: string;
  timezone: string;
  /** Tares Cloud only. */
  email_available: boolean;
  /** "Last sent Tuesday 09:00 to Slack and 2 people." or what failed; empty until it has run. */
  last_result: string;
}

export interface MorningResult { ok: boolean; result: string }

export interface SettingsPage {
  can_change: boolean;
  morning?: MorningStatus;
  tools: SettingsTool[];
  crew: SettingsCrew;
  models: { default_provider: string; chosen: boolean; budget_text: string };
  people: { keys: { count: number; text: string }; cloud_team_href: string | null };
  edition: SettingsEdition;
}

export const factorySettings = () => request<SettingsPage>("/api/factory/settings");

/** The fields the crew's settings route changes on this page; each call sends only the one given. */
export type CrewChange = Partial<{ autonomy: Autonomy; releaser: boolean; challenger: boolean; builders_max: number; pace: boolean }>;

export const changeCrew = (change: CrewChange) =>
  request<unknown>("/api/crew/settings", { method: "PUT", body: JSON.stringify(change) });

export const addGrant = (words: string) =>
  request<unknown>("/api/grants", { method: "POST", body: JSON.stringify({ words, scope: "all" }) });

export const switchEdition = (edition: string) =>
  request<unknown>("/api/settings/edition", { method: "PUT", body: JSON.stringify({ edition }) });

export const saveMorning = (m: MorningStatus) =>
  request<MorningStatus>("/api/factory/settings/morning", { method: "PUT", body: JSON.stringify(m) });

export const sendMorningNow = () =>
  request<MorningResult>("/api/factory/settings/morning/send", { method: "POST" });
