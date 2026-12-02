"""Morning status (TR-825): the standup, sent by the cell on weekday mornings.

The schedule from an injected clock: only on, only weekdays in the cell's zone, inside the window
after the set time, and once a day even if the send fails; Monday's report covers the weekend; the
date is recorded before anything is sent; a time zone moves the day. The save route is admin-only
and validates the time, the zone and that an enabled report can go somewhere; it never takes the
timer's dates from a request. "Send one now" leaves today's date alone. Slack and email each failing
alone does not stop the other. The token goes in the Authorization header and nowhere else. Private
projects are left out of a report meant for a shared place. No real Slack or mail service is called.

Every send is kept (TR-1858): one row of `standup_sends` each, by the timer or by "Send one now" and
whom, with the range, where it went, what failed and the markdown; a report that could not be put
together is kept with its reason. "Last sent ..." is the newest row's. The Crew page's Standup tab
reads the settings (GET /api/factory/crew/standup) and the rows (GET /api/factory/crew/standup/sends,
20 a page, newest first) for an admin only; Settings no longer has them.

Run: .venv/bin/python tests/test_morning_status.py
"""
import asyncio
import contextlib
import io
import json
import os
import sys
import tempfile
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="tares-morning-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-morning-status"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"
for _k in ("TARES_WORKSPACE_API_URL", "TARES_SLACK_BOT_TOKEN", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
    os.environ.pop(_k, None)

import httpx

from tares import morning_status as ms
from tares.store import Store

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


# 2026-11-09 is a Monday; 09:00 Berlin is 08:00 UTC in November.
def utc(day, h, m=0):
    return datetime(2026, 11, day, h, m, tzinfo=timezone.utc)


CFG = {**ms.DEFAULTS, "enabled": True, "time": "09:00", "timezone": "Europe/Berlin",
       "to_slack": True, "channel": "C1"}


def schedule():
    print("== the schedule ==")
    ck("off never sends", not ms.due({**CFG, "enabled": False}, utc(9, 8)))
    ck("a weekday, at the set time", ms.due(CFG, utc(10, 8)))
    ck("the minute before is not due", not ms.due(CFG, utc(10, 7, 59)))
    ck("inside the window a restart still sends", ms.due(CFG, utc(10, 8, 30)))
    ck("past the window it does not", not ms.due(CFG, utc(10, 10, 0)))
    ck("a restart at 17:00 does not send", not ms.due(CFG, utc(10, 16)))
    ck("Saturday does not", not ms.due(CFG, utc(7, 8)))
    ck("Sunday does not", not ms.due(CFG, utc(8, 8)))
    ck("sent today means not again", not ms.due({**CFG, "last_sent_date": "2026-11-10"}, utc(10, 8)))
    ck("sent yesterday is not today", ms.due({**CFG, "last_sent_date": "2026-11-09"}, utc(10, 8)))
    ny = {**CFG, "timezone": "America/New_York"}
    ck("the time zone moves the moment", not ms.due(ny, utc(10, 8)) and ms.due(ny, utc(10, 14)))
    tokyo = {**CFG, "timezone": "Asia/Tokyo"}
    ck("the zone's own day counts: Friday evening UTC is Saturday in Tokyo",
       not ms.due(tokyo, utc(6, 23, 30)) and ms.due(tokyo, utc(6, 0, 30)))
    since, until = ms.report_range(CFG, utc(9, 8))
    ck("Monday's range is 72 hours", (until - since).total_seconds() == 72 * 3600, (since, until))
    since, until = ms.report_range(CFG, utc(10, 8))
    ck("any other day's range is 24 hours", (until - since).total_seconds() == 24 * 3600, (since, until))
    ck("the range is in the cell's zone", until.tzinfo is not None and until.hour == 9, until)
    r = {"projects": [{"needs_you": [1, 2]}], "quiet": [{"needs_you": 1}]}
    ck("the top line counts the whole team", ms.top_line(r) == "3 things are waiting for you.", ms.top_line(r))
    ck("one thing", ms.top_line({"projects": [{"needs_you": [1]}], "quiet": []}) == "1 thing is waiting for you.")
    ck("nothing", ms.top_line({"projects": [], "quiet": []}) == "Nothing is waiting for you.")
    p = ms.plain_text("# Crew standup\n\n**Done**\n- [T1](https://x/1) a title\n")
    ck("an email is plain text", p == "Crew standup\n\nDone\n- T1 (https://x/1) a title\n", p)


def fakes(calls, slack=None, email=None, summary=None):
    report = {"since": None, "until": None, "projects": [], "quiet": []}

    async def post_slack(channel, text, title):
        calls.append(("slack", channel, text, title))
        if slack:
            raise RuntimeError(slack)

    async def post_email(subject, text, recipients):
        calls.append(("email", subject, text, recipients))
        if email:
            raise email

    async def summarise(_report, _timeout):
        calls.append(("summarise",))
        if summary:
            raise summary
        return None, "no model"

    def report_fn(since, until):
        calls.append(("report", since, until))
        return {**report, "since": since, "until": until}

    return dict(report=report_fn, summarise=summarise, post_slack=post_slack, post_email=post_email,
                slack_connected=lambda: True)


def store_with_people():
    s = Store(os.path.join(tempfile.mkdtemp(prefix="tares-morning-store-"), "s"))
    s.create_person("Alex", "alex@example.com")
    s.create_person("Kim", "Kim@example.com")
    return s


def set_cfg(store, **over):
    store.set_setting(ms.SETTING_KEY, json.dumps({**ms.DEFAULTS, **CFG, **over}))


async def timer():
    print("== the timer ==")
    store = store_with_people()
    calls = []
    m = ms.MorningStatus(store, **fakes(calls))
    set_cfg(store, to_email=False)
    sent = await m.tick(utc(10, 8, 1))
    ck("it sends when due", sent is True and len([c for c in calls if c[0] == "slack"]) == 1, calls)
    ck("the date is saved", ms.load(store)["last_sent_date"] == "2026-11-10", ms.load(store))
    ck("a second tick sends nothing", (await m.tick(utc(10, 8, 2))) is False)
    ck("still only one post", len([c for c in calls if c[0] == "slack"]) == 1)
    rows = store.standup_sends()
    ck("the send is kept, once", len(rows) == 1, rows)
    row = rows[0]
    ck("kept: by the timer, at the tick, with no person",
       row["trigger"] == "timer" and row["person_id"] is None and row["sent_at"] == utc(10, 8, 1), row)
    ck("kept: the range it covers", row["until"] == utc(10, 8, 1) and row["since"] == utc(9, 8, 1), row)
    ck("kept: where it went and nothing failed",
       row["slack_channel"] == "C1" and row["email_to"] == [] and row["failures"] == [], row)
    posted = next(c for c in calls if c[0] == "slack")[2]
    ck("kept: the text exactly as sent, top line included",
       row["text"] == posted and row["text"].startswith("Nothing is waiting for you.") and row["reason"] is None, row)
    ck("the last result is the newest row's", m.page()["last_result"] == "Last sent Tuesday 09:01 to Slack.",
       m.page())
    ck("the last result is not kept in the setting", "last_result" not in json.loads(store.get_setting(ms.SETTING_KEY)))
    # the date goes in before anything is sent, so a crash mid-send cannot send it twice
    calls2 = []

    async def boom(*a):
        calls2.append("post")
        raise SystemExit("the process died")

    m2 = ms.MorningStatus(store_with_people(), **{**fakes([]), "post_slack": boom})
    set_cfg(m2.store, to_email=False)
    try:
        await m2.tick(utc(10, 8, 1))
    except SystemExit:
        pass
    ck("the date is recorded before the send", ms.load(m2.store)["last_sent_date"] == "2026-11-10"
       and (await m2.tick(utc(10, 8, 5))) is False, ms.load(m2.store))
    # Monday's report reaches back over the weekend
    calls3 = []
    m3 = ms.MorningStatus(store_with_people(), **fakes(calls3))
    set_cfg(m3.store, to_email=False)
    await m3.tick(utc(9, 8))
    _, since, until = next(c for c in calls3 if c[0] == "report")
    ck("Monday's report covers 72 hours", (until - since).total_seconds() == 72 * 3600, (since, until))
    # send now leaves the scheduled day alone
    calls4 = []
    m4 = ms.MorningStatus(store_with_people(), **fakes(calls4), clock=lambda: utc(10, 8, 5))
    set_cfg(m4.store, to_email=False)
    pid = m4.store.list_people()[0]["id"]
    r = await m4.send_now(pid)
    ck("send now sends", r["ok"] is True and any(c[0] == "slack" for c in calls4), r)
    kept = m4.store.standup_sends()
    ck("send now is kept with who pressed it", len(kept) == 1 and kept[0]["trigger"] == "now"
       and kept[0]["person_id"] == pid and kept[0]["person_name"], kept)
    ck("send now does not touch the scheduled date", ms.load(m4.store)["last_sent_date"] == "", ms.load(m4.store))
    ck("so the scheduled one still goes", (await m4.tick(utc(10, 8, 6))) is True)
    # the facts stand alone when the summary fails
    calls5 = []
    m5 = ms.MorningStatus(store_with_people(), **fakes(calls5, summary=RuntimeError("no model")), clock=lambda: utc(10, 8, 5))
    set_cfg(m5.store, to_email=False)
    r = await m5.send_now()
    ck("a failing summary still sends the facts", r["ok"] is True and any(c[0] == "slack" for c in calls5), r)
    # a report that could not be put together is kept too, with no text and the reason
    calls6 = []

    def broken(since, until):
        raise RuntimeError("the store is down")

    m6 = ms.MorningStatus(store_with_people(), **{**fakes(calls6), "report": broken}, clock=lambda: utc(10, 8, 5))
    set_cfg(m6.store, to_email=False)
    r = await m6.send_now()
    kept = m6.store.standup_sends()
    ck("a report that could not be put together: not sent, and said so",
       r["ok"] is False and r["result"] == "Not sent Tuesday 09:05. The report could not be put together.", r)
    ck("it is kept with no text and the reason", len(kept) == 1 and kept[0]["text"] is None
       and kept[0]["reason"] == "The report could not be put together.", kept)
    ck("and nothing was posted", not any(c[0] == "slack" for c in calls6), calls6)
    ck("its page says it", m6.page()["last_result"] == r["result"], m6.page())


async def upgrade_line():
    print("== a cell from before sends were kept (TR-1858 review) ==")
    store = store_with_people()
    old = "Last sent Monday 09:00 to Slack."
    store.set_setting(ms.SETTING_KEY, json.dumps({**ms.DEFAULTS, **CFG, "to_email": False, "last_result": old}))
    calls = []
    m = ms.MorningStatus(store, **fakes(calls), clock=lambda: utc(10, 8, 5))
    ck("no send kept yet: the line the setting held is shown", m.page()["last_result"] == old, m.page())
    ck("the settings read leave it out", "last_result" not in ms.load(store), ms.load(store))
    m.save({"time": "09:30"})
    ck("a save keeps the old line while no send is kept", m.page()["last_result"] == old
       and json.loads(store.get_setting(ms.SETTING_KEY)).get("last_result") == old, store.get_setting(ms.SETTING_KEY))
    m.save({"time": "09:00"})
    r = await m.send_now()
    ck("after the first kept send, the row's line", m.page()["last_result"] == r["result"] != old, m.page())
    ck("and the old line is gone from the setting", "last_result" not in json.loads(store.get_setting(ms.SETTING_KEY)),
       store.get_setting(ms.SETTING_KEY))
    ck("the rest of the setting stays", ms.load(store)["channel"] == "C1" and ms.load(store)["timezone"] == "Europe/Berlin",
       ms.load(store))
    # the timer's claim of the day keeps the line too, until its send is kept
    store2 = store_with_people()
    store2.set_setting(ms.SETTING_KEY, json.dumps({**ms.DEFAULTS, **CFG, "to_email": False, "last_result": old}))
    m2 = ms.MorningStatus(store2, **fakes([]))
    seen = []
    real_add = store2.add_standup_send

    def add_after_claim(row):
        seen.append(json.loads(store2.get_setting(ms.SETTING_KEY)).get("last_result"))
        return real_add(row)
    store2.add_standup_send = add_after_claim
    await m2.tick(utc(10, 8, 1))
    ck("the timer's claim keeps the old line until the send is kept", seen == [old]
       and "last_result" not in json.loads(store2.get_setting(ms.SETTING_KEY)), (seen, store2.get_setting(ms.SETTING_KEY)))
    # a send whose row cannot be kept: its line goes into the setting, and the page says it over older rows
    def broken_add(row):
        raise RuntimeError("the store is down")
    store2.add_standup_send = broken_add
    m2.clock = lambda: utc(11, 8, 5)
    r2 = await m2.send_now()
    ck("a send that was not kept: the page shows its line, not the older kept one",
       m2.page()["last_result"] == r2["result"] and r2["result"].startswith("Last sent Wednesday 09:05")
       and json.loads(store2.get_setting(ms.SETTING_KEY)).get("last_result") == r2["result"], (m2.page(), r2))
    store2.add_standup_send = real_add
    m2.clock = lambda: utc(12, 8, 5)
    r3 = await m2.send_now()
    ck("the next kept send takes over, and the line leaves the setting", m2.page()["last_result"] == r3["result"]
       and "last_result" not in json.loads(store2.get_setting(ms.SETTING_KEY)), store2.get_setting(ms.SETTING_KEY))
    # neither the row nor its line can be kept: the send went out, and still answers what it did
    real_set = store2.set_setting

    def broken_set(*a, **kw):
        raise RuntimeError("the settings are down too")
    store2.add_standup_send, store2.set_setting = broken_add, broken_set
    m2.clock = lambda: utc(13, 8, 5)
    try:
        r4 = await m2.send_now()
        ck("the row and the setting both fail: the send still answers with its result line",
           r4["ok"] is True and r4["result"].startswith("Last sent Friday 09:05"), r4)
    except Exception as e:  # noqa: BLE001
        ck("the row and the setting both fail: the send still answers with its result line", False, repr(e))
    # the row is kept but the old line cannot be cleared from the setting: the send answers all the same
    store2.add_standup_send = real_add
    store2.set_setting = real_set
    store2.set_setting(ms.SETTING_KEY, json.dumps({**json.loads(store2.get_setting(ms.SETTING_KEY)), "last_result": old}))
    store2.set_setting = broken_set
    m2.clock = lambda: utc(14, 8, 5)
    try:
        r5 = await m2.send_now()
        ck("a kept send whose old line cannot be cleared still answers", r5["ok"] is True and r5["result"].startswith("Last sent"), r5)
    except Exception as e:  # noqa: BLE001
        ck("a kept send whose old line cannot be cleared still answers", False, repr(e))
    store2.set_setting = real_set
    try:
        store.add_standup_send({"id": "x", "sent_at": None, "trigger": "timer"})
        ck("a send with no time is refused", False)
    except ValueError:
        ck("a send with no time is refused", True)
    row = {"failures": [{"to": "slack", "error": "channel_not_found"}, {"to": "email", "error": "down"}]}
    ck("one wording for a failure, in the list and the line",
       [ms.failure_words(f) for f in row["failures"]] == ["Slack failed: channel_not_found", "Email failed: down"]
       and ms.failed_text(row) == "Slack failed: channel_not_found. Email failed: down.", ms.failed_text(row))


async def destinations():
    print("== each destination fails alone ==")
    os.environ["TARES_WORKSPACE_API_URL"] = "https://console.example.com/api/workspaces/demo"
    try:
        store = store_with_people()
        calls = []
        m = ms.MorningStatus(store, **fakes(calls, slack="channel_not_found"), clock=lambda: utc(10, 8, 5))
        set_cfg(store, to_email=True, recipients=["ALEX@example.com", "kim@example.com"])
        r = await m.send_now()
        ck("Slack failing: the email still goes", r["ok"] is True and any(c[0] == "email" for c in calls), r)
        ck("the result names what failed", "Slack failed: channel_not_found" in r["result"] and "to 2 people" in r["result"], r)
        ck("the recipients keep the address the people list holds",
           next(c for c in calls if c[0] == "email")[3] == ["alex@example.com", "kim@example.com"], calls)
        row = store.standup_sends()[0]
        ids = {p["email"].lower(): p["id"] for p in store.list_people() if p.get("email")}
        ck("kept: the email recipients, person and address as sent",
           row["email_to"] == [{"person_id": ids["alex@example.com"], "email": "alex@example.com"},
                               {"person_id": ids["kim@example.com"], "email": "kim@example.com"}], row)
        ck("kept: what failed, per destination, with the error line",
           row["failures"] == [{"to": "slack", "error": "channel_not_found"}], row)
        calls2 = []
        store2 = store_with_people()
        m2 = ms.MorningStatus(store2, **fakes(calls2, email=ms.EmailFailed("the mail service did not accept it")),
                              clock=lambda: utc(10, 8, 5))
        set_cfg(store2, to_email=True, recipients=["alex@example.com"])
        r = await m2.send_now()
        ck("Email failing: Slack still goes", r["ok"] is True and any(c[0] == "slack" for c in calls2), r)
        ck("the result names the email failure", "Email failed: the mail service did not accept it" in r["result"], r)
        calls3 = []
        store3 = store_with_people()
        m3 = ms.MorningStatus(store3, **fakes(calls3, slack="down", email=ms.EmailFailed("down")),
                              clock=lambda: utc(10, 8, 5))
        set_cfg(store3, to_email=True, recipients=["alex@example.com"])
        r = await m3.send_now()
        ck("both failing: said so, and not sent", r["ok"] is False and r["result"].startswith("Not sent Tuesday 09:05."), r)
        ck("the last result is what the page shows", m3.page()["last_result"] == r["result"], m3.page())
        ck("kept: both failures", [f["to"] for f in store3.standup_sends()[0]["failures"]] == ["slack", "email"],
           store3.standup_sends())
        # a person removed since the save does not make the whole email refused
        store4 = store_with_people()
        calls4 = []
        m4 = ms.MorningStatus(store4, **fakes(calls4), clock=lambda: utc(10, 8, 5))
        set_cfg(store4, to_email=True, recipients=["alex@example.com", "gone@example.com"])
        r = await m4.send_now()
        ck("someone removed since the save is left out", next(c for c in calls4 if c[0] == "email")[3] == ["alex@example.com"], calls4)
    finally:
        os.environ.pop("TARES_WORKSPACE_API_URL", None)


async def the_token():
    print("== the token goes in the header and nowhere else ==")
    os.environ["TARES_WORKSPACE_API_URL"] = "https://console.example.com/api/workspaces/demo"
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        return httpx.Response(200, json={"accepted": True, "sent": 1})

    real = httpx.AsyncClient
    ms.httpx.AsyncClient = lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    try:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            await ms.post_email("Morning status", "body", ["alex@example.com"])
        req = seen[-1]
        ck("the address is the workspace API plus /status-email",
           str(req.url) == "https://console.example.com/api/workspaces/demo/status-email", str(req.url))
        ck("the cell's own token as Bearer", req.headers["authorization"] == f"Bearer {TOKEN}", req.headers)
        ck("the token is not in the body", TOKEN not in req.content.decode(), req.content)
        ck("nothing printed carries the token", TOKEN not in out.getvalue(), out.getvalue())

        def echoes(_req):
            return httpx.Response(500, json={"detail": f"bad token {TOKEN} here"})

        ms.httpx.AsyncClient = lambda **kw: real(transport=httpx.MockTransport(echoes), **kw)
        try:
            await ms.post_email("s", "t", ["a@example.com"])
            ck("a refusal raises", False)
        except ms.EmailFailed as e:
            ck("even an answer that repeats the token does not reach the message", TOKEN not in str(e), str(e))

        def no(_req):
            return httpx.Response(401, json={"detail": "nope"})

        ms.httpx.AsyncClient = lambda **kw: real(transport=httpx.MockTransport(no), **kw)
        try:
            await ms.post_email("s", "t", ["a@example.com"])
            ck("a 401 raises", False)
        except ms.EmailFailed as e:
            ck("a refused key is worded for a person", "key" in str(e) and TOKEN not in str(e), str(e))

        def down(_req):
            raise httpx.ConnectError(f"could not connect with {TOKEN}")

        ms.httpx.AsyncClient = lambda **kw: real(transport=httpx.MockTransport(down), **kw)
        store = store_with_people()

        async def nothing(_r, _t):
            return None, None

        async def no_slack(*a):
            return None

        m = ms.MorningStatus(store, report=lambda s, u: {"since": s, "until": u, "projects": [], "quiet": []},
                             summarise=nothing, post_slack=no_slack, slack_connected=lambda: False,
                             clock=lambda: utc(10, 8, 5))
        set_cfg(store, to_slack=False, channel="", to_email=True, recipients=["alex@example.com"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            r = await m.send_now()
        ck("a network failure names no token in the result", TOKEN not in json.dumps(r), r)
        ck("nor in what is logged", TOKEN not in out.getvalue(), out.getvalue())
        ck("nor in the kept send", TOKEN not in json.dumps(store.standup_sends(), default=str), store.standup_sends())
    finally:
        ms.httpx.AsyncClient = real
        os.environ.pop("TARES_WORKSPACE_API_URL", None)


async def routes():
    print("== the routes ==")
    from tares.daemon import make_app
    app = make_app()
    calls = []
    store = app.state.store
    store.create_person("Alex", "alex@example.com")
    m = app.state.morning
    for k, v in fakes(calls).items():
        if k != "report":
            setattr(m, k, v)
    m.clock = lambda: utc(10, 8, 5)
    async with app.router.lifespan_context(app):
        admin = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                  headers={"Authorization": f"Bearer {TOKEN}"})
        anon = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")
        r = await admin.get("/api/factory/settings")
        ck("Settings no longer has Morning status", r.status_code == 200 and "morning" not in r.json(), r.text)
        r = await admin.get("/api/factory/crew/standup")
        ck("the Standup tab says it is off", r.status_code == 200 and r.json()["morning"]["enabled"] is False, r.text)
        ck("self-hosted: email is not available", r.json()["morning"]["email_available"] is False, r.text)
        ck("nothing sent yet: no last result", r.json()["morning"]["last_result"] == "", r.text)
        ck("the Standup tab says whether Slack can be picked", r.json()["slack_connected"] is True, r.text)
        r = await admin.get("/api/factory/crew/standup/sends")
        ck("no standup sent yet", r.status_code == 200 and r.json() == {"sends": [], "next_before": None}, r.text)
        put = lambda **b: admin.put("/api/factory/settings/morning", json=b)
        good = {"enabled": True, "to_slack": True, "to_email": False, "channel": "C1", "time": "09:00",
                "timezone": "Europe/Berlin", "recipients": []}
        r = await anon.put("/api/factory/settings/morning", json=good)
        ck("no key: refused", r.status_code == 401, r.status_code)
        key = (await admin.post("/api/keys", json={"name": "reader", "scopes": ["read"]})).json()["secret"]
        ro = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                               headers={"Authorization": f"Bearer {key}"})
        ck("a read key cannot save", (await ro.put("/api/factory/settings/morning", json=good)).status_code == 403)
        ck("a read key cannot send", (await ro.post("/api/factory/settings/morning/send")).status_code == 403)
        ck("a read key cannot read the Standup tab", (await ro.get("/api/factory/crew/standup")).status_code == 403)
        ck("a read key cannot read the standups sent", (await ro.get("/api/factory/crew/standup/sends")).status_code == 403)
        ck("no key: the standups sent refused", (await anon.get("/api/factory/crew/standup/sends")).status_code == 401)
        wr = (await admin.post("/api/keys", json={"name": "writer", "scopes": ["ingest"]})).json()["secret"]
        wc = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                               headers={"Authorization": f"Bearer {wr}"})
        ck("a writing key is not an admin either", (await wc.put("/api/factory/settings/morning", json=good)).status_code == 403)
        ck("nor reads the standups sent", (await wc.get("/api/factory/crew/standup/sends")).status_code == 403)
        for label, body, needle in [
            ("a bad time", {**good, "time": "9am"}, "time"),
            ("an hour out of range", {**good, "time": "25:00"}, "time"),
            ("a bad time zone", {**good, "timezone": "Mars/Base"}, "time zone"),
            ("no destination", {**good, "to_slack": False}, "where"),
            ("no channel", {**good, "channel": ""}, "channel"),
            ("email where it is not available", {**good, "to_slack": False, "to_email": True, "recipients": ["alex@example.com"]}, "not available"),
            ("a non-boolean flag", {**good, "enabled": "yes"}, "true or false"),
        ]:
            r = await put(**body)
            ck(f"refused: {label}", r.status_code == 400 and needle in r.json()["detail"], r.text)
        r = await put(**good)
        ck("a good save", r.status_code == 200 and r.json()["enabled"] is True, r.text)
        r = await put(**{**good, "last_sent_date": "2026-11-10", "last_result": "forged"})
        ck("the dates are the timer's, not the request's",
           ms.load(store)["last_sent_date"] == "" and "last_result" not in json.loads(store.get_setting(ms.SETTING_KEY)),
           ms.load(store))
        m.slack_connected = lambda: False
        r = await put(**good)
        ck("Slack gone: not usable", r.status_code == 400 and "Slack is not connected" in r.json()["detail"], r.text)
        m.slack_connected = lambda: True
        r = await put(**{**good, "enabled": False, "to_slack": False, "channel": ""})
        ck("off can be saved with nowhere to send", r.status_code == 200, r.text)
        r = await admin.post("/api/factory/settings/morning/send")
        ck("send now with nowhere to send is refused", r.status_code == 400, r.text)
        await put(**good)
        os.environ["TARES_WORKSPACE_API_URL"] = "https://console.example.com/api/workspaces/demo"
        try:
            r = await put(**{**good, "to_slack": False, "channel": "", "to_email": True, "recipients": ["ALEX@example.com"]})
            ck("email only on a cloud cell, Slack unconnected", r.status_code == 200 and r.json()["recipients"] == ["alex@example.com"], r.text)
            r = await put(**{**good, "to_slack": False, "channel": "", "to_email": True, "recipients": ["stranger@example.com"]})
            ck("a recipient not on the cell is refused", r.status_code == 400 and "stranger" in r.json()["detail"], r.text)
            r = await put(**{**good, "to_slack": False, "channel": "", "to_email": True, "recipients": []})
            ck("email with nobody picked is refused", r.status_code == 400, r.text)
            ck("the page says email is available", (await admin.get("/api/factory/crew/standup")).json()["morning"]["email_available"] is True)
        finally:
            os.environ.pop("TARES_WORKSPACE_API_URL", None)
        await put(**good)
        r = await admin.post("/api/factory/settings/morning/send")
        ck("send now answers the result line", r.status_code == 200 and r.json()["ok"] is True and "Last sent Tuesday" in r.json()["result"], r.text)
        ck("the page shows the last result", (await admin.get("/api/factory/crew/standup")).json()["morning"]["last_result"].startswith("Last sent Tuesday"))
        got = (await admin.get("/api/factory/crew/standup/sends")).json()
        one = got["sends"][0] if got["sends"] else {}
        ck("the standups sent list it", len(got["sends"]) == 1 and got["next_before"] is None, got)
        ck("as sent with Send one now, by the cell's own credential (no person)",
           one.get("started_by") == "now" and one.get("how") == "Send one now", one)
        ck("where it went, what failed and its text", one.get("where") == ["Slack, channel C1"] and one.get("failed") == []
           and one.get("ok") is True and (one.get("text") or "").startswith("Nothing is waiting"), one)
        # pages of 20, newest first, by when it went and then the id
        base = utc(1, 8)
        for i in range(24):
            store.add_standup_send({"id": f"z{i:02d}", "sent_at": base.replace(minute=i // 2), "trigger": "timer",
                                    "slack_channel": "C1", "text": f"report {i}"})
        page1 = (await admin.get("/api/factory/crew/standup/sends")).json()
        ck("a page is 20", len(page1["sends"]) == 20 and page1["next_before"], page1.get("next_before"))
        ck("the cursor is UTC with Z, no '+' to lose in an address", "+" not in page1["next_before"]
           and page1["next_before"].split("|")[0].endswith("Z"), page1["next_before"])
        ck("newest first", page1["sends"][0]["id"] == one.get("id") and page1["sends"][1]["id"] == "z23", [x["id"] for x in page1["sends"][:3]])
        page2 = (await admin.get("/api/factory/crew/standup/sends", params={"before": page1["next_before"]})).json()
        seen = [x["id"] for x in page1["sends"] + page2["sends"]]
        ck("Show older reads the rest, none twice", len(page2["sends"]) == 5 and page2["next_before"] is None
           and len(set(seen)) == 25 and seen[-1] == "z00", seen)
        ck("two sends at one time come in id order, newest id first",
           seen.index("z23") < seen.index("z22"), seen)
        store.add_standup_send({"id": "zfail", "sent_at": utc(1, 7), "trigger": "timer", "slack_channel": "C1",
                                "failures": [{"to": "slack", "error": "not_in_channel"}], "text": "x"})
        rows = (await admin.get("/api/factory/crew/standup/sends", params={"before": page1["next_before"]})).json()["sends"]
        fail_row = next(x for x in rows if x["id"] == "zfail")
        kept = next(x for x in store.standup_sends(limit=100) if x["id"] == "zfail")
        ck("the list says a failure as the Last sent line does", fail_row["failed"] == ["Slack failed: not_in_channel"]
           and ms.result_line(kept, "") .endswith(" " + fail_row["failed"][0] + "."), (fail_row, ms.result_line(kept, "")))
        old_form = page1["next_before"].replace("Z|", "+00:00|")
        z_ids = [x["id"] for x in (await admin.get("/api/factory/crew/standup/sends", params={"before": page1["next_before"]})).json()["sends"]]
        o_ids = [x["id"] for x in (await admin.get("/api/factory/crew/standup/sends", params={"before": old_form})).json()["sends"]]
        ck("a cursor with +00:00 reads the same page as one with Z", z_ids == o_ids and z_ids, (z_ids, o_ids))
        ck("a before that is no place is refused", (await admin.get("/api/factory/crew/standup/sends", params={"before": "nope|x"})).status_code == 400)

        # a real standup report: a private project stays out of it
        px = (await admin.post("/api/projects", json={"template": "custom", "name": "open-project", "objects": [], "goal": "g", "kind": "software_factory"})).json()["id"]
        sx = (await admin.post("/api/projects", json={"template": "custom", "name": "secret-project", "objects": [], "goal": "g", "kind": "software_factory"})).json()["id"]
        store.set_project_scope(sx, "private")
        hidden = {p["id"] for p in store.private_projects()}
        ck("the report's hide set holds the private project", sx in hidden and px not in hidden, hidden)
        since, until = ms.report_range(CFG, utc(10, 8))
        report = await asyncio.to_thread(m.report, since, until)
        names = [p["name"] for p in report["projects"]] + [q["name"] for q in report["quiet"]]
        ck("a private project is not in the report", "secret-project" not in names, names)
        await admin.aclose(); await anon.aclose(); await ro.aclose(); await wc.aclose()


async def main():
    schedule()
    await timer()
    await upgrade_line()
    await destinations()
    await the_token()
    await routes()


asyncio.run(main())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
