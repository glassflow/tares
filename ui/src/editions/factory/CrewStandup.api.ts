// The Crew page's Standup tab (tares/screens/factory_crew.py, TR-1858), an admin's: the morning status
// (GET /api/factory/crew/standup, as Settings had it) and every standup that went out (GET
// /api/factory/crew/standup/sends, a page of 20, newest first). Saving and sending go through the routes
// that exist: PUT /api/factory/settings/morning and POST /api/factory/settings/morning/send.

import { request } from "../../api";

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
  /** The newest standup sent: "Last sent Tuesday 09:00 to Slack and 2 people." or what failed; empty until one went. */
  last_result: string;
}

export interface MorningResult { ok: boolean; result: string }

export interface StandupTab {
  morning: MorningStatus;
  /** Slack is connected, so a channel can be picked. */
  slack_connected: boolean;
}

/** One standup that went out. */
export interface StandupSend {
  id: string;
  /** When it went, ISO. */
  sent_at: string | null;
  started_by: "timer" | "now";
  /** "The morning timer", "Send one now, by Alex". */
  how: string;
  /** ["Slack, channel C1", "Email to alex@example.com, kim@example.com"], or ["Nowhere"]. */
  where: string[];
  /** Each place that failed, with its error line, or why the report could not be put together. */
  failed: string[];
  /** It reached at least one place. */
  ok: boolean;
  /** The markdown that went out, as sent; null when the report could not be put together. */
  text: string | null;
}

export interface StandupSends {
  sends: StandupSend[];
  /** Passed as `before` to read the next page; null on the last. */
  next_before: string | null;
}

export const standupTab = () => request<StandupTab>("/api/factory/crew/standup");

export const standupSends = (before?: string) =>
  request<StandupSends>(`/api/factory/crew/standup/sends${before ? `?before=${encodeURIComponent(before)}` : ""}`);

export const saveMorning = (m: MorningStatus) =>
  request<MorningStatus>("/api/factory/settings/morning", { method: "PUT", body: JSON.stringify(m) });

export const sendMorningNow = () =>
  request<MorningResult>("/api/factory/settings/morning/send", { method: "POST" });
