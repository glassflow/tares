"""The short texts written from figures: the summary of an accepted milestone (TR-1645) and the
weekly paragraph at the top of the Report (TR-1675).

The number check, `figures_text` and its template, and the summary through the API (queued on
acceptance, written on first read, once, "Write again", who may read). Then the paragraph: its
facts, the figure each number links to, when it is written and kept, and who is counted in it.
No model is ever called: a fake provider stands in, and the model settings are removed from the
environment before anything is imported.

    python tests/test_report_words.py
"""
import asyncio
import json
import os
import re
import sys
import tempfile
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

sys.path.insert(0, os.path.dirname(__file__))
from _env import scrub_os_environ  # noqa: E402

scrub_os_environ()
for key in [k for k in os.environ
            if k.startswith(("ANTHROPIC_", "OPENAI_", "TARES_PLATFORM_PROVIDER_", "TARES_SLACK_"))
            or k in ("TARES_ANTHROPIC_BASE", "TARES_MODEL_PROVIDER", "TARES_AGENT_MODEL")]:
    del os.environ[key]

TMP = tempfile.mkdtemp()
TOKEN = "root-token"
os.environ["TARES_HOME"] = os.path.join(TMP, "tares")
os.environ["TARES_CATALOG"] = os.path.join(TMP, "catalog.yaml")
os.environ["TARES_AUTH_TOKEN"] = TOKEN
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"
os.environ["TARES_PR_SYNC_SECONDS"] = "off"

import httpx  # noqa: E402
from sqlalchemy import select  # noqa: E402

from tares import daemon, milestone_summary, report, report_week, report_words  # noqa: E402
from tares import factory as factory_mod  # noqa: E402
from tares.daemon import make_app  # noqa: E402
from tares.envelope import now_utc  # noqa: E402
from tares.models import ModelReply  # noqa: E402
from tares.report_words import numbers_ok, unbacked  # noqa: E402
from tares.session_store.tables import report_texts  # noqa: E402

PG = os.environ.get("TARES_TEST_PG")
P = F = 0


def ck(label, cond, detail=""):
    global P, F
    if cond:
        P += 1
        print(f"  ok   {label}")
    else:
        F += 1
        print(f"  FAIL {label} {detail}")


class Fake:
    """A model provider that answers what the test told it to."""
    kind = "anthropic"

    def __init__(self):
        self.reset()

    def reset(self):
        self.calls = []
        self.text = "The slides are done."
        self.stop = "end_turn"
        self.error = None
        self.gate = None          # an asyncio.Event the answer waits for
        self.now = self.most = 0  # calls under way, and the most at once

    async def complete(self, **kw):
        self.calls.append(kw)
        self.now += 1
        self.most = max(self.most, self.now)
        try:
            if self.gate is not None:
                await self.gate.wait()
            if self.error is not None:
                raise self.error
            return ModelReply(text=self.text, tool_calls=[], stop_reason=self.stop,
                              usage={"input_tokens": 900, "output_tokens": 120,
                                     "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0})
        finally:
            self.now -= 1


# ── the number check ─────────────────────────────────────────────────────────
FIGURES = {
    "delivered": {"count": 3, "tickets": [
        {"ref": "T12", "title": "Raise the limit to 6 digits"},
        {"ref": "T13", "title": "Release v1.2.3 on 2026-11-24"},
        {"ref": "T14", "title": "Keep the 30 day history"}]},
    "cost_usd": 12.5, "spend_usd": 1234.567, "done_pct": 46.2, "kept_share": 0.4567,
    "build_h": 1.2833, "open_age_s": 3870, "wait_days": 2, "lines": 1234,
    "weeks": [{"merged": 4}, {"merged": 21}], "flag": True,
}


def number_check():
    print("== the number check ==")
    good = [
        ("no numbers at all", "The slides are done."),
        ("a count", "3 tickets were delivered."),
        ("a count in a nested list", "21 were merged, after 4."),
        ("a number written as a word", "Three tickets were delivered, then twenty-one."),
        ("thousands with a comma", "It added 1,234 lines."),
        ("money", "It cost $12.50."),
        ("money in words", "It cost 12.50 dollars."),
        ("money rounded to cents", "Spend was $1,234.57."),
        ("a percent rounded as the page does", "46% is done."),
        ("a percent with a decimal", "46.2 percent is done."),
        ("a share shown as a percent", "45.7% was kept."),
        ("a duration with one decimal", "The build took 1.3 h."),
        ("a duration in two units", "It has been open for 1 hour 4 minutes."),
        ("a duration cut to its largest unit", "It has been open for 1 h."),
        ("a duration in days", "It waited 2 days."),
        ("a ticket's name", "T12 and T13 are in."),
        ("a version and a date from a title", "v1.2.3 went out on 2026-11-24."),
        ("a number quoted from a title", "Numbers now run to 6 digits."),
        ("one that counts nothing", "One of the tickets raised the limit, the one about history."),
    ]
    for label, t in good:
        ck(f"passes: {label}", numbers_ok(t, FIGURES), unbacked(t, FIGURES))
    bad = [
        ("an invented count", "5 tickets were delivered."),
        ("an invented count written as a word", "Seven tickets were delivered."),
        ("a count off by one", "It added 1,235 lines."),
        ("a count rounded off", "About 1,200 lines were added."),
        ("money that is not the figure", "It cost $13."),
        ("money cut to whole dollars", "It cost $12."),
        ("a count read as money", "It cost $3."),
        ("a count read as a percent", "3% is done."),
        ("a percent off by one", "47% is done."),
        ("a fraction not shown as a percent", "0.4567% was kept."),
        ("a duration that is not the figure", "The build took 1.4 h."),
        ("the wrong unit", "The build took 1.3 days."),
        ("a duration in two units off by a minute", "It has been open for 1 hour 5 minutes."),
        ("a ticket that is not there", "T99 is in."),
        ("a version that is not there", "v1.3.0 went out."),
        ("a date that is not there", "It went out on 2026-11-23."),
        ("a number from a title put beside another word", "The team closed 6 bugs."),
        ("a duration from a title read as a count", "The team closed 30 bugs."),
        ("a negative count", "The change was -3 tickets."),
        ("a vague amount", "A dozen fixes went in."),
        ("a half", "Half of it is left."),
        ("a number hidden in a good sentence", "3 tickets were delivered and 8 bugs fixed."),
    ]
    for label, t in bad:
        ck(f"refused: {label}", not numbers_ok(t, FIGURES), t)
    ck("it names what it refuses", unbacked("3 tickets and 8 bugs.", FIGURES) == ["8"],
       unbacked("3 tickets and 8 bugs.", FIGURES))
    ck("a yes or no in the figures is not the number 1",
       not numbers_ok("1 ticket.", {"done": True}))
    ck("a figure that is no number is ignored",
       not numbers_ok("7 left.", {"left": float("nan"), "list": [None]}))


# ── figures_text ─────────────────────────────────────────────────────────────
FACTS = {
    "project": "Slides",
    "milestone": {"name": "M1: The slides", "goal": "A deck people can open"},
    "delivered": {"count": 2, "tickets": [{"ref": "T1", "title": "Draw the first slide"},
                                          {"ref": "T2", "title": "Add 4 charts \u2014 and notes"}]},
    "decisions": {"count": 1, "items": [{"ref": "D1", "question": "Which export format?",
                                         "answer": "PDF only"}]},
    "left": {"count": 3, "milestone_count": 1, "later_milestones": [
        {"name": "M2: The search page", "open_count": 3, "tickets": []}]},
}
TEMPLATE_TEXT = ("Delivered: 2 tickets. Draw the first slide; Add 4 charts, and notes.\n"
                 "Decided on the way: 1. Which export format? PDF only.\n"
                 "Left: 3 open tickets in later milestones. M2: The search page, 3.")


async def writing_the_text(store, fake):
    print("== figures_text ==")
    report_words.resolve_provider = lambda s: (None, "")
    got = await report_words.figures_text("milestone", FACTS, store=store)
    ck("no key: the template, marked template:no-key", got == (TEMPLATE_TEXT, "template:no-key"), got)
    ck("the template's own numbers pass the check", numbers_ok(got[0], FACTS), unbacked(got[0], FACTS))
    ck("the template has no em dash", "\u2014" not in got[0])

    report_words.resolve_provider = lambda s: (fake, "console")
    used = []
    record = lambda *a: used.append(a)

    async def ask(**kw):
        return await report_words.figures_text("milestone", FACTS, store=store, record_usage=record, **kw)

    fake.reset()
    fake.text = "2 tickets delivered.\n\n  Export is PDF only \u2014 decided.  \n3 open in M2."
    got = await ask()
    ck("a text whose numbers are in the figures is kept", got == (
        "2 tickets delivered.\nExport is PDF only, decided.\n3 open in M2.", "model"), got)
    call = fake.calls[0]
    ck("the model gets no tools", call["tools"] == [] and call["tools_allowed"] is False, call)
    ck("it gets the figures and the rules", '"Draw the first slide"' in call["messages"][0]["content"]
       and "Use only the facts" in call["system"] and "no em dashes" in call["system"], call["system"])
    ck("the model usage is recorded once, with who paid",
       len(used) == 1 and used[0][1]["input_tokens"] == 900 and used[0][1]["calls"] == 1
       and used[0][2:4] == ("console", "anthropic"), used)
    # the summary reaches the model with the cell's agent tracing gone (TR-1810)
    import importlib.util
    ck("the model is called with no tracing module installed",
       importlib.util.find_spec("tares.tracing") is None and len(fake.calls) == 1,
       str(importlib.util.find_spec("tares.tracing")))

    fake.reset()
    fake.text = "2 tickets delivered and 17 bugs fixed."
    got = await ask()
    ck("an invented number is rejected and the template used",
       got == (TEMPLATE_TEXT, "template:rejected"), got)

    fake.reset()
    fake.text = "\n".join(["Done."] * 9)
    ck("more lines than a summary has: rejected", (await ask())[1] == "template:rejected")
    fake.reset()
    fake.text = "done " * 300
    ck("too long a text: rejected", (await ask())[1] == "template:rejected")

    for label, change in (("an error", {"error": RuntimeError("boom")}),
                          ("an empty answer", {"text": "  \n "}),
                          ("an answer cut off", {"stop": "max_tokens"})):
        fake.reset()
        for k, v in change.items():
            setattr(fake, k, v)
        got = await ask()
        ck(f"{label}: the template", got == (TEMPLATE_TEXT, "template"), got)
    fake.reset()
    fake.gate = asyncio.Event()
    got = await ask(timeout=0.05)
    ck("no answer in time: the template", got == (TEMPLATE_TEXT, "template"), got)

    fake.reset()

    def broken(*a):
        raise RuntimeError("ledger down")
    got = await report_words.figures_text("milestone", FACTS, store=store, record_usage=broken)
    ck("a usage count that fails does not lose the text", got == ("The slides are done.", "model"), got)

    print("== the template's sentences ==")
    template = report_words.TEMPLATES["milestone"]
    empty = {"delivered": {"count": 0, "tickets": []}, "decisions": {"count": 0, "items": []},
             "left": {"count": 0, "milestone_count": 0, "later_milestones": []}}
    ck("nothing at all", template(empty) == (
        "Delivered: no tickets.\nNo decisions were recorded on these tickets.\n"
        "Nothing is left in later milestones."), template(empty))
    big = {
        "delivered": {"count": 1200, "tickets": [{"title": t} for t in ("A.", "B", "C", "D")]},
        "decisions": {"count": 5, "items": [{"question": "One", "answer": "yes"},
                                            {"question": "Two?", "answer": ""},
                                            {"question": "Three?", "answer": "no"}]},
        "left": {"count": 12, "milestone_count": 5, "later_milestones": [
            {"name": f"M{i}: part", "open_count": i} for i in range(2, 7)]},
    }
    ck("large: the counts are whole, the names are the first few", template(big) == (
        "Delivered: 1,200 tickets. Among them: A; B; C.\n"
        "Decided on the way: 5. Among them: One: yes. Two?\n"
        "Left: 12 open tickets in 5 later milestones. The next ones: M2: part, 2; M3: part, 3; "
        "M4: part, 4."), template(big))


# ── the summary through the API ──────────────────────────────────────────────
async def through_the_api(app, store, fake):
    report_words.resolve_provider = lambda s: (fake, "console")
    root = {"Authorization": f"Bearer {TOKEN}"}
    crew = {**root, "X-Tares-Station": "demo-build-m1", "X-Tares-Role": "builder"}

    def project(name):
        uid = "uc_" + uuid.uuid4().hex[:10]
        store.create_project(uid, name, goal=f"build {name}")
        store.set_project_kind(uid, "software_factory")
        return uid

    def ticket(uid, mid, title, state="merged"):
        t = store.create_ticket(uid, "tares", title, milestone=mid)
        if state == "merged":
            store.update_ticket(t, stage="merged", status="done")
        elif state == "canceled":
            store.update_ticket(t, status="canceled")
        elif state == "merged, then canceled":
            store.update_ticket(t, stage="merged", status="canceled")
        return factory_mod.label(store.get_ticket(uid, t))

    def accepted_by_itself(uid, name):
        """A milestone with no checks and every ticket merged: accepted, with no acceptance."""
        mid = store.create_milestone(uid, name, "", [])
        ticket(uid, mid, f"{name} work")
        return mid

    def for_a_person(uid, name):
        """A merged milestone that waits for a person to accept it."""
        mid = store.create_milestone(uid, name, "", factory_mod.checks_ok(
            [{"check": "open the page", "expect": "it shows", "for": "person"}]))
        ticket(uid, mid, f"{name} work")
        return mid

    def decide(uid, question, tickets, words, choice="", command=None):
        at = now_utc() - timedelta(minutes=1)
        d = store.add_desk_item(uid, question, "", [], "yes", "because", "", tickets, False,
                                "orchestrator", [], at, command=command,
                                station="demo-build-m1" if command else None)
        store.add_decision(uid, d["id"], question, words, choice, False, "", True, None, False,
                           tickets, now_utc())

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as cx:
        def url(uid, mid, more=""):
            return f"/api/projects/{uid}/milestones/{mid}/summary{more}"

        async def read(uid, mid, headers=root):
            return await cx.get(url(uid, mid), headers=headers)

        async def written(uid, mid):
            """The summary once nothing is writing it."""
            for _ in range(200):
                body = (await read(uid, mid)).json()
                if not body["writing"]:
                    return body
                await asyncio.sleep(0.02)
            raise AssertionError("still writing")

        async def until(fn):
            for _ in range(200):
                if fn():
                    return True
                await asyncio.sleep(0.02)
            return False

        def accept(uid, mid):
            return cx.post(f"/api/projects/{uid}/milestones/{mid}/accept", json={}, headers=root)

        def kept(mid):
            return store.get_report_text("milestone", mid)

        print("== what the summary is written from ==")
        a = project("Slides")
        m1 = store.create_milestone(a, "M1: The slides", "A deck people can open", factory_mod.checks_ok(
            [{"check": "open the deck", "expect": "it opens", "for": "person"}]))
        t1 = ticket(a, m1, "Draw the first slide")
        t2 = ticket(a, m1, "Add the notes")
        ticket(a, m1, "A dropped idea", "canceled")
        ticket(a, m1, "A reverted idea", "merged, then canceled")
        m2 = store.create_milestone(a, "M2: The search page", "", [])
        t4 = ticket(a, m2, "Search the slides", "open")
        ticket(a, m2, "Rank the results of /srv/crew/deck", "open")
        ticket(a, m2, "Index the slides")
        ticket(a, m2, "A dropped search", "canceled")
        m3 = store.create_milestone(a, "M3: All done", "", [])
        ticket(a, m3, "Tidy up")
        decide(a, "Which export format?", [t1], "A", "PDF only")
        decide(a, "May the station run npm install?", [t2], "yes", command="npm install")
        decide(a, f"Merge PR #12 (notes) at 1a2b3c4?", [t2], "yes")
        decide(a, "Rank by date?", [t4], "no")
        store.set_handover(a, [{"path": "/srv/crew/deck", "name": "deck"}], None, None, now_utc())
        facts = milestone_summary.figures(store, a, m1)
        ck("delivered: the merged tickets, not the canceled one",
           facts["delivered"] == {"count": 2, "tickets": [
               {"ref": t1, "title": "Draw the first slide"}, {"ref": t2, "title": "Add the notes"}]},
           facts["delivered"])
        ck("decisions: the ones on these tickets, without a command allowed or a merge",
           [(d["question"], d["answer"]) for d in facts["decisions"]["items"]]
           == [("Which export format?", "PDF only")] and facts["decisions"]["count"] == 1,
           facts["decisions"])
        ck("left: the unfinished tickets of later milestones only",
           facts["left"]["count"] == 2 and facts["left"]["milestone_count"] == 1
           and facts["left"]["later_milestones"][0]["name"] == "M2: The search page"
           and facts["left"]["later_milestones"][0]["open_count"] == 2, facts["left"])
        later = facts["left"]["later_milestones"]
        ck("a crew folder in a title is shown as the repo's name",
           "Rank the results of deck" in [t["title"] for m in later for t in m["tickets"]]
           and "/srv/" not in str(facts), later)
        last = milestone_summary.figures(store, a, m3)["left"]
        ck("after the last milestone nothing is left, whatever is open before it",
           last == {"count": 0, "milestone_count": 0, "later_milestones": []}, last)
        ck("the milestone is named as the page names it", facts["milestone"] == {
            "name": "M1: The slides", "goal": "A deck people can open"}, facts["milestone"])
        long = project("Long")
        lm = store.create_milestone(long, "Big", "", [])
        for i in range(milestone_summary.MAX_DELIVERED + 2):
            ticket(long, lm, "x" * 400 if i == 0 else f"work {i}")
        facts = milestone_summary.figures(store, long, lm)
        ck("a large milestone is counted whole and listed in part",
           facts["delivered"]["count"] == milestone_summary.MAX_DELIVERED + 2
           and len(facts["delivered"]["tickets"]) == milestone_summary.MAX_DELIVERED, facts["delivered"]["count"])
        ck("a long title is cut", len(facts["delivered"]["tickets"][0]["title"])
           == milestone_summary.MAX_TITLE, facts["delivered"]["tickets"][0])

        print("== a milestone not accepted ==")
        fake.reset()
        r = await read(a, m1)
        ck("it has no summary, and the read asks no model", r.status_code == 200 and r.json() == {
            "milestone": m1, "summary": None, "writing": False} and not fake.calls, r.text)
        r = await cx.post(url(a, m1, "/rewrite"), headers=root)
        ck("and cannot be written again", r.status_code == 409 and "not accepted" in r.text
           and not fake.calls, r.text)

        print("== accepting it queues the summary ==")
        fake.gate = asyncio.Event()
        fake.text = "2 tickets delivered.\nExport is PDF only.\n2 tickets left in M2."
        r = await asyncio.wait_for(accept(a, m1), 5)
        ck("the acceptance answers while the model is still writing",
           r.status_code == 200 and r.json()["accepted"] and kept(m1) is None, r.text)
        ck("the model is asked without any read", await until(lambda: len(fake.calls) == 1), fake.calls)
        body = (await read(a, m1)).json()
        ck("a read meanwhile says it is being written", body["writing"] and body["summary"] is None, body)
        fake.gate.set()
        body = await written(a, m1)
        got = body["summary"] or {}
        ck("then it shows the text, where it came from, the figures and the time",
           got.get("text") == fake.text and got.get("source") == "model" and got.get("written_at")
           and got["figures"]["delivered"]["count"] == 2, body)
        ck("the usage is in the cell's ledger",
           store.model_usage_summary()["total"]["calls"] == 1, store.model_usage_summary())
        await read(a, m1)
        await read(a, m1)
        ck("a second read makes no model call", len(fake.calls) == 1, len(fake.calls))
        r = await read(a, "M1: The slides")
        ck("the milestone can be named instead of its id",
           r.status_code == 200 and r.json()["milestone"] == m1, r.text)

        print("== written once ==")
        first = kept(m1)
        store.put_report_text("milestone", m1, "other", "model", {}, now_utc())
        ck("a second write leaves the kept text", kept(m1)["text"] == first["text"], kept(m1))
        ticket(a, m2, "A new search idea", "open")
        await read(a, m1)
        ck("new figures do not change it by themselves", kept(m1)["figures"]["left"]["count"] == 2
           and len(fake.calls) == 1, kept(m1)["figures"]["left"])

        print("== write again ==")
        fake.gate = asyncio.Event()
        fake.text = "3 tickets left in M2."
        r = await cx.post(url(a, m1, "/rewrite"), headers=root)
        ck("it answers at once with the kept text", r.status_code == 202 and r.json()["writing"]
           and r.json()["summary"]["text"] == first["text"], r.text)
        r = await cx.post(url(a, m1, "/rewrite"), headers=root)
        ck("a second press while writing is accepted", r.status_code == 202 and r.json()["writing"], r.text)
        await until(lambda: len(fake.calls) >= 2)
        await asyncio.sleep(0.1)
        ck("and starts no second write", len(fake.calls) == 2, len(fake.calls))
        fake.gate.set()
        body = await written(a, m1)
        ck("the new text replaces the old, from today's figures",
           body["summary"]["text"] == "3 tickets left in M2."
           and body["summary"]["figures"]["left"]["count"] == 3
           and kept(m1)["written_at"] > first["written_at"], body)

        print("== a milestone accepted before this shipped ==")
        b = project("Search")
        old = accepted_by_itself(b, "Old")
        fake.reset()
        fake.gate = asyncio.Event()
        answers = await asyncio.gather(*[read(b, old) for _ in range(8)])
        ck("the first reads say it is being written",
           all(r.status_code == 200 and r.json()["writing"] for r in answers),
           [r.text for r in answers][:2])
        await until(lambda: bool(fake.calls))
        await asyncio.sleep(0.1)
        ck("eight first reads at once make one call", len(fake.calls) == 1, len(fake.calls))
        fake.gate.set()
        body = await written(b, old)
        ck("and all get the one text", body["summary"]["text"] == fake.text and len(fake.calls) == 1, body)
        again = milestone_summary.Summaries(store)
        again.queue(b, old)
        await until(lambda: not again.writing(old))
        ck("queueing one that is already written asks no model", len(fake.calls) == 1, len(fake.calls))

        print("== many at once ==")
        many = [accepted_by_itself(b, f"Part {i}") for i in range(5)]
        fake.reset()
        fake.gate = asyncio.Event()
        for mid in many:
            await read(b, mid)
        await until(lambda: len(fake.calls) >= milestone_summary.MAX_AT_ONCE)
        await asyncio.sleep(0.2)
        ck("only so many are written at once", len(fake.calls) == milestone_summary.MAX_AT_ONCE,
           len(fake.calls))
        fake.gate.set()
        for mid in many:
            await written(b, mid)
        ck("and every one is written in the end", len(fake.calls) == 5
           and fake.most == milestone_summary.MAX_AT_ONCE and all(kept(m) for m in many),
           (len(fake.calls), fake.most))

        print("== failures ==")
        c = project("Failing")
        broken_model = for_a_person(c, "Model fails")
        fake.reset()
        fake.error = RuntimeError("overloaded")
        r = await accept(c, broken_model)
        body = await written(c, broken_model)
        ck("a model that fails does not fail the acceptance, and the template is kept",
           r.status_code == 200 and r.json()["accepted"] and body["summary"]["source"] == "template"
           and body["summary"]["text"].startswith("Delivered: 1 ticket."), (r.text, body))

        no_loop = for_a_person(c, "Cannot start")
        spawn = milestone_summary.loop_mod.spawn

        def refuse(coro):
            coro.close()
            raise RuntimeError("no event loop")
        milestone_summary.loop_mod.spawn = refuse
        try:
            queued = milestone_summary.Summaries(store).queue(c, no_loop)
            milestone_summary.loop_mod.spawn = lambda coro: (
                refuse(coro) if coro.__name__ == "_write" else spawn(coro))
            r = await accept(c, no_loop)
        finally:
            milestone_summary.loop_mod.spawn = spawn
        ck("a write that cannot start does not fail the acceptance",
           queued is False and r.status_code == 200 and r.json()["accepted"], r.text)
        await read(c, no_loop)
        ck("and a later read writes it", (await written(c, no_loop))["summary"] is not None)

        broken_store = for_a_person(c, "Store fails")
        put = store.put_report_text

        def full(*a, **kw):
            raise OSError("disk full")
        fake.reset()
        store.put_report_text = full
        retry = milestone_summary.RETRY_S
        try:
            r = await accept(c, broken_store)
            body = await written(c, broken_store)
            ck("a store that fails does not fail the acceptance",
               r.status_code == 200 and body["summary"] is None and len(fake.calls) == 1, (r.text, body))
            await read(c, broken_store)
            await asyncio.sleep(0.1)
            ck("reads do not start a failed write over and over", len(fake.calls) == 1, len(fake.calls))
            store.put_report_text = put
            milestone_summary.RETRY_S = 0
            await read(c, broken_store)
            body = await written(c, broken_store)
            ck("after the wait a read tries again", body["summary"] is not None and len(fake.calls) == 2,
               (body, len(fake.calls)))
        finally:
            store.put_report_text = put
            milestone_summary.RETRY_S = retry

        print("== deleted while writing ==")
        gone = accepted_by_itself(c, "Going")
        fake.reset()
        fake.gate = asyncio.Event()
        await read(c, gone)
        await until(lambda: bool(fake.calls))
        store.delete_milestone(gone)
        fake.gate.set()
        await asyncio.sleep(0.3)
        ck("no text is kept for a milestone that was deleted", kept(gone) is None, kept(gone))
        r = await read(c, gone)
        ck("and it is not found", r.status_code == 404, r.text)

        print("== who may ==")
        fake.reset()
        before = kept(m1)
        r = await cx.get(url(a, m1))
        ck("no token: refused", r.status_code == 401, r.text)
        r = await read(a, m1, crew)
        ck("a station may read it", r.status_code == 200 and r.json()["summary"], r.text)
        r = await cx.post(url(a, m1, "/rewrite"), headers=crew)
        ck("a station may not ask for it again", r.status_code == 403 and "station" in r.text, r.text)

        async def key(uid, scopes):
            r = await cx.post("/api/keys", json={"name": uuid.uuid4().hex[:8], "project": uid,
                                                 "scopes": scopes}, headers=root)
            return {"Authorization": f"Bearer {r.json()['secret']}"}
        mine, theirs = await key(a, ["read"]), await key(b, ["read"])
        r = await read(a, m1, mine)
        ck("a read key of the project may read it", r.status_code == 200 and r.json()["summary"], r.text)
        r = await cx.post(url(a, m1, "/rewrite"), headers=mine)
        ck("but not write it again", r.status_code == 403, r.text)
        r = await read(a, m1, theirs)
        ck("another project's key may not read it", r.status_code == 403 and "slides" not in r.text.lower(),
           r.text)
        reader = await cx.post("/api/keys", json={"name": "reader", "scopes": ["read"]}, headers=root)
        r = await cx.post(url(a, m1, "/rewrite"),
                          headers={"Authorization": f"Bearer {reader.json()['secret']}"})
        ck("a read key of the cell may not write either", r.status_code == 403, r.text)
        r = await read(b, m1)
        ck("a milestone is only found in its own project", r.status_code == 404, r.text)
        await asyncio.sleep(0.1)
        ck("none of that changed the text or asked the model", kept(m1) == before and not fake.calls,
           len(fake.calls))

        store.set_project_scope(b, "private")
        theirs_by_cell = await cx.get(url(b, old), headers={
            "Authorization": f"Bearer {reader.json()['secret']}"})
        ck("a private project's summary is unknown to who is not on it",
           theirs_by_cell.status_code == 404 and "unknown project" in theirs_by_cell.text,
           theirs_by_cell.text)
        ck("and its own key still reads it", (await read(b, old, theirs)).status_code == 200)

        print("== deleting a project ==")
        ck("the project's texts are there", kept(m1) is not None and kept(old) is not None)
        store.delete_project(a)
        ck("go with it, and only its own", kept(m1) is None and kept(old) is not None)


# ── the weekly paragraph at the top of the Report (TR-1675) ──────────────────
WEEK = date(2026, 11, 23)                      # a Monday, ISO week 48
EARLIER = WEEK - timedelta(weeks=1)
PAGE_FIGURES = {"merged", "start_to_merge", "first_pass", "rounds", "cost", "stuck_tickets",
                "stuck_questions"}


def weekly(week, project="uc_1", **cols):
    """One row of report_weeks, as report.read_weeks gives it."""
    return {"week": week, "project": project, "merged": 0, "start_to_merge": [], "reviewed": 0,
            "passed_first": 0, "rounds": [], "cost_by_role": {}, "milestones_accepted": 0,
            "findings": [], **cols}


def spent(usd, unpriced=0):
    return {"builder": {"cost_usd": usd, "unpriced": unpriced}}


def stuck_at(tickets=0, questions=0, at="2026-11-30T00:00:00+00:00"):
    return {"at": at, "tickets": {"count": tickets}, "questions": {"count": questions}}


ROWS = [
    weekly(WEEK - timedelta(weeks=2), merged=50),          # in neither week
    weekly(EARLIER, merged=1, start_to_merge=[30.5], reviewed=4, passed_first=1,
           rounds=[1, 2, 2, 1], cost_by_role=spent(1234.567, 2)),
    weekly(WEEK, merged=2, start_to_merge=[1.5], reviewed=1, passed_first=1, rounds=[3, 2, 2],
           cost_by_role=spent(0.00456)),
    weekly(WEEK, "uc_2", merged=1, start_to_merge=[2.5], reviewed=1, rounds=[2]),
]
WEEK_FACTS = {
    "merged_tickets": 3, "merged_tickets_week_before": 1,
    "start_to_merge_median": "2 hours", "start_to_merge_median_s": 7200,
    "start_to_merge_median_week_before": "1 day 6 hours",
    "start_to_merge_median_week_before_s": 108000,
    "first_round_pass_pct": 50, "first_round_pass_week_before_pct": 25,
    "review_rounds_per_ticket": 2.3, "review_rounds_per_ticket_week_before": 1.5,
    "api_equivalent_cost_usd": 0.0046, "api_equivalent_cost_week_before_usd": 1234.57,
    "api_equivalent_cost_week_before_is": "at least",
    "tickets_in_a_stage_now": 2, "blocking_project_questions_open_now": 1,
    "changed_most_against_week_before": "API-equivalent cost",
}
# every figure the same value: only the words around a number say which it is
SAME = {
    **{k: 2 for k in report_week.LINKS},
    "start_to_merge_median_s": 120, "start_to_merge_median_week_before_s": 120,
    "start_to_merge_median": "2 minutes", "start_to_merge_median_week_before": "2 minutes",
}
BOTH = lambda said, figure: [(said, figure, 0), (said, figure, -1)]  # noqa: E731
TEMPLATE_LINKS = [*BOTH("2", "merged"), *BOTH("2 minutes", "start_to_merge"),
                  *BOTH("2%", "first_pass"), *BOTH("2", "rounds"), *BOTH("$2.00", "cost"),
                  ("2", "stuck_tickets", None), ("2", "stuck_questions", None)]
MODEL_TEXTS = [
    ("one clause for each week",
     "This week 2 tickets were merged; the week before it was 2. The median time from start to "
     "merge was 2 minutes (week before: 2 minutes). Review rounds per ticket held at 2 against 2, "
     "and first-round pass was 2% compared with 2%. API-equivalent cost came to $2.00, versus "
     "$2.00 in the previous week. Right now 2 tickets are stuck in a stage, with 2 blocking "
     "project questions open.",
     [*BOTH("2", "merged"), *BOTH("2 minutes", "start_to_merge"), *BOTH("2", "rounds"),
      *BOTH("2%", "first_pass"), *BOTH("$2.00", "cost"), ("2", "stuck_tickets", None),
      ("2", "stuck_questions", None)]),
    ("the week before said first, the questions before the tickets",
     "The week before, 2 tickets were merged; this week it was 2. As of writing, 2 blocking "
     "project questions are open and 2 tickets sit in a stage.",
     [("2", "merged", -1), ("2", "merged", 0), ("2", "stuck_questions", None),
      ("2", "stuck_tickets", None)]),
    ("rounds said with the word ticket, then carried into the next sentence",
     "The team delivered 2 tickets, compared with 2 previously. Each ticket needed 2 review "
     "rounds. The week before needed 2.",
     [*BOTH("2", "merged"), *BOTH("2", "rounds")]),
    ("merged and stuck in one sentence",
     "2 tickets merged and 2 tickets are stuck now.",
     [("2", "merged", 0), ("2", "stuck_tickets", None)]),
]


def links(parts):
    """The linked numbers of a paragraph: (as written, figure, week: 0, -1 or None)."""
    of = {WEEK.isoformat(): 0, EARLIER.isoformat(): -1, None: None}
    return [(p["text"], p["figure"], of[p["week"]]) for p in parts if "figure" in p]


def said(parts):
    return "".join(p["text"] for p in parts)


def sent(call):
    """The facts one model call was given."""
    return json.loads(call["messages"][0]["content"].removeprefix("Facts:\n"))


def loose_digits(parts):
    return [p["text"] for p in parts if "figure" not in p and re.search(r"\d", p["text"])]


def paragraph_facts():
    print("== the weekly paragraph: its facts ==")
    got = report_week.figures(ROWS, WEEK, stuck_at(2, 1))
    ck("the page's figures of the week and the week before, rounded as it prints them",
       got == WEEK_FACTS, got)
    empty = {"merged_tickets": 0, "merged_tickets_week_before": 0, "api_equivalent_cost_usd": 0,
             "api_equivalent_cost_week_before_usd": 0}
    got = report_week.figures([], WEEK, None)
    ck("an empty week with no stuck snapshot: no median, review, stuck or change", got == empty, got)
    unreviewed = [weekly(EARLIER, merged=2, start_to_merge=[1.0]),
                  weekly(WEEK, merged=4, reviewed=2, passed_first=2, rounds=[1, 1])]
    got = report_week.figures(unreviewed, WEEK, None)
    ck("a figure one week has no value for is left out for that week only",
       "start_to_merge_median_s" not in got and "first_round_pass_week_before_pct" not in got
       and "review_rounds_per_ticket_week_before" not in got
       and got["start_to_merge_median_week_before_s"] == 3600
       and got["first_round_pass_pct"] == 100, got)
    tie = report_week.figures(
        [weekly(EARLIER, merged=4, rounds=[1]), weekly(WEEK, merged=2, rounds=[2])], WEEK, None)
    ck("of two equal changes the first named is the biggest",
       tie["changed_most_against_week_before"] == "merged tickets", tie)

    print("== the weekly paragraph: the template ==")
    cases = {
        "all figures": WEEK_FACTS,
        "an empty week, nothing stuck worked out": empty,
        "an empty week, nothing stuck": report_week.figures([], WEEK, stuck_at()),
        "no review, one merge": report_week.figures(
            [weekly(EARLIER, merged=1, start_to_merge=[30.0]),
             weekly(WEEK, merged=1, cost_by_role=spent(0.0, 3))], WEEK, stuck_at(1, 1)),
        "only this week's median": report_week.figures(
            [weekly(WEEK, merged=1, start_to_merge=[0.001])], WEEK, stuck_at()),
        "large counts": report_week.figures(
            [weekly(WEEK, merged=1200, cost_by_role=spent(98765.4))], WEEK, stuck_at(1500, 2000)),
        "all equal": SAME,
    }
    for label, facts in cases.items():
        text = report_words.TEMPLATES["week"](facts)
        parts, keys = report_week.segments(text, facts, WEEK)
        ck(f"{label}: every number is one of the figures, and the check passes",
           not report_words.unbacked(text, facts) and not report_words.CHECKS["week"](text, facts),
           (text, report_words.unbacked(text, facts)))
        ck(f"{label}: one to six sentences, none saying a figure is not known, no em dash, every digit "
           "inside a link to a figure",
           1 <= len(re.split(r"(?<=\.) ", text)) <= 6 and "not known" not in text
           and "no biggest change" not in text and "\u2014" not in text and said(parts) == text
           and not loose_digits(parts)
           and {p["figure"] for p in parts if "figure" in p} <= PAGE_FIGURES, (text, parts))
        ck(f"{label}: each link stands for the value written",
           all(report_words.unbacked(p["text"], {k: facts[k] for k, (figure, off)
                                                 in report_week.LINKS.items()
                                                 if k in facts and figure == p["figure"] and p["week"]
                                                 == (None if off is None else
                                                     (WEEK + timedelta(weeks=off)).isoformat())}) == []
               for p in parts if "figure" in p), parts)
    parts, _ = report_week.segments(report_words.TEMPLATES["week"](WEEK_FACTS), WEEK_FACTS, WEEK)
    ck("distinct values: each number links to its figure and week", links(parts) == [
        ("3", "merged", 0), ("1", "merged", -1), ("2 hours", "start_to_merge", 0),
        ("1 day 6 hours", "start_to_merge", -1), ("50%", "first_pass", 0),
        ("25%", "first_pass", -1), ("2.3", "rounds", 0), ("1.5", "rounds", -1),
        ("$0.0046", "cost", 0), ("$1234.57", "cost", -1), ("2", "stuck_tickets", None),
        ("1", "stuck_questions", None)], links(parts))

    print("== the weekly paragraph: equal values ==")
    parts, _ = report_week.segments(report_words.TEMPLATES["week"](SAME), SAME, WEEK)
    ck("the template: every number goes to its own figure and week",
       links(parts) == TEMPLATE_LINKS, links(parts))
    for label, text, want in MODEL_TEXTS:
        parts, _ = report_week.segments(text, SAME, WEEK)
        ck(f"a model's text, {label}: every number goes to its own figure and week",
           not report_words.unbacked(text, SAME) and links(parts) == want, links(parts))
    parts, _ = report_week.segments("Two tickets were merged.", SAME, WEEK)
    ck("a number written as a word is shown in digits and linked",
       said(parts) == "2 tickets were merged." and links(parts) == [("2", "merged", 0)], parts)

    print("== the weekly paragraph: its key ==")
    key = report_week.key_of
    mine = key("factory", ["uc_b", "uc_a"], True, WEEK)
    ck("the key says the scope and the ISO week", mine.startswith("factory|2026-W48|"), mine)
    ck("the same projects in another order are the same text",
       mine == key("factory", ["uc_a", "uc_b"], True, WEEK))
    others = [key("factory", ["uc_a"], True, WEEK), key("factory", ["uc_a", "uc_b"], False, WEEK),
              key("mine", ["uc_a", "uc_b"], True, WEEK),
              key("factory", ["uc_a", "uc_b"], True, EARLIER)]
    ck("other projects, no unfiled cost, another scope or week: another text",
       len({mine, *others}) == 5, [mine, *others])

    def final(stuck):
        return report_week.subject("factory", ["uc_1"], True, [], WEEK, stuck).final
    ck("a week is final once the full pass ran after it ended, not a second before",
       not final(None) and not final(stuck_at(at="2026-11-29T23:59:59+00:00"))
       and final(stuck_at(at="2026-11-30T00:00:00+00:00")))


async def settled(paragraphs, about):
    for _ in range(300):
        if not paragraphs.writing(about.key):
            return paragraphs.read(about)
        await asyncio.sleep(0.01)
    raise AssertionError("still writing")


async def reached(fn):
    for _ in range(300):
        if fn():
            return True
        await asyncio.sleep(0.01)
    return False


async def paragraph_writing(store, fake):
    print("== the weekly paragraph: what the model's text must pass ==")
    report_words.resolve_provider = lambda s: (fake, "console")
    template = report_words.TEMPLATES["week"](WEEK_FACTS)

    async def ask(text):
        fake.reset()
        fake.text = text
        return await report_words.figures_text("week", WEEK_FACTS, store=store)

    got = await ask("Three tickets were merged,\nfrom 1 in the week before.\n\n"
                    "API-equivalent cost was $0.0046.")
    ck("a good text is kept as one paragraph in digits", got == (
        "3 tickets were merged, from 1 in the week before. API-equivalent cost was $0.0046.",
        "model"), got)
    system = fake.calls[0]["system"]
    ck("the model is told the shape and gets the facts only",
       "short paragraph" in system and sent(fake.calls[0]) == WEEK_FACTS,
       (system, fake.calls[0]["messages"][0]["content"]))
    for label, text in (
            ("an invented number", "3 tickets were merged and 17 bugs fixed."),
            ("money not called API-equivalent", "3 tickets were merged. It cost $0.0046."),
            ("digits the check cannot read", "3 tickets were merged, \uff13 of them today."),
            ("seven sentences' worth of text", "3 tickets were merged. " * 80)):
        got = await ask(text)
        ck(f"{label}: the template, marked rejected", got == (template, "template:rejected"), got)

    print("== the weekly paragraph: written once ==")
    paragraphs = report_week.Paragraphs(store)
    kept = lambda about: store.get_report_text("week", about.key)  # noqa: E731

    def subject(name, rows=ROWS, stuck=None):
        return report_week.subject(f"project:{name}", [name], False, rows, WEEK,
                                   stuck or stuck_at(2, 1))

    def shown_template(got, about):
        return said(got["segments"]) == report_words.TEMPLATES["week"](about.facts)

    early = subject("uc_early", stuck=stuck_at(2, 1, at="2026-11-29T12:00:00+00:00"))
    fake.reset()
    got = paragraphs.read(early)
    await asyncio.sleep(0.05)
    ck("before the pass after the week: the template, and nothing is asked or kept",
       got["source"] == "template" and not got["writing"] and not got["can_rewrite"]
       and got["written_at"] is None and shown_template(got, early) and not fake.calls
       and await paragraphs.write(early) is None and kept(early) is None and not fake.calls,
       (got, len(fake.calls)))

    about = subject("uc_once")
    report_words.resolve_provider = lambda s: (None, "")
    got = paragraphs.read(about)
    ck("no key: the template with the reason", got["source"] == "template:no-key"
       and not got["writing"] and not got["can_rewrite"] and shown_template(got, about), got)
    again = paragraphs.rewrite(about)
    ck("no key: nothing is written or kept, also on write again",
       await paragraphs.write(about) is None and again["source"] == "template:no-key"
       and not again["writing"] and kept(about) is None and not fake.calls, again)
    ck("no key before the pass: the reason too",
       paragraphs.read(early)["source"] == "template:no-key")
    report_words.resolve_provider = lambda s: (fake, "console")

    fake.reset()
    fake.gate = asyncio.Event()
    fake.text = "3 tickets were merged, from 1 in the week before."
    answers = [paragraphs.read(about) for _ in range(8)]
    ck("the first reads show the template while it is written",
       all(a["writing"] and a["source"] == "template" and shown_template(a, about)
           for a in answers), answers[0])
    await reached(lambda: bool(fake.calls))
    await asyncio.sleep(0.05)
    ck("eight first reads make one call", len(fake.calls) == 1, len(fake.calls))
    fake.gate.set()
    got = await settled(paragraphs, about)
    row = kept(about)
    ck("then the kept text, its time and links", got["source"] == "model" and got["written_at"]
       and got["can_rewrite"] and not got["writing"] and not got["stale"]
       and said(got["segments"]) == fake.text
       and links(got["segments"]) == [("3", "merged", 0), ("1", "merged", -1)]
       and got["week"] == WEEK.isoformat(), got)
    ck("it is kept with the facts it was written from",
       row and row["text"] == fake.text and row["figures"] == WEEK_FACTS, row)
    paragraphs.read(about)
    other = report_week.Paragraphs(store)          # as after a restart
    second = other.read(about)
    ck("read back with no second call", second["source"] == "model" and not second["writing"]
       and len(fake.calls) == 1, (second, len(fake.calls)))
    await other.write(about)
    ck("a second write keeps the first text", len(fake.calls) == 1 and kept(about) == row)

    print("== the weekly paragraph: stale, and written again ==")
    unrelated = about._replace(facts={**about.facts, "review_rounds_per_ticket": 9})
    ck("a figure the text does not name changed: not stale",
       paragraphs.read(unrelated)["stale"] is False)
    changed = about._replace(facts={**about.facts, "merged_tickets": 4})
    got = paragraphs.read(changed)
    ck("a figure the text names changed: stale, the kept text stays, no call",
       got["stale"] and said(got["segments"]) == fake.text and len(fake.calls) == 1, got)
    first = fake.text
    fake.gate = asyncio.Event()
    fake.text = "4 tickets were merged."
    got = paragraphs.rewrite(changed)
    ck("write again shows the kept text while writing",
       got["writing"] and said(got["segments"]) == first, got)
    paragraphs.rewrite(changed)
    await reached(lambda: len(fake.calls) >= 2)
    await asyncio.sleep(0.05)
    ck("a second press starts no second write", len(fake.calls) == 2, len(fake.calls))
    fake.gate.set()
    got = await settled(paragraphs, changed)
    ck("the new text replaces the old", said(got["segments"]) == "4 tickets were merged."
       and not got["stale"] and got["written_at"] > row["written_at"], got)

    print("== the weekly paragraph: rejected, and failures ==")
    refused = subject("uc_refused")
    used = []
    recording = report_week.Paragraphs(store, lambda *a: used.append(a))
    fake.reset()
    fake.text = "17 tickets were merged."
    recording.read(refused)
    got = await settled(recording, refused)
    ck("a rejected text never shows: the template does, with the reason",
       got["source"] == "template:rejected" and shown_template(got, refused)
       and "17" not in said(got["segments"]) and "17" not in kept(refused)["text"], got)
    recording.read(refused)
    ck("and the model is not asked again by a read", len(fake.calls) == 1, len(fake.calls))
    ck("its usage is recorded", len(used) == 1 and used[0][1]["calls"] == 1, used)

    down = subject("uc_down")
    fake.reset()
    fake.error = RuntimeError("overloaded")
    paragraphs.read(down)
    got = await settled(paragraphs, down)
    ck("a model that fails: the template is kept with its time",
       got["source"] == "template" and got["written_at"] and got["can_rewrite"]
       and shown_template(got, down), got)

    full = subject("uc_full")
    put = store.put_report_text

    def broken(*a, **kw):
        raise OSError("disk full")
    fake.reset()
    store.put_report_text = broken
    retry = report_week.RETRY_S
    try:
        paragraphs.read(full)
        got = await settled(paragraphs, full)
        paragraphs.read(full)
        await asyncio.sleep(0.05)
        ck("a write that fails is not started over by every read",
           not got["writing"] and shown_template(got, full) and len(fake.calls) == 1,
           (got, len(fake.calls)))
        store.put_report_text = put
        report_week.RETRY_S = 0
        paragraphs.read(full)
        got = await settled(paragraphs, full)
        ck("after the wait a read tries again", got["source"] == "model" and len(fake.calls) == 2,
           (got, len(fake.calls)))
    finally:
        store.put_report_text = put
        report_week.RETRY_S = retry


async def paragraph_through_the_api(fake):
    daemon.DATA_DIR = os.path.join(tempfile.mkdtemp(dir=TMP), "paragraph")
    app = daemon.make_app()
    report_words.resolve_provider = lambda s: (fake, "console")
    root = {"Authorization": f"Bearer {TOKEN}"}
    station = {**root, "X-Tares-Station": "demo-build-m1", "X-Tares-Role": "builder"}
    today = datetime.now(timezone.utc).date()
    monday = today - timedelta(days=today.weekday())
    last, earlier = monday - timedelta(weeks=1), monday - timedelta(weeks=2)
    async with app.router.lifespan_context(app):
        store = app.state.store
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as cx:
            def project(uid, private=False):
                store.create_project(uid, uid, goal="g")
                store.set_project_kind(uid, "software_factory")
                if private:
                    store.set_project_scope(uid, "private")

            def merge(uid, week):
                when = datetime.combine(week, datetime.min.time(), timezone.utc) + timedelta(hours=12)
                t = store.create_ticket(uid, "tares", "t")
                store.add_ticket_history(t, uid, "stage", "doing", None, None, None,
                                         when - timedelta(hours=2))
                store.add_ticket_history(t, uid, "stage", "merged", None, None, None, when)

            async def get(headers=root, **params):
                r = await cx.get("/api/factory/report", params=params, headers=headers)
                assert r.status_code == 200, r.text
                return r.json()["sections"]["paragraph"]

            async def written(headers=root, **params):
                for _ in range(300):
                    got = await get(headers, **params)
                    if not got["writing"]:
                        return got
                    await asyncio.sleep(0.01)
                raise AssertionError("still writing")

            async def rewrite(headers=root, **params):
                return await cx.post("/api/factory/report/paragraph/rewrite", params=params,
                                     headers=headers)

            def kept():
                with store.sessions_db.begin() as conn:
                    q = select(report_texts).where(report_texts.c.kind == "week")
                    return [dict(r._mapping) for r in
                            conn.execute(q.order_by(report_texts.c.key))]

            project("uc_open")
            project("uc_hidden", private=True)
            merge("uc_open", earlier)
            merge("uc_open", last)
            merge("uc_open", last)
            for _ in range(5):
                merge("uc_hidden", last)
            waiting = store.create_ticket("uc_hidden", "tares", "waiting")
            store.update_ticket(waiting, stage="doing")
            store.add_ticket_history(waiting, "uc_hidden", "stage", "doing", None, None, None,
                                     now_utc() - timedelta(days=3))
            r = await cx.post("/api/keys", json={"name": "reader", "scopes": ["read"]}, headers=root)
            reader = {"Authorization": f"Bearer {r.json()['secret']}"}

            print("== the weekly paragraph through the API: not before the figures are rebuilt ==")
            fake.reset()
            fake.text = "Tickets were merged."
            report.rebuild_all(store)
            snapshot = json.loads(store.get_setting(report.STUCK_SETTING))
            old = datetime.combine(monday, datetime.min.time(), timezone.utc) - timedelta(seconds=1)
            store.set_setting(report.STUCK_SETTING, json.dumps({**snapshot, "at": old.isoformat()}))
            got = await get()
            await asyncio.sleep(0.05)
            ck("a snapshot from before the week ended: the template, nothing asked or kept",
               got["week"] == last.isoformat() and got["source"] == "template"
               and not got["writing"] and not fake.calls and not kept(), (got, kept()))

            print("== the weekly paragraph through the API: each reader's own projects ==")
            report.rebuild_all(store)
            everyone = "7 tickets were merged, from 1 in the week before. 1 ticket is stuck now."
            fake.text = everyone
            first = await get()
            ck("the first read after the pass starts the write", first["writing"], first)
            got = await written()
            ck("the whole factory, for who reads all of it", got["source"] == "model"
               and said(got["segments"]) == everyone
               and [(p["figure"], p["week"]) for p in got["segments"] if "figure" in p]
               == [("merged", last.isoformat()), ("merged", earlier.isoformat()),
                   ("stuck_tickets", None)], got)
            facts = sent(fake.calls[0])
            ck("its facts are the page's", facts["merged_tickets"] == 7
               and facts["tickets_in_a_stage_now"] == 1, facts)
            fake.text = "2 tickets were merged, from 1 in the week before."
            await get(reader)
            got = await written(reader)
            ck("a reader without the private project gets a text of their own",
               said(got["segments"]) == fake.text and len(fake.calls) == 2, (got, len(fake.calls)))
            facts = sent(fake.calls[1])
            ck("which counts nothing of the hidden project", facts["merged_tickets"] == 2
               and facts["tickets_in_a_stage_now"] == 0 and 7 not in facts.values(), facts)
            texts = kept()
            ck("two kept texts, one for each set of projects",
               len(texts) == 2 and len({t["key"] for t in texts}) == 2
               and all(t["key"].startswith("factory|") for t in texts), texts)
            ck("and each reads their own again, with no call",
               said((await get())["segments"]) == everyone
               and said((await get(reader))["segments"]) == fake.text and len(fake.calls) == 2)
            http_free = report_week.read_subject(
                store, {p["id"]: p for p in store.list_projects()}, "factory",
                ["uc_open", "uc_hidden"], True, last)
            ck("the same text is found without a request",
               http_free.final and store.get_report_text("week", http_free.key)["text"] == everyone,
               http_free)
            fake.text = "2 tickets were merged."
            await get(scope="project:uc_open")
            one = await written(scope="project:uc_open")
            ck("a project's scope has its own text", said(one["segments"]) == fake.text
               and len(kept()) == 3, one)
            fake.text = "1 ticket was merged."
            span = {"from": earlier.isoformat(), "to": earlier.isoformat()}
            await get(**span)
            got = await written(**span)
            ck("a range that ends earlier gets the paragraph of its last week",
               got["week"] == earlier.isoformat() and said(got["segments"]) == fake.text
               and [p["week"] for p in got["segments"] if "figure" in p] == [earlier.isoformat()]
               and len(kept()) == 4, got)
            this = {"from": monday.isoformat()}
            ck("a range with no finished week has no paragraph", await get(**this) is None)

            print("== the weekly paragraph through the API: who may ask for it again ==")
            calls, before = len(fake.calls), kept()
            r = await rewrite(station)
            ck("a station is refused", r.status_code == 403 and "station" in r.text, r.text)
            r = await rewrite(reader)
            ck("a read key is refused", r.status_code == 403, r.text)
            r = await cx.post("/api/factory/report/paragraph/rewrite")
            ck("no token is refused", r.status_code == 401, r.text)
            ck("a station may read it", (await get(station))["source"] == "model")
            await asyncio.sleep(0.05)
            ck("none of that asked the model or changed a text",
               len(fake.calls) == calls and kept() == before, len(fake.calls))
            r = await rewrite(**this)
            ck("with no finished week there is nothing to write again",
               r.status_code == 409 and "no finished week" in r.text, r.text)
            r = await rewrite(scope="project:uc_nothing")
            ck("an unknown scope is not found", r.status_code == 404, r.text)
            fake.text = "7 tickets were merged."
            fake.gate = asyncio.Event()
            r = await rewrite()
            ck("a person is answered at once with the kept text", r.status_code == 202
               and r.json()["writing"] and said(r.json()["segments"]) == everyone, r.text)
            fake.gate.set()
            got = await written()
            ck("then the new text shows, and the other reader's is untouched",
               said(got["segments"]) == "7 tickets were merged."
               and said((await get(reader))["segments"])
               == "2 tickets were merged, from 1 in the week before.", got)


def quiet_weeks():
    print("== the weekly paragraph: a week with no work ==")
    quiet = report_week.quiet
    ck("no row at all is quiet", quiet(report_week.figures([], WEEK, stuck_at(2, 1))))
    ck("the seeded weeks are not", not quiet(report_week.figures(ROWS, WEEK, stuck_at(2, 1))))
    nothing = {"merged_tickets": 0, "merged_tickets_week_before": 0,
               "api_equivalent_cost_usd": Decimal(0), "api_equivalent_cost_week_before_usd": Decimal(0)}
    ck("zeros and no measure are quiet", quiet(nothing))
    for label, more in (("every first review failed: 0% is review work", {"first_round_pass_pct": 0}),
                        ("so is a week before where every one failed", {"first_round_pass_week_before_pct": 0}),
                        ("a merge is work", {"merged_tickets": 1}),
                        ("cost with no price is work", {"api_equivalent_cost_is": "at least"})):
        ck(label, not quiet({**nothing, **more}))
    ck("what is stuck now does not count", quiet({**nothing, "tickets_in_a_stage_now": 3}))


async def main():
    number_check()
    paragraph_facts()
    quiet_weeks()
    app = make_app()
    store = app.state.store
    fake = Fake()
    async with app.router.lifespan_context(app):
        await writing_the_text(store, fake)
        await through_the_api(app, store, fake)
        await paragraph_writing(store, fake)
    await paragraph_through_the_api(fake)


asyncio.run(main())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
