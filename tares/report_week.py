"""The weekly paragraph at the top of the Report (TR-1675): what was delivered in the last finished
week of a scope, how fast, how good, at what cost, what is stuck, and what changed most against the
week before. The model writes it from these figures only, report_words.py checks every number of it,
and the page links each number to the figure it stands for (`segments`).

A text is kept in `report_texts`, kind "week", for one scope, one ISO week and one set of projects
(`key_of`), so a reader only ever gets a text written from the projects they can read. It is written
once the cell's full report pass has run after the week ended; until then, and on a cell with no
model, the template sentences are shown and nothing is kept.

Nothing here needs an HTTP request: `read_subject` gives a week's facts and `Paragraphs.write` writes
and keeps its text (for a later sender of the paragraph, TR-1678).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import NamedTuple

from . import loop as loop_mod
from . import report, report_words
from .envelope import now_utc

log = logging.getLogger("tares.report_week")

KIND = "week"       # the report_texts kind
MAX_AT_ONCE = 2     # model calls for paragraphs, as for milestone summaries
QUIET = "quiet"     # the source of a week with no work in it or the week before: no sentences
RETRY_S = 300       # after a write that failed, a read starts it again no sooner than this

# Every facts key a number can stand for: the figure's id on the page, and which week it is of (0 the
# paragraph's, -1 the week before; None for what is stuck now, which is of no week).
LINKS: dict[str, tuple[str, int | None]] = {
    "merged_tickets": ("merged", 0),
    "merged_tickets_week_before": ("merged", -1),
    "start_to_merge_median_s": ("start_to_merge", 0),
    "start_to_merge_median_week_before_s": ("start_to_merge", -1),
    "first_round_pass_pct": ("first_pass", 0),
    "first_round_pass_week_before_pct": ("first_pass", -1),
    "review_rounds_per_ticket": ("rounds", 0),
    "review_rounds_per_ticket_week_before": ("rounds", -1),
    "api_equivalent_cost_usd": ("cost", 0),
    "api_equivalent_cost_week_before_usd": ("cost", -1),
    "tickets_in_a_stage_now": ("stuck_tickets", None),
    "blocking_project_questions_open_now": ("stuck_questions", None),
}

# the five figures "the biggest change" is picked from: the name said, the week's key, the week before's
_COMPARED = (
    ("merged tickets", "merged_tickets", "merged_tickets_week_before"),
    ("median time from start to merge", "start_to_merge_median_s",
     "start_to_merge_median_week_before_s"),
    ("first-round pass percent", "first_round_pass_pct", "first_round_pass_week_before_pct"),
    ("review rounds per ticket", "review_rounds_per_ticket", "review_rounds_per_ticket_week_before"),
    ("API-equivalent cost", "api_equivalent_cost_usd", "api_equivalent_cost_week_before_usd"),
)


# ── the facts of one week ────────────────────────────────────────────────────
def _page_seconds(hours: float) -> int:
    """A length cut to what the page's words say of it (ui/src/lib/time.ts durationWords): nothing
    under a minute, whole minutes under a day, whole hours from then on."""
    s = math.floor(hours * 3_600_000 + 0.5) // 1000
    unit = 60 if s < 86400 else 3600
    return s // unit * unit


def _length(seconds: int) -> str:
    """The page's words for a length cut by `_page_seconds`."""
    def said(n: int, word: str) -> str:
        return f"{n} {word}" + ("" if n == 1 else "s")
    if seconds < 60:
        return "less than a minute"
    minutes = seconds // 60
    if minutes < 60:
        return said(minutes, "minute")
    hours = minutes // 60
    if hours < 24:
        return " ".join([said(hours, "hour")] + ([said(minutes % 60, "minute")] if minutes % 60 else []))
    days = hours // 24
    return " ".join([said(days, "day")] + ([said(hours % 24, "hour")] if hours % 24 else []))


def _number(value: Decimal, step: str) -> int | float:
    """`value` rounded half up to `step`, whole when nothing is left after the point."""
    v = value.quantize(Decimal(step), rounding=ROUND_HALF_UP)
    return int(v) if v == v.to_integral_value() else float(v)


def figures(rows: list[dict], week: date, stuck: dict | None) -> dict:
    """The facts of the week `week` is the Monday of: the Report's weekly figures for it and for the
    week before, rounded as the page prints them, from the weekly rows `rows` (report.read_weeks,
    holding at least those two weeks), with what is stuck from `stuck` (report._stuck_now, over
    projects only). A figure the page has no value for has no key. No names, dates or numbers of
    anything: every number here is one the page shows."""
    weeks = [week - timedelta(weeks=1), week]
    of = [r for r in rows if r["week"] in weeks]
    delivered = report.delivered(of, weeks)["weeks"]
    reviewed = report.review(of, weeks)["weeks"]
    spent = report.spend(of, weeks)["weeks"]
    out: dict = {}
    for i, before in ((1, False), (0, True)):
        end = "_week_before" if before else ""
        out[f"merged_tickets{end}"] = delivered[i]["merged"]
        hours = delivered[i]["p50"]
        if hours is not None:
            seconds = _page_seconds(hours)
            out[f"start_to_merge_median{end}"] = _length(seconds)
            out[f"start_to_merge_median{end}_s"] = seconds
        first = reviewed[i]["first_pass"]
        if first["reviewed"]:   # half up, as Math.round on the page
            out[f"first_round_pass{end}_pct"] = ((200 * first["passed"] + first["reviewed"])
                                                 // (2 * first["reviewed"]))
        rounds = reviewed[i]["rounds_per_ticket"]
        if rounds is not None:  # the shortest writing of the number, as toLocaleString rounds it
            out[f"review_rounds_per_ticket{end}"] = _number(Decimal(repr(float(rounds))), "0.1")
        cost, unpriced = spent[i]["cost_usd"], spent[i]["unpriced"]
        exact = Decimal(float(cost))    # the binary value, as toFixed rounds it
        out[f"api_equivalent_cost{end}_usd"] = _number(exact, "0.01" if exact >= 1 else "0.0001")
        if unpriced:
            out[f"api_equivalent_cost{end}_is"] = "at least"
    if stuck is not None:
        out["tickets_in_a_stage_now"] = stuck["tickets"]["count"]
        out["blocking_project_questions_open_now"] = stuck["questions"]["count"]
    changes = []
    for name, now, before in _COMPARED:
        a, b = out.get(now), out.get(before)
        if a is not None and b is not None and a != b:
            changes.append((abs(a - b) / max(abs(a), abs(b)), name))
    if changes:     # the first of the largest, in the order above
        out["changed_most_against_week_before"] = max(changes, key=lambda c: c[0])[1]
    return out


# a count or a cost: work when it is not zero (or, for `_is`, when some of it had no price)
_COUNTED = ("merged_tickets", "merged_tickets_week_before", "api_equivalent_cost_usd",
            "api_equivalent_cost_week_before_usd", "api_equivalent_cost_is",
            "api_equivalent_cost_week_before_is")
# a measure of work: there only when the week had that work, and work even at 0 (every first
# review failed reads 0%)
_MEASURED = ("start_to_merge_median_s", "start_to_merge_median_week_before_s",
             "first_round_pass_pct", "first_round_pass_week_before_pct",
             "review_rounds_per_ticket", "review_rounds_per_ticket_week_before")


def quiet(facts: dict) -> bool:
    """Whether the week and the week before hold no work: nothing merged, no review and no cost in
    either. A cell that has just started reads so until its first finished week with work in it,
    and the page says that in one line instead of a paragraph of zeros. What is stuck now does not
    count: the Time section shows it."""
    return (not any(facts.get(k) for k in _COUNTED)
            and all(facts.get(k) is None for k in _MEASURED))


class Subject(NamedTuple):
    """What one paragraph is written from."""
    key: str        # its report_texts key
    week: date      # the Monday of its week
    facts: dict
    final: bool     # the cell's last full pass ran after the week was over


def key_of(scope: str, ids: list[str], rest: bool, week: date) -> str:
    """`<scope>|<ISO week>|<digest of the projects>`: the same scope over other projects (another
    reader's, or a project that came or went) is another text."""
    year, number, _ = week.isocalendar()
    digest = hashlib.sha256(json.dumps([sorted(ids), bool(rest)]).encode()).hexdigest()[:12]
    return f"{scope}|{year}-W{number:02d}|{digest}"


def subject(scope: str, ids: list[str], rest: bool, rows: list[dict], week: date,
            stuck: dict | None) -> Subject:
    over = datetime.combine(week + timedelta(weeks=1), datetime.min.time(), timezone.utc)
    final = stuck is not None and datetime.fromisoformat(stuck["at"]) >= over
    return Subject(key_of(scope, ids, rest, week), week, figures(rows, week, stuck), final)


def read_subject(store, visible: dict[str, dict], scope: str, ids: list[str], rest: bool,
                 week: date) -> Subject:
    """`subject` read from the store. `visible` holds the projects the reader can read, `ids` the
    scope's among them and `rest` whether the scope holds what belongs to no project."""
    rows = report.read_weeks(store, ids + ([report.NO_PROJECT] if rest else []),
                             week - timedelta(weeks=1), week)
    return subject(scope, ids, rest, rows, week, report._stuck_now(store, visible, ids, None))


# ── which figure a number stands for ─────────────────────────────────────────
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_BREAK = re.compile(r"[,;:]|\b(?:and|while|but)\b", re.I)
_WEEK_BEFORE = re.compile(r"\b(?:week before|previous week|prior week|week earlier|preceding week)\b", re.I)
_COMES_BEFORE = re.compile(
    r"\b(?:from|against|versus|vs\.?|compared (?:with|to))\s+(?:at least\s+)?$", re.I)
_LABEL_OPENS = re.compile(r"(?:^|[(;,])\s*(?:(?:in )?the )?$", re.I)     # "(week before: 2)"
_LABEL_GIVES = re.compile(r"\s*:\s*(?:at least\s+)?")
_NOUN_AFTER = re.compile(r"[ -]*(?:(?:review|blocking|project|open|stuck|more)[ -]+)*", re.I)
_STUCK_CUE = re.compile(r"\b(?:stuck|stage|open|blocking|blocked|waiting|now|currently|as of)\b", re.I)
_MERGE_CUE = re.compile(r"(?<!start to )\b(?:merged|delivered|shipped)\b", re.I)
_TICKET = re.compile(r"(?<!per )\btickets?\b", re.I)
# the words that name each figure a plain number can be; "ticket" is given out by `_named`
_NAMES = {
    "merged": _MERGE_CUE,
    "rounds": re.compile(r"(?<!first-)(?<!first )\brounds?\b", re.I),
    "stuck_tickets": re.compile(r"\b(?:stuck|stage)\b", re.I),
    "stuck_questions": re.compile(r"\bquestions?\b", re.I),
}


def _named(sentence: str) -> dict[str, list[tuple[int, int]]]:
    """Where each figure is named in a sentence."""
    out = {metric: [m.span() for m in words.finditer(sentence)] for metric, words in _NAMES.items()}
    stuck, merged = _STUCK_CUE.search(sentence), _MERGE_CUE.search(sentence)
    if not (stuck and merged):  # with both said, "ticket" tells nothing and the verbs decide
        out["stuck_tickets" if stuck else "merged"] += [m.span() for m in _TICKET.finditer(sentence)]
    return out


def _apart(sentence: str, a: tuple[int, int], b: tuple[int, int]) -> tuple[int, int]:
    """How far apart two spans of a sentence are: first whether a clause ends between them, then
    the characters between them."""
    low, high = (a[1], b[0]) if a[0] <= b[0] else (b[1], a[0])
    return int(bool(_BREAK.search(sentence[low:max(low, high)]))), max(0, high - low)


def _of_week_before(sentence: str, spans: list[tuple[int, int]]) -> set[int]:
    """Which of a sentence's numbers (by place in `spans`) are said of the week before: led in by
    "from", "against" and the like, the one "the week before:" labels, or else the nearest number to
    "the week before" in its clause (the next one when its clause has none)."""
    out = {i for i, (start, _) in enumerate(spans) if _COMES_BEFORE.search(sentence[:start])}
    for phrase in _WEEK_BEFORE.finditer(sentence):
        gives = _LABEL_GIVES.match(sentence, phrase.end())
        labelled = [i for i, (start, _) in enumerate(spans) if gives and start == gives.end()]
        near = sorted((_apart(sentence, span, phrase.span()), i) for i, span in enumerate(spans))
        if labelled and _LABEL_OPENS.search(sentence[:phrase.start()]):
            out.update(labelled)
        elif near and not near[0][0][0]:
            out.add(near[0][1])
        else:
            out.update([i for i, (start, _) in enumerate(spans) if start >= phrase.end()][:1])
    return out


def _rank(sentence: str, number: tuple[int, int], named: tuple[int, int]) -> tuple:
    """How well a naming word fits a number: one in its clause before one past it, then the noun
    the number counts ("2 review rounds") before a word that is only near."""
    broken, far = _apart(sentence, number, named)
    noun = named[0] >= number[1] and bool(_NOUN_AFTER.fullmatch(sentence[number[1]:named[0]]))
    return broken, not noun, far


def _linked(read: str, found: list) -> list[tuple[report_words.Backed, str]]:
    """Each number of a text with the facts key it stands for. With one figure of its value that is
    it; with several, the words around the number say which figure and which week."""
    numbers = [(b, [k for k in b.keys if k in LINKS]) for b in found]
    numbers = [(b, keys) for b, keys in numbers if keys]
    cuts = [0] + [m.end() for m in _SENTENCE_END.finditer(read)] + [len(read)]
    out: list[tuple[report_words.Backed, str]] = []
    last: str | None = None         # the figure named last before this sentence
    for low, high in zip(cuts, cuts[1:]):
        sentence = read[low:high]
        here = [(b, keys) for b, keys in numbers if low <= b.mention.start < high]
        spans = [(b.mention.start - low, b.mention.end - low) for b, _ in here]
        before = _of_week_before(sentence, spans)
        named = _named(sentence)
        for i, (b, keys) in enumerate(here):
            metrics = list(dict.fromkeys(LINKS[k][0] for k in keys))
            near = sorted((_rank(sentence, spans[i], at), metrics.index(metric), metric)
                          for metric in metrics for at in named.get(metric, []))
            metric = (near[0][2] if near else last if last in metrics else metrics[0])
            of = [k for k in keys if LINKS[k][0] == metric]
            key = next((k for k in of if (LINKS[k][1] == -1) == (i in before)), of[0])
            out.append((b, key))
        said = sorted((at[0], metric) for metric, places in named.items() for at in places)
        last = said[-1][1] if said else last
    return out


def segments(text: str, facts: dict, week: date) -> tuple[list[dict], set[str]]:
    """A paragraph cut for the page, and the facts keys it links. A piece is {text}, or for a number
    {text, figure, week}: the figure's id and the Monday it is of (None for what is stuck now)."""
    read, found = report_words.backing(text, facts)
    out: list[dict] = []
    keys: set[str] = set()
    at = 0
    for b, key in _linked(read, found):
        start, end = b.mention.start, b.mention.end
        if start > at:
            out.append({"text": read[at:start]})
        figure, offset = LINKS[key]
        out.append({"text": read[start:end], "figure": figure,
                    "week": None if offset is None else (week + timedelta(weeks=offset)).isoformat()})
        keys.add(key)
        at = end
    if at < len(read):
        out.append({"text": read[at:]})
    return out, keys


# ── writing and reading ──────────────────────────────────────────────────────
class Paragraphs:
    """The weekly paragraphs of one daemon. A write runs in the background on the daemon's loop, so
    no read of the report waits for the model; a second request for the same paragraph while one is
    running starts nothing."""

    def __init__(self, store, record_usage=None):
        self.store, self.record_usage = store, record_usage
        self._lock = threading.Lock()   # reads run on worker threads
        self._writing: dict[str, list] = {}     # report_texts key -> its task, once started
        self._failed: dict[str, float] = {}
        self._turns = asyncio.Semaphore(MAX_AT_ONCE)

    def writing(self, key: str) -> bool:
        return key in self._writing

    async def write(self, about: Subject, replace: bool = False) -> dict | None:
        """Write the paragraph, keep it and return the kept row. One that is kept already stays
        unless `replace`. None when nothing can be kept: the week's figures are not final, the
        week and the week before had no work (`quiet`), or the cell has no model."""
        if not about.final or quiet(about.facts):
            return None
        async with self._turns:
            # another write may have finished between the read that asked for this one and now
            if not replace:
                row = await asyncio.to_thread(self.store.get_report_text, KIND, about.key)
                if row:
                    return row
            text, source = await report_words.figures_text(
                KIND, about.facts, store=self.store, record_usage=self.record_usage)
            if source == report_words.NO_KEY:
                return None
            await asyncio.to_thread(self.store.put_report_text, KIND, about.key, text, source,
                                    about.facts, now_utc(), replace)
        return await asyncio.to_thread(self.store.get_report_text, KIND, about.key)

    def queue(self, about: Subject, replace: bool = False) -> bool:
        """Start writing in the background. True when a write is now running."""
        with self._lock:
            if about.key in self._writing:
                return True
            task = self._writing[about.key] = []
        try:
            task.append(loop_mod.spawn(self._background(about, replace)))
        except Exception:  # noqa: BLE001
            log.exception("could not start writing the weekly paragraph %s", about.key)
            self._done(about.key)
            return False
        return True

    def _done(self, key: str) -> None:
        with self._lock:
            self._writing.pop(key, None)

    async def _background(self, about: Subject, replace: bool) -> None:
        try:
            await self.write(about, replace)
            self._failed.pop(about.key, None)
        except Exception:  # noqa: BLE001 -- a later read, or "Write again", starts it again
            self._failed[about.key] = time.monotonic()
            log.exception("could not write the weekly paragraph %s", about.key)
        finally:
            self._done(about.key)

    def _has_model(self) -> bool:
        try:
            return report_words.resolve_provider(self.store)[0] is not None
        except Exception:  # noqa: BLE001 -- the write meets the same fault and says the template
            log.exception("could not tell whether the cell has a model")
            return True

    @staticmethod
    def _shown(about: Subject, text: str, facts: dict, source: str, written_at=None,
               writing: bool = False, can_rewrite: bool = False) -> dict:
        """What the page is given. `stale`: a figure the text links reads otherwise now."""
        parts, keys = segments(text, facts, about.week)
        return {"week": about.week.isoformat(), "writing": writing, "source": source,
                "written_at": written_at, "can_rewrite": can_rewrite,
                "stale": any(about.facts.get(k) != facts.get(k) for k in keys), "segments": parts}

    def read(self, about: Subject) -> dict:
        """The kept paragraph of a week, or the template sentences while there is none. A final week
        with a model and no text is queued by this read."""
        def plain(source: str, **more) -> dict:
            text = report_words.TEMPLATES[KIND](about.facts)
            return self._shown(about, text, about.facts, source, **more)

        if quiet(about.facts):      # nothing to write about, and no model call for it
            return {"week": about.week.isoformat(), "writing": False, "source": QUIET,
                    "written_at": None, "can_rewrite": False, "stale": False, "segments": []}
        if not about.final:
            return plain(report_words.TEMPLATE if self._has_model() else report_words.NO_KEY)
        if not self._has_model():
            return plain(report_words.NO_KEY)
        # asked before the row: a write that ends between the two costs one more poll, never a
        # reader left with the old text
        writing = self.writing(about.key)
        row = self.store.get_report_text(KIND, about.key)
        if row:
            return self._shown(about, row["text"], row["figures"], row["source"], row["written_at"],
                               writing=writing, can_rewrite=True)
        failed = self._failed.get(about.key)
        if not writing and (failed is None or time.monotonic() - failed >= RETRY_S):
            writing = self.queue(about)
        return plain(report_words.TEMPLATE, writing=writing, can_rewrite=True)

    def rewrite(self, about: Subject) -> dict:
        """Write it again from today's figures. The kept text is shown until the new one replaces
        it."""
        if about.final and not quiet(about.facts) and self._has_model():
            self.queue(about, replace=True)
        return self.read(about)
