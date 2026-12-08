"""The cell's routes for a crew on GitHub Copilot CLI (TR-1885): its account's quota and its stations' record.

The mapping itself (readings, thresholds, facts to lines) is tests/test_copilot_record.py; here the daemon's own
routes are asked, with its own store.

  a. PUT /api/crew/copilot-limits keeps a reading, and GET /api/crew/pace?runtime=github_copilot is worked out
     from it and from nothing else; who may send one
  b. POST /ingest/github_copilot stores what a crew's recorder posts; a repeat adds nothing; who may post

Run: python tests/test_copilot_usage.py
"""
import asyncio
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SCRATCH = Path(tempfile.mkdtemp(prefix="tares-copilot-usage-"))
for _k in [k for k in os.environ if k.startswith(("TARES", "FACTORY", "FAKE_CLAUDE", "CLAUDE_PLUGIN_OPTION_"))]:
    del os.environ[_k]
os.environ.pop("TARESD_URL", None)
os.environ.update(
    HOME=str(SCRATCH / "home"), USERPROFILE=str(SCRATCH / "home"),
    PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring", TARES_HOME=str(SCRATCH / "tares-home"),
    TARES_CATALOG=str(SCRATCH / "none.yaml"),
    TARES_OTLP_GRPC_PORT="off", TARES_AUTH_TOKEN="root-token-copilot-usage",
)
(SCRATCH / "home").mkdir()
ROOT_TOKEN = os.environ["TARES_AUTH_TOKEN"]

sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from tares import copilot_usage as cu  # noqa: E402
from tares import factory  # noqa: E402

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def has(got, want):
    return all(got.get(k) == v for k, v in want.items())


def quota(left, resets, **more):
    return {"premium_interactions": {"entitlementRequests": 300, "usedRequests": round(3 * (100 - left)),
                                     "remainingPercentage": left, "overage": 0, "isUnlimitedEntitlement": False,
                                     "usageAllowedWithExhaustedQuota": False, "overageAllowedWithExhaustedQuota": False,
                                     "resetDate": resets.isoformat().replace("+00:00", "Z"), **more},
            "chat": {"entitlementRequests": -1, "usedRequests": 0, "remainingPercentage": 100.0, "isUnlimitedEntitlement": True}}


async def main():
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store
    hdr = {"Authorization": f"Bearer {ROOT_TOKEN}"}
    PACE = {"runtime": "github_copilot"}
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", headers=hdr) as root:
            print("a. the quota and the pace")
            await root.put("/api/crew/settings", json={"pace": True})
            now = datetime.now(timezone.utc)
            resets = now + timedelta(days=12)
            r = await root.get("/api/crew/pace", params=PACE)
            ck("before any reading a Copilot crew's pace is unknown, and says so",
               r.status_code == 200 and has(r.json(), {"on": True, "known": False, "level": 0, "reading": "none",
                                                       "source": "github_copilot", "read_at": None, "quotas": []})
               and "no reading of the Copilot account's quota has arrived" in r.json()["note"], r.text[:300])
            body = {"quota": {**quota(5.0, resets), "login": "pat", "premium_interactions": {
                **quota(5.0, resets)["premium_interactions"], "login": "pat", "email": "pat@example.com"}},
                    "taken_at": now.isoformat()}
            r = await root.put("/api/crew/copilot-limits", json=body)
            ck("a reading is taken, and the answer says how many quotas it holds and that it is kept",
               r.status_code == 200 and r.json() == {"quotas": 2, "kept": True}, r.text[:300])
            raw = store.get_setting(f"{cu.PLAN_SETTING}:local") or ""
            ck("what the cell keeps names nobody", "pat" not in raw and "example.com" not in raw and "premium_interactions" in raw, raw[:300])
            got = (await root.get("/api/crew/pace", params=PACE)).json()
            ck("the pace is worked out from it: slow at 95% of the premium requests, until the reset date",
               has(got, {"known": True, "level": 1, "state": "slow", "at_limit": False, "reading": "ok", "source": "github_copilot"})
               and [(x["kind"], x["percent"]) for x in got["limits"]] == [("copilot_premium", 95.0)]
               and got["until"] and "Copilot account's premium requests quota" in got["note"], got)
            ck("both quotas are shown, the unlimited one as never pacing",
               [(q["name"], q["paces"]) for q in got["quotas"]] == [("chat", False), ("premium_interactions", True)], got["quotas"])
            # each person's crews are paced by their own account's reading (review of #1135)
            ana = store.create_person("Ana Example", email="ana@example.test", via="admin")
            ben = store.create_person("Ben Example", email="ben@example.test", via="admin")
            keys = {}
            for who in (ana, ben):
                made = await root.post("/api/keys", json={"name": who["name"], "scopes": ["read", "ingest"], "person_id": who["id"]})
                keys[who["id"]] = {"Authorization": f"Bearer {made.json()['secret']}"}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as people:
                async def pace_of(who):
                    return (await people.get("/api/crew/pace", params=PACE, headers=keys[who["id"]])).json()
                got = await pace_of(ana)
                ck("a person whose crews sent no reading has none: another person's reading is not theirs",
                   has(got, {"known": False, "level": 0, "reading": "none", "read_at": None, "quotas": []}), got)
                r1 = await people.put("/api/crew/copilot-limits", json={"quota": quota(0.0, resets)}, headers=keys[ana["id"]])
                r2 = await people.put("/api/crew/copilot-limits", json={"quota": quota(70.0, resets)}, headers=keys[ben["id"]])
                a, b = await pace_of(ana), await pace_of(ben)
                ck("one person's used-up account holds their own crews, whoever sent a reading last",
                   r1.status_code == 200 and r2.status_code == 200
                   and has(a, {"known": True, "at_limit": True, "state": "limit", "reading": "ok"}), a)
                ck("and not the other person's, whose account has room",
                   has(b, {"known": True, "level": 0, "state": "ok", "at_limit": False, "reading": "ok"}), b)
                await people.put("/api/crew/copilot-limits", json={"quota": quota(0.0, resets)}, headers=keys[ben["id"]])
                await people.put("/api/crew/copilot-limits", json={"quota": quota(70.0, resets)}, headers=keys[ana["id"]])
                a, b = await pace_of(ana), await pace_of(ben)
                ck("each person's newer reading replaces their own alone",
                   has(a, {"known": True, "level": 0, "at_limit": False}) and has(b, {"known": True, "at_limit": True}), (a, b))
                # Two crews of one person's send the same account's quota, each as it last read it and each with how
                # long ago that was (`age_s`). The reading that was read last is the account's, whichever arrives
                # last (review of #1135).
                put = lambda who, left, age, when=resets: people.put(  # noqa: E731
                    "/api/crew/copilot-limits", json={"quota": quota(left, when), "age_s": age}, headers=keys[who["id"]])
                r1 = await put(ana, 0.0, 0)
                fresh_at = (await pace_of(ana))["read_at"]
                r2 = await put(ana, 70.0, 600)
                a = await pace_of(ana)
                ck("an older reading from another crew of the same person's does not reopen an account a newer one showed used up",
                   r1.status_code == 200 and r2.status_code == 200
                   and has(a, {"known": True, "at_limit": True, "state": "limit", "reading": "ok"}) and a["read_at"] == fresh_at, a)
                ck("the answer says whether the reading was kept", r1.json() == {"quotas": 2, "kept": True}
                   and r2.json() == {"quotas": 2, "kept": False}, (r1.text, r2.text))
                cy = store.create_person("Cy Example", email="cy@example.test", via="admin")
                made = await root.post("/api/keys", json={"name": "Cy", "scopes": ["read", "ingest"], "person_id": cy["id"]})
                keys[cy["id"]] = {"Authorization": f"Bearer {made.json()['secret']}"}
                kept = [(await put(cy, left, age)).json()["kept"]   # out of order: the one read 20 s ago is the newest
                        for left, age in ((40.0, 300), (0.0, 20), (10.0, 120), (55.0, 900))]
                c = await pace_of(cy)
                ck("readings that arrive out of order: the one that was read last is kept, wherever it came in the line",
                   kept == [True, True, False, False] and has(c, {"known": True, "at_limit": True, "state": "limit"})
                   and [x["percent"] for x in c["limits"]] == [100.0], (kept, c))
                await put(ben, 0.0, 0)
                await put(ben, 70.0, 5)
                b, a = await pace_of(ben), await pace_of(ana)
                ck("a few seconds are enough: the reading read 5 s ago does not replace the one read now",
                   has(b, {"known": True, "at_limit": True, "state": "limit"}), b)
                ck("one person's readings, old or new, never touch another person's",
                   has(a, {"known": True, "at_limit": True}) and a["read_at"] == fresh_at, a)
                after = now + timedelta(days=42)   # the quota was reset: the account reports all of the next period
                r = await put(ana, 100.0, 0, after)
                a = await pace_of(ana)
                ck("a reading that really is newer clears the limit after the reset",
                   r.json() == {"quotas": 2, "kept": True} and has(a, {"known": True, "level": 0, "state": "ok", "at_limit": False})
                   and a["read_at"] > fresh_at and [x["percent"] for x in a["limits"]] == [0.0], a)
                # Review of #1135, second round. Two crews of one person's read the quota within the same second:
                # their ages, cut to whole seconds, were both 0, so the cell dated both by their arrival and the
                # one that arrived last won, older or not.
                async def person(name):
                    one = store.create_person(f"{name} Example", email=f"{name.lower()}@example.test", via="admin")
                    made = await root.post("/api/keys", json={"name": name, "scopes": ["read", "ingest"], "person_id": one["id"]})
                    keys[one["id"]] = {"Authorization": f"Bearer {made.json()['secret']}"}
                    return one
                dee = await person("Dee")
                r1 = await put(dee, 0.0, 0.2)
                r2 = await put(dee, 70.0, 0.9)
                d = await pace_of(dee)
                ck("two readings less than a second apart: the older one, arriving second, does not reopen the account",
                   r1.json()["kept"] is True and r2.json()["kept"] is False
                   and has(d, {"known": True, "at_limit": True, "state": "limit", "reading": "ok"}), (r1.text, r2.text, d))
                eli = await person("Eli")
                r1 = await put(eli, 70.0, 0.45)
                r2 = await put(eli, 0.0, 0.05)
                r3 = await put(eli, 70.0, 0.5)   # the first one, sent again by its crew a round later
                e = await pace_of(eli)
                ck("and in the order they were read, the later one replaces the earlier, which sent again changes nothing",
                   [r.json()["kept"] for r in (r1, r2, r3)] == [True, True, False]
                   and has(e, {"known": True, "at_limit": True, "state": "limit"}), (r3.text, e))
                fay = await person("Fay")
                await put(fay, 0.0, 10)
                r2 = await put(fay, 70.0, 0)
                f = await pace_of(fay)
                ck("a reading read ten seconds later that shows room (the account was given more) does clear the limit",
                   r2.json()["kept"] is True and has(f, {"known": True, "at_limit": False, "state": "ok"}), (r2.text, f))
                # One reading's quotas are not all as old as each other: a station that just found the premium
                # requests used up still holds the chat quota it read ten minutes ago. Dated as a whole by its
                # oldest quota, that reading lost to another crew's, read ten seconds before it.
                gus = await person("Gus")
                parts = lambda who, left, ages: people.put(  # noqa: E731
                    "/api/crew/copilot-limits", headers=keys[who["id"]],
                    json={"quota": quota(left, resets), "ages": ages, "age_s": max(ages.values())})
                r1 = await parts(gus, 0.0, {"premium_interactions": 0.5, "chat": 600})
                r2 = await parts(gus, 70.0, {"premium_interactions": 10, "chat": 10})
                g = await pace_of(gus)
                kept_now = {q["name"]: q for q in cu.saved(store, gus["id"])["reading"]["quotas"]}
                ck("a fresh reading of the premium requests is not hidden by an old chat quota that came with it",
                   has(g, {"known": True, "at_limit": True, "state": "limit", "reading": "ok"})
                   and [x["percent"] for x in g["limits"]] == [100.0], g)
                ck("each quota is kept as it was read last: the premium requests of the first, the chat quota of the second",
                   r1.json()["kept"] is True and r2.json()["kept"] is True and kept_now["premium_interactions"]["remaining"] == 0.0
                   and cu._when(kept_now["premium_interactions"]["at"]) - cu._when(kept_now["chat"]["at"]) > timedelta(seconds=8), kept_now)
                r3 = await parts(gus, 70.0, {"premium_interactions": 10, "chat": 600})
                ck("and a reading with nothing newer in it is not kept at all", r3.json()["kept"] is False, r3.text)
                ck("the reading is dated by the quota that paces", g["read_at"] == kept_now["premium_interactions"]["at"], g)
                # Review of #1135, third round. A watch from before each quota had its own age sends `age_s` and
                # no `ages`: what it sends is one whole reading of the account. A kept quota that such a reading
                # does not name, and that was read before it, is not the account's any more.
                chat = {"chat": quota(100.0, resets)["chat"]}
                whole = lambda who, body, age: people.put(  # noqa: E731
                    "/api/crew/copilot-limits", headers=keys[who["id"]], json={"quota": body, "age_s": age})
                names = lambda who: sorted(q["name"] for q in cu.saved(store, who["id"])["reading"]["quotas"])  # noqa: E731
                part = lambda who, body, ages: people.put(  # noqa: E731
                    "/api/crew/copilot-limits", headers=keys[who["id"]],
                    json={"quota": body, "ages": ages, "age_s": max(ages.values())})
                hal = await person("Hal")
                r1 = await whole(hal, quota(0.0, resets), 10)
                h1 = await pace_of(hal)
                r2 = await whole(hal, chat, 0)
                h2 = await pace_of(hal)
                ck("an older watch's newer reading, with the chat quota alone, after one that found the premium requests "
                   "used up: no quota paces any more, as before quotas were kept one by one",
                   has(h1, {"known": True, "at_limit": True, "state": "limit"}) and r2.json() == {"quotas": 1, "kept": True}
                   and has(h2, {"known": False, "level": 0, "at_limit": False, "reading": "unsupported"})
                   and names(hal) == ["chat"], (r1.text, r2.text, h2))
                r3 = await whole(hal, quota(0.0, resets), 10)   # the first crew sends its reading again, a round later
                h3 = await pace_of(hal)
                ck("and the reading it replaced, sent again, does not bring the quota back",
                   r3.json()["kept"] is False and h3["reading"] == "unsupported" and names(hal) == ["chat"], (r3.text, h3))
                r4 = await part(hal, {"premium_interactions": quota(0.0, resets)["premium_interactions"]},
                                {"premium_interactions": 10})
                ck("nor does a newer watch that read it before that whole reading",
                   r4.json()["kept"] is False and names(hal) == ["chat"], r4.text)
                r5 = await whole(hal, quota(70.0, resets), 0)
                h5 = await pace_of(hal)
                ck("a reading read after it, with the premium requests in it again, is taken",
                   r5.json() == {"quotas": 2, "kept": True} and has(h5, {"known": True, "at_limit": False, "state": "ok"}), (r5.text, h5))
                ida = await person("Ida")
                r1 = await whole(ida, quota(0.0, resets), 0)
                r2 = await whole(ida, chat, 600)   # read ten minutes before the other, and arriving after it
                i = await pace_of(ida)
                ck("the other order: an older watch's reading that arrives late erases no quota read after it",
                   r1.json()["kept"] is True and r2.json()["kept"] is False and names(ida) == ["chat", "premium_interactions"]
                   and has(i, {"known": True, "at_limit": True, "state": "limit", "reading": "ok"})
                   and [x["percent"] for x in i["limits"]] == [100.0], (r2.text, i))
                jo = await person("Jo")
                await parts(jo, 0.0, {"premium_interactions": 0.5, "chat": 0.5})
                r2 = await whole(jo, chat, 600)   # the same, after a watch that dates each quota
                j = await pace_of(jo)
                ck("nor one that a newer watch read after it", r2.json()["kept"] is False
                   and has(j, {"known": True, "at_limit": True, "state": "limit"}), (r2.text, j))
                r3 = await whole(jo, {}, 0)
                j = await pace_of(jo)
                ck("a whole reading with no quota in it, read last, leaves none", r3.json() == {"quotas": 0, "kept": True}
                   and names(jo) == [] and has(j, {"known": False, "reading": "unsupported"}), (r3.text, j))
                # A watch that dates each quota (`ages`) names the quotas it has a fresh reading of, and says
                # nothing of the others: a part of the account's quota takes nothing away.
                kai = await person("Kai")
                await parts(kai, 0.0, {"premium_interactions": 10, "chat": 10})
                r2 = await part(kai, chat, {"chat": 0})
                k = await pace_of(kai)
                at = {q["name"]: cu._when(q["at"]) for q in cu.saved(store, kai["id"])["reading"]["quotas"]}
                ck("a newer watch's reading of the chat quota alone leaves the premium requests as they were read",
                   r2.json() == {"quotas": 1, "kept": True} and names(kai) == ["chat", "premium_interactions"]
                   and has(k, {"known": True, "at_limit": True, "state": "limit", "reading": "ok"})
                   and at["chat"] - at["premium_interactions"] > timedelta(seconds=8), (r2.text, k, at))
                r3 = await part(kai, {"premium_interactions": quota(70.0, resets)["premium_interactions"]},
                                {"premium_interactions": 0})
                k = await pace_of(kai)
                ck("and one of the premium requests alone, read last, replaces them and leaves the chat quota",
                   r3.json() == {"quotas": 1, "kept": True} and names(kai) == ["chat", "premium_interactions"]
                   and has(k, {"known": True, "at_limit": False, "state": "ok"}), (r3.text, k))
                r4 = await part(kai, {"premium_interactions": quota(0.0, resets)["premium_interactions"]},
                                {"premium_interactions": 30})
                ck("while a part read before what is kept changes nothing", r4.json()["kept"] is False
                   and (await pace_of(kai))["at_limit"] is False, r4.text)
                ck("none of it touched another person's reading",
                   has(await pace_of(gus), {"known": True, "at_limit": True}) and names(gus) == ["chat", "premium_interactions"])
                # A reading kept before each quota had its own time is as old as the whole of it was.
                store.set_setting(f"{cu.PLAN_SETTING}:before", json.dumps({
                    "at": cu._iso(datetime.now(timezone.utc)), "person_id": "before",
                    "reading": cu.compact_reading({"quota": quota(0.0, resets)})}))
                was = cu.keep(store, {"quota": quota(70.0, resets), "age_s": 60}, "before", datetime.now(timezone.utc))[1]
                ck("a reading kept before this is compared by the time of the whole of it", was is False
                   and cu.plan_now(cu.saved(store, "before"), datetime.now(timezone.utc))[0]["limits"][0]["percent"] == 100.0)
                old_chat = {"at": cu._iso(now), "person_id": "x", "reading": {"quotas": [
                    {**cu.compact_reading({"quota": quota(95.0, resets)})["quotas"][1], "at": cu._iso(now)},
                    {"name": "other", "remaining": 0.0, "resets_at": None, "at": cu._iso(now - timedelta(minutes=45))}]}}
                plan, what = cu.plan_now(old_chat, now)
                ck("a quota read more than 30 minutes ago is no limit, next to one that is fresh",
                   what == "ok" and [x["kind"] for x in plan["limits"]] == ["copilot_premium"], plan)
            # Two readings that arrive together. The comparison and the write are one step: while one writer is
            # between the two, the other waits, and then compares with what the first one wrote.
            import threading

            def together(first, second):
                """`first` is held between its comparison and its write while `second` arrives; both are {left,
                age_s}. Returns (what the second writer found kept when it compared, had it compared while the first
                was held, the pace afterwards, [was each kept])."""
                _race[0] += 1
                who = f"race-{_race[0]}"
                inside, go, compared = threading.Event(), threading.Event(), threading.Event()
                found, kept = [], [None, None]
                real = store.change_setting

                class Held:   # the store, with a stop between the first writer's comparison and its write
                    def change_setting(self, key, decide):
                        def held(current):
                            new = decide(current)
                            inside.set()
                            go.wait(30)
                            return new
                        return real(key, held)

                class Seen:   # the store, saying when the second writer compares and with what
                    def change_setting(self, key, decide):
                        def seen(current):
                            found.append(current)
                            compared.set()
                            return decide(current)
                        return real(key, seen)

                def send(i, st, r):
                    kept[i] = cu.keep(st, {"quota": quota(r["left"], resets), "age_s": r["age_s"]}, who, datetime.now(timezone.utc))[1]

                one = threading.Thread(target=send, args=(0, Held(), first))
                two = threading.Thread(target=send, args=(1, Seen(), second))
                one.start()
                inside.wait(30)
                two.start()
                early = compared.wait(0.5)   # the second writer does not get to compare while the first is held
                go.set()
                one.join(30)
                two.join(30)
                got = cu.pace(store, {"pace": True}, datetime.now(timezone.utc), factory.pace_now, who)
                return (json.loads(found[0]) if found and found[0] else None), early, got, kept

            _race = [0]
            saw, early, got, kept = await asyncio.to_thread(together, {"left": 70.0, "age_s": 600}, {"left": 0.0, "age_s": 0})
            ck("overlapping writes, the older reading first: the newer one waits for its write, compares with it, and is kept",
               not early and saw is not None and saw["reading"]["quotas"][1]["remaining"] == 70.0 and kept == [True, True]
               and has(got, {"known": True, "at_limit": True, "state": "limit"}), (early, saw, kept, got))
            saw, early, got, kept = await asyncio.to_thread(together, {"left": 0.0, "age_s": 0}, {"left": 70.0, "age_s": 600})
            ck("the newer reading first: the older one waits, finds it, and is not kept; the account stays at its limit",
               not early and saw is not None and saw["reading"]["quotas"][1]["remaining"] == 0.0 and kept == [True, False]
               and has(got, {"known": True, "at_limit": True, "state": "limit"}), (early, saw, kept, got))
            ck("the store's step answers what the key holds afterwards, and leaves it when the answer is None",
               store.change_setting("copilot-usage-test", lambda cur: "a" if cur is None else None) == "a"
               and store.change_setting("copilot-usage-test", lambda cur: None) == "a"
               and store.change_setting("copilot-usage-test", lambda cur: cur + "b") == "ab"
               and store.get_setting("copilot-usage-test") == "ab")
            back = cu.keep(store, {"quota": quota(70.0, resets)}, "clock", now + timedelta(hours=3))[1]   # kept with a later clock
            ck("a kept reading dated after the cell's clock (it was set back) does not hold off what is read now",
               back and cu.keep(store, {"quota": quota(0.0, resets)}, "clock", now)[1]
               and cu.plan_now(cu.saved(store, "clock"), now)[0]["limits"][0]["percent"] == 100.0)
            got = (await root.get("/api/crew/pace", params=PACE)).json()
            ck("none of it changed the reading of the person who sent the first one",
               has(got, {"known": True, "level": 1, "state": "slow"})
               and [(x["kind"], x["percent"]) for x in got["limits"]] == [("copilot_premium", 95.0)], got)
            ck("a reading is kept under its person, and nowhere for the whole cell",
               store.get_setting(cu.PLAN_SETTING) is None
               and all(store.get_setting(f"{cu.PLAN_SETTING}:{w}") for w in ("local", ana["id"], ben["id"])))
            crew = (await root.get("/api/crew/pace")).json()
            ck("a Claude Code crew on the same cell is not paced from it", has(crew, {"known": False, "level": 0}) and "source" not in crew, crew)
            codex = (await root.get("/api/crew/pace", params={"runtime": "codex"})).json()
            ck("nor is a Codex crew", has(codex, {"known": False, "level": 0, "source": "codex", "reading": "none"}), codex)
            store.set_plan_usage(None, now, {"limits": [
                {"kind": "session", "label": "Current session (5 hours)", "percent": 99,
                 "resets_at": (now + timedelta(hours=1)).isoformat()}]})
            await root.put("/api/crew/copilot-limits", json={"quota": quota(70.0, resets), "taken_at": now.isoformat()})
            got = (await root.get("/api/crew/pace", params=PACE)).json()
            ck("a Claude plan at 99% leaves the Copilot crew alone: its own reading says there is room",
               has(got, {"known": True, "level": 0, "state": "ok", "at_limit": False}), got)
            await root.put("/api/crew/copilot-limits", json={"quota": quota(0.0, resets), "taken_at": now.isoformat()})
            got = (await root.get("/api/crew/pace", params=PACE)).json()
            ck("a used-up quota is the account at its limit", has(got, {"known": True, "at_limit": True, "state": "limit"}), got)
            await root.put("/api/crew/copilot-limits", json={"quota": quota(0.0, resets, overageAllowedWithExhaustedQuota=True)})
            got = (await root.get("/api/crew/pace", params=PACE)).json()
            ck("one the account may run over is nothing to pace by: unknown, said as unsupported",
               has(got, {"known": False, "level": 0, "at_limit": False, "reading": "unsupported"})
               and got["quotas"] and "nothing to pace by" in got["note"], got)
            r = await root.put("/api/factory/integrations/runtime",
                               json={"name": "github_copilot", "settings": {}, "preview": True})   # a preview: said so (TR-1883)
            await root.put("/api/crew/copilot-limits", json={"quota": quota(5.0, resets)})
            got = (await root.get("/api/crew/pace")).json()
            on_crew = (await root.get("/api/crew")).json()["pace"]
            ck("with the cell's runtime set to Copilot, the pace asked without a runtime is the Copilot one, on /api/crew too",
               r.status_code == 200 and has(got, {"source": "github_copilot", "level": 1})
               and has(on_crew, {"source": "github_copilot", "level": 1}), (r.status_code, got, on_crew))
            await root.put("/api/factory/integrations/runtime", json={"name": "claude_code", "settings": {}})
            for junk in ({}, {"quota": [1]}, {"quota": "full"}):
                r = await root.put("/api/crew/copilot-limits", json=junk)
                ck(f"a reading without a quota is refused: {junk}", r.status_code == 400, r.text[:200])
            rk = (await root.post("/api/keys", json={"name": "reader", "scopes": ["read"]})).json()["secret"]
            ik = (await root.post("/api/keys", json={"name": "crew", "scopes": ["ingest", "read"]})).json()["secret"]

            print("b. the record")
            sid = "20e77f38-1e64-46ff-84fc-4605ec3c1d3c"
            base = {"type": "copilot", "v": 1, "sessionId": sid, "timestamp": now.isoformat(), "factory_station": "crew-builder",
                    "factory_crew": "crew", "cwd": "/w", "model": "gpt-5.6"}
            posted = [{**base, "kind": "session", "station": "crew-builder", "role": "builder"},
                      {**base, "kind": "start", "call": "c1", "tool": "Bash", "command": "pytest -q"},
                      {**base, "kind": "end", "call": "c1", "tool": "Bash", "outcome": "ended",
                       "exit_code": 0, "failed": False, "output": "14 passed", "command_cwd": "/w/app"},
                      {**base, "kind": "start", "call": "c2", "tool": "Bash", "command": "sleep 40"},
                      {**base, "kind": "unknown", "call": "c2", "why": "its turn was cut off with no record of how the call ended"},
                      {**base, "kind": "usage", "id": "u1", "usage": {"input_tokens": 100, "cache_read_tokens": 40, "output_tokens": 7}}]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as cx:
            r = await cx.put("/api/crew/copilot-limits", json=body, headers={"Authorization": f"Bearer {rk}"})
            ck("a read key may not send a reading", r.status_code == 403, (r.status_code, r.text[:200]))
            r = await cx.put("/api/crew/copilot-limits", json=body, headers={"Authorization": f"Bearer {ik}"})
            ck("an ingest key may", r.status_code == 200, (r.status_code, r.text[:200]))
            r = await cx.put("/api/crew/copilot-limits", json=body)
            ck("no key at all is refused", r.status_code in (401, 403), r.status_code)
            KH = {"Authorization": f"Bearer {ik}", "content-type": "application/json"}
            r = await cx.post("/ingest/github_copilot", headers=KH, content=json.dumps(posted))
            ck("POST /ingest/github_copilot answers 202 with what it stored", r.status_code == 202 and r.json().get("ingested", 0) >= 5, r.text[:200])
            from tares.session_map import SOURCE  # noqa: E402
            rows = {c["command"]: c for c in store.recorded_commands(SOURCE, [sid])}
            ck("the commands are rows of the session's, with how each ended",
               rows.get("pytest -q", {}).get("outcome") == "ended" and rows["pytest -q"]["exit_code"] == 0
               and rows.get("sleep 40", {}).get("outcome") == "unknown" and rows["sleep 40"]["exit_code"] is None, rows)
            from sqlalchemy import func, select  # noqa: E402

            from tares.session_store.tables import session_lines, session_usage, sessions  # noqa: E402

            def counts():
                with store.sessions_db.begin() as c:
                    return (c.execute(select(func.count()).select_from(session_lines).where(session_lines.c.session == sid)).scalar(),
                            c.execute(select(sessions.c.line_count, sessions.c.tool_calls).where(sessions.c.session == sid)).one()[:],
                            c.execute(select(func.count()).select_from(session_usage).where(session_usage.c.session == sid)).scalar())
            before = counts()
            r = await cx.post("/ingest/github_copilot", headers=KH, content=json.dumps(posted))
            ck("the same post again is taken and adds no command",
               r.status_code == 202 and len(store.recorded_commands(SOURCE, [sid])) == 2, (r.text[:200], store.recorded_commands(SOURCE, [sid])))
            ck("and no line: the session's lines, its line and tool counts and its usage are what they were",
               counts() == before and before[0] == 5 and before[2] == 1, (before, counts()))
            r = await cx.post("/ingest/github_copilot", headers=KH, content=json.dumps(posted[::-1] + posted[1:3]))
            ck("nor does a post in another order, with a fact in it twice", r.status_code == 202 and counts() == before, counts())
            late = {**base, "kind": "end", "call": "c2", "tool": "Bash", "outcome": "ended", "exit_code": 0,
                    "failed": False, "output": "late"}
            r = await cx.post("/ingest/github_copilot", headers=KH, content=json.dumps([late]))
            row = {c["command"]: c for c in store.recorded_commands(SOURCE, [sid])}["sleep 40"]
            ck("a later end for a call the cell keeps as unknown changes nothing: unknown stays unknown",
               r.status_code == 202 and (row["outcome"], row["exit_code"]) == ("unknown", None) and counts() == before, row)
            again = store.recorded_commands(SOURCE, [sid])
            ck("a command that ended matches a claim that it passed; one of unknown outcome does not",
               factory.match_check({"command": "pytest -q", "result": "14 passed"}, again)[0] == "matched"
               and factory.match_check({"command": "sleep 40", "result": "passed"}, again)[0] == "differs")
            r = await cx.post("/ingest/github_copilot", headers={"Authorization": f"Bearer {rk}", "content-type": "application/json"},
                              content=json.dumps(posted))
            ck("a read key may not post a record", r.status_code == 403, r.status_code)
            r = await cx.post("/ingest/github_copilot", content=json.dumps(posted))
            ck("no key at all is refused", r.status_code in (401, 403), r.status_code)
    print(f"\n{P} passed, {F} failed")
    sys.exit(1 if F else 0)


asyncio.run(main())
