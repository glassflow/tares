# Tares enterprise licence, see ee/LICENSE
"""Connecting CodeRabbit, choosing it for a project, and what the connection test may claim (TR-1972).

Through the HTTP routes of a cell with auth on: an admin, the project's lead, another person, a read
key and a crew station, with a licence and without. GitHub is a fake transport. The connection test
never calls a repository ready without a review of CodeRabbit's own there: a credential that works, a
look-alike account or app, or an installed app that has not reviewed is not enough.

Run: .venv/bin/python ee/tests/test_coderabbit_setup.py
"""
import asyncio
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import licensed  # noqa: E402

TOKEN = "root-token-for-this-test"
os.environ["TARES_HOME"] = tempfile.mkdtemp(prefix="tares-coderabbit-setup-")
os.environ["TARES_AUTH_TOKEN"] = TOKEN
os.environ["TARES_PR_SYNC_SECONDS"] = "off"

import httpx  # noqa: E402

from tares import factory_github, licence  # noqa: E402
from tares.integrations import registry, resolve  # noqa: E402
from tares_ee.integrations import coderabbit as cr  # noqa: E402

P = F = 0
GH_TOKEN = "ghp_not_a_real_token_0001"
SAID = []        # every answer of the cell, searched for the GitHub token at the end


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {str(detail)[:500]}"))


# ── the fake GitHub ──────────────────────────────────────────────────────────
NOW = datetime.now(timezone.utc)
REPOS = {}       # repo -> {pulls, suites, refuse, down}
CALLS = []


def sha(n):
    return f"{n:040x}"


def ago(days):
    return (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def review(state, commit, days=1.0, user=cr.BOT_USER_ID, kind="Bot"):
    return {"id": int(1e6 - days * 1000), "state": state, "commit_id": commit, "submitted_at": ago(days), "body": "",
            "user": {"id": user, "login": "coderabbitai[bot]", "type": kind}, "html_url": f"https://github.com/r/{state}"}


def run(conclusion="success", app=cr.APP_ID, status="completed", title="Review completed"):
    return {"id": 5, "name": cr.CHECK_NAME, "status": status, "conclusion": conclusion, "app": {"id": app},
            "started_at": ago(1), "output": {"title": title}}


def pull(number, head, reviews=(), runs=None):
    """`runs` maps a commit to its check runs."""
    return {"number": number, "head": head, "reviews": list(reviews), "runs": runs or {}}


def repo(name, *pulls, suites=(), refuse=(), down=False):
    """`suites` is the commits (or HEAD) with a check suite of CodeRabbit's app; `refuse` the parts GitHub
    answers 403 for."""
    REPOS[name] = {"pulls": pulls, "suites": suites, "refuse": refuse, "down": down}
    return name


async def github(req: httpx.Request):
    p, q = req.url.path.strip("/").split("/"), req.url.params
    CALLS.append((req.method, req.url.path))
    r = REPOS.get("/".join(p[1:3]))
    if r is None or req.headers.get("authorization") != f"Bearer {GH_TOKEN}":
        return httpx.Response(404, json={"message": "Not Found"})
    if r["down"]:
        return httpx.Response(502, json={})
    if p[-1] in r["refuse"]:
        return httpx.Response(403, json={"message": "Resource not accessible by personal access token"})
    if p[3:] == ["pulls"]:
        return httpx.Response(200, json=[{"number": x["number"], "draft": False, "head": {"sha": x["head"]}}
                                         for x in r["pulls"]])
    if p[-1] == "reviews":
        return httpx.Response(200, json=next(x["reviews"] for x in r["pulls"] if str(x["number"]) == p[4]))
    if p[-1] == "check-runs":
        runs = [{**one, "head_sha": p[4], "pull_requests": [
                    {"number": x["number"], "url": f"https://api.github.com/repos/{p[1]}/{p[2]}/pulls/{x['number']}"}]}
                for x in r["pulls"] for one in x["runs"].get(p[4], [])]
        return httpx.Response(200, json={"total_count": len(runs), "check_runs": runs})
    if p[-1] == "check-suites":
        # GitHub filters by app; a proxy that does not must not fool the test, so another app's is always there
        got = [{"id": 1, "app": {"id": cr.APP_ID}, "created_at": ago(2)}] if p[4] in r["suites"] else []
        ck("check suites are asked for CodeRabbit's app only", q["app_id"] == str(cr.APP_ID), q)
        return httpx.Response(200, json={"total_count": len(got), "check_suites": got + [
            {"id": 2, "app": {"id": 15368}, "created_at": ago(1)}]})
    return httpx.Response(404, json={})


factory_github._transport = httpx.MockTransport(github)


def said(r):
    SAID.append(r.text)
    return r


async def main():
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store

    def client(token, **headers):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                 headers={"Authorization": f"Bearer {token}", **headers})

    def use_licence(on):
        os.environ.pop("TARES_LICENSE", None)
        if on:
            os.environ["TARES_LICENSE"] = licensed.test_licence()
        licence.current(store, force=True)
        return licence.ee_allowed()

    async with app.router.lifespan_context(app):
        lee = store.create_person("Lee", email="lee@example.com")
        kim = store.create_person("Kim", email="kim@example.com")
        for uid in ("p1", "p2"):
            store.create_project(uid, uid, lead_person_id=lee["id"])
            store.set_project_kind(uid, "software_factory")
        async with client(TOKEN) as root:
            async def key(name, scopes, person=None):
                r = await root.post("/api/keys", json={"name": name, "scopes": scopes,
                                                       **({"person_id": person["id"]} if person else {})})
                return r.json()["secret"]
            keys = {"lead": await key("lee", ["read", "ingest"], lee), "other": await key("kim", ["read", "ingest"], kim),
                    "reader": await key("reader", ["read"]), "lead's read key": await key("lee-read", ["read"], lee)}

        FACT, MINE = "/api/factory/integrations/review", "/api/projects/p1/integrations/review"
        PICK = {"name": "coderabbit", "settings": {}}
        async with client(TOKEN) as admin, client(keys["lead"]) as lead, client(keys["other"]) as other, \
                client(keys["reader"]) as reader, client(keys["lead's read key"]) as lead_read, \
                client(TOKEN, **{"X-Tares-Station": "shop-build-x", "X-Tares-Role": "builder"}) as station:

            async def step(who=admin):
                r = said(await who.get("/api/factory/setup"))
                return next(s for s in r.json()["steps"] if s["slot"] == "review") if r.status_code == 200 else r

            print("== no licence ==")
            ck("no licence on this cell", not use_licence(False))
            row = next(a for a in (await step())["available"] if a["id"] == "coderabbit")
            ck("the admin sees it as Enterprise, not allowed, with the reason and no form",
               row["enterprise"] and not row["allowed"] and row["form"] is None
               and "This workspace has no licence. Without it, CodeRabbit cannot be connected." in row["reason"], row)
            r = said(await admin.put(FACT, json=PICK))
            ck("connecting it is refused: needs a licence", r.status_code == 402, (r.status_code, r.text))
            r = said(await admin.post(FACT + "/test", json=PICK))
            ck("so is testing it, and GitHub is not asked", r.status_code == 402 and not CALLS, (r.status_code, CALLS))
            r = said(await lead.put(MINE, json=PICK))
            ck("the lead cannot pick it either", r.status_code == 402, (r.status_code, r.text))
            got = said(await lead.get(MINE)).json()
            ck("the lead sees that the Tares reviewer applies, and CodeRabbit is not allowed",
               got["effective"]["integration"] == "tares" and got["choice"] is None
               and not next(a for a in got["available"] if a["name"] == "coderabbit")["allowed"], got)

            print("== a licence, not connected yet ==")
            ck("licensed", use_licence(True))
            form = next(a for a in (await step())["available"] if a["id"] == "coderabbit")["form"]
            ck("the form asks for no key, only for the wait, which is optional",
               [(f["name"], f["kind"], f["required"]) for f in form["fields"]] == [("wait_minutes", "select", False)]
               and "30" in form["fields"][0]["help"], form)
            ck("connecting it does not make it the default: no project changes reviewer by it",
               form["save_as_default"] is False and "The default stays Tares reviewer" in form["lead"], form["lead"])
            ck("the form says the test does not show that CodeRabbit is on a repository",
               "each project's Settings" in form["test_hint"], form["test_hint"])
            r = said(await lead.put(MINE, json=PICK))
            ck("a lead cannot pick it before an admin connected it", r.status_code == 422 and "not connected" in r.text, r.text)
            for name, who in (("the lead", lead), ("another person", other), ("a read key", reader), ("a station", station)):
                a, b = await who.put(FACT, json=PICK), await who.post(FACT + "/test", json=PICK)
                ck(f"{name} may not connect or test it for the workspace", (a.status_code, b.status_code) == (403, 403),
                   (a.status_code, b.status_code))

            print("== the workspace's test ==")
            r = said(await admin.post(FACT + "/test", json=PICK)).json()
            ck("no GitHub credential: not passed, access denied, and it says what to add",
               (r["ok"], r["state"], r["repos"]) == (False, "denied", []) and "Settings, GitHub" in r["message"], r)
            store.upsert_github_credential("main", GH_TOKEN)
            r = said(await admin.post(FACT + "/test", json=PICK)).json()
            ck("a credential alone never passes: unverified, with where to look",
               (r["ok"], r["state"]) == (False, "unverified") and "does not show that CodeRabbit reviews" in r["message"], r)
            r = said(await admin.post(FACT + "/test", json={"name": "coderabbit", "settings": {"wait_minutes": "7"}}))
            ck("a wait that is not offered is refused", r.status_code == 422 and "wait_minutes" in r.text, r.text)

            print("== connected, and picked by a project ==")
            r = said(await admin.put(FACT, json={**PICK, "default": False}))
            ck("the admin connects it and the Tares reviewer stays the default",
               r.status_code == 200 and r.json()["effective"]["integration"] == "tares", r.text)
            ck("nothing changes for the projects", all(resolve.effective("review", u, store=store).integration == "tares"
                                                       for u in ("p1", "p2")))
            for name, who in (("another person", other), ("a read key", reader), ("a station", station)):
                got = [(await who.put(MINE, json=PICK)).status_code, (await who.post(MINE + "/test", json=PICK)).status_code,
                       (await who.delete(MINE)).status_code, (await who.get(MINE)).status_code]
                ck(f"{name} may not pick, test, clear or read p1's choice", got == [403] * 4, got)
            got = [(await lead_read.put(MINE, json=PICK)).status_code, (await lead_read.delete(MINE)).status_code]
            ck("the lead's key that only reads may not pick or clear", got == [403, 403], got)
            for name, who, may in (("the admin", admin, True), ("the lead", lead, True), ("another person", other, False),
                                   ("the lead's read key", lead_read, False)):
                r = said(await who.get("/api/factory/projects/p1")).json()
                ck(f"the project page tells {name} whether they may choose", r.get("can_edit_review") is may, r.get("can_edit_review"))
            r = said(await lead.put(MINE, json={"name": "coderabbit", "settings": {"wait_minutes": "45"}}))
            ck("the lead picks it with the project's own wait", r.status_code == 200
               and r.json()["effective"]["integration"] == "coderabbit" and r.json()["effective"]["source"] == "project"
               and r.json()["effective"]["settings"] == {"wait_minutes": "45"}, r.text)
            ck("the other project keeps the Tares reviewer",
               resolve.effective("review", "p2", store=store).integration == "tares")
            eff = {s["slot"]: s for s in said(await other.get("/api/factory/integrations/effective?project=p1")).json()["slots"]}
            ck("anyone on the project can read who reviews, without settings",
               (eff["review"]["title"], eff["review"]["source"]) == ("CodeRabbit", "project") and "settings" not in eff["review"], eff)

            print("== the project's repositories ==")
            r = said(await lead.post(MINE + "/test", json={"name": "coderabbit"})).json()
            ck("a project with no repository: not passed", (r["ok"], r["state"], r["repos"]) == (False, "unverified", []), r)

            async def look(*names, uid="p1", who=lead):
                store.set_handover(uid, [{"path": f"/w/{i}", "name": n} for i, n in enumerate(names)], "L4-ship", None, NOW)
                r = said(await who.post(f"/api/projects/{uid}/integrations/review/test", json={"name": "coderabbit"}))
                return r.json()

            async def one(name, *pulls, **kw):
                r = await look(repo(name, *pulls, **kw))
                return r, r["repos"][0]

            H = [sha(n) for n in range(0xa0, 0xc0)]
            r, x = await one("acme/ready", pull(4, H[0]), pull(3, H[1], [review("APPROVED", H[1])], {H[1]: [run()]}))
            ck("a finished review that approved: ready, naming the pull request",
               r["ok"] and r["state"] == x["state"] == "reviewed" and "approved pull request #3" in x["message"]
               and x["url"].startswith("https://"), r)
            ck("the test only reads", {m for m, _ in CALLS} == {"GET"}, CALLS)
            r, x = await one("acme/pushed", pull(3, H[2], [review("APPROVED", H[1])], {H[1]: [run()]}))
            ck("a review of an earlier commit of the pull request counts too", r["ok"], r)
            r, x = await one("acme/changes", pull(3, H[1], [review("CHANGES_REQUESTED", H[1])], {H[1]: [run()]}))
            ck("only requests for changes: reviewing, and it says no approval was seen",
               r["ok"] and "not seen it approve" in x["message"], r)

            for label, state, words, pulls, kw in [
                ("nothing of CodeRabbit", "unverified", "cannot tell whether", [pull(3, H[1])], {}),
                ("no pull request at all", "unverified", "Install the CodeRabbit app", [], {}),
                ("a look-alike account", "unverified", "cannot tell whether",
                 [pull(3, H[1], [review("APPROVED", H[1], user=99)], {H[1]: [run(app=99)]})], {}),
                ("a person with the bot's id", "unverified", "cannot tell whether",
                 [pull(3, H[1], [review("APPROVED", H[1], kind="User")])], {}),
                ("a check suite of the app on the main branch, and no review", "seen", "Tares has seen no review by it", [],
                 {"suites": ("HEAD",)}),
                ("one on the last pull request, and no review", "seen", "Tares has seen no review by it",
                 [pull(3, H[1])], {"suites": (H[1],)}),
                ("an approval with no finished check", "seen", "review_progress must be on",
                 [pull(3, H[1], [review("APPROVED", H[1])])], {}),
                ("a finished check with no decision", "seen", "auto_approvals.enabled must be on",
                 [pull(3, H[1], [review("COMMENTED", H[1])], {H[1]: [run()]})], {}),
                ("an approval of a skipped review", "seen", "skipped this commit",
                 [pull(3, H[1], [review("APPROVED", H[1])], {H[1]: [run("skipped")]})], {}),
                ("a rate limited review", "seen", "review limit",
                 [pull(3, H[1], [], {H[1]: [run("neutral", title="Review rate limited")]})], {}),
                ("a review that still goes", "seen", "still going",
                 [pull(3, H[1], [], {H[1]: [run(None, status="in_progress")]})], {}),
                ("the last review is 60 days old", "unverified", "Its last review Tares can see is from",
                 [pull(3, H[1], [review("APPROVED", H[1], days=60)], {H[1]: [run()]})], {}),
                ("GitHub refuses pull requests", "denied", "Pull requests: read", [], {"refuse": ("pulls",)}),
                ("GitHub refuses checks", "denied", "Checks: read", [pull(3, H[1])], {"refuse": ("check-runs",)}),
                ("GitHub refuses check suites", "denied", "Checks: read", [pull(3, H[1])], {"refuse": ("check-suites",)}),
                ("GitHub is down", "unreadable", "read again later", [], {"down": True}),
            ]:
                r, x = await one("acme/case", *pulls, **kw)
                ck(f"{label}: {state}, not ready, and it says what to do",
                   not r["ok"] and r["state"] == x["state"] == state and words in x["message"], x)

            # the app was removed after each of these: GitHub keeps the reviews, checks and check suites it left
            NOW_IT_IS = re.compile(r"(app|CodeRabbit) is installed (?!there now)|is reviewing|reviews (it|here|this)|\bready\b", re.I)
            for label, pulls, kw in [
                ("a check suite on the main branch", [], {"suites": ("HEAD",)}),
                ("a check suite on a pull request", [pull(3, H[1])], {"suites": (H[1],)}),
                ("a finished review", [pull(3, H[1], [review("APPROVED", H[1])], {H[1]: [run()]})], {"suites": ("HEAD", H[1])}),
                ("a finished check with no decision", [pull(3, H[1], [], {H[1]: [run()]})], {"suites": (H[1],)})]:
                r, x = await one("acme/removed", *pulls, **kw)
                ck(f"{label} left by an app that is gone: what was seen, never that it is installed now",
                   x["state"] in ("seen", "reviewed") and not NOW_IT_IS.search(x["message"])
                   and "does not tell Tares whether the app is installed there now" in x["message"], x)
                ck("with the day it is from", re.search(r"\b[A-Z][a-z]{2} \d{1,2}, 20\d\d", x["message"]), x)

            r = await look("acme/hidden")
            ck("a repository the credential cannot see: denied", r["state"] == "denied" and "404" in r["message"], r)
            r = await look("just-a-folder")
            ck("a folder with no GitHub name: invalid", r["state"] == "invalid" and "owner/name" in r["message"], r)
            repo("acme/bare")
            r = await look("acme/ready", "acme/bare", "acme/hidden")
            ck("one ready repository does not make the project ready",
               not r["ok"] and r["message"] == "A recent review by CodeRabbit was seen on 1 of 3 repositories."
               and [x["state"] for x in r["repos"]] == ["reviewed", "unverified", "denied"] and r["state"] == "denied", r)
            for n in range(12):
                repo(f"acme/many{n}", pull(3, H[1], [review("APPROVED", H[1])], {H[1]: [run()]}))
            r = await look(*(f"acme/many{n}" for n in range(12)))
            ck("more repositories than one test looks at: said, and not called ready",
               not r["ok"] and len(r["repos"]) == 10 and "Only the first 10 of 12" in r["message"], r)
            r = await look("acme/ready", uid="p2", who=admin)
            ck("a check of a project that has not picked it yet works too, and picks nothing",
               r["ok"] and store.get_project_choice("p2", "review") is None, r)

            was, cr.CHECK_SECONDS = cr.CHECK_SECONDS, 0.05

            async def slow(req):
                await asyncio.sleep(5)
            factory_github._transport = httpx.MockTransport(slow)
            r = await look("acme/ready")
            ck("no answer in time: unreadable, not ready", (r["ok"], r["state"]) == (False, "unreadable"), r)
            cr.CHECK_SECONDS, factory_github._transport = was, httpx.MockTransport(github)

            print("== back to the default, and the licence ends ==")
            r = said(await lead.delete(MINE)).json()
            ck("the lead goes back to the workspace's reviewer", r["effective"]["integration"] == "tares" and r["choice"] is None, r)
            said(await lead.put(MINE, json=PICK))
            ck("the licence is gone", not use_licence(False))
            got = said(await lead.get(MINE)).json()
            ck("without it the Tares reviewer applies, the pick is kept and the reason is said",
               got["effective"]["integration"] == "tares" and got["effective"]["reason"] == resolve.NEEDS_LICENCE
               and got["choice"]["name"] == "coderabbit", got)
            r = await lead.post(MINE + "/test", json={"name": "coderabbit"})
            ck("and the test needs the licence", r.status_code == 402, r.status_code)
    ck("the GitHub token is in no answer", not any(GH_TOKEN in t for t in SAID))


licensed.install_test_root()
registry.load()
asyncio.run(main())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
