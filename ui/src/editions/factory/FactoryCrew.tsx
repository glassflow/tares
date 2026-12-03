import * as React from "react";
import { Link, useSearchParams } from "react-router-dom";

import { Banner, Button, Collapse, LoadingBlocks, ProgressBar, Skeleton, StatusDot, Tabs, toneOf } from "../../components/edition";
import { ApiError } from "../../api";
import { cn } from "@/lib/utils";
import { usePagePolling } from "../usePagePolling";
import { useSample } from "../sample";
import {
  crewMember, crewToolOutput, decideRule, endCrew, factoryCrew, factoryCrewOpened, factoryCrewRules, markEnded, readMemoryAgain,
  type ConvoItem, type CrewBuilders, type CrewLine, type CrewMember, type CrewOpened, type CrewPage, type CrewPlan, type CrewProposal,
  type CrewRules, type HeldTicket, type MemberDetail,
} from "./FactoryCrew.api";
import { Conversation } from "./CrewConversation";
import { AutonomyTabLoad } from "./CrewAutonomy";
import { GrantsTabLoad } from "./FactoryCrewGrants";
import { StandupTabLoad } from "./CrewStandup";
import { useWho } from "../who";
import { CrewPersonPicker } from "./CrewPerson";
import { TabLead } from "./CrewTabLead";
import { InlineIcon } from "./ProjectIcon";
import { ChevronDown, ChevronRight } from "../../components/icons";
import { isSample, sampleDetail, sampleLoad, sampleOpened, sampleRules, sampleToolOutput } from "./crewSamples";

// The factory Crew page (TR-1856, TR-1859), in tabs, each read only while it is open. Above them, whose
// crews (CrewPerson.tsx: the reader's by default, another person's or every crew, kept in the address as
// ?person=), which the Crew, Autonomy and Grants tabs follow. Crew: a line per crew, and an opened crew's members,
// each crew read on its own when it is opened; the chosen person's Claude plan beside them (TR-1857). Autonomy
// (?tab=autonomy, CrewAutonomy.tsx): the chosen person's crew settings, or the team's ceiling. Grants
// (?tab=grants, FactoryCrewGrants.tsx, TR-1860): what the crew may do without asking again. Rules the
// crew proposes (?tab=rules): the open rule proposals and where an accepted rule goes. Standup (?tab=standup,
// CrewStandup.tsx, TR-1858), shown to an admin only: the morning status and every standup that went out.
// FactoryCrewView is pure: it draws what it is
// given and asks `actions` for the rest. Every string from the cell is drawn as text.

const POLL_MS = 10_000;
const WARN_AT = 80;
const ASKED_RELOAD_MS = 4_000;

const SECTION_H = "m-0 text-base";
const CARD = "min-w-0 border border-border bg-card [overflow-wrap:anywhere]";
const MUTED = "text-xs text-muted-foreground";
const INK_FILL = "[&>div:first-child]:bg-foreground";
const LINK = "text-foreground underline";
const FOLD_BTN = "linklike text-[13px]";
const CODE = "mt-0.5 inline-block border border-border bg-muted px-1.5 py-0.5 font-mono";

export interface CrewActions {
  /** The member's session; `before` reads the lines before a point, `since` from a point to the newest. */
  detail: (station: string, at?: { before?: number; since?: number }, crew?: string | null) => Promise<MemberDetail>;
  toolOutput: (station: string, id: string, crew?: string | null) => Promise<string>;
  ask: (station: string, crew?: string | null) => Promise<unknown>;
  decide: (id: string, decision: "accept" | "reject") => Promise<unknown>;
  /** One crew's members, read while its line is open. */
  opened: (id: string) => Promise<CrewOpened>;
  /** Marks a quiet member's session ended. */
  end: (station: string, crew: string) => Promise<unknown>;
  /** Marks every station of a quiet crew ended. */
  endCrew: (crew: string) => Promise<unknown>;
}

function SectionHead({ title, aside }: { title: string; aside?: React.ReactNode }) {
  return (
    <div className="mb-2 flex items-baseline justify-between gap-3">
      <h2 className={SECTION_H}>{title}</h2>
      {aside}
    </div>
  );
}


/** What it did lately, the terminal command and a way to ask for a fresh memory reading. Read only
 *  while the fold is open. */
function Fold({ member, actions }: { member: CrewMember; actions: CrewActions }) {
  const [open, setOpen] = React.useState(false);
  const [detail, setDetail] = React.useState<MemberDetail>();
  const [older, setOlder] = React.useState<{ items: ConvoItem[]; from: number } | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [asked, setAsked] = React.useState<"idle" | "asked" | "failed">("idle");
  const timer = React.useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  React.useEffect(() => () => clearTimeout(timer.current), []);

  const load = React.useCallback(() => {
    setFailed(false);
    actions.detail(member.station, undefined, member.crew).then(setDetail).catch(() => setFailed(true));
  }, [actions, member.station, member.crew]);

  // while open it follows the session: a fresh read every few seconds. Once earlier lines are loaded
  // the read starts where they end, so the lines between stay; when the session outgrew what one read
  // holds, the earlier lines no longer join on and are let go
  const olderEnd = React.useRef<number | null>(null);
  React.useEffect(() => {
    if (!open) return undefined;
    const id = setInterval(() => {
      const since = olderEnd.current;
      actions.detail(member.station, since === null ? undefined : { since }, member.crew).then((d) => {
        if (since !== null && (d.conversation_from ?? 0) > since) { olderEnd.current = null; setOlder(null); }
        setDetail(d);
      }).catch(() => undefined);
    }, POLL_MS);
    return () => clearInterval(id);
  }, [open, actions, member.station, member.crew]);

  const toggle = () => {
    if (!open && !detail) load();
    setOpen(!open);
  };
  const ask = () => {
    setAsked("asked");
    actions.ask(member.station, member.crew)
      .then(() => { timer.current = setTimeout(load, ASKED_RELOAD_MS); })
      .catch(() => setAsked("failed"));
  };
  const from = older ? older.from : (detail?.conversation_from ?? 0);
  const earlier = async () => {
    const d = await actions.detail(member.station, { before: from }, member.crew);
    if (olderEnd.current === null) olderEnd.current = detail?.conversation_from ?? 0;
    setOlder({ items: [...(d.conversation ?? []), ...(older?.items ?? [])], from: d.conversation_from ?? 0 });
  };
  const items = React.useMemo(() => [...(older?.items ?? []), ...(detail?.conversation ?? [])], [older, detail]);
  const loadFull = React.useCallback((id: string) => actions.toolOutput(member.station, id, member.crew), [actions, member.station, member.crew]);

  return (
    <div className="min-w-0 md:col-start-2 md:col-end-[-1]">
      <button type="button" className={FOLD_BTN} aria-expanded={open} onClick={toggle} data-testid="member-fold">
        {open ? "Hide what it did" : "Show what it did"}
      </button>
      {open && (
        <div data-testid="member-detail">
          {failed && (
            <p className="m-0 mt-2 text-[13px] text-err">
              It did not load. <button type="button" className={FOLD_BTN} onClick={load}>Try again</button>
            </p>
          )}
          {!failed && !detail && <Skeleton className="mt-2" width="70%" />}
          {detail && (
            <>
              <Conversation items={items} who={member.station} earlier={from > 0} onEarlier={earlier} loadFull={loadFull} />
              {detail.attach && (
                <div className={cn(MUTED, "mt-2")}>
                  Open in a terminal<br />
                  <code data-words-exempt className={CODE} data-testid="member-attach">{detail.attach}</code>
                </div>
              )}
              <div className="mt-2 flex flex-wrap items-center gap-3">
                <Button variant="secondary" className="h-[30px] text-[13px]" onClick={ask} disabled={asked === "asked"}>
                  Read memory again
                </Button>
                {asked === "asked" && <span className={MUTED} role="status">Asked. It answers in a few seconds.</span>}
                {asked === "failed" && <span className="text-xs text-err" role="status">It could not be asked. Try again.</span>}
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}

/** "Mark as ended" on a quiet member, or the whole crew: the session's state is set to ended; a session
 *  that is still alive turns its row back with its next line. */
function EndButton({ label, run, testid }: { label: string; run: () => Promise<unknown>; testid: string }) {
  const [state, setState] = React.useState<"idle" | "busy" | "failed">("idle");
  const go = () => {
    setState("busy");
    run().then(() => setState("idle")).catch(() => setState("failed"));
  };
  return (
    <span className="inline-flex flex-wrap items-center gap-2">
      <Button variant="secondary" className="h-[30px] text-[13px]" onClick={go} disabled={state === "busy"} data-testid={testid}>
        {label}
      </Button>
      {state === "failed" && <span className="text-xs text-err" role="status">It could not be marked ended. Try again.</span>}
    </span>
  );
}

// a PR's url is what a builder reported: only a web address becomes a link, as on Reviews
const webUrl = (u: string | null): u is string => !!u && /^https?:\/\//i.test(u);

/** Where a builder's work is (TR-1899): the ticket's ref (to its page), the repo and the pull request. */
function Where({ t }: { t: HeldTicket }) {
  return (
    <div className={MUTED} data-testid="crew-ticket">
      <Link to={t.href} className={LINK} data-user-text>{t.ref}</Link>
      {t.repo && <> in <span className="font-mono" data-user-text>{t.repo}</span></>}
      {t.pr && <>, {webUrl(t.pr.url)
        ? <a href={t.pr.url} target="_blank" rel="noreferrer" className={LINK}>PR #{t.pr.number}</a>
        : <>PR #{t.pr.number}</>}</>}
    </div>
  );
}

/** A builder's state as its project's count names it: an idle builder whose ticket is in review or sent
 *  back counts as that, since that is what it waits on. */
const COUNT_ORDER = ["waiting for you", "changes asked", "working", "in review", "idle", "not heard"];
function countWord(m: CrewMember): string {
  if (m.state === "idle" && m.ticket?.stage === "changes") return "changes asked";
  if (m.state === "idle" && m.ticket?.stage === "review") return "in review";
  return m.state;
}
/** "2 working · 1 in review" over a project's builders (the cell sends no ended one). */
function countsText(ms: CrewMember[]): string {
  const n = new Map<string, number>();
  for (const m of ms) { const w = countWord(m); n.set(w, (n.get(w) ?? 0) + 1); }
  return [...COUNT_ORDER, ...[...n.keys()].filter((w) => !COUNT_ORDER.includes(w))]
    .filter((w) => n.has(w)).map((w) => `${n.get(w)} ${w}`).join(" · ");
}

function Member({ m, actions, reload }: { m: CrewMember; actions: CrewActions; reload: () => void }) {
  const pct = typeof m.memory_pct === "number" ? m.memory_pct : null;
  const helpers = m.helpers > 0 ? `${m.helpers} ${m.helpers === 1 ? "helper" : "helpers"}` : null;
  // one row: the role, its state once (with when it was last heard from), what it runs on, and its memory;
  // what it is doing only when that is more than what the role does
  return (
    <div
      className="grid grid-cols-[minmax(0,1fr)] gap-x-4 gap-y-1 border-b border-border px-4 py-3 last:border-b-0 md:grid-cols-[150px_minmax(0,1fr)_auto]"
      data-testid="crew-member" data-state={m.state}
    >
      <div className="flex min-w-0 items-center gap-2.5 font-semibold">
        <StatusDot tone={toneOf("crew", m.state)} />
        <span>{m.role_label}</span>
      </div>
      <div className="min-w-0 text-sm">
        <div>
          <span data-testid="member-state">{m.state_text}</span>
          {m.runtime_text && <span className="text-muted-foreground" data-testid="crew-runtime"> · {m.runtime_text}</span>}
        </div>
        {m.doing && <div className="text-muted-foreground" data-user-text data-testid="member-doing">{m.doing}</div>}
        {m.ticket && <Where t={m.ticket} />}
        {m.usage_text && <div className={MUTED} data-testid="crew-usage">{m.usage_text}</div>}
      </div>
      <div className={cn(MUTED, "flex flex-wrap items-center gap-x-3 gap-y-1 md:justify-end")}>
        {pct !== null && (
          <span className="inline-flex items-center gap-2" title={m.memory_text ?? undefined}>
            <ProgressBar value={pct} aria-label="Memory" data-testid="memory-bar" className={cn("mt-0 h-1 w-[60px] shrink-0", INK_FILL)} />
            <span className={cn(pct >= WARN_AT && "font-medium text-foreground")} data-testid="memory-text">{Math.round(pct)}%</span>
          </span>
        )}
        {helpers && <span>{helpers}</span>}
        {m.can_end && m.crew && (
          <EndButton label="Mark as ended" testid="member-end" run={() => actions.end(m.station, m.crew as string).then(reload)} />
        )}
      </div>
      {m.state !== "ended" && <Fold member={m} actions={actions} />}
    </div>
  );
}

/** Which crews the reader folded or opened, kept in this browser only (a convenience: without it the
 *  reader's own running crew opens and the others start folded). */
const FOLD_KEY = "taresCrewFolds";
function readFolds(): Record<string, boolean> {
  try { return JSON.parse(localStorage.getItem(FOLD_KEY) || "{}") as Record<string, boolean>; } catch { return {}; }
}
function writeFold(id: string, open: boolean) {
  try { localStorage.setItem(FOLD_KEY, JSON.stringify({ ...readFolds(), [id]: open })); } catch { /* none */ }
}

/** One crew's line: whose it is, its name, the machine when the person has more than one crew, and when it
 *  was last active. It folds; opened, it reads its members and shows them. */
function PersonCrew({ c, actions, changed, linked }: { c: CrewLine; actions: CrewActions; changed: () => void; linked: boolean }) {
  const name = c.person.name ?? (c.mine ? "You" : "A crew with no person");
  // a link to this crew (?crew=, Home's "Open in Crew") opens it, whatever was kept in this browser
  const [open, setOpen] = React.useState<boolean>(() => linked || (readFolds()[c.id] ?? (c.mine && !c.ended)));
  const here = React.useRef<HTMLElement>(null);
  React.useEffect(() => { if (linked) here.current?.scrollIntoView?.({ block: "start" }); }, [linked]);
  const toggle = () => { setOpen(!open); writeFold(c.id, !open); };
  return (
    <section ref={here} className="min-w-0 scroll-mt-4 border-b border-border last:border-b-0" data-testid="crew-of-person"
             aria-label={`${name}'s crew`} data-crew={c.id}>
      <h2 className="m-0 text-base font-normal">
        <button type="button" className="block w-full px-4 py-3 text-left hover:bg-row-hover" aria-expanded={open} onClick={toggle}
                data-testid="crew-of-person-toggle">
          <span className="flex w-full min-w-0 items-center gap-3">
            {open ? <ChevronDown className="size-4 shrink-0" /> : <ChevronRight className="size-4 shrink-0" />}
            <span className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-2.5">
              <span className="font-semibold" data-user-text>{c.name && c.name !== "crew" ? c.name : "crew"}</span>
              <span className="text-sm text-muted-foreground">
                <span data-user-text>{name}</span>{c.mine && c.person.name && " (you)"}
                {c.machine
                  ? <> on <span data-user-text>{c.machine}</span></>
                  : " on an unknown machine"}
              </span>
            </span>
            <span className="shrink-0 text-sm text-muted-foreground" data-testid="crew-of-person-line">{c.last_active}</span>
          </span>
        </button>
      </h2>
      {open && <OpenedCrew id={c.id} actions={actions} changed={changed} />}
    </section>
  );
}

/** An opened crew: read on its own, and again every few seconds while it stays open. */
function OpenedCrew({ id, actions, changed }: { id: string; actions: CrewActions; changed: () => void }) {
  const { data, error, reload } = usePagePolling<CrewOpened>(() => actions.opened(id), POLL_MS);
  // the crew's line moves under the ended crews too, so the tab's list is read again with it
  const endCrew = () => actions.endCrew(id).then(() => { reload(); changed(); });
  // a member marked ended may have been the crew's last one running: the list is read again with it
  const refresh = () => { reload(); changed(); };
  return (
    <div className="grid min-w-0 gap-3 border-t border-border bg-background px-4 py-4" data-testid="crew-of-person-body">
      {error && !data && (
        <Banner tone="error" action={<Button variant="secondary" onClick={reload}>Retry</Button>}>
          <b>This crew did not load.</b> <span className="text-foreground">Try again in a moment.</span>
        </Banner>
      )}
      {!data && !error && <LoadingBlocks data-testid="crew-opened-loading" count={2} widths={["60%", "40%"]} />}
      {data && (
        <>
          {data.can_end && (
            <div className="flex justify-end"><EndButton label="Mark crew as ended" testid="crew-end" run={endCrew} /></div>
          )}
          <div className={CARD}>
            {data.talk_to ? <Member m={data.talk_to} actions={actions} reload={refresh} /> : (
              <div className="border-b border-border px-4 py-3 text-muted-foreground">No orchestrator has reported for this crew.</div>
            )}
            {data.reviewer && <Member m={data.reviewer} actions={actions} reload={refresh} />}
            {data.releaser && <Member m={data.releaser} actions={actions} reload={refresh} />}
          </div>
          <Builders groups={data.builders} actions={actions} reload={refresh} />
        </>
      )}
    </div>
  );
}

/** The crew lines, the running ones first; the ones whose stations all ended behind a button. */
function People({ crews, actions, changed, openCrew }: {
  crews: CrewLine[]; actions: CrewActions; changed: () => void; openCrew: string | null;
}) {
  const live = crews.filter((c) => !c.ended);
  const ended = crews.filter((c) => c.ended);
  const [showEnded, setShowEnded] = React.useState(() => ended.some((c) => c.id === openCrew));
  return (
    <div className="grid min-w-0 gap-3" data-testid="crew-people">
      {live.length > 0 && (
        <div className={CARD}>
          {live.map((c) => <PersonCrew key={c.id} c={c} actions={actions} changed={changed} linked={c.id === openCrew} />)}
        </div>
      )}
      {ended.length > 0 && (
        <button type="button" className={cn(FOLD_BTN, "justify-self-start")} aria-expanded={showEnded}
                onClick={() => setShowEnded(!showEnded)} data-testid="crew-ended-toggle">
          {showEnded ? "Hide" : "Show"} {ended.length} ended {ended.length === 1 ? "crew" : "crews"}
        </button>
      )}
      {showEnded && (
        <div className={CARD}>
          {ended.map((c) => <PersonCrew key={c.id} c={c} actions={actions} changed={changed} linked={c.id === openCrew} />)}
        </div>
      )}
    </div>
  );
}

function NotStarted() {
  return (
    <div className={cn(CARD, "px-4 py-5 text-muted-foreground")} data-testid="crew-not-started">
      The crew is not started. Start it from a terminal and it appears here.
      <div className={cn(MUTED, "mt-2")}>
        Open in a terminal<br />
        <code data-words-exempt className={CODE}>tares factory crew up</code>
      </div>
    </div>
  );
}

/** One project's builders: the ones on the crew now (a quiet one counts). */
function BuilderGroup({ g, actions, reload }: { g: CrewBuilders; actions: CrewActions; reload: () => void }) {
  return (
    <div data-testid="crew-group">
      <div className="flex items-baseline justify-between gap-3 border-b border-border bg-wash-strong px-4 py-2.5 text-[13px] font-semibold">
        <span>Builders · <span data-user-text><InlineIcon icon={g.project.icon} />{g.project.name}</span></span>
        <span className="shrink-0 whitespace-nowrap font-mono text-xs font-normal text-muted-foreground" data-testid="crew-group-counts">{countsText(g.members)}</span>
      </div>
      {g.members.map((m) => <Member key={m.station} m={m} actions={actions} reload={reload} />)}
    </div>
  );
}

function Builders({ groups, actions, reload }: { groups: CrewBuilders[]; actions: CrewActions; reload: () => void }) {
  return (
    <section data-testid="crew-builders">
      <div className={CARD}>
        {groups.length === 0 && <div className="px-4 py-5 text-muted-foreground">No builder is on the crew.</div>}
        {groups.map((g) => <BuilderGroup key={g.project.id ?? "none"} g={g} actions={actions} reload={reload} />)}
      </div>
    </section>
  );
}

/** A proposal's text without the count its line under it already gives: "…for review: it came back in 13
 *  tickets." reads "…for review." The rule written on accepting it keeps its whole text. */
const ruleText = (t: string) => t.replace(/: it came back in \d+ tickets?\.$/, ".");

function Proposals({ data, actions, reload }: { data: CrewRules; actions: CrewActions; reload: () => void }) {
  const [gone, setGone] = React.useState<Set<string>>(new Set());
  const [failed, setFailed] = React.useState<string | null>(null);
  const shown = data.rule_proposals.filter((p) => !gone.has(p.id));
  const decide = (id: string, decision: "accept" | "reject") => {
    setFailed(null);
    actions.decide(id, decision)
      .catch((e) => { if (!(e instanceof ApiError && e.status === 409)) throw e; })
      .then(() => { setGone((g) => new Set(g).add(id)); reload(); })
      .catch(() => setFailed(id));
  };
  return (
    <section data-testid="crew-rules">
      <TabLead data-testid="crew-rules-where">
        Accepted rules go to <Link to={data.rules_href || "/docs"} className={LINK} data-testid="crew-rules-link">the crew's rules in Docs and memory</Link>, or to the project's AGENTS.md.
      </TabLead>
      <div className={CARD}>
        {shown.length === 0 && <div className="px-4 py-5 text-muted-foreground">No rules are proposed.</div>}
        {shown.map((p: CrewProposal) => (
          <div key={p.id} className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 border-b border-border px-4 py-3.5 last:border-b-0" data-testid="crew-rule">
            <div className="min-w-0 flex-[1_1_320px]">
              <div data-user-text>{ruleText(p.text)}</div>
              <div className={cn(MUTED, "mt-0.5")} data-testid="crew-rule-meta">
                {p.for && (p.project
                  ? <><Link to={`/projects/${encodeURIComponent(p.project.id)}/docs`} className="font-semibold text-foreground underline" data-user-text>{p.for}</Link> · </>
                  : <><b className="font-semibold text-foreground">{p.for}</b> · </>)}
                {p.tickets && p.tickets.length > 0 ? (
                  <span title={p.tickets.join(", ")} data-user-text data-testid="crew-rule-tickets">
                    {p.tickets.length} {p.tickets.length === 1 ? "ticket" : "tickets"}
                  </span>
                ) : <>from the reviews</>} · {p.when}
              </div>
              {failed === p.id && <div className="mt-1 text-xs text-err" role="alert">It could not be saved. Try again.</div>}
            </div>
            <div className="flex gap-2">
              <Button variant="secondary" className="h-8 border-foreground text-[13px]" onClick={() => decide(p.id, "accept")}>Accept</Button>
              <Button variant="secondary" className="h-8 text-[13px]" onClick={() => decide(p.id, "reject")}>Reject</Button>
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}

function Plan({ plan }: { plan: CrewPlan }) {
  return (
    <section data-testid="crew-plan">
      <SectionHead title={plan.title} />
      <div className={CARD}>
        {plan.empty_text && (
          <div className="border-b border-border px-4 py-3 text-[13px] text-muted-foreground last:border-b-0" data-testid="crew-plan-empty">{plan.empty_text}</div>
        )}
        {plan.limits.map((l) => (
          <div key={l.kind} className="border-b border-border px-4 py-3">
            <div className="mb-1.5 flex justify-between gap-3 text-[13px]"><span>{l.label}</span><span>{l.text}</span></div>
            <ProgressBar value={l.pct} aria-label={l.label} className={cn("mt-0 h-1", INK_FILL)} />
          </div>
        ))}
        {(plan.by_project ?? []).length > 0 && (
          <div className="px-4 py-3 text-[13px]">
            {plan.by_project.map((r) => (
              <div key={r.name} className="flex justify-between gap-3 py-0.5">
                <span data-user-text>{r.name}</span>
                <span className="text-right text-muted-foreground">{r.share_text}{r.cost_text ? `, ${r.cost_text}` : ""}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </section>
  );
}

export type CrewTab = "crew" | "autonomy" | "grants" | "rules" | "standup";
/** The tabs that follow the person dropdown above them. */
const BY_PERSON: CrewTab[] = ["crew", "autonomy", "grants"];

function LoadFailed({ reload, what }: { reload: () => void; what: string }) {
  return (
    <Banner tone="error" action={<Button variant="secondary" onClick={reload}>Retry</Button>}>
      <b>{what} did not load.</b> <span className="text-foreground">The cell did not answer. Try again in a moment.</span>
    </Banner>
  );
}

const HOUR_MS = 3_600_000;

/** The Crew tab's line: how many crews are listed, and how many of them were active in the last hour. */
function crewsLine(data: CrewPage): string {
  const live = data.crews.filter((c) => !c.ended);
  const now = Date.parse(data.now);
  const recent = live.filter((c) => c.last_seen && now - Date.parse(c.last_seen) < HOUR_MS).length;
  if (live.length === 0) return data.crews.length > 0 ? "No crew is running." : "No crew has reported yet.";
  return `${live.length} ${live.length === 1 ? "crew" : "crews"}, ${recent} active in the last hour.`;
}

/** The Crew tab, drawn from its read. */
export function CrewTabView({ data, error, reload, actions }: {
  data: CrewPage | undefined; error: string | undefined; reload: () => void; actions: CrewActions;
}) {
  return (
    <>
      <Collapse>{error && <LoadFailed reload={reload} what="The crew" />}</Collapse>
      {!data && !error && <LoadingBlocks data-testid="crew-loading" count={4} widths={["60%", "40%", "75%"]} />}
      {data && (
        <div className="grid">
          <TabLead data-testid="crew-count">{crewsLine(data)}</TabLead>
          <Collapse>{data.pacing && <Banner tone="warn" className="mb-3" data-testid="crew-pacing">{data.pacing}</Banner>}</Collapse>
          <div className="flex flex-wrap items-start gap-8">
            <div className="grid min-w-0 flex-[2_1_560px] gap-7">
              {data.crews.length > 0 ? <People crews={data.crews} actions={actions} changed={reload} openCrew={data.open_crew ?? null} />
                : data.mine || data.person === "all" ? <NotStarted />
                : <div className={cn(CARD, "px-4 py-5 text-muted-foreground")} data-testid="crew-none-shown">No crew of theirs has reported yet.</div>}
            </div>
            {data.plan && (
              <div className="grid min-w-0 flex-[1_1_300px] gap-6"><Plan plan={data.plan} /></div>
            )}
          </div>
        </div>
      )}
    </>
  );
}

/** The Rules tab, drawn from its read. */
export function RulesTabView({ data, error, reload, actions }: {
  data: CrewRules | undefined; error: string | undefined; reload: () => void; actions: CrewActions;
}) {
  return (
    <>
      <Collapse>{error && <LoadFailed reload={reload} what="The rules" />}</Collapse>
      {!data && !error && <LoadingBlocks data-testid="crew-rules-loading" count={3} widths={["70%", "50%", "60%"]} />}
      {data && <Proposals data={data} actions={actions} reload={reload} />}
    </>
  );
}

/** The page: its heading, the person dropdown (`picker`, over the tabs that follow it) and the tabs, each
 *  its own address (?tab=autonomy, ?tab=grants, ?tab=rules, ?tab=standup), and each drawn only while it is open (the kit's tabs mount
 *  the open one alone), so each reads its own data only then. The Rules tab's count comes from whichever
 *  read is there. Standup, the last, is there only when `standup` is given: for an admin (TR-1858). */
export function FactoryCrewView({ tab, onTab, rulesCount, picker, crew, autonomy, grants, rules, standup, notice }: {
  tab: CrewTab; onTab: (t: CrewTab) => void; rulesCount: number | undefined; picker?: React.ReactNode;
  crew: React.ReactNode; autonomy: React.ReactNode; grants: React.ReactNode; rules: React.ReactNode;
  standup?: React.ReactNode;
  /** Said above the tabs: why a tab is not shown when the cell could not say who this is. */
  notice?: React.ReactNode;
}) {
  return (
    <div className="grid gap-4 md:gap-5" data-testid="factory-crew">
      {/* the dropdown keeps its place on every tab, hidden where the tab does not follow it, so the tabs never move */}
      <div className="flex flex-wrap items-end justify-between gap-x-6 gap-y-3">
        <h1 className="m-0 text-[22px] md:text-[28px]">Crew</h1>
        {picker && (
          <div className={cn("w-full sm:w-64", !BY_PERSON.includes(tab) && "invisible")}
               aria-hidden={!BY_PERSON.includes(tab) || undefined}
               {...(BY_PERSON.includes(tab) ? {} : { inert: "" } as React.HTMLAttributes<HTMLDivElement>)}
               data-testid="crew-person-slot">
            {picker}
          </div>
        )}
      </div>
      <Collapse>{notice}</Collapse>
      <Tabs aria-label="Crew" value={tab}
            onValueChange={(v) => onTab(v === "rules" || v === "autonomy" || v === "grants" || (v === "standup" && standup) ? v : "crew")}
            data-testid="crew-tabs"
            items={[
              { value: "crew", label: "Crew", content: crew },
              { value: "autonomy", label: "Autonomy", content: autonomy },
              { value: "grants", label: "Grants", content: grants },
              { value: "rules", label: rulesCount ? `Proposed rules ${rulesCount}` : "Proposed rules", content: rules },
              ...(standup ? [{ value: "standup", label: "Standup", content: standup }] : []),
            ]} />
    </div>
  );
}

const LIVE_ACTIONS: CrewActions = {
  detail: crewMember,
  toolOutput: crewToolOutput,
  ask: readMemoryAgain,
  decide: decideRule,
  opened: factoryCrewOpened,
  end: markEnded,
  endCrew,
};
const SAMPLE_ACTIONS: CrewActions = {
  detail: () => sampleDetail(),
  toolOutput: (_s: string, id: string) => sampleToolOutput(id),
  ask: () => Promise.resolve(),
  decide: () => Promise.resolve(),
  opened: (id: string) => sampleOpened(id),
  end: () => Promise.resolve(),
  endCrew: () => Promise.resolve(),
};

function CrewTabLoad({ sample, person, crew, onCount, actions }: {
  sample: string | null; person: string; crew: string; onCount: (n: number) => void; actions: CrewActions;
}) {
  const { data, error, reload } = usePagePolling<CrewPage>(
    () => (sample ? sampleLoad(sample, crew) : factoryCrew(person || undefined, crew || undefined)), POLL_MS,
  );
  React.useEffect(() => { if (data) onCount(data.rules_open); }, [data, onCount]);
  return <CrewTabView data={data} error={error} reload={reload} actions={actions} />;
}

function RulesTabLoad({ sample, onCount, actions }: {
  sample: string | null; onCount: (n: number) => void; actions: CrewActions;
}) {
  const { data, error, reload } = usePagePolling<CrewRules>(
    () => (sample ? sampleRules(sample) : factoryCrewRules()), POLL_MS,
  );
  React.useEffect(() => { if (data) onCount(data.rule_proposals.length); }, [data, onCount]);
  return <RulesTabView data={data} error={error} reload={reload} actions={actions} />;
}

export default function FactoryCrew() {
  const named = useSample();
  const sample = isSample(named) ? named : null;
  const [params, setParams] = useSearchParams();
  const asked = params.get("tab");
  // the Standup tab is an admin's (TR-1858): a sample shows it, anyone else gets the Crew tab and reads none
  // of it; until the cell has said who this is, an address that asks for it waits
  // when the cell did not say who this is, the page says the tab is hidden and offers Retry
  const { admin, loaded, failed, reload: askWho } = useWho();
  const standup = !!sample || admin === true;
  const waiting = asked === "standup" && !standup && !loaded;
  // `allowed` is the Grants tab's other address (Settings, What you allowed, TR-1860)
  const tab: CrewTab = asked === "rules" || asked === "autonomy" || asked === "grants" ? asked
    : asked === "allowed" ? "grants" : asked === "standup" && (standup || waiting) ? "standup" : "crew";
  const person = params.get("person") ?? "";
  // a link to one crew (Home's "Open in Crew": ?crew=<id>&member=<station>) opens it; choosing a person drops it
  const crew = params.get("crew") ?? "";
  const [count, setCount] = React.useState<number>();
  // a new choice keeps the tab: the tabs below the dropdown all follow it
  const onPerson = React.useCallback((p: string) => setParams((q) => {
    const n = new URLSearchParams(q);
    n.set("person", p);
    for (const k of ["crew", "member"]) n.delete(k);
    return n;
  }), [setParams]);
  const onTab = (t: CrewTab) => setParams((q) => {
    const n = new URLSearchParams(q);
    if (t === "crew") n.delete("tab"); else n.set("tab", t);
    return n;
  });
  const actions = sample ? SAMPLE_ACTIONS : LIVE_ACTIONS;
  return (
    <FactoryCrewView tab={tab} onTab={onTab} rulesCount={count}
      picker={<CrewPersonPicker sample={sample} person={person} crew={crew} onPerson={onPerson} onCount={setCount} />}
      crew={<CrewTabLoad key={`${person}/${crew}`} sample={sample} person={person} crew={crew} onCount={setCount} actions={actions} />}
      autonomy={<AutonomyTabLoad key={`${person}/${crew}`} sample={sample} person={person} crew={crew} />}
      grants={<GrantsTabLoad key={`${person}/${crew}`} sample={sample} person={person} crew={crew} />}
      rules={<RulesTabLoad sample={sample} onCount={setCount} actions={actions} />}
      notice={!sample && failed ? (
        <Banner tone="error" data-testid="crew-who-failed" action={<Button variant="secondary" onClick={() => void askWho()}>Retry</Button>}>
          <b>The Standup tab is not shown.</b> <span className="text-foreground">The cell did not say whether this key may change settings. Try again in a moment.</span>
        </Banner>
      ) : undefined}
      standup={standup || waiting ? (waiting ? <LoadingBlocks data-testid="standup-loading" count={4} widths={["35%", "60%", "80%"]} />
                                             : <StandupTabLoad sample={sample} />) : undefined} />
  );
}
