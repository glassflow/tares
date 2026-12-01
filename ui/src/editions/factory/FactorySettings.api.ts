// The body of GET /api/factory/settings on a factory cell (tares/screens/factory_settings.py).
// Every string is worded for people and shown as it is. The grants are the Crew page's Grants tab (TR-1860),
// the morning status its Standup tab (TR-1858, CrewStandup.api.ts).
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
}

export interface SettingsPage {
  can_change: boolean;
  tools: SettingsTool[];
  crew: SettingsCrew;
  models: { default_provider: string; chosen: boolean };
  people: { keys: { count: number; text: string }; cloud_team_href: string | null };
}

export const factorySettings = () => request<SettingsPage>("/api/factory/settings");

/** The fields the crew's settings route changes on this page; each call sends only the one given. */
export type CrewChange = Partial<{ autonomy: Autonomy; releaser: boolean; challenger: boolean; builders_max: number; pace: boolean }>;

export const changeCrew = (change: CrewChange) =>
  request<unknown>("/api/crew/settings", { method: "PUT", body: JSON.stringify(change) });
