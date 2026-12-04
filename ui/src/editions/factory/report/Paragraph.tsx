import * as React from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";

import { ApiError } from "../../../api";
import { Button } from "../../../components/edition";
import { DAY, formatDayUTC, formatDistance, formatStampUTC } from "../../../lib/time";
import { rewriteParagraph, type ParagraphFigure, type ParagraphSource, type ReportData } from "../FactoryReport.api";
import { LINK, NOTE } from "./shared";

// The paragraph at the top of the Report (TR-1675): a few sentences on the last finished week of the range,
// written by Tares from the figures the page shows below it. It comes with the page's one read. Every
// number in it is a link to the figure it came from.

/** Where a figure is on the page. `cell` finds it for one week, in a weekly table; a page that does not
 *  hold that week opens one that does. `rest` are the parts to fall back to, nearest first, for a table
 *  or a tile the page does not draw (no value in these weeks). A figure with no `cell` is counted as of
 *  now and has no week. */
interface Target { cell?: (week: string) => HTMLElement | null; rest: string[] }

const testid = (id: string) => `[data-testid="${id}"]`;
const one = (selector: string) => document.querySelector<HTMLElement>(selector);

/** A measure's cell in a chart's table: its row, in the column the week's head is in. */
const chartCell = (chart: string, series: string) => (week: string) => {
  const heads = [...document.querySelectorAll(`${testid(chart)} thead th[data-week]`)];
  const at = heads.findIndex((head) => head.getAttribute("data-week") === week);
  return at < 0 ? null : one(`${testid(chart)} tr[data-series="${series}"] td:nth-of-type(${at + 1})`);
};

const TARGETS: Record<ParagraphFigure, Target> = {
  merged: {
    cell: chartCell("delivered-merged-weeks", "Merged"),
    rest: ["delivered-merged-weeks", "delivered-merged", "delivered-empty", "report-section-delivered"],
  },
  start_to_merge: {
    cell: chartCell("delivered-p50-weeks", "p50"),
    rest: ["delivered-p50-weeks", "delivered-start-to-merge", "delivered-empty", "report-section-delivered"],
  },
  first_pass: {
    cell: chartCell("review-pass-weeks", "Passed"),
    rest: ["review-pass-weeks", "review-first-pass", "review-empty", "report-section-review"],
  },
  rounds: {
    cell: chartCell("review-rounds-weeks", "Rounds"),
    rest: ["review-rounds-weeks", "review-rounds", "review-empty", "report-section-review"],
  },
  cost: {
    cell: (week) => one(`${testid("cost-weeks")} tr[data-week="${week}"] td[data-total]`),
    rest: ["cost-total", "cost-empty", "report-section-cost"],
  },
  stuck_tickets: { rest: ["stuck-tickets", "stuck-not-yet", "time-stuck", "report-section-time"] },
  stuck_questions: { rest: ["stuck-questions", "stuck-not-yet", "time-stuck", "report-section-time"] },
};

const REACHED = "data-figure-reached";
const NOT_SAVED = "That was not saved. Try again in a moment.";

/** Brings a figure into view, marks it and moves the focus to it. One figure is marked at a time. */
function reach(figure: string, week: string | null): boolean {
  const target = TARGETS[figure as ParagraphFigure] as Target | undefined;
  if (!target) return false;
  let found = week && target.cell ? target.cell(week) : null;
  for (const id of target.rest) found = found ?? one(testid(id));
  if (!found) return false;
  document.querySelectorAll(`[${REACHED}]`).forEach((old) => old.removeAttribute(REACHED));
  found.setAttribute(REACHED, figure);
  if (!found.hasAttribute("tabindex")) found.setAttribute("tabindex", "-1");
  found.focus({ preventScroll: true });
  found.scrollIntoView({ block: "center", inline: "center" });
  return true;
}

const HASH = /^#figure=([a-z0-9_]+)(?:@(\d{4}-\d{2}-\d{2}))?$/;
const hashOf = (figure: string, week: string | null) => `#figure=${figure}${week ? `@${week}` : ""}`;

const shift = (day: string, days: number) => new Date(Date.parse(day) + days * DAY).toISOString().slice(0, 10);

/** What the reader is told under sentences the model did not write. */
const WHY: Record<ParagraphSource, string> = {
  model: "",
  "template:no-key": "No model key is set, so these are plain sentences.",
  "template:rejected": "The model's text held a number that is not in the figures, so these are plain sentences.",
  template: "The model did not answer, so these are plain sentences.",
  quiet: "",
};
/** The week that is over had no work in the scope: one line instead of a paragraph of zeros. */
const QUIET = "Tares writes a summary here once a finished week has work in it.";
/** A model is set, and the cell has not worked out the week's figures since the week ended: nothing is
 *  written yet, and there is nothing to ask for again. */
const NOT_YET = "Tares writes this paragraph once it has worked out the week's figures. Until then these are plain sentences.";

/** `query` is the page's own read, `reread` reads it again, `slow` says the page stopped asking whether
 *  the writing is done. */
export function Paragraph({ data, query, reread, slow }: {
  data: ReportData; query: string; reread: () => void; slow: boolean;
}) {
  const paragraph = data.sections.paragraph;
  const [params] = useSearchParams();
  const { hash } = useLocation();
  const navigate = useNavigate();
  const [asking, setAsking] = React.useState(false);
  const [refused, setRefused] = React.useState("");
  // The address's figure, once the page has brought it into view: a later read leaves the page where it is.
  const arrived = React.useRef("");
  React.useEffect(() => {
    const match = HASH.exec(hash);
    if (!match || arrived.current === hash) return;
    // after the paint that lays out the sections below
    const frame = requestAnimationFrame(() => {
      if (reach(match[1], match[2] ?? null)) arrived.current = hash;
    });
    return () => cancelAnimationFrame(frame);
  });
  if (!paragraph) return null;

  const { week, writing, source, written_at: at } = paragraph;
  if (source === "quiet") {
    return (
      <div className="grid justify-items-start gap-1" data-testid="report-paragraph" data-source={source} data-week={week}>
        <p className={NOTE} data-testid="report-paragraph-text">{QUIET}</p>
      </div>
    );
  }
  const why = source === "template" && !paragraph.can_rewrite ? NOT_YET : WHY[source];
  /** Whether the figure's week is not on this page, so its link opens other weeks. */
  const away = (figure: ParagraphFigure, of: string | null) =>
    !!of && !!TARGETS[figure]?.cell && !data.range.weeks.includes(of);

  /** The address a number goes to: this page, or the two weeks the paragraph compares. The last
   *  finished week of those two is the paragraph's own, so it is the same paragraph there. */
  const to = (figure: ParagraphFigure, of: string | null) => {
    const next = new URLSearchParams(params);
    if (away(figure, of)) {
      next.set("range", "dates");
      next.set("from", shift(week, -7));
      next.set("to", shift(week, 6));
    }
    return { search: `?${next}`, hash: hashOf(figure, of) };
  };
  /** A number already on the page is brought into view at once, a second press too. A new tab, or
   *  other weeks, go by the address. */
  const follow = (event: React.MouseEvent, figure: ParagraphFigure, of: string | null) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || away(figure, of)) return;
    event.preventDefault();
    const target = to(figure, of);
    arrived.current = target.hash;
    navigate(target, { replace: true });
    reach(figure, of);
  };

  const again = async () => {
    setAsking(true);
    setRefused("");
    try {
      await rewriteParagraph(query);
      reread();
    } catch (e) {
      setRefused(e instanceof ApiError ? e.message : NOT_SAVED);
    } finally {
      setAsking(false);
    }
  };

  const written = at && (
    <>
      Written by Tares from these figures,{" "}
      <time className="whitespace-nowrap font-mono" dateTime={at} title={formatDistance(Date.parse(at), Date.now())}>
        {formatStampUTC(at)}
      </time>
    </>
  );
  const state = writing
    ? slow ? "Writing is taking longer than usual. Reload the page to see it."
      : at ? "Writing it again." : "Tares is writing this paragraph. Until then these are plain sentences."
    : at ? "" : "Written by Tares from these figures.";

  return (
    <div className="grid justify-items-start gap-1" data-testid="report-paragraph" data-source={source}
         data-writing={writing} data-week={week}>
      <p className="m-0 max-w-[68ch] text-[15px] [overflow-wrap:anywhere]" data-testid="report-paragraph-text" data-words-exempt>
        {paragraph.segments.map((s, i) => s.figure ? (
          <Link key={i} className={LINK} to={to(s.figure, s.week ?? null)} replace={!away(s.figure, s.week ?? null)}
                onClick={(e) => follow(e, s.figure!, s.week ?? null)} data-figure={s.figure} data-figure-week={s.week ?? undefined}
                title={s.week ? `Show the figure for the week of ${formatDayUTC(s.week)}` : "Show the figure"}>
            {s.text}
          </Link>
        ) : <React.Fragment key={i}>{s.text}</React.Fragment>)}
      </p>
      <p className={NOTE} role="status" data-testid="report-paragraph-state">
        {written}{written && state && ". "}{state}
      </p>
      {!writing && why && (
        <p className={NOTE} data-testid="report-paragraph-why">
          {why}
          {source === "template:no-key" && (
            <> <Link className={LINK} to="/settings?tab=providers">Set a model key in Settings</Link></>
          )}
        </p>
      )}
      {paragraph.stale && !writing && (
        <p className={NOTE} data-testid="report-paragraph-stale">Some figures changed since it was written.</p>
      )}
      {paragraph.can_rewrite && !writing && (
        <Button variant="secondary" className="h-7 text-xs" busy={asking} onClick={() => void again()}
                data-testid="report-paragraph-again" data-print="hide">
          Write again
        </Button>
      )}
      {refused && <div role="alert" className="text-[13px] text-err" data-testid="report-paragraph-error">{refused}</div>}
    </div>
  );
}
