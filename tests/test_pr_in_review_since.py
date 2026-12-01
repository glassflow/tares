"""A pull request's row keeps when its ticket last moved to review (TR-1849): `in_review_since`.

The Reviews page shows each pull request's wait from that column and reads no ticket history. It is
written by every move to review, in the same transaction as the history line
(store.add_ticket_history), and by a ticket already in review linking its pull request
(store.update_ticket, from the history in the same statement). Checked here: the stage route (POST
.../stage, the crew's set_stage), with the pull request already linked and with the link in the same
call; a move back after changes; a move written late with an older time, which keeps the newer one;
a pull request linked after the move; a pull request another ticket in the work holds, which keeps
its own; a ticket that never moved to review with a time, NULL. The sync's move back to review after
new commits is checked in tests/test_pr_sync_from_table.py, the merge queue's after CI is green again
in tests/test_merge_queue_ci_rerun.py.

Run: .venv/bin/python tests/test_pr_in_review_since.py
"""
import asyncio
import os
import sys
import tempfile
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _env import scrub_os_environ
scrub_os_environ()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="tares-pr-in-review-since-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-in-review-since"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"

import httpx

from tares import factory as factory_mod
from tares import factory_github
from tares.store import now_utc

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


REPO = "example-org/service-a"


def pr_of(n):
    return {"url": f"https://github.com/{REPO}/pull/{n}", "number": n, "repo": REPO,
            "head": "a" * 40, "state": "open", "merged": False, "title": f"PR {n}"}


async def fake_read_pr(store, repo, number, prev=None):
    return {**pr_of(int(number)), "checked_at": now_utc().isoformat()}


async def main():
    factory_github.read_pr = fake_read_pr      # no GitHub in the test
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store
    mk = lambda: httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                   headers={"Authorization": f"Bearer {TOKEN}"})

    def since(n):
        return (store.pull_request(REPO, n) or {}).get("in_review_since")

    def moves(tid):
        return [h["at"] for h in store.ticket_history(tid) if h["field"] == "stage" and h["value"] == "review"]

    async with app.router.lifespan_context(app):
        async with mk() as cx:
            uid = "uc_since"
            store.create_project(uid, "since", goal="A project for the test")
            store.set_project_kind(uid, "software_factory")

            async def stage(tid, to, **body):
                ref = factory_mod.label(store.get_ticket(uid, tid))
                r = await cx.post(f"/api/projects/{uid}/tickets/{ref}/stage", json={"stage": to, **body})
                assert r.status_code == 200, r.text

            print("== the stage route ==")
            a = store.create_ticket(uid, "tares", "Linked first", repo=REPO)
            store.update_ticket(a, stage="doing", pr=pr_of(1))
            ck("a pull request of a ticket not yet in review waits from nothing", since(1) is None, since(1))
            await stage(a, "review", reason="ready")
            ck("the move to review sets it, the time the history says", since(1) is not None
               and since(1) == moves(a)[-1], (since(1), moves(a)))
            b = store.create_ticket(uid, "tares", "Linked by the move", repo=REPO)
            store.update_ticket(b, stage="doing")
            await stage(b, "review", pr=f"{REPO}#2")
            ck("a move that links its pull request in the same call sets it",
               since(2) is not None and since(2) == moves(b)[-1], (since(2), moves(b)))

            print("== changes, then back ==")
            first = since(1)
            await stage(a, "changes", reason="fix the test")
            ck("a move to changes leaves it", since(1) == first)
            await stage(a, "review", reason="fixed")
            ck("the move back to review is the new wait", since(1) == moves(a)[-1] and since(1) > first,
               (since(1), first))
            now = since(1)
            store.add_ticket_history(a, uid, "stage", "review", None, "crew-build", "builder", now - timedelta(days=3))
            ck("a move written late with an older time keeps the newer one", since(1) == now, since(1))
            store.add_ticket_history(a, uid, "stage", "review", None, "crew-build", "builder", None)
            ck("a move with no time changes nothing", since(1) == now, since(1))

            print("== linked after the move ==")
            c = store.create_ticket(uid, "tares", "Linked late", repo=REPO)
            at = now_utc() - timedelta(hours=5)
            store.update_ticket(c, stage="review")
            store.add_ticket_history(c, uid, "stage", "review", None, "crew-build", "builder", at)
            store.update_ticket(c, pr=pr_of(3))
            ck("a pull request linked to a ticket already in review waits from the move", since(3) == at, since(3))
            store.update_ticket(c, pr={**pr_of(3), "head": "b" * 40})
            ck("a later write of the same link keeps it", since(3) == at, since(3))

            print("== a pull request another ticket holds ==")
            d = store.create_ticket(uid, "tares", "Links the same", repo=REPO)
            store.update_ticket(d, stage="doing")
            store.add_ticket_history(d, uid, "stage", "review", None, "crew-build", "builder", now_utc())
            store.update_ticket(d, pr=pr_of(3))
            row = store.pull_request(REPO, 3)
            ck("the row stays with the ticket in the work that holds it, and keeps its wait",
               row["ticket"] == c and since(3) == at, (row["ticket"], since(3)))

            print("== no move with a time ==")
            e = store.create_ticket(uid, "tares", "Set to review by hand", repo=REPO)
            store.update_ticket(e, stage="review", pr=pr_of(4))
            ck("a ticket put in review with no history line: NULL (the page shows the ticket's last change)",
               since(4) is None, since(4))


asyncio.run(main())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
