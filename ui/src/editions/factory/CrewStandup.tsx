import * as React from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { api, ApiError } from "../../api";
import { Banner, Button, Collapse, EmptyState, LoadingBlocks } from "../../components/edition";
import { cn } from "@/lib/utils";
import { formatDistance, formatStampUTC } from "../../lib/time";
import type { Person } from "../../types";
import { usePagePolling } from "../usePagePolling";
import {
  saveMorning, sendMorningNow, standupSends, standupTab,
  type MorningResult, type MorningStatus, type StandupSend, type StandupSends, type StandupTab,
} from "./CrewStandup.api";
import { MorningStatusPane } from "./MorningStatus";
import { TabLead } from "./CrewTabLead";
import { SAMPLE_PEOPLE, sampleSends, sampleStandup } from "./standupSamples";

// The Crew page's Standup tab (TR-1858), an admin's: the morning status as Settings had it (on or off, where
// it goes, the time, Save and Send one now), and below it every standup that went out, newest first, each
// with when, how it was started, where it went and what failed, and its text opened on click. Its data is
// read only while the tab is open: the settings, the people it can email, and the first page of the
// standups sent (20); "Show older" reads the next page. The page shows the tab to an admin only, so nothing
// here is read for anyone else.

const POLL_MS = 30_000;
const SAVE_FAILED = "That change was not saved. Try again in a moment.";
const CARD = "min-w-0 border border-border bg-card [overflow-wrap:anywhere]";

export interface StandupActions {
  load: () => Promise<StandupTab>;
  sends: (before?: string) => Promise<StandupSends>;
  /** Everyone on the workspace, for the email's recipients. */
  people: () => Promise<Person[]>;
  /** Saves the settings; what went wrong, or null. */
  save: (m: MorningStatus) => Promise<string | null>;
  /** One report now on the saved settings; null when nothing was sent (a sample). */
  sendNow: () => Promise<MorningResult | null>;
}

const failedText = (e: unknown) =>
  e instanceof ApiError && e.status === 403 ? "Only an admin can change this."
    : e instanceof ApiError && e.message ? e.message : SAVE_FAILED;

const LIVE: StandupActions = {
  load: standupTab,
  sends: standupSends,
  people: () => api.people().then((r) => r.people),
  save: async (m) => { try { await saveMorning(m); return null; } catch (e) { return failedText(e); } },
  sendNow: sendMorningNow,
};

const sampleActions = (name: string): StandupActions => ({
  load: () => sampleStandup(name),
  sends: (before?: string) => sampleSends(name, before),
  people: () => Promise.resolve(SAMPLE_PEOPLE),
  save: async () => null,
  sendNow: async () => null,
});

/** One standup that went out: when, how, where and what failed; its text opens on click. */
function SendRow({ s, now }: { s: StandupSend; now: number }) {
  const [open, setOpen] = React.useState(false);
  const at = s.sent_at ? Date.parse(s.sent_at) : NaN;
  return (
    <div className="border-b border-border px-4 py-3 last:border-b-0" data-testid="standup-send" data-ok={s.ok}>
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <div className="min-w-0">
          <span className="font-mono text-xs text-muted-foreground" title={Number.isFinite(at) ? formatDistance(at, now) : undefined}
                data-testid="standup-send-when">{s.sent_at ? formatStampUTC(s.sent_at) : "Not known"}</span>
          <span className="ml-3 text-[13px]" data-testid="standup-send-how" data-user-text>{s.how}</span>
        </div>
        {s.text && (
          <Button variant="quiet" className="h-7 px-0 text-[13px] text-foreground underline" aria-expanded={open}
                  data-testid="standup-send-toggle" onClick={() => setOpen((o) => !o)}>
            {open ? "Hide what went out" : "Show what went out"}
          </Button>
        )}
      </div>
      <div className="mt-1 text-[13px] text-muted-foreground" data-testid="standup-send-where" data-user-text>{s.where.join(". ")}</div>
      {s.failed.map((f, i) => (
        <div key={i} className="mt-1 text-[13px] text-err" data-testid="standup-send-failed" data-user-text>{f}</div>
      ))}
      {open && s.text && (
        <div className={cn("md mt-2.5 min-w-0 border-t border-border pt-2.5 text-[14px] [&_pre]:max-w-full [&_pre]:text-xs")}
             data-testid="standup-send-text" data-words-exempt>
          <ReactMarkdown remarkPlugins={[remarkGfm]}>{s.text}</ReactMarkdown>
        </div>
      )}
    </div>
  );
}

/** Standups sent: the first page, the pages read with Show older after it. */
export function StandupSendsView({ data, more, error, moreError, reload, onMore, moreBusy }: {
  data: StandupSends | undefined;
  more: StandupSend[];
  error: string | undefined;
  /** Set when Show older could not read the next page. */
  moreError?: boolean;
  reload: () => void;
  onMore?: () => void;
  moreBusy?: boolean;
}) {
  const now = Date.now();
  const shown = data ? [...data.sends, ...more.filter((m) => !data.sends.some((s) => s.id === m.id))] : [];
  return (
    <section className="grid gap-3" data-testid="standup-sends">
      <div className="min-w-0">
        <h2 className="m-0 text-xl">Standups sent</h2>
      </div>
      <Collapse>{error && (
        <Banner tone="error" action={<Button variant="secondary" onClick={reload}>Retry</Button>}>
          <b>The standups sent did not load.</b> <span className="text-foreground">The workspace did not answer. Try again in a moment.</span>
        </Banner>
      )}</Collapse>
      <Collapse>{moreError && (
        <Banner tone="error" data-testid="standup-sends-older-failed" action={onMore && <Button variant="secondary" onClick={onMore}>Retry</Button>}>
          <b>The older standups did not load.</b> <span className="text-foreground">The workspace did not answer. Try again in a moment.</span>
        </Banner>
      )}</Collapse>
      {!data && !error && <LoadingBlocks data-testid="standup-sends-loading" count={3} widths={["60%", "45%", "70%"]} />}
      {data && (
        <div className={CARD}>
          {shown.length === 0
            ? <EmptyState className="p-4" data-testid="standup-sends-empty">No standup has gone out yet.</EmptyState>
            : shown.map((s) => <SendRow key={s.id} s={s} now={now} />)}
          {onMore && (
            <div className="flex items-center justify-end border-t border-border px-4 py-2.5" data-testid="standup-sends-more">
              <Button variant="secondary" className="h-8 text-[13px]" busy={moreBusy} data-testid="standup-sends-older" onClick={onMore}>Show older</Button>
            </div>
          )}
        </div>
      )}
    </section>
  );
}

/** The Standup tab with its reads: the settings and the first page of the standups sent, polled; the people
 *  it can email, once; the older pages on Show older. */
export function StandupTabLoad({ sample }: { sample: string | null }) {
  const actions = React.useMemo(() => (sample ? sampleActions(sample) : LIVE), [sample]);
  const tab = usePagePolling<StandupTab>(actions.load, POLL_MS);
  const sends = usePagePolling<StandupSends>(() => actions.sends(), POLL_MS);
  const [people, setPeople] = React.useState<Person[] | null>(null);
  React.useEffect(() => {
    let stop = false;
    actions.people().then((p) => { if (!stop) setPeople(p); }).catch(() => { if (!stop) setPeople([]); });
    return () => { stop = true; };
  }, [actions]);
  const [more, setMore] = React.useState<StandupSend[]>([]);
  const [next, setNext] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [moreError, setMoreError] = React.useState(false);
  // The pages read with Show older stay through the polls and a return to the tab. They start again only
  // when the first page really changed (a new standup went out): its ids or where its next page begins.
  // Each start counts, so a Show older answer that lands after one is dropped.
  const firstKey = React.useRef<string | null>(null);
  const round = React.useRef(0);
  React.useEffect(() => {
    const d = sends.data;
    if (!d) return;
    const key = `${d.sends.map((s) => s.id).join(",")}|${d.next_before ?? ""}`;
    if (key === firstKey.current) return;
    firstKey.current = key;
    round.current += 1;
    setMore([]); setNext(d.next_before); setMoreError(false); setBusy(false);
  }, [sends.data]);
  const onMore = async () => {
    if (!next) return;
    const mine = round.current;
    setBusy(true);
    setMoreError(false);
    try {
      const page = await actions.sends(next);
      if (mine !== round.current) return;      // the list started again meanwhile
      setMore((m) => [...m, ...page.sends]);
      setNext(page.next_before);
    } catch {
      if (mine === round.current) setMoreError(true);
    } finally {
      if (mine === round.current) setBusy(false);
    }
  };
  const onSave = async (m: MorningStatus) => {
    const failed = await actions.save(m);
    if (!failed) tab.reload();
    return failed;
  };
  const onSendNow = async () => {
    try {
      return await actions.sendNow();
    } finally {
      // a send that failed may still have been kept: both reads say what happened
      tab.reload();
      sends.reload();
    }
  };
  return (
    <div className="grid max-w-[900px] gap-8" data-testid="crew-standup-tab">
      <div>
      <TabLead data-testid="standup-lead">A short report each weekday morning: what got done, what is moving and what waits for you.</TabLead>
      <Collapse>{tab.error && (
        <Banner tone="error" action={<Button variant="secondary" onClick={tab.reload}>Retry</Button>}>
          <b>The morning status did not load.</b> <span className="text-foreground">The workspace did not answer. Try again in a moment.</span>
        </Banner>
      )}</Collapse>
      {!tab.data && !tab.error && <LoadingBlocks data-testid="standup-loading" count={4} widths={["35%", "60%", "80%"]} />}
      {tab.data && (
        <MorningStatusPane value={tab.data.morning} dim={false} slackConnected={tab.data.slack_connected}
                           people={people} onSave={onSave} onSendNow={onSendNow} />
      )}
      </div>
      <StandupSendsView data={sends.data} more={more} error={sends.error} moreError={moreError} reload={sends.reload}
                        onMore={next ? () => void onMore() : undefined} moreBusy={busy} />
    </div>
  );
}
