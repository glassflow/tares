"""How long a pull request has waited for an outside review tool, and the question to a person when it
is too long (TR-1973).

One row of `review_waits` per ticket: the pull request, the commit, the tool and when the wait began. The
wait begins at the first read that finds the pull request ready for the tool's review: open, not a draft,
its ticket in review, the tool chosen for its project. It is on the row, so polling and a restart change
nothing. It ends when the tool decides on the commit, and when the pull request is no longer ready for a
review or waits for another tool; a new commit begins a new one.

After the project's wait (`wait_minutes` of the tool's settings, else the tool's `review_wait_minutes`)
one desk item names the pull request, the commit and the cause. It is asked only right after a read of
the tool, so a verdict that has come is never asked about. A commit has one item: when its wait ends the
item is withdrawn, and a later wait on the same commit opens that item again. One a person answered or
closed stays closed, in later waits on the commit too (`asked_at` stays set). When several tickets have the
same pull request, the first to be due asks for all of them.

Nothing here lets a pull request merge. merge_ready asks the tool itself and does not read these rows, and
an answer to the item only closes it. The 60 seconds an approval has to stand are merge_ready's own
(approval_hold).
"""
from __future__ import annotations

from datetime import timedelta

from . import factory as factory_mod
from . import review_request
from .envelope import now_utc
from .integrations import registry
from .integrations import resolve
from .integrations.review import GateUnreadable

ASKER = "Tares review wait"       # who the desk item says asked it

# What holds the review up, from a verdict's cause; any other cause is `slow`: the tool may still decide
# by itself. `denied` and `unreadable` are reads that failed.
SKIPPED = ("skipped", "rate_limited", "cancelled", "failed", "unnamed_check", "no_decision",
           "approved_unreviewed", "dismissed")
LEAD = {
    "slow": "Waiting for {title}",
    "skipped": "{title} has not decided",
    "denied": "Tares has no access to {title}'s review",
    "unreadable": "{title}'s review could not be read",
}
DO = {
    "slow": "Open the pull request on GitHub and see whether {title} is working on it. Ask it for a review there "
            "if it never started.",
    "skipped": "Ask {title} for a new review on the pull request, or pick another reviewer in the project's "
               "Settings, under Review.",
    "denied": "Give Tares the GitHub access it lacks, in Settings, GitHub.",
    "unreadable": "Tares keeps reading. If it goes on, check GitHub's status and the credential in Settings, "
                  "GitHub.",
}


def kind_of(v=None, error: Exception | None = None) -> str:
    if error is not None:
        return "denied" if getattr(error, "cause", "") == "denied" else "unreadable"
    return "skipped" if getattr(v, "cause", "") in SKIPPED else "slow"


def lead(row: dict, title: str) -> str:
    """What the wait is for, in a few words."""
    return LEAD.get(row["kind"], LEAD["slow"]).format(title=title)


def words(row: dict, title: str) -> str:
    """What holds the review of the commit up, in a sentence or two."""
    said = " ".join(str(row.get("said") or "").split()).rstrip(".")
    return f"{lead(row, title)}." + (f" {said[:1].upper()}{said[1:]}." if said else "")


def of_ticket(t: dict, row: dict | None, gate: tuple[str, str] | None) -> dict | None:
    """The ticket's wait as it is shown, None when none is on for its commit and its project's tool."""
    if not row or row["ended_at"] is not None or not gate or row["gate"] != gate[0] or _over(t, row):
        return None
    return {"kind": row["kind"], "lead": lead(row, gate[1]), "text": words(row, gate[1]),
            "since": row["started_at"], "desk_item": row["desk_item"] if row["asked_at"] else None}


def _same(row: dict | None, pr: dict) -> bool:
    return bool(row) and (row["repo"], row["pr"], row["head"]) == (
        pr.get("repo"), int(pr.get("number") or 0), str(pr.get("head") or "").strip().lower())


def _over(t: dict | None, row: dict) -> str:
    """Why the pull request of `row` no longer waits for a review, "" while it does."""
    pr = (t or {}).get("pr") or {}
    if t is None:
        return "the ticket is gone"
    if (pr.get("repo"), int(pr.get("number") or 0)) != (row["repo"], row["pr"]):
        return "the ticket has another pull request"
    if pr.get("merged") or t.get("stage") in ("merged", "shipped"):
        return "the pull request is merged"
    if pr.get("state") and pr.get("state") != "open":
        return "the pull request is closed"
    if t.get("stage") != "review":
        return "the ticket is not in review"
    if pr.get("draft"):
        return "the pull request is a draft"
    if not _same(row, pr):
        return "the pull request has a new commit"
    return ""


def minutes(store, uid: str, cls) -> int:
    """How long the project lets the tool take."""
    try:
        said = resolve.effective("review", uid, store=store).settings.get("wait_minutes")
        if int(said or 0) > 0:
            return int(said)
    except Exception:  # noqa: BLE001 - a setting that cannot be read is the default
        pass
    return int(getattr(cls, "review_wait_minutes", 0) or 30)


def _question(row: dict, title: str, wait: int) -> dict:
    n, short = row["pr"], row["head"][:7]
    return {"question": f"{title} has not decided on pull request #{n} at {short}",
            "context": f"{row['repo']}#{n} has waited {wait} minutes for {title} at commit {short}. "
                       f"{words(row, title)} Tares keeps checking. An answer here does not merge the pull "
                       f"request: only {title}'s approval of this commit does.",
            "recommendation": DO[row["kind"]].format(title=title)}


def observe(store, uid: str, tid: str, pr: dict, gate: tuple[str, str], mark: tuple, v=None,
            error: Exception | None = None) -> None:
    """The tool was read for `pr`'s commit and has not decided (`v`), or could not be read (`error`).
    `mark` is factory_api.rounds_mark from before the read: an answer that a verdict overtook is dropped."""
    from . import factory_api       # here: factory_api imports this module
    name, title = gate
    now = now_utc()
    with store._swrite:
        cur = store.get_ticket(uid, tid)
        if (cur is None or factory_api.rounds_mark(store, tid) != mark
                or (factory_api.read_outside_gate(store, uid) or ("",))[0] != name):
            return
        row = store.review_wait(tid)
        here = {"ticket": tid, "project_uid": uid, "repo": pr.get("repo"), "pr": int(pr.get("number") or 0),
                "head": str(pr.get("head") or "").strip().lower()}
        if not _same(here, cur.get("pr") or {}):
            return              # another pull request or another commit meanwhile
        over = _over(cur, here) or ("the pull request is a draft" if getattr(v, "cause", "") == "draft" else "")
        if over:
            store.review_wait_end(tid, over, now)
            return
        fresh = not _same(row, pr) or row["gate"] != name or row["ended_at"] is not None
        if fresh and row and row["ended_at"] is None:
            store.review_wait_end(tid, "the pull request has a new commit" if not _same(row, pr) else
                                  "the project has another reviewer", now)
            row = store.review_wait(tid)
        said = str(error) if isinstance(error, GateUnreadable) else (
            f"{type(error).__name__} while it was read" if error is not None else getattr(v, "summary", "") or "")
        if getattr(v, "cause", "") == "no_decision":
            said = ". ".join(x for x in (review_request.words(store, name, title, here["repo"], here["pr"],
                                                              here["head"]), said) if x)
        new = {**here, "gate": name, "kind": kind_of(v, error), "said": said[:500], "read_at": now,
               "started_at": now if fresh else row["started_at"],
               "asked_at": row["asked_at"] if _same(row, pr) else None, "ended_at": None,
               # a commit has one item, whatever waits it has had
               "desk_item": row["desk_item"] if _same(row, pr) else None}
        store.review_wait_put(new)
        wait = minutes(store, uid, registry.get("review", name))
        item = store.get_desk_item(new["desk_item"]) if new["desk_item"] else None
        if new["asked_at"] is not None:
            if item and item["state"] == "open" and row["kind"] != new["kind"]:
                store.review_wait_ask(tid, item["id"], now, **_question(new, title, wait))
        elif now - new["started_at"] >= timedelta(minutes=wait) and not any(
                w["asked_at"] and w["ticket"] != tid and w["gate"] == name and _same(w, pr)
                for w in store.review_waits()):
            q = _question(new, title, wait)
            if item is None:
                person = (store.get_handover(uid) or {}).get("person") or {}
                store.add_desk_item(
                    uid, q["question"], q["context"], [], q["recommendation"],
                    f"Nothing merges until {title} approves the commit.", f"The merge of PR #{new['pr']}",
                    [factory_mod.label(cur)], True, ASKER, [], now, to_person_id=person.get("id"),
                    review_wait_of=tid)
            else:       # withdrawn by an earlier wait's end
                store.review_wait_ask(tid, item["id"], now, **q)


def tick(store) -> None:
    """End every wait whose pull request no longer waits: merged, closed, a draft, moved on, or its project
    has another reviewer. It reads this cell only. The sync calls it after each refresh."""
    from . import factory_api       # here: factory_api imports this module
    gates: dict = {}

    def moved(uid: str, name: str) -> bool:
        """The project has another reviewer. A choice that cannot be read now is no change."""
        if uid not in gates:
            try:
                gates[uid] = (factory_api.read_outside_gate(store, uid) or ("",))[0]
            except Exception as e:  # noqa: BLE001 - looked at again on the next tick
                print(f"[tares] review gate of {uid} not read: {type(e).__name__}: {e}", flush=True)
                gates[uid] = None
        return gates[uid] is not None and gates[uid] != name

    for row in store.review_waits():
        with store._swrite:
            cur = store.review_wait(row["ticket"])
            if cur is None or cur["ended_at"] is not None:
                continue
            why = _over(store.get_ticket(cur["project_uid"], cur["ticket"]), cur)
            if not why and moved(cur["project_uid"], cur["gate"]):
                why = "the project has another reviewer"
            if why:
                store.review_wait_end(cur["ticket"], why, now_utc())
