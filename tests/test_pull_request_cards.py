"""The project page's Pull requests box, the Pull requests tab and the sidebar count read the pull
request table (TR-1838).

Each part is compared with what the old code made from the project's tickets and their last reviews
(`old_tab`, `old_box` below, the route as it was before TR-1838), on one project that has an open
pull request with CI and a review, a draft, merged ones, one closed without merging, one whose last
GitHub read failed, one whose first read failed, a link written by hand that GitHub never read (its
ticket's stage says merged), a review on an older commit and a merge queue pass over a reviewer's
changes asked. Then:
 - the tab reads no ticket list and no reviews (the readers raise while it answers), and the page
   none for its box;
 - a pull request opened, updated, merged or closed by GitHub's deliveries changes the box and the
   tab, with no ticket written;
 - a ticket that links another pull request, or none, takes its old card away, and a pull request
   two tickets link is one card, the ticket's that holds it;
 - the tab and the page make the same statements on a project with 5 tickets as with 300 more
   finished tickets with merged pull requests (a statement's numbers blanked).

Run: .venv/bin/python tests/test_pull_request_cards.py
With Postgres: TARES_TEST_PG=postgresql://... PYTHONPATH=tests/pg_harness .venv/bin/python tests/test_pull_request_cards.py
"""
import asyncio
import os
import re
import sys
import tempfile
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _env import scrub_os_environ
scrub_os_environ()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="tares-pr-cards-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-pr-cards"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"
os.environ["TARES_PR_SYNC_SECONDS"] = "off"

import httpx
from sqlalchemy import event

from tares import factory as factory_mod
from tares import github_events, github_webhook
from tares.envelope import Envelope
from tares.factory_home import plain_ago
from tares.screens import factory_project as fp
from tares.store import now_utc

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


API, WEB = "acme/api", "acme/web"


def ago(**kw):
    return (now_utc() - timedelta(**kw)).isoformat()


def pr(repo, n, title, state="open", **kw):
    return {"url": f"https://github.com/{repo}/pull/{n}", "repo": repo, "number": n, "title": title,
            "head": f"{n:04d}abcdef", "branch": f"factory/x{n}", "base": "main", "state": state,
            "merged": False, "author": "crew-bot", "checked_at": now_utc().isoformat(), "error": None,
            "updated_at": now_utc().isoformat(), **kw}


# ── the old answers, from the tickets (the code before TR-1838) ──────────────────────────────────

def old_tab(store, uid):
    now = now_utc()
    tickets = store.list_tickets(uid)
    reviews = store.last_reviews([t["id"] for t in tickets if fp.pr_state(t)])
    handover = store.get_handover(uid) or {}
    clean = fp.cleaner(handover)
    cards = [fp.pr_card(t, factory_mod.label(t), uid, fp._review_out(reviews.get(t["id"]), t), now, clean)
             for t in tickets if fp.pr_state(t)]
    order = [r.get("name") for r in handover.get("repos") or [] if r.get("name")]
    by_repo = {}
    for c in cards:
        by_repo.setdefault(c["repo"] or "", []).append(c)
    repos = []
    for name in sorted(by_repo, key=lambda n: (not n, order.index(n.rsplit("/", 1)[-1])
                                               if n.rsplit("/", 1)[-1] in order else len(order), n)):
        prs = sorted(by_repo[name], key=lambda c: c["_at"], reverse=True)
        prs.sort(key=lambda c: fp._PR_ORDER[c["state"]])
        for c in prs:
            c.pop("_at")
        merged = [c for c in prs if c["state"] == "merged"]
        repos.append({"name": name or None, "url": f"https://github.com/{name}" if name else None,
                      "counts": {"open": sum(c["state"] in ("open", "draft") for c in prs),
                                 "merged": len(merged), "closed": sum(c["state"] == "closed" for c in prs)},
                      "added": sum((c["size"] or {}).get("additions", 0) for c in merged),
                      "removed": sum((c["size"] or {}).get("deletions", 0) for c in merged), "prs": prs})
    checked = max((str((t.get("pr") or {}).get("checked_at") or "") for t in tickets
                   if fp.pr_state(t) and not (t.get("pr") or {}).get("error")), default="")
    errors = [c["error"] for c in cards if c["error"]]
    shared = errors[0] if errors and len(set(errors)) == 1 else None
    for c in cards:
        if shared and c["error"] == shared:
            c["error"] = None
    return {"repos": repos, "counts": {k: sum(r["counts"][k] for r in repos) for k in ("open", "merged", "closed")},
            "checked": plain_ago(checked, now) if checked else None,
            "github_error": (errors[0][:1].upper() + errors[0][1:] + ".") if shared
            else (f"{len(errors)} could not be read, each says why." if errors else None)}


def old_box(store, uid):
    now = now_utc()
    tickets = store.list_tickets(uid)
    reviews = store.last_reviews([t["id"] for t in tickets])
    clean = fp.cleaner(store.get_handover(uid))
    with_pr = [t for t in tickets if fp.pr_state(t)]
    with_pr.sort(key=lambda t: (str((t["pr"] or {}).get("created_at") or ""),
                                (t["pr"] or {}).get("number") or 0), reverse=True)
    recent = []
    for t in with_pr[:3]:
        c = fp.pr_card(t, factory_mod.label(t), uid, fp._review_out(reviews.get(t["id"]), t), now, clean)
        c.pop("_at")
        recent.append(c)
    return {"prs_total": sum(1 for t in tickets if fp.pr_state(t)),
            "prs_counts": {"open": sum(fp.pr_state(t) in ("open", "draft") for t in tickets),
                           "merged": sum(fp.pr_state(t) == "merged" for t in tickets),
                           "closed": sum(fp.pr_state(t) == "closed" for t in tickets)},
            "prs_recent": recent}


def tab_of(a):
    return {k: a[k] for k in ("repos", "counts", "checked", "github_error")}


def box_of(d):
    return {k: d[k] for k in ("prs_total", "prs_counts", "prs_recent")}


def first_diff(a, b, path=""):
    if type(a) is not type(b):
        return f"{path}: {a!r} != {b!r}"
    if isinstance(a, dict):
        for k in sorted(set(a) | set(b)):
            got = first_diff(a.get(k), b.get(k), f"{path}.{k}")
            if got:
                return got
        return None
    if isinstance(a, list):
        if len(a) != len(b):
            return f"{path}: {len(a)} items != {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            got = first_diff(x, y, f"{path}[{i}]")
            if got:
                return got
        return None
    return None if a == b else f"{path}: {a!r} != {b!r}"


def deliver(store, repo, n, action, head, state="open", merged=False, **pr_kw):
    """A GitHub App pull_request delivery, through the webhook's after_store."""
    at = now_utc()
    payload = {"action": action, "repository": {"full_name": repo}, "pull_request": {
        "number": n, "state": state, "merged": merged, "draft": False, "title": pr_kw.pop("title", "PR"),
        "head": {"sha": head, "ref": f"factory/x{n}"}, "base": {"ref": "main"},
        "html_url": f"https://github.com/{repo}/pull/{n}", "updated_at": at.isoformat(), **pr_kw}}
    built = github_events.build("pull_request", payload)
    env = Envelope(source="github", source_type="event_stream", key_value=built["key"],
                   event_type="pull_request", text=built["text"], event_time=built["event_time"],
                   payload=payload, labels=built["labels"])
    github_webhook.after_store(store, "github", [env])


async def main():
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store
    cx = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                           headers={"Authorization": f"Bearer {TOKEN}"})

    def project(name):
        uid = f"uc_{name.replace('-', '')}"
        store.create_project(uid, name, goal="A goal")
        store.set_project_kind(uid, "software_factory")
        store.set_handover(uid, [{"path": "/w/web", "name": "web"}, {"path": "/w/api", "name": "api"}],
                           None, None, now_utc())
        return uid

    def ticket(uid, title, **fields):
        tid = store.create_ticket(uid, "tares", title)
        if fields:
            store.update_ticket(tid, **fields)
        return tid

    def review(uid, tid, head, verdict, by="crew-reviewer"):
        store.add_review(uid, tid, None, head, verdict, "ran the tests", None, by, [], {},
                         factory_mod.finding_kind, now_utc())

    g = project("cards-g")
    ticket(g, "Merged long ago", stage="merged", status="done",
           pr=pr(API, 41, "First", state="closed", merged=True, merged_at=ago(days=2), merged_by="kim",
                 created_at=ago(days=3), changed_files=7, additions=300, deletions=18, commits=4))
    ticket(g, "Merged lately", stage="merged", status="done",
           pr=pr(API, 44, "Second", state="closed", merged=True, merged_at=ago(hours=5), merged_by="alex",
                 created_at=ago(days=1), changed_files=3, additions=96, deletions=41, commits=2))
    t47 = ticket(g, "In review", stage="review", status="in_progress",
                 pr=pr(API, 47, "Third", created_at=ago(hours=3), ci="success",
                       changed_files=2, additions=58, deletions=4, commits=1))
    review(g, t47, "0047abcdef", "pass")
    ticket(g, "Given up", status="canceled",
           pr=pr(API, 43, "Background job", state="closed", created_at=ago(days=2), closed_at=ago(days=1),
                 changed_files=9, additions=420, deletions=30, commits=5))
    ticket(g, "A draft", stage="doing", status="in_progress",
           pr=pr(WEB, 115, "Progress bar", created_at=ago(minutes=40), draft=True, ci="pending"))
    ticket(g, "Merged by the builder, never read", stage="merged", status="done",
           pr={"url": f"https://github.com/{WEB}/pull/110"})
    # a read that failed keeps the facts it had, and says why
    t120 = ticket(g, "Read failed", stage="review", status="in_progress",
                  pr=pr(WEB, 120, "Failing read", created_at=ago(hours=6), ci="failure"))
    review(g, t120, "old0000000", "changes")           # on an older commit
    store.update_ticket(t120, pr={**pr(WEB, 120, "Failing read", created_at=ago(hours=6), ci="failure"),
                                  "error": "GitHub answered 404 for acme/web#120"})
    # a first read that failed: nothing known but the link
    ticket(g, "First read failed", stage="review", status="in_progress",
           pr={"repo": WEB, "number": 121, "url": f"https://github.com/{WEB}/pull/121",
               "checked_at": now_utc().isoformat(), "error": "could not read acme/web#121: ConnectError"})
    # the merge queue's pass over a reviewer's changes asked: the reviewer's round stands
    t130 = ticket(g, "Queue pass", stage="review", status="in_progress",
                  pr=pr(API, 130, "Queue", created_at=ago(hours=2), ci="success"))
    review(g, t130, "0130abcdef", "changes")
    review(g, t130, "0130abcdef", "pass", by=factory_mod.MERGE_QUEUE)
    # a stage merged with GitHub's open state: GitHub's word counts
    ticket(g, "Says merged, GitHub says open", stage="merged", status="done",
           pr=pr(API, 131, "Open still", created_at=ago(hours=1)))
    ticket(g, "No pull request yet")

    print("== the tab and the box say what they said from the tickets ==")
    a = (await cx.get(f"/api/factory/projects/{g}/github")).json()
    want = old_tab(store, g)
    ck("the tab: the same repos, cards, order, counts, checked and error line",
       tab_of(a) == want, first_diff(tab_of(a), want))
    states = sorted({c["state"] for r in a["repos"] for c in r["prs"]})
    ck("open, draft, merged and closed are among them", states == ["closed", "draft", "merged", "open"], states)
    rows = {c["number"]: c for r in a["repos"] for c in r["prs"]}
    ck("a failed read says why on its card", rows[120]["error"] == "GitHub answered 404 for acme/web#120"
       and a["github_error"] == "2 could not be read, each says why.", [rows[120]["error"], a["github_error"]])
    ck("a review on an older commit says so", rows[120]["review"] == "round 1: changes asked, then the pull request changed",
       rows[120]["review"])
    ck("the reviewer's round stands over the queue's pass", rows[130]["review"] == "round 1: changes asked",
       rows[130]["review"])
    ck("a link GitHub never read is merged by its ticket's stage", rows[110]["state"] == "merged", rows[110])
    ck("GitHub's open beats the ticket's merged stage", rows[131]["state"] == "open", rows[131])
    d = (await cx.get(f"/api/factory/projects/{g}")).json()
    want = old_box(store, g)
    ck("the box and the sidebar count: the same counts and three newest", box_of(d) == want,
       first_diff(box_of(d), want))
    ck("the count", d["prs_total"] == 10, d["prs_total"])

    print("== the writers keep the row's card columns ==")
    r41 = store.pull_request(API, 41)
    ck("a ticket's link: title, author, times, who merged, size, read time",
       (r41["title"], r41["author"], r41["merged_by"], r41["changed_files"], r41["additions"], r41["deletions"],
        r41["commits"], r41["state"], r41["state_seen"]) == ("First", "crew-bot", "kim", 7, 300, 18, 4, "merged", True)
       and r41["merged_at"] is not None and r41["created_at"] is not None and r41["read_at"] is not None
       and r41["read_error"] is None, r41)
    r120 = store.pull_request(WEB, 120)
    ck("a failed read: its error and time, the facts it had kept",
       r120["read_error"] == "GitHub answered 404 for acme/web#120" and r120["title"] == "Failing read"
       and r120["ci"] == "failure", r120)
    r110 = store.pull_request(WEB, 110)
    ck("a link with only a URL has its row, its state never said", r110 is not None and not r110["state_seen"]
       and r110["repo_name"] == WEB, r110)
    r47 = store.pull_request(API, 47)
    ck("the reviewer's verdict: its round, verdict and commit",
       (r47["review_round"], r47["review_round_verdict"], r47["review_round_head"]) == (1, "pass", "0047abcdef"), r47)
    r130 = store.pull_request(API, 130)
    ck("a queue pass over changes asked leaves the reviewer's round",
       (r130["review_round"], r130["review_round_verdict"]) == (1, "changes"), r130)
    store.pull_request_seen(API, 44, at=now_utc(), **store.pr_facts({"title": "Second, read again", "commits": 3}))
    ck("a read the merge queue makes keeps them too (pr_facts)",
       (store.pull_request(API, 44)["title"], store.pull_request(API, 44)["commits"]) == ("Second, read again", 3))
    store.pull_request_seen(API, 44, at=now_utc() - timedelta(days=9), **store.pr_facts({"title": "Stale"}))
    ck("an older read does not undo a newer one", store.pull_request(API, 44)["title"] == "Second, read again")
    store.pull_request_seen(API, 44, at=now_utc(), **store.pr_facts({"title": "Second"}))

    print("== no ticket walk ==")
    real = {k: getattr(store, k) for k in ("list_tickets", "last_reviews", "ticket_reviews", "get_ticket")}

    def refuse(name):
        def f(*a, **kw):
            raise AssertionError(f"{name} read")
        return f
    for k in real:
        setattr(store, k, refuse(k))
    try:
        r = await cx.get(f"/api/factory/projects/{g}/github")
    finally:
        for k, v in real.items():
            setattr(store, k, v)
    ck("the tab reads no ticket list and no reviews", r.status_code == 200, r.text[:300])
    real_pr_state = fp.pr_state
    looked = []
    fp.pr_state = lambda t: (looked.append(t.get("id")), real_pr_state(t))[1]
    try:
        await cx.get(f"/api/factory/projects/{g}")
    finally:
        fp.pr_state = real_pr_state
    with_row = {r["ticket"] for r in store.project_pull_requests(g)}
    ck("the box looks only at the tickets with a pull request row", set(looked) <= with_row,
       sorted(set(looked) - with_row))

    print("== GitHub's deliveries change the box and the tab, with no ticket written ==")
    before = {t["id"]: t["pr"] for t in store.list_tickets(g)}
    deliver(store, API, 47, "synchronize", "0047beef00", title="Third, again", additions=60, deletions=5,
            changed_files=3, commits=2, created_at=ago(hours=3), user={"login": "crew-bot"})
    a = (await cx.get(f"/api/factory/projects/{g}/github")).json()
    c47 = next(c for r in a["repos"] for c in r["prs"] if c["number"] == 47)
    ck("a new commit: the new head, title and size; the review is for the older commit; CI unknown",
       c47["head"] == "0047bee" and c47["title"] == "Third, again" and c47["size"]["files"] == 3
       and c47["review"] == "round 1: passed, then the pull request changed" and c47["ci"] is None, c47)
    deliver(store, API, 47, "closed", "0047beef00", state="closed", merged=True,
            merged_at=now_utc().isoformat(), merged_by={"login": "kim"})
    a = (await cx.get(f"/api/factory/projects/{g}/github")).json()
    c47 = next(c for r in a["repos"] for c in r["prs"] if c["number"] == 47)
    ck("merged: a merged card, who merged it", c47["state"] == "merged" and c47["when"] == "merged just now by kim", c47)
    d = (await cx.get(f"/api/factory/projects/{g}")).json()
    ck("the box counts it merged", d["prs_counts"] == {"open": 5, "merged": 4, "closed": 1}, d["prs_counts"])
    deliver(store, API, 131, "closed", "0131abcdef", state="closed")
    d = (await cx.get(f"/api/factory/projects/{g}")).json()
    ck("closed without merging: the box counts it closed", d["prs_counts"]["closed"] == 2, d["prs_counts"])
    deliver(store, API, 131, "reopened", "0131abcdef", state="open")
    d = (await cx.get(f"/api/factory/projects/{g}")).json()
    ck("opened again: open again", d["prs_counts"]["closed"] == 1, d["prs_counts"])
    ck("no ticket was written", {t["id"]: t["pr"] for t in store.list_tickets(g)} == before)

    print("== a ticket that links another pull request takes its old card away ==")
    t9 = ticket(g, "Relinked", stage="review", status="in_progress", pr=pr(API, 140, "One", created_at=ago(hours=1)))
    store.update_ticket(t9, pr=pr(API, 141, "Two", created_at=ago(minutes=30)))
    a = (await cx.get(f"/api/factory/projects/{g}/github")).json()
    nums = {c["number"] for r in a["repos"] for c in r["prs"]}
    ck("the new one is there, the old one is not", 141 in nums and 140 not in nums, sorted(nums))
    store.update_ticket(t9, pr=None)
    a = (await cx.get(f"/api/factory/projects/{g}/github")).json()
    nums = {c["number"] for r in a["repos"] for c in r["prs"]}
    ck("a link cleared: no card", 141 not in nums, sorted(nums))
    tA = ticket(g, "Shares 150 first", stage="review", status="in_progress", pr=pr(API, 150, "Shared"))
    tB = ticket(g, "Shares 150 too", stage="review", status="in_progress", pr=pr(API, 150, "Shared"))
    ck("a pull request two tickets link: one row, the first ticket's", store.pull_request(API, 150)["ticket"] == tA)
    store.update_ticket(tA, pr=pr(API, 151, "Moved on"))
    store.update_ticket(tB, pr=pr(API, 150, "Shared"))          # the next read of the other ticket
    row = store.pull_request(API, 150)
    a = (await cx.get(f"/api/factory/projects/{g}/github")).json()
    c150 = [c for r in a["repos"] for c in r["prs"] if c["number"] == 150]
    ck("once the first links another, the other ticket's next read takes the row and its card",
       row["ticket"] == tB and [c["ticket_title"] for c in c150] == ["Shares 150 too"], [tA, tB, row, c150])

    print("== the tab and the page do not grow with tickets ==")
    eng = store.sessions_db.engine

    async def statements(path):
        seen = []

        def on(conn, cursor, statement, parameters, context, executemany):
            seen.append(re.sub(r"'[^']*'|\b\d+\b", "N", " ".join(statement.split())))
        await cx.get(path)                     # once to settle
        event.listen(eng, "before_cursor_execute", on)
        try:
            r = await cx.get(path)
        finally:
            event.remove(eng, "before_cursor_execute", on)
        return r, seen

    small = project("cards-small")
    big = project("cards-big")
    for uid in (small, big):
        for i in range(5):
            ticket(uid, f"open {i}", stage="review", status="in_progress",
                   pr=pr(API, (200 if uid == small else 300) + i, f"Open {i}", created_at=ago(hours=i + 1)))
    for i in range(300):
        ticket(big, f"done {i}", stage="merged", status="done",
               pr=pr(API, 1000 + i, f"Done {i}", state="closed", merged=True, merged_at=ago(days=1)))
    for path in ("/api/factory/projects/{p}/github", "/api/factory/projects/{p}"):
        (rs, s_small), (rb, s_big) = [await statements(path.format(p=u)) for u in (small, big)]
        ck(f"{path}: the same statements on the big project ({len(s_small)})",
           rs.status_code == rb.status_code == 200 and s_small == s_big,
           [x for x in s_big if x not in s_small][:2] or [x for x in s_small if x not in s_big][:2])
        if path.endswith("/github"):
            alone = [x for x in s_big if re.search(r"\bFROM tickets\b", x)]
            ck("the tab reads tickets only joined to its pull requests", alone == [], alone[:1])
    a = (await cx.get(f"/api/factory/projects/{big}/github")).json()
    ck("the big project's tab lists all 305", sum(len(r["prs"]) for r in a["repos"]) == 305)
    await cx.aclose()


asyncio.run(main())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
