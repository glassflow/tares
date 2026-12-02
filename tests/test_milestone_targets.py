"""A milestone's target date, in Tares, Linear and GitHub Issues (TR-1868).

Runs against a fake Linear and a fake GitHub (httpx.MockTransport), never the live APIs. Like the real
ones, both answer only the milestone fields a query names. Covered: what reads as a date from a person
and from a tracker; a Tares milestone's date set, kept, changed and cleared, a bad one saving nothing;
a Linear and a GitHub milestone's date read, changed and cleared by the sync, one that does not read,
a read of the tracker that fails (no date changes), a sync with nothing new (no date written);
`target` refused with 409 on a tracker milestone before anything is made there; the write_milestone
and list_milestones tools; a store from before the column, upgraded and filled by the next sync; the
date kept when the tracker is unlinked.

Run: .venv/bin/python tests/test_milestone_targets.py
"""
import asyncio
import json
import logging
import os
import sys
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
from _env import scrub_os_environ
scrub_os_environ()
os.environ.pop("TARES_STATE_DSN", None)        # never somebody's real database
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-milestone-targets"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"

import httpx
from alembic import command
from sqlalchemy import inspect

import tares.mcp_factory as mf
import tares.mcp_server as m
from tares import github_tickets, linear, milestone_targets
from tares.integrations import registry
from tares.integrations import sync as integration_sync
from tares.integrations.types import TicketRef
from tares.store import Store

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


async def no_runner(store, stop, tick_s=5.0):
    """The daemon's background sync stays out: this test says when a sync runs."""
    await stop.wait()


integration_sync.run = no_runner


def boom():
    return httpx.Response(200, json={"errors": [{"message": "boom"}]})


def only_asked(rows, query):
    return [{k: v for k, v in row.items() if k in query} for row in rows]


def paged(rows, after, size):
    """One page of `rows`; the cursor is the offset."""
    off = int(after or 0)
    more = bool(size) and off + size < len(rows)
    return {"nodes": rows[off:off + size] if size else rows,
            "pageInfo": {"hasNextPage": more, "endCursor": str(off + size) if more else None}}


# ── the fake Linear ──────────────────────────────────────────────────────────
PROJECT = {"id": "lp-uuid-1", "name": "Invoicing", "url": "https://linear.app/acme/project/invoicing-ab12cd34ef56",
           "slugId": "ab12cd34ef56"}


def lm(mid, name, order, **extra):
    return {"id": mid, "name": name, "description": "", "sortOrder": order, **extra}


# fail: "" | "milestones" | "second_page" (of the milestones) | "issues"
LIN = {"milestones": [lm("lm1", "Alpha", 1.0, targetDate="2026-12-04"),
                      lm("lm2", "Beta", 2.0, targetDate=None),
                      lm("lm3", "Gamma", 3.0, targetDate="2026-12-31")],
       "writes": [], "fail": "", "page": 0}


def fake_linear(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    q, v = body["query"], body.get("variables") or {}
    if "mutation" in q:
        LIN["writes"].append((q, v))
    if "viewer" in q:
        return httpx.Response(200, json={"data": {"viewer": {
            "id": "u1", "name": "Ada", "email": "ada@acme.dev",
            "organization": {"name": "Acme", "urlKey": "acme"}}}})
    if "projectMilestoneCreate" in q:
        made = lm(f"lm{len(LIN['milestones']) + 1}", v["input"]["name"], 9.0)
        LIN["milestones"].append(made)
        return httpx.Response(200, json={"data": {"projectMilestoneCreate": {
            "success": True, "projectMilestone": made}}})
    if "issues(" in q:
        if LIN["fail"] == "issues":
            return boom()
        return httpx.Response(200, json={"data": {"project": {"issues": paged([], None, 0)}}})
    if "projectMilestones" in q:
        if LIN["fail"] == "milestones" or (LIN["fail"] == "second_page" and v.get("after")):
            return boom()
        size = 1 if LIN["fail"] == "second_page" else LIN["page"]
        page = paged(only_asked(LIN["milestones"], q), v.get("after"), size)
        return httpx.Response(200, json={"data": {"project": {"projectMilestones": page}}})
    if "project(id" in q:
        return httpx.Response(200, json={"data": {"project": PROJECT}})
    if "projects(" in q:
        return httpx.Response(200, json={"data": {"projects": {"nodes": [PROJECT]}}})
    return httpx.Response(400, json={"errors": [{"message": "unexpected query"}]})


linear._transport = httpx.MockTransport(fake_linear)


# ── the fake GitHub ──────────────────────────────────────────────────────────
def gm(n, title, **extra):
    return {"id": f"MI_{n}", "number": n, "title": title, "description": "", **extra}


# `used` are the milestones a labeled issue is in; fail: "" | "all" | "second_page" (of the issues)
GH = {"milestones": [gm(1, "Launch", dueOn="2026-12-04T07:00:00Z"),
                     gm(2, "Beta", dueOn=None),
                     gm(3, "Unused", dueOn="2026-12-20T07:00:00Z")],
      "used": [1, 2], "fail": "", "other_calls": []}


def fake_github(request: httpx.Request) -> httpx.Response:
    if request.method != "POST" or not request.url.path.endswith("/graphql"):
        GH["other_calls"].append((request.method, request.url.path))
        return httpx.Response(404, json={"message": "Not Found"})
    body = json.loads(request.content)
    q, v = body["query"], body["variables"]
    if GH["fail"] == "all" or (GH["fail"] == "second_page" and v.get("after")):
        return boom()
    issues = [{"id": f"I_{n}", "number": n, "title": f"Issue {n}",
               "url": f"https://github.com/acme/app/issues/{n}", "state": "OPEN", "stateReason": None,
               "labels": {"nodes": [{"name": v["label"]}]},
               "milestone": {"id": f"MI_{n}"} if n in GH["used"] else None,
               "blockedBy": {"nodes": []}} for n in (1, 2)]
    return httpx.Response(200, json={"data": {
        "rateLimit": {"remaining": 4999, "resetAt": "2026-10-19T16:00:00Z"},
        "repository": {"nameWithOwner": "acme/app", "url": "https://github.com/acme/app",
                       "milestones": paged(only_asked(GH["milestones"], q), None, 0),
                       "issues": paged(issues, v.get("after"),
                                       1 if GH["fail"] == "second_page" else 0)}}})


github_tickets._transport = httpx.MockTransport(fake_github)


class Said(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


SAID = Said()
logging.getLogger("tares.milestones").addHandler(SAID)


def reads(value):
    try:
        return milestone_targets.parse(value)
    except ValueError as e:
        return str(e)


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                             headers={"Authorization": f"Bearer {TOKEN}"})


def dates(store, uid) -> dict:
    return {x["name"]: x["target"] for x in store.list_milestones(uid)}


def check_reading():
    print("== (A) what reads as a date ==")
    ck("(A) a day", reads("2026-12-04") == date(2026, 12, 4), reads("2026-12-04"))
    ck("(A) null and an empty string are no date", reads(None) is None and reads("") is None)
    for bad in ("2026-13-01", "2026-02-30", "04-12-2026", "20261204", "2026-12-04T00:00:00Z",
                " 2026-12-04", "2026-12-04\n", "tomorrow", " ", 20261204, 0, False, [], {}):
        got = reads(bad)
        ck(f"(A) {bad!r} is refused", isinstance(got, str) and "YYYY-MM-DD" in got, got)
    ck("(A) a long value is cut in the message", len(reads("x" * 500)) < 120, len(reads("x" * 500)))
    read = milestone_targets.from_tracker
    for value, want in (("2026-12-04", date(2026, 12, 4)),
                        ("2026-12-04T07:00:00Z", date(2026, 12, 4)),
                        ("2026-12-04T00:00:00Z", date(2026, 12, 4)),
                        ("2026-12-04T23:30:00-07:00", date(2026, 12, 5)),
                        ("2026-12-05T01:00:00+02:00", date(2026, 12, 4)),
                        (None, None), ("", None)):
        got = read(value, "milestone m")
        ck(f"(A) a tracker's {value!r} is {want}", got == want, got)
    ck("(A) none of those is warned about", SAID.lines == [], SAID.lines)
    for bad in ("soon", "2026-13-01", "T", 5, "9999-12-31T23:00:00-05:00"):
        SAID.lines.clear()
        got = read(bad, "milestone m7")
        ck(f"(A) a tracker's {bad!r} is no date, said in the log with the milestone", got is None
           and len(SAID.lines) == 1 and "milestone m7" in SAID.lines[0], (got, SAID.lines))


async def first_run() -> dict:
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store
    m.TARESD = mf.TARESD = "http://t"
    m._cx = mf._cx = lambda timeout=10: client(app)
    date_writes = []
    real_update = store.update_milestone

    def spy(mid, **fields):
        if "target" in fields:
            date_writes.append((mid, fields["target"]))
        return real_update(mid, **fields)

    store.update_milestone = spy
    async with app.router.lifespan_context(app):
        cx = client(app)

        async def new_project(name):
            r = await cx.post("/api/projects", json={"name": name, "template": "custom", "objects": []})
            assert r.status_code in (200, 201), r.text
            return r.json()["id"]

        async def listed(uid):
            r = await cx.get(f"/api/projects/{uid}/milestones")
            return {x["name"]: x["target"] for x in r.json()["milestones"]}

        def row(uid, name):
            return store.get_milestone(uid, name) or {}

        def kept(uid, name):
            return row(uid, name).get("target")

        print("== (B) a Tares milestone ==")
        plain = await new_project("plain")
        ms = f"/api/projects/{plain}/milestones"
        r = await cx.post(ms, json={"name": "One", "goal": "first", "target": "2026-12-04"})
        one = r.json().get("id")
        ck("(B) made with a date", r.status_code == 201 and r.json()["target"] == "2026-12-04"
           and kept(plain, "One") == date(2026, 12, 4), r.text)
        r = await cx.post(ms, json={"name": "Two"})
        ck("(B) made without one", r.status_code == 201 and r.json()["target"] is None, r.text)
        ck("(B) the list gives each date", await listed(plain) == {"One": "2026-12-04", "Two": None},
           await listed(plain))
        for body in ({"name": "Three", "target": None}, {"name": "Four", "target": ""}):
            r = await cx.post(ms, json=body)
            ck(f"(B) made with target {body['target']!r}: no date",
               r.status_code == 201 and r.json()["target"] is None, r.text)
        r = await cx.post(ms, json={"name": "One", "goal": "again"})
        ck("(B) the same name without target keeps the date",
           r.status_code == 201 and r.json()["target"] == "2026-12-04", r.text)
        r = await cx.post(ms, json={"name": "One", "target": "2026-12-05"})
        ck("(B) the same name with one changes it", r.json().get("target") == "2026-12-05", r.text)
        r = await cx.put(f"{ms}/{one}", json={"goal": "still"})
        ck("(B) a change without target keeps it", r.json().get("target") == "2026-12-05", r.text)
        r = await cx.put(f"{ms}/{one}", json={"target": "2026-12-06"})
        ck("(B) a change of the date", r.status_code == 200 and r.json()["target"] == "2026-12-06"
           and kept(plain, "One") == date(2026, 12, 6), r.text)
        for empty in (None, ""):
            await cx.put(f"{ms}/{one}", json={"target": "2026-12-06"})
            r = await cx.put(f"{ms}/{one}", json={"target": empty})
            ck(f"(B) target {empty!r} clears it", r.status_code == 200 and r.json()["target"] is None
               and kept(plain, "One") is None, r.text)
        await cx.put(f"{ms}/{one}", json={"target": "2026-12-06"})
        before = row(plain, "One")
        r = await cx.put(f"{ms}/{one}", json={"target": "soon", "goal": "not saved", "name": "Renamed"})
        ck("(B) a change with a bad date: 400, nothing saved", r.status_code == 400
           and "YYYY-MM-DD" in r.json()["detail"] and row(plain, "One") == before, (r.text, row(plain, "One")))
        r = await cx.post(ms, json={"name": "One", "target": "soon", "goal": "not saved"})
        ck("(B) the same by name", r.status_code == 400 and row(plain, "One") == before, r.text)
        r = await cx.post(ms, json={"name": "Five", "target": "soon"})
        ck("(B) a new one with a bad date is not made",
           r.status_code == 400 and store.get_milestone(plain, "Five") is None, r.text)

        print("== (C) a Linear milestone ==")
        # the key in the tickets slot's Linear connection, as its form saves it (TR-1878)
        store.set_choice("tickets", "linear", {"api_key": "lin_api_good"}, "test", default=False,
                         kept={"account": {"name": "Ada", "org": "Acme"}})
        inv = await new_project("inv")
        ms = f"/api/projects/{inv}/milestones"
        # written before the link: two Linear holds under the same name, and one it does not
        for name in ("Beta", "Gamma", "Local"):
            await cx.post(ms, json={"name": name, "target": "2027-01-15"})
        r = await cx.put(f"/api/projects/{inv}/tickets/link",
                         json={"integration": "linear", "link_fields": {"project": "Invoicing"}})
        ck("(C) linked", r.status_code == 200 and not r.json()["linear"].get("error"), r.text)
        want = {"Alpha": "2026-12-04", "Beta": None, "Gamma": "2026-12-31", "Local": "2027-01-15"}
        ck("(C) a date is read from Linear, which wins over one written here; a Tares milestone keeps its own",
           await listed(inv) == want, await listed(inv))
        ck("(C) the adopted ones are Linear's",
           {x["name"]: x["owner"] for x in store.list_milestones(inv)}
           == {"Alpha": "linear", "Beta": "linear", "Gamma": "linear", "Local": "tares"},
           store.list_milestones(inv))

        alpha = row(inv, "Alpha")["id"]
        before = row(inv, "Alpha")
        for value in ("2027-02-01", "", None, "soon"):
            r = await cx.put(f"{ms}/{alpha}", json={"target": value, "goal": "not saved"})
            ck(f"(C) a change with target {value!r}: 409, set it there, nothing saved",
               r.status_code == 409 and r.json()["detail"] == "Alpha lives in Linear: set its date there"
               and row(inv, "Alpha") == before, (r.status_code, r.text, row(inv, "Alpha")))
        r = await cx.post(ms, json={"name": "Alpha", "target": "2027-02-01", "goal": "not saved"})
        ck("(C) the same by name", r.status_code == 409
           and r.json()["detail"] == "Alpha lives in Linear: set its date there"
           and row(inv, "Alpha") == before, (r.status_code, r.text))
        r = await cx.put(f"{ms}/{alpha}", json={"goal": "ship it"})
        ck("(C) its goal still changes here, the date stays", r.status_code == 200
           and r.json()["goal"] == "ship it" and r.json()["target"] == "2026-12-04", r.text)
        for value in ("2027-02-01", None, "soon"):
            r = await cx.post(ms, json={"name": "Delta", "target": value})
            ck(f"(C) a new one with target {value!r}: 409, nothing made in Linear or here",
               r.status_code == 409
               and r.json()["detail"] == "Delta will live in Linear: its date is set in Linear"
               and LIN["writes"] == [] and store.get_milestone(inv, "Delta") is None,
               (r.status_code, r.text, LIN["writes"]))
        local = row(inv, "Local")
        r = await cx.post(ms, json={"name": "Local", "target": "2027-02-01"})
        ck("(C) a Tares one that this call would make in Linear: 409 too, nothing made",
           r.status_code == 409 and LIN["writes"] == [] and row(inv, "Local") == local, r.text)
        r = await cx.put(f"{ms}/{local['id']}", json={"target": "2027-01-16"})
        ck("(C) changed by id it stays a Tares one and takes the date",
           r.status_code == 200 and kept(inv, "Local") == date(2027, 1, 16), r.text)
        r = await cx.post(ms, json={"name": "Delta"})
        ck("(C) without target it is made in Linear, with no date sent", r.status_code == 201
           and r.json()["target"] is None and len(LIN["writes"]) == 1
           and "targetDate" not in json.dumps(LIN["writes"]), (r.text, LIN["writes"]))

        async def sync_linear():
            return await cx.post(f"/api/projects/{inv}/linear/sync")

        first, second = LIN["milestones"][0], LIN["milestones"][1]
        first["targetDate"], second["targetDate"] = "2026-12-11", "2026-12-12"
        r = await sync_linear()
        ck("(C) a sync brings a changed date and a new one", r.status_code == 200
           and kept(inv, "Alpha") == date(2026, 12, 11) and kept(inv, "Beta") == date(2026, 12, 12),
           (r.text, dates(store, inv)))
        date_writes.clear()
        r = await sync_linear()
        ck("(C) a sync with nothing new writes no date", r.status_code == 200 and date_writes == [],
           date_writes)
        held = dates(store, inv)
        for fail in ("milestones", "second_page", "issues"):
            first["targetDate"], second["targetDate"] = "2027-07-07", None
            LIN["fail"] = fail
            r = await sync_linear()
            LIN["fail"] = ""
            ck(f"(C) a sync whose read fails ({fail}) changes no date", r.status_code >= 400
               and dates(store, inv) == held, (r.status_code, dates(store, inv)))
        first["targetDate"], second["targetDate"] = "2026-12-11", "2026-12-12"
        LIN["page"] = 2
        second["targetDate"] = "2026-12-13"
        LIN["milestones"][2]["targetDate"] = "2027-01-01"
        r = await sync_linear()
        ck("(C) the dates of every page are read", kept(inv, "Beta") == date(2026, 12, 13)
           and kept(inv, "Gamma") == date(2027, 1, 1), dates(store, inv))
        LIN["page"] = 0
        SAID.lines.clear()
        for label, change in (("null", {"targetDate": None}), ("empty", {"targetDate": ""}),
                              ("missing", {})):
            first["targetDate"] = "2026-12-11"
            await sync_linear()
            had = kept(inv, "Alpha")
            del first["targetDate"]
            first.update(change)
            await sync_linear()
            ck(f"(C) a date that is {label} in Linear is cleared",
               had == date(2026, 12, 11) and kept(inv, "Alpha") is None, (had, kept(inv, "Alpha")))
        ck("(C) none of that is warned about", SAID.lines == [], SAID.lines)
        first["targetDate"] = "2026-12-11"
        await sync_linear()
        first["targetDate"], second["targetDate"] = "soon", "2026-12-14"
        r = await sync_linear()
        ck("(C) a date that does not read is cleared, said in the log, and the sync goes on",
           r.status_code == 200 and kept(inv, "Alpha") is None and kept(inv, "Beta") == date(2026, 12, 14)
           and any("lm1" in line and "soon" in line for line in SAID.lines), (r.text, SAID.lines))
        ck("(C) a Tares milestone's date is left alone by all those syncs",
           kept(inv, "Local") == date(2027, 1, 16), kept(inv, "Local"))
        ck("(C) nothing about a date was ever written to Linear", len(LIN["writes"]) == 1
           and "targetDate" not in json.dumps(LIN["writes"]), LIN["writes"])
        first["targetDate"] = "2026-12-11"
        await sync_linear()

        print("== (D) a GitHub milestone ==")
        store.upsert_github_credential("cred-a", "tok-a")
        gh = await new_project("issues")
        ms = f"/api/projects/{gh}/milestones"
        for name in ("Launch", "Beta", "Local"):
            await cx.post(ms, json={"name": name, "target": "2027-03-01"})
        r = await cx.put(f"/api/projects/{gh}/tickets/link", json={
            "integration": "github", "link_fields": {"repo": "acme/app", "issue_label": "tares:issues"}})
        ck("(D) linked", r.status_code == 200 and not r.json()["github"].get("error"), r.text)
        want = {"Launch": "2026-12-04", "Beta": None, "Local": "2027-03-01"}
        ck("(D) a date is read from GitHub, which wins over one written here; an unused one is not mirrored",
           await listed(gh) == want, await listed(gh))
        launch = row(gh, "Launch")
        for value in ("2027-03-02", "", None, "soon"):
            r = await cx.put(f"{ms}/{launch['id']}", json={"target": value, "goal": "not saved"})
            ck(f"(D) a change with target {value!r}: 409, set it there, nothing saved",
               r.status_code == 409 and r.json()["detail"] == "Launch lives in GitHub: set its date there"
               and row(gh, "Launch") == launch, (r.status_code, r.text, row(gh, "Launch")))
        r = await cx.post(ms, json={"name": "Launch", "target": "2027-03-03"})
        ck("(D) the same by name", r.status_code == 409 and row(gh, "Launch") == launch, r.text)

        cls = registry.get("tickets", "github")
        real_create, made = cls.create, []

        async def create(self, project, milestones, tickets):
            made.append(milestones[0]["name"])
            return [TicketRef("MI_9", "", "")]

        cls.create = create
        try:
            for value in ("2027-04-01", "soon"):
                r = await cx.post(ms, json={"name": "Next", "target": value})
                ck(f"(D) a new one with target {value!r}: 409, nothing made in GitHub or here",
                   r.status_code == 409
                   and r.json()["detail"] == "Next will live in GitHub: its date is set in GitHub"
                   and made == [] and store.get_milestone(gh, "Next") is None,
                   (r.status_code, r.text, made))
            r = await cx.post(ms, json={"name": "Next"})
            ck("(D) without target it is made in GitHub, with no date", r.status_code == 201
               and made == ["Next"] and r.json()["target"] is None, (r.text, made))
        finally:
            cls.create = real_create

        async def sync_github():
            return await cx.post(f"/api/projects/{gh}/github/sync")

        first, second = GH["milestones"][0], GH["milestones"][1]
        first["dueOn"], second["dueOn"] = "2026-12-31T23:30:00-07:00", "2026-12-12T08:00:00Z"
        r = await sync_github()
        ck("(D) a sync brings a changed date and a new one, as the UTC day", r.status_code == 200
           and kept(gh, "Launch") == date(2027, 1, 1) and kept(gh, "Beta") == date(2026, 12, 12),
           (r.text, dates(store, gh)))
        date_writes.clear()
        r = await sync_github()
        ck("(D) a sync with nothing new writes no date", r.status_code == 200 and date_writes == [],
           date_writes)
        held = dates(store, gh)
        for fail in ("all", "second_page"):
            first["dueOn"], second["dueOn"] = "2027-07-07T07:00:00Z", None
            GH["fail"] = fail
            r = await sync_github()
            GH["fail"] = ""
            ck(f"(D) a sync whose read fails ({fail}) changes no date", r.status_code >= 400
               and dates(store, gh) == held, (r.status_code, dates(store, gh)))
        GH["used"] = [1]
        second["dueOn"] = "2026-12-15T07:00:00Z"
        first["dueOn"] = "2026-12-31T07:00:00Z"
        r = await sync_github()
        ck("(D) a mirrored milestone no issue uses any more still follows GitHub",
           kept(gh, "Beta") == date(2026, 12, 15), dates(store, gh))
        GH["used"] = [1, 2]
        SAID.lines.clear()
        for label, change in (("null", {"dueOn": None}), ("empty", {"dueOn": ""}), ("missing", {})):
            first["dueOn"] = "2026-12-11T07:00:00Z"
            await sync_github()
            had = kept(gh, "Launch")
            del first["dueOn"]
            first.update(change)
            await sync_github()
            ck(f"(D) a date that is {label} in GitHub is cleared",
               had == date(2026, 12, 11) and kept(gh, "Launch") is None, (had, kept(gh, "Launch")))
        ck("(D) none of that is warned about", SAID.lines == [], SAID.lines)
        first["dueOn"] = "2026-12-11T07:00:00Z"
        await sync_github()
        first["dueOn"], second["dueOn"] = "soon", "2026-12-16T07:00:00Z"
        r = await sync_github()
        ck("(D) a date that does not read is cleared, said in the log, and the sync goes on",
           r.status_code == 200 and kept(gh, "Launch") is None and kept(gh, "Beta") == date(2026, 12, 16)
           and any("milestone 1" in line and "soon" in line for line in SAID.lines), (r.text, SAID.lines))
        ck("(D) a Tares milestone's date is left alone by all those syncs",
           kept(gh, "Local") == date(2027, 3, 1), kept(gh, "Local"))
        ck("(D) nothing but reads reached GitHub", GH["other_calls"] == [], GH["other_calls"])
        first["dueOn"] = "2026-12-04T07:00:00Z"
        await sync_github()

        print("== (E) the MCP tools ==")
        tools = await new_project("tools")
        out = await mf.write_milestone("Tool", target="2026-12-15", project="tools")
        ck("(E) write_milestone sets the date and gives it back",
           out.startswith("{") and json.loads(out).get("target") == "2026-12-15"
           and kept(tools, "Tool") == date(2026, 12, 15), out)
        tool = row(tools, "Tool").get("id") or ""
        out = await mf.write_milestone("Tool", goal="g", project="tools")
        ck("(E) a change without target keeps it",
           out.startswith("{") and json.loads(out).get("target") == "2026-12-15", out)
        rows = json.loads(await mf.list_milestones(project="tools"))
        ck("(E) list_milestones gives it", rows[0].get("target") == "2026-12-15", rows)
        out = await mf.write_milestone("Tool", id=tool, target="2026-12-16", project="tools")
        ck("(E) a change by id", out.startswith("{") and json.loads(out).get("target") == "2026-12-16"
           and kept(tools, "Tool") == date(2026, 12, 16), out)
        store.create_ticket(tools, "tares", "Finished", "done", milestone=tool)
        rows = json.loads(await mf.list_milestones(project="tools"))
        ck("(E) a finished milestone's short row keeps it",
           rows[0].get("finished") and rows[0].get("target") == "2026-12-16", rows)
        out = await mf.write_milestone("Tool", id=tool, target="", project="tools")
        ck('(E) target "" clears it', out.startswith("{") and json.loads(out).get("target") is None
           and kept(tools, "Tool") is None, out)
        rows = json.loads(await mf.list_milestones(project="tools", detail="full"))
        ck("(E) none is listed as null", "target" in rows[0] and rows[0]["target"] is None, rows)
        out = await mf.write_milestone("Tool", target="soon", project="tools")
        ck("(E) a bad date is said", out.startswith("error 400") and "YYYY-MM-DD" in out, out)
        out = await mf.write_milestone("Alpha", target="2027-05-01", project=inv)
        ck("(E) a Linear milestone: 409, set it there", out.startswith("error 409")
           and "Alpha lives in Linear: set its date there" in out, out)
        rows = {x["name"]: x["target"] for x in json.loads(await mf.list_milestones(project=inv))}
        ck("(E) a tracker's dates are listed", rows.get("Alpha") == "2026-12-11", rows)
        await cx.aclose()
    return {"plain": plain, "inv": inv, "gh": gh}


def downgrade_to_before_the_column():
    """The store as Tares 2.0.1 leaves it: the same milestones, no `target` column."""
    st = Store(os.environ["TARES_HOME"])
    with st.sessions_db.begin() as conn:
        cfg = st.sessions_db._config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0002_rc1_stores")
    cols = {c["name"] for c in inspect(st.sessions_db.engine).get_columns("milestones")}
    st.close()
    return cols


async def upgraded_run(ids: dict):
    print("== (F) a store from before the column ==")
    cols = downgrade_to_before_the_column()
    ck("(F) before the upgrade the milestones have no target column",
       "name" in cols and "target" not in cols, sorted(cols))
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store
    async with app.router.lifespan_context(app):
        cx = client(app)
        inv, gh, plain = ids["inv"], ids["gh"], ids["plain"]
        before = {**dates(store, inv), **{f"gh {k}": v for k, v in dates(store, gh).items()}}
        ck("(F) after it every milestone is there with no date",
           {"Alpha", "Gamma", "gh Launch", "gh Beta"} <= set(before) and set(before.values()) == {None}, before)
        await integration_sync.sync_once(store)
        got = dates(store, inv)
        ck("(F) the next sync fills the Linear dates",
           got.get("Alpha") == date(2026, 12, 11) and got.get("Gamma") == date(2027, 1, 1)
           and got.get("Local") is None, got)
        got = dates(store, gh)
        ck("(F) and the GitHub ones", got.get("Launch") == date(2026, 12, 4)
           and got.get("Beta") == date(2026, 12, 16) and got.get("Local") is None, got)
        ck("(F) a milestone nobody dated stays empty",
           set(dates(store, plain).values()) == {None}, dates(store, plain))

        print("== (G) the tracker unlinked ==")
        for uid, path, name, day in ((inv, "linear", "Alpha", date(2026, 12, 11)),
                                     (gh, "github", "Launch", date(2026, 12, 4))):
            r = await cx.delete(f"/api/projects/{uid}/{path}")
            x = store.get_milestone(uid, name)
            ck(f"(G) {path}: the milestone is a Tares one and keeps its date",
               r.status_code == 200 and x["owner"] == "tares" and x["target"] == day, (r.text, x))
            r = await cx.put(f"/api/projects/{uid}/milestones/{x['id']}", json={"target": "2027-06-01"})
            ck(f"(G) {path}: and takes a new one", r.status_code == 200
               and r.json()["target"] == "2027-06-01", r.text)
        await cx.aclose()


async def main():
    check_reading()
    ids = await first_run()
    await upgraded_run(ids)


if __name__ == "__main__":
    asyncio.run(main())
    print(f"\n{P} passed, {F} failed")
    sys.exit(1 if F else 0)
