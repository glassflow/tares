import * as React from "react";

import { Button, EmptyState } from "../../../components/edition";
import { formatCount } from "../../../lib/number";
import { formatDayUTC, formatDistance, formatStampUTC } from "../../../lib/time";
import { outsideQueueCsv } from "../FactoryReport.api";
import type { CommitCounts, OutsideCommit, OutsideData, OutsideRepo, ReportData } from "../FactoryReport.api";
import { CAPTION, CELL, download, Figure, HEAD, LINK, NOTE, SUB, TABLE, webUrl } from "./shared";

// Outside the queue (TR-1681): the commits on each repo's default branch in these weeks by how they
// got there, and the newest of those that did not go through the merge queue. They come with the page's
// one read (tares/main_commits.py `report`); the CSV of all of them is a request of its own, made when
// the person downloads it.

const KINDS: { key: keyof CommitCounts; head: string }[] = [
  { key: "queue", head: "Merge queue" },
  { key: "pr", head: "Pull request merged outside the queue" },
  { key: "push", head: "Direct push" },
];

const COUNTED = [
  "A commit counts when it is on the default branch's first-parent line: a merge commit counts once, and the commits it brought in are part of it. A pull request merged by rebasing puts each of its commits on that line.",
  "Merge queue means Tares has a record that its queue merged the commit or its pull request.",
  "Pull request merged outside the queue means a merged pull request brought the commit in and there is no such record: a person used GitHub's merge button, or something else did. A queue merge from before the merge ledger is counted here too.",
  "Direct push means no merged pull request into the default branch is known for the commit.",
  "A commit counts in the week of its commit date (Monday to Sunday, UTC), which is not when it was pushed. An old commit pushed today counts in its old week.",
  "The first read of a repo goes back 26 weeks, or less for a very busy one. A week before that, or after the last read that worked, reads Not read, which is not the same as zero. Tares reads again about every 15 minutes.",
  "A kind is put right on a later read when the queue's record or GitHub's link to the pull request comes late, while the commit is among the newest. A commit that a force push removed stays listed.",
  "The repos are those on the lists of the projects in this scope. A commit whose pull request belongs to a project you cannot open is left out of the list and the counts.",
];

const TITLE = "Commits outside the merge queue";

function Repo({ r, running, now }: { r: OutsideRepo; running: string | null; now: number }) {
  const from = r.read_from;
  const title = `Commits per week in ${r.repo}`;
  return (
    <div className="grid min-w-0 gap-1.5" data-outside-repo={r.repo}>
      <h3 className="m-0 text-[13px] font-semibold" data-user-text>{r.repo}</h3>
      {r.error ? (
        <p className="m-0 max-w-[640px] text-xs text-foreground" data-error>
          <b>This repo could not be read:</b> <span data-words-exempt>{r.error}</span>.
          {r.read_at && <> Tried <span title={formatStampUTC(r.read_at)}>{formatDistance(Date.parse(r.read_at), now)}</span>.</>}
          {from && " The counts are from the reads before that."}
        </p>
      ) : r.read_at ? (
        <p className={NOTE} data-read>
          Read <span title={formatStampUTC(r.read_at)}>{formatDistance(Date.parse(r.read_at), now)}</span>.
        </p>
      ) : (
        <p className={NOTE} data-unread>Not read yet. Tares reads it within 15 minutes.</p>
      )}
      {from && (
        <div role="region" aria-label={title} tabIndex={0} className="relative min-w-0 overflow-x-auto focus-visible:outline-2 focus-visible:outline-ring">
          <table aria-label={title} className={TABLE}>
            <thead>
              <tr>
                <th scope="col" className={HEAD}>Week</th>
                {KINDS.map((k) => <th key={k.key} scope="col" className={HEAD}>{k.head}</th>)}
              </tr>
            </thead>
            <tbody>
              {r.weeks.map((w) => (
                <tr key={w.week} data-week={w.week}>
                  <th scope="row" className={CELL}>
                    <span className="whitespace-nowrap">{formatDayUTC(w.week)}</span>
                    {w.week === running && <span className={SUB}>so far</span>}
                    {w.queue !== null && Date.parse(w.week) < Date.parse(from) && <span className={SUB}>from {formatDayUTC(from)}</span>}
                  </th>
                  {w.queue === null ? (
                    <td className={`${CELL} text-muted-foreground`} colSpan={KINDS.length} data-not-read>Not read</td>
                  ) : (
                    KINDS.map((k) => <td key={k.key} className={CELL} data-kind={k.key}>{formatCount(w[k.key] ?? 0)}</td>)
                  )}
                </tr>
              ))}
              <tr data-total>
                <th scope="row" className={`${CELL} font-semibold`}>All these weeks</th>
                {r.queue === null ? (
                  <td className={`${CELL} text-muted-foreground`} colSpan={KINDS.length} data-not-read>Not read</td>
                ) : (
                  KINDS.map((k) => <td key={k.key} className={`${CELL} font-semibold`} data-kind={k.key}>{formatCount(r[k.key] ?? 0)}</td>)
                )}
              </tr>
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function Row({ c, now }: { c: OutsideCommit; now: number }) {
  const short = c.sha.slice(0, 7);
  return (
    <tr data-commit={c.sha}>
      <th scope="row" className={CELL}>
        <span className="whitespace-nowrap" title={formatDistance(Date.parse(c.at), now)}>{formatStampUTC(c.at)}</span>
      </th>
      <td className={`${CELL} min-w-[120px]`}>
        <span className="block font-mono text-xs" title={c.sha} data-sha>
          {webUrl(c.url) ? <a href={c.url} target="_blank" rel="noopener noreferrer" className={LINK}>{short}</a> : short}
        </span>
        <span className={SUB} data-user-text>{c.repo}</span>
      </td>
      <td className={`${CELL} min-w-[110px]`} data-author {...(c.author ? { "data-user-text": true } : {})}>{c.author ?? "not recorded"}</td>
      <td className={`${CELL} min-w-[200px]`} data-subject data-words-exempt>{c.subject}</td>
      <td className={`${CELL} min-w-[150px]`}>
        <span className="block" data-kind={c.kind}>{c.kind_words}</span>
        {c.pr !== null && <span className={SUB} data-pr>#{c.pr}</span>}
      </td>
    </tr>
  );
}

export function OutsideQueue({ data }: { data: ReportData }) {
  const d = data.sections.outside_queue as OutsideData;
  const { from, to, running_week: running } = data.range;
  const now = Date.now();
  const read = d.repos.some((r) => r.queue !== null);
  const [saving, setSaving] = React.useState(false);
  const [saveError, setSaveError] = React.useState<string | null>(null);
  // the file holds up to csv_limit commits, so it is asked for when the person wants it and not with the page
  const save = () => {
    setSaving(true);
    setSaveError(null);
    outsideQueueCsv(data.scope.value, from, to)
      .then((csv) => download(csv, `outside-queue-${from}-to-${to}.csv`))
      .catch((e: unknown) => setSaveError(e instanceof Error ? e.message : "the file could not be made"))
      .finally(() => setSaving(false));
  };
  return (
    <div className="grid min-w-0 grid-cols-1 gap-6 pt-3 [overflow-wrap:anywhere]">
      {d.repos.length === 0 ? (
        <EmptyState className="py-0" data-testid="outside-no-repos">
          No project in this scope lists a repo, so there is no commit to count.
        </EmptyState>
      ) : (
        <>
          <div className="grid min-w-0 gap-5" data-testid="outside-repos">
            {d.repos.map((r) => <Repo key={r.repo} r={r} running={running} now={now} />)}
          </div>
          {d.total > 0 ? (
            <div className="grid min-w-0 gap-2">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <p className={NOTE} data-testid="outside-shown">
                  {d.total > d.rows.length
                    ? `Showing the newest ${formatCount(d.rows.length)} of ${formatCount(d.total)} commits. The CSV holds ${d.total > d.csv_limit ? `the newest ${formatCount(d.csv_limit)}` : "all of them"}.`
                    : `${formatCount(d.total)} ${d.total === 1 ? "commit" : "commits"} outside the merge queue in these weeks, newest first.`}
                </p>
                <Button variant="secondary" data-testid="outside-csv" disabled={saving} onClick={save}>
                  Download CSV
                </Button>
              </div>
              {saveError && (
                <p className="m-0 max-w-[640px] text-xs text-foreground" data-testid="outside-csv-error" data-error>
                  <b>The file could not be made:</b> <span data-words-exempt>{saveError}</span>.
                </p>
              )}
              <Figure title={TITLE} data-testid="outside-commits">
                <table aria-label={TITLE} className={TABLE}>
                  <thead>
                    <tr>{["Committed", "Commit", "Author", "First line", "Kind"].map((h) => <th key={h} scope="col" className={HEAD}>{h}</th>)}</tr>
                  </thead>
                  <tbody>
                    {d.rows.map((c) => <Row key={`${c.repo}@${c.sha}`} c={c} now={now} />)}
                  </tbody>
                </table>
              </Figure>
            </div>
          ) : read && (
            <EmptyState className="py-0" data-testid="outside-empty">No commit outside the merge queue in the weeks that were read.</EmptyState>
          )}
        </>
      )}
      <div className="grid min-w-0 gap-1" data-testid="outside-counted">
        <div className={CAPTION}>How this is counted</div>
        {COUNTED.map((line) => <p key={line} className={NOTE}>{line}</p>)}
      </div>
    </div>
  );
}
