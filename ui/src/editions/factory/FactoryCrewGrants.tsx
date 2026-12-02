import * as React from "react";

import { ApiError } from "../../api";
import { Banner, Button, Collapse, Dialog, EmptyState, LoadingBlocks, Textarea } from "../../components/edition";
import { cn } from "@/lib/utils";
import { usePagePolling } from "../usePagePolling";
import { addGrant, factoryCrewGrants, revokeGrant, type CrewGrant, type CrewGrants } from "./FactoryCrewGrants.api";
import { sampleGrantActions } from "./grantsSamples";

// The Crew page's Grants tab (TR-1860): what the crew may do without asking again, moved here from
// Settings. It follows the person dropdown: the viewer's own grants they change, another person's are
// read only, All crews shows the team's and the projects' grants. Its data is read only while the tab is
// open, a page of 50 at a time; "Show more" reads the next page.

const POLL_MS = 30_000;
const MAX_GRANT = 400;
const CARD = "min-w-0 border border-border bg-card [overflow-wrap:anywhere]";

export interface GrantActions {
  load: (person?: string, before?: string, crew?: string) => Promise<CrewGrants>;
  add: (words: string) => Promise<unknown>;
  revoke: (id: string) => Promise<unknown>;
}

export const LIVE_GRANT_ACTIONS: GrantActions = { load: factoryCrewGrants, add: addGrant, revoke: revokeGrant };

function failedText(e: unknown): string {
  if (e instanceof ApiError && e.status === 403) return "Only an admin can do that.";
  return e instanceof ApiError && e.message ? e.message : "That change was not saved. Try again in a moment.";
}

function GrantRow({ g, onRevoke }: { g: CrewGrant; onRevoke?: (g: CrewGrant) => void }) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2 border-b border-border px-4 py-3 last:border-b-0" data-testid="grant">
      <div className="min-w-0 flex-[1_1_320px]">
        <div><span data-user-text data-testid="grant-text">{`“${g.text}”`}</span></div>
        {g.question && (
          <div className="mt-1 text-[13px]" data-testid="grant-question">Answer to: <span data-user-text>{g.question}</span></div>
        )}
        <div className="mt-1 text-xs text-muted-foreground" data-user-text data-testid="grant-meta">{[g.scope_text, g.state_text].filter(Boolean).join(", ")}</div>
      </div>
      {onRevoke && g.can_revoke && (
        <Button variant="secondary" className="h-8 text-[13px]" data-testid="grant-revoke" onClick={() => onRevoke(g)}>Revoke</Button>
      )}
    </div>
  );
}

function GrantDialog({ open, onOpenChange, onAdd }: { open: boolean; onOpenChange: (o: boolean) => void; onAdd: (words: string) => Promise<string | null> }) {
  const [words, setWords] = React.useState("");
  const [error, setError] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const w = words.trim();
    if (!w) { setError("Write what the crew may do first."); return; }
    setBusy(true);
    const failed = await onAdd(w);
    setBusy(false);
    if (failed) setError(failed);
    else { setWords(""); setError(""); onOpenChange(false); }
  };
  return (
    <Dialog open={open} onOpenChange={(o) => { onOpenChange(o); if (!o) setError(""); }} data-testid="grant-dialog"
            title="Add a grant" description="Say what the crew may do without asking again. It applies to every project."
            footer={<>
              <Button variant="secondary" onClick={() => onOpenChange(false)}>Cancel</Button>
              <Button type="submit" form="grant-form" busy={busy} data-testid="grant-save">Add grant</Button>
            </>}>
      <form id="grant-form" onSubmit={submit}>
        <Textarea label="What the crew may do" value={words} maxLength={MAX_GRANT} rows={4} error={error || undefined}
                  hint={`Up to ${MAX_GRANT} characters.`} onChange={(e) => { setWords(e.target.value); if (error) setError(""); }} data-testid="grant-input" />
      </form>
    </Dialog>
  );
}

function RevokeDialog({ grant, onClose, onRevoke }: { grant: CrewGrant | null; onClose: () => void; onRevoke: (g: CrewGrant) => Promise<string | null> }) {
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState("");
  React.useEffect(() => { setError(""); }, [grant]);
  const go = async () => {
    if (!grant) return;
    setBusy(true);
    const failed = await onRevoke(grant);
    setBusy(false);
    if (failed) setError(failed); else onClose();
  };
  return (
    <Dialog open={grant !== null} onOpenChange={(o) => { if (!o) onClose(); }} data-testid="grant-revoke-dialog"
            title="Revoke this grant?"
            description="The crew asks again before it does this. A crew member it reached picks up the change between turns."
            footer={<>
              <Button variant="secondary" onClick={onClose}>Keep it</Button>
              <Button busy={busy} data-testid="grant-revoke-yes" onClick={() => void go()}>Revoke</Button>
            </>}>
      {grant && <p className="m-0 [overflow-wrap:anywhere]" data-user-text>{`“${grant.text}”`}</p>}
      {error && <p className="m-0 mt-2 text-[13px] text-err" role="alert">{error}</p>}
    </Dialog>
  );
}

/** The Grants tab, drawn from its pages. */
export function GrantsTabView({ data, more, error, moreError, reload, onAdd, onRevoke, onMore, moreBusy }: {
  data: CrewGrants | undefined;
  /** The grants of the pages read with Show more, after the first page's. */
  more: CrewGrant[];
  error: string | undefined;
  /** Set when Show more could not read the next page. */
  moreError?: string;
  reload: () => void;
  onAdd: (words: string) => Promise<string | null>;
  onRevoke: (g: CrewGrant) => Promise<string | null>;
  onMore?: () => void;
  moreBusy?: boolean;
}) {
  const [adding, setAdding] = React.useState(false);
  const [revoking, setRevoking] = React.useState<CrewGrant | null>(null);
  // a page read with Show more before the first page moved on can hold a grant the first page now has
  const first = new Set((data?.grants ?? []).map((g) => g.id));
  const shown = data ? [...data.grants, ...more.filter((g) => !first.has(g.id))] : [];
  return (
    <>
      <Collapse>{error && (
        <Banner tone="error" action={<Button variant="secondary" onClick={reload}>Retry</Button>}>
          <b>The grants did not load.</b> <span className="text-foreground">The cell did not answer. Try again in a moment.</span>
        </Banner>
      )}</Collapse>
      <Collapse>{moreError && (
        <Banner tone="error" data-testid="grants-more-failed" action={onMore && <Button variant="secondary" onClick={onMore}>Retry</Button>}>
          <b>The next grants did not load.</b> <span className="text-foreground">The cell did not answer. Try again in a moment.</span>
        </Banner>
      )}</Collapse>
      {!data && !error && <LoadingBlocks data-testid="crew-grants-loading" count={3} widths={["70%", "50%", "60%"]} />}
      {data && (
        <section className="grid gap-3" data-testid="crew-grants">
          <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
            <div className="min-w-0">
              <h2 className="m-0 text-base" data-testid="crew-grants-title" data-user-text>{data.title}</h2>
              <p className="m-0 text-[13px] text-muted-foreground">What the crew may do without asking again.</p>
            </div>
            {data.can_add && <Button variant="primary" data-testid="grant-add" onClick={() => setAdding(true)}>Add a grant</Button>}
          </div>
          <div className={CARD} data-testid="grants">
            {shown.length === 0 ? (
              <EmptyState className="p-4" data-testid="grants-empty">Nothing allowed yet. The crew asks when it needs something.</EmptyState>
            ) : shown.map((g) => <GrantRow key={g.id} g={g} onRevoke={data.editable ? setRevoking : undefined} />)}
            {data.total > shown.length && (
              <div className={cn("flex flex-wrap items-center justify-between gap-3 border-t border-border px-4 py-2.5 text-xs text-muted-foreground")}
                   data-testid="grants-more">
                <span>Showing the newest {shown.length} of {data.total}.</span>
                {onMore && <Button variant="secondary" className="h-8 text-[13px]" busy={moreBusy} data-testid="grants-show-more" onClick={onMore}>Show more</Button>}
              </div>
            )}
          </div>
        </section>
      )}
      <GrantDialog open={adding} onOpenChange={setAdding} onAdd={onAdd} />
      <RevokeDialog grant={revoking} onClose={() => setRevoking(null)} onRevoke={onRevoke} />
    </>
  );
}

/** The Grants tab with its reads: the first page polled, the next ones read with Show more. */
/** One list of grants, each once, in the order given: the first time a grant comes it stays where it came. */
function onceEach(grants: CrewGrant[]): CrewGrant[] {
  const seen = new Set<string>();
  return grants.filter((g) => (seen.has(g.id) ? false : (seen.add(g.id), true)));
}

export function GrantsTabLoad({ sample, person, crew = "" }: { sample: string | null; person: string; crew?: string }) {
  const actions = React.useMemo(() => (sample ? sampleGrantActions(sample) : LIVE_GRANT_ACTIONS), [sample]);
  const load = React.useCallback((before?: string) => actions.load(person || undefined, before, crew || undefined),
                                 [actions, person, crew]);
  const { data, error, reload } = usePagePolling<CrewGrants>(() => load(), POLL_MS);
  const [more, setMore] = React.useState<CrewGrant[]>([]);
  const [next, setNext] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [moreError, setMoreError] = React.useState<string>();
  // The pages read with Show more stay through the polls (TR-1860). They start again after an add or a revoke
  // made here (the tab is drawn afresh for another person: its key is the person). When a poll's first page ends
  // on another grant than before (grants added or gone meanwhile), the pages after it are read again, up to as
  // many grants as were shown, so the list neither loses grants nor skips any. Each re-read and each Show more
  // takes the next round (`round`): an answer of an older round is dropped, so the two never mix.
  const round = React.useRef(0);
  const fresh = React.useRef(true);
  const firstLast = React.useRef<string | undefined>(undefined);
  const shownCount = React.useRef(0);
  const more0 = more.length === 0;
  React.useEffect(() => {
    if (!data) return undefined;
    const last = data.grants[data.grants.length - 1]?.id;
    if (fresh.current || more0) {
      round.current += 1;   // a Show more still on its way belongs to the list before this one
      setMore([]); setNext(data.next_before); fresh.current = false; firstLast.current = last;
      return undefined;
    }
    if (last === firstLast.current) return undefined;   // the same first page: the pages after it still follow on
    firstLast.current = last;
    const want = shownCount.current;
    const mine = ++round.current;
    const current = () => mine === round.current;
    void (async () => {
      let got: CrewGrant[] = [];
      let cursor = data.next_before;
      while (cursor && data.grants.length + got.length < want) {
        const page = await load(cursor);
        if (!current()) return;
        got = [...got, ...page.grants];
        cursor = page.next_before;
      }
      if (current()) { setMore(onceEach(got)); setNext(cursor); }
    })().catch(() => { if (current()) setMoreError("failed"); });
    return undefined;
  }, [data, more0, load]);
  React.useEffect(() => { shownCount.current = (data?.grants.length ?? 0) + more.length; });
  const again = () => { fresh.current = true; setMoreError(undefined); reload(); };
  const onMore = async () => {
    if (!next) return;
    setBusy(true);
    setMoreError(undefined);
    const mine = ++round.current;
    try {
      const page = await load(next);
      if (mine === round.current) {   // a re-read that started meanwhile has the list now
        setMore((m) => onceEach([...m, ...page.grants]));
        setNext(page.next_before);
      }
    } catch {
      if (mine === round.current) setMoreError("failed");
    } finally {
      setBusy(false);
    }
  };
  const onAdd = async (words: string) => {
    try { await actions.add(words); again(); return null; } catch (e) { return failedText(e); }
  };
  const onRevoke = async (g: CrewGrant) => {
    try { await actions.revoke(g.id); again(); return null; } catch (e) {
      if (e instanceof ApiError && e.status === 409) { again(); return null; }   // revoked meanwhile
      return failedText(e);
    }
  };
  return <GrantsTabView data={data} more={more} error={error} moreError={moreError} reload={reload} onAdd={onAdd} onRevoke={onRevoke}
                        onMore={next ? () => void onMore() : undefined} moreBusy={busy} />;
}
