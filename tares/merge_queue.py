"""The merge queue (TR-856): Tares merges a ready pull request itself, one at a time per (repo,
base), in order, on every cell. No agent runs and no tokens are spent: the daemon's pull request
sync calls `tick` after each refresh, and `tick` reads GitHub and the project's gates, asks the
person at L3-review, and merges.

A row of the `merge_queue` table is one pull request. Its states:

- queued            ready, in line; the merge happens when it is first of its (repo, base) whose
                    dependencies are merged (and, at L3-review, once it is approved)
- waiting_ci        Tares updated the pull request's branch to the base (CI integration `github`)
                    and the row waits for checks on the new commit
                    One row per (repo, base) is in this state at a time: a ready row that is
                    behind waits queued ("waits its turn") until it merges or leaves. The turn
                    is kept while the row waits for checks (CI_WAIT), for the person's yes
                    (ASK_WAIT) and, once the update gave the same changes, until it merges or
                    CI_WAIT after its last change; a row that waits longer lets the next one go on
- waiting_approval  L3-review: a desk item asks the person; nothing merges until a yes
- merging           claimed by a tick, the merge call in flight (one per repo and base)
- merged            GitHub shows it merged (by Tares or by anyone)
- sent_back         the ticket left review, the pull request was closed, or Tares sent the ticket
                    back to its builder (a conflict, CI failing on a reviewed commit, a blocking
                    guardrail); a new commit on the pull request deletes the row
- blocked           a person must act: they said no, no credential can write to the repo, GitHub
                    refuses the merge by a rule of the repo (405), or it cannot tell whether the
                    pull request merges

A new commit on the pull request deletes its row (and withdraws its question); the pull request
enters again when it is ready, so an approval never carries over to a different commit. The one
exception is the commit Tares itself makes by updating the branch (TR-858): the row stays in
`waiting_ci` and, when the changes against the base are the same as before, keeps its review.

A ticket the queue sent back for failing CI returns to `review` by itself when that same commit
turns green, as when the failed job is rerun (TR-1652): only while that send-back is still why it
is in `changes`, the commit is still the pull request's head, the review still approves it and CI
says success. Its `sent_back` row is deleted, and CI failing again on the commit sends it back
again. A conflict or guardrail send-back, and a `changes` a station, a person or a reviewer set,
stay.
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta
from fnmatch import fnmatchcase

from . import factory as factory_mod
from . import factory_api
from . import factory_github
from . import merge_ledger
from .envelope import now_utc
from .factory_store import BOUNCE_LADDER
from .factory_waiting import crew_has, effective_autonomy, handover_of
from .integrations.types import DENIED_LEAD
from .merge_ready import merge_ready, review_gone

# Head branches the queue never touches: a milestone branch is merged by the crew's releaser, not
# here.
MILESTONE_BRANCHES = ("factory-modular/*",)

AUTO = "L4-ship"      # any other level is treated as L3-review
BY = factory_mod.MERGE_QUEUE
# what the console approval records as the person's words and choice; the merge queue page
# (TR-1094) reads them back to tell this yes from an answer given elsewhere
APPROVE_WORDS = "Approved in the console"
APPROVE_CHOICE = "Yes, merge"
_FAR = 10 ** 9        # sorts after every real position
UNKNOWN_LIMIT = 10    # ticks in a row GitHub may answer "mergeable: null" before the row blocks
FILES_SHOWN = 5       # conflict files named in a reason
LADDER = BOUNCE_LADDER   # bounces at which a ticket climbs a step (TR-1092): the orchestrator, then the desk
REASON_SHOWN = 200    # characters of the last reason a desk line carries
CI_WAIT = timedelta(hours=2)    # an updated row keeps the turn this long for its checks (CI runs about 30 minutes)
ASK_WAIT = timedelta(hours=4)   # a row waiting for the person's yes keeps the turn this long

# what a person's answer says "yes" with, and the words that turn a yes into a request for a change
_YES = re.compile(r"(yes|approved)\b", re.I)
_CHANGE = re.compile(r"\b(but|however|except|unless|instead|rather|change|changes|fix|before)\b",
                     re.I)


def is_milestone_branch(branch: str | None) -> bool:
    b = str(branch or "").strip()
    return any(fnmatchcase(b, pat) for pat in MILESTONE_BRANCHES)


def _plain(text) -> str:
    """Text for a reason or a desk line: no em dashes (the house rule)."""
    return str(text or "").replace("—", ",").replace("–", "-").strip()


def judge(decision: dict) -> tuple[bool, str]:
    """(approved, the person's words) of a decision row: a yes only when the choice (or the
    words when no choice was picked) starts with yes or approved, and neither asks for a change."""
    choice = str(decision.get("choice") or "").strip()
    words = str(decision.get("words") or "").strip()
    first = (choice or words).lower()
    said = choice or words
    yes = bool(_YES.match(first))
    asks = bool(_CHANGE.search(choice) or _CHANGE.search(words))
    return yes and not asks, said


def autonomy_of(store, project_id: str, handovers: dict | None = None, memo: dict | None = None) -> str:
    """L4-ship when the hand-over (else the crew's setting, with the hand-over person's own over
    it) says so, and the team's stored autonomy, a ceiling, allows it; L3-review for anything
    else. A hand-over's own L4-ship never beats a team set to L3-review. A caller that asks for
    many projects gives `handovers` ({project id: hand-over}, one read of them) and one `memo`
    dict, so each crew setting is read once, not once per project."""
    memo = {} if memo is None else memo
    ho = handover_of(store, project_id, handovers) or {}
    who = (ho.get("person") or {}).get("id")
    if ("crew", who) not in memo:
        memo[("crew", who)] = factory_api.crew_settings(store, ho.get("person")).get("autonomy")
    level = effective_autonomy(store, None, project_id, crew=memo[("crew", who)], handovers=handovers)
    if "team" not in memo:
        memo["team"] = factory_api.stored_crew_setting(store, factory_api.CREW_SETTING).get("autonomy")
    level = factory_mod._stricter_autonomy(level, memo["team"])
    return AUTO if level == AUTO else "L3-review"


def _person_id(store, project_id: str) -> str | None:
    return ((store.get_handover(project_id) or {}).get("person") or {}).get("id")


def _withdraw(store, row: dict, why: str) -> None:
    """Close the row's open question as withdrawn; nothing when it has none, it is closed, or
    another open row still points at it (the credential question serves every blocked row of a
    repo)."""
    did = row.get("desk_item")
    d = store.get_desk_item(did) if did else None
    if d and d.get("state") == "open" and not any(
            x["id"] != row["id"] and x.get("desk_item") == did for x in store.merge_queue_open()):
        store.close_desk_item(d["id"], "withdrawn", why, now_utc())


def _set(store, row: dict, state: str, reason: str | None = None, **more) -> None:
    """Write the row's state and reason when they changed."""
    reason = _plain(reason) or None
    if row["state"] == state and (row.get("reason") or None) == reason and not more:
        return
    store.merge_queue_update(row["id"], state=state, reason=reason, **more)
    row.update(state=state, reason=reason, **more)


def approve(store, row: dict, person_id: str | None = None) -> dict:
    """A person's yes through the console route: the decision is recorded as a console answer
    on the row's question, the question closes as answered, and the row is approved for the
    commit it holds and goes back in line."""
    d = store.get_desk_item(row["desk_item"]) if row.get("desk_item") else None
    if d and d.get("state") == "open":
        store.add_decision(d["project"], d["id"], d["question"], APPROVE_WORDS,
                           APPROVE_CHOICE, False, "project", False, None, False, d["tickets"],
                           now_utc(), via="console", person_id=person_id)
        store.close_desk_item(d["id"], "answered", None, now_utc())
    _set(store, row, "queued", None, approved_head=row["head"])
    _note_approval(store, row, person_id, now_utc())
    return {"id": row["id"], "state": row["state"], "approved_head": row["approved_head"],
            "pr": row["pr"], "repo": row["repo"]}


def _ask(store, row: dict, t: dict) -> None:
    """L3-review: one question for the hand-over's person, and the row waits for the answer."""
    d = store.get_desk_item(row["desk_item"]) if row.get("desk_item") else None
    if d is None or d.get("state") != "open":
        title = " ".join(str(t.get("title") or "").split())
        d = store.add_desk_item(
            row["project_uid"], f"Merge PR #{row['pr']} ({title}) at {row['head'][:7]}?",
            f"{row['repo']} into {row['base']}. The review gate passed and CI is green. Tares "
            "merges it once you say yes.",
            ["Yes, merge", "No, hold"], "Yes, merge",
            "Tares merges ready pull requests itself and asks you first at L3-review.",
            f"The merge of PR #{row['pr']}", [factory_mod.label(t)], True, BY, [], now_utc(),
            to_person_id=_person_id(store, row["project_uid"]))
    _set(store, row, "waiting_approval", None, desk_item=d["id"], approved_head=None)


def no_write_reason(repo: str) -> str:
    return f"No GitHub credential can write to {repo}"


def _blocked_for_credential(store, row: dict, t: dict) -> None:
    """No credential on this Tares can write to the repo: the row is blocked and ONE question
    (not one per pull request, not one per tick) tells the person what to add."""
    q = (f"No GitHub credential on this Tares can write to {row['repo']}. Add one with write "
         "access in Settings, GitHub.")
    d = next((x for x in store.list_desk("open", row["project_uid"]) if x["question"] == q), None)
    if d is None:
        d = store.add_desk_item(
            row["project_uid"], q,
            f"PR #{row['pr']} is ready to merge, but GitHub refused every credential.",
            [], "Add a GitHub credential with write access to the repo",
            "Tares merges ready pull requests itself and needs write access to do it.",
            f"The merge of PR #{row['pr']}", [factory_mod.label(t)], True, BY, [], now_utc(),
            to_person_id=_person_id(store, row["project_uid"]))
    _set(store, row, "blocked", no_write_reason(row["repo"]), desk_item=d["id"])


def _blocked_with_question(store, row: dict, t: dict, question: str, body: str, reason: str,
                           why: str) -> None:
    """The row is blocked and ONE open question per pull request tells the person what GitHub
    said. Never a message to the builder: the cause is a rule of the repo or GitHub, not code."""
    d = next((x for x in store.list_desk("open", row["project_uid"]) if x["question"] == question),
             None)
    if d is None:
        d = store.add_desk_item(
            row["project_uid"], question, body, [], why,
            "Tares merges ready pull requests itself and tells you when GitHub will not let it.",
            f"The merge of PR #{row['pr']}", [factory_mod.label(t)], True, BY, [], now_utc(),
            to_person_id=_person_id(store, row["project_uid"]))
    _set(store, row, "blocked", reason, desk_item=d["id"])


def _blocked_by_rule(store, row: dict, t: dict, message: str) -> None:
    """GitHub answered 405: a rule of the repo (a required check, a review, a merge queue) stops
    the merge. The desk gets GitHub's words."""
    said = " ".join(str(message or "").split()) or "GitHub gave no reason"
    _blocked_with_question(
        store, row, t, f"GitHub will not merge PR #{row['pr']} into {row['base']}",
        f"{row['repo']}: GitHub answered that the pull request is not mergeable. It said: {said}",
        f"GitHub will not merge it: {said}", "Fix the rule in GitHub, or merge it by hand")


def _blocked_unknown(store, row: dict, t: dict) -> None:
    """GitHub has not said whether the pull request merges for UNKNOWN_LIMIT ticks in a row."""
    _blocked_with_question(
        store, row, t, f"GitHub cannot tell whether PR #{row['pr']} merges",
        f"{row['repo']}: for {UNKNOWN_LIMIT} checks in a row GitHub gave no answer on whether "
        f"the pull request merges into {row['base']}.",
        "GitHub cannot tell whether it merges", "Open the pull request on GitHub and look")


async def _merged(store, row: dict, t: dict | None, reason: str, by: str, role: str,
                  pr: dict | None = None, ans: dict | None = None, merged: dict | None = None,
                  unasked: bool | None = True) -> None:
    """The pull request is merged: the ledger records it, the row says so and the ticket's stage
    follows. `ans`, `merged` and `unasked` are for the record (`_record_merge`)."""
    seen = pr
    if seen is None:        # seen merged without a read of the commit the merge made
        seen = await factory_github.read_pr(store, row["repo"], int(row["pr"]), (t or {}).get("pr"))
    await asyncio.to_thread(_record_merge, store, row, t, seen, ans, merged, unasked)
    await asyncio.to_thread(_set, store, row, "merged", None)
    if t is not None:
        await factory_api.mark_merged(store, row["project_uid"], t, reason, by, role, pr)


# ── the merge ledger (TR-1672) ────────────────────────────────────────────────
# What a merge went through is written as it happens (merge_ledger.py). Every write here catches
# its own errors: a record that cannot be written never holds a merge up or takes one back.

def _ledger_failed(row: dict, e: Exception) -> None:
    print(f"[tares] merge ledger of {row.get('id')} failed: {type(e).__name__}: {e}", flush=True)


def _same_head(a, b) -> bool:
    return bool(a) and bool(b) and factory_mod.same_commit(str(a), str(b))


def _note_approval(store, row: dict, person_id: str | None, at) -> None:
    """Who said yes to the commit the row holds, and when, kept ahead of the merge: the row's
    question may be replaced by another before it merges."""
    try:
        merge_ledger.save(store, row, approver_id=person_id, approved_at=at)
    except Exception as e:  # noqa: BLE001
        _ledger_failed(row, e)


def _approval(store, row: dict, t: dict | None, kept: dict) -> tuple:
    """(person id, when) of the yes the row merges on: the one noted on its record, else the
    newest yes the desk and the console have for it since the row entered. (None, None) when there
    is neither."""
    if kept.get("approved_at"):
        return kept.get("approver_id"), kept["approved_at"]
    found: list[tuple] = []
    ref = factory_mod.label(t) if t else row["ticket"]        # as the console's approve names it
    items = [f"prs_to_review:{row['project_uid']}:{ref}"]
    d = store.get_desk_item(row["desk_item"]) if row.get("desk_item") else None
    if d:
        items += [f"question:{d['label']}", f"permission:{d['label']}"]
        said = next((x for x in store.list_decisions(row["project_uid"], all_=True)
                     if x.get("desk_item") == d["id"] and judge(x)[0]), None)
        if said:
            found.append((said["at"], (said.get("person") or {}).get("id")))
    a = store.last_answer(items)
    if a and judge({"choice": a.get("choice"), "words": a.get("said")})[0] \
            and a["at"] >= row["entered_at"]:       # an older one was for an earlier commit
        found.append((a["at"], (a.get("person") or {}).get("id")))
    if not found:
        return None, None
    at, who = max(found, key=lambda x: x[0])
    return who, at


def _facts(store, row: dict, level: str | None, head: str | None, ci: str | None) -> dict:
    """What a record says of the gate: the level, the head it passed, that head's CI state and the
    review rounds counted by now (None when no review is known)."""
    from .report import counted_rounds       # report.py reads the ledger
    return {"level": level or autonomy_of(store, row["project_uid"]), "reviewed_sha": head,
            "ci_state": ci, "rounds": len(counted_rounds(store.ticket_reviews(row["ticket"]))) or None}


def _before_merge(store, row: dict, level: str | None, ans: dict) -> dict:
    """Write what the row is about to merge with, so a tick that dies in the merge call leaves
    it. Returns those values, {} when they could not be worked out."""
    facts: dict = {}
    try:
        facts = _facts(store, row, level, row["head"], (ans.get("ci") or {}).get("state"))
        merge_ledger.save(store, row, **facts)
    except Exception as e:  # noqa: BLE001
        _ledger_failed(row, e)
    return facts


def _refused(store, row: dict) -> None:
    """GitHub refused the merge call: the record no longer says a merge was asked for."""
    try:
        merge_ledger.save(store, row, level=None)
    except Exception as e:  # noqa: BLE001
        _ledger_failed(row, e)


def _passed_head(row: dict, kept: dict, ans: dict | None) -> str | None:
    """The row's head when the gate is known to have passed it: it is the head the row entered
    with, or the gate passed it since the queue updated the branch. Else None."""
    head = row["head"]
    updated_from = _load_before(row)[0]
    if not updated_from or _same_head(updated_from, head) or _same_head(kept.get("reviewed_sha"), head):
        return head
    a = ans or {}
    passed = (_same_head(a.get("head"), head) and (a.get("review") or {}).get("state") == "approved"
              and (a.get("ci") or {}).get("state") in ("success", "none"))
    return head if passed else None


def _stamp(text) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None


def _record_merge(store, row: dict, t: dict | None, pr: dict | None, ans: dict | None = None,
                  merged: dict | None = None, unasked: bool | None = True) -> None:
    """Complete the row's record: its pull request merged. `pr` is GitHub's read of it and `ans`
    this tick's gate answer, when there is one. `merged` is what the queue's own merge call went
    with, and the commit it made (`sha`), when GitHub answered that call; None for a merge seen on
    GitHub. Such a merge is the queue's when it asked GitHub for that very head and got no answer;
    else `unasked` says whether it was made outside Tares (None: that is not known). A complete
    record stays as it is."""
    try:
        kept = merge_ledger.get(store, row["id"]) or {}
        if kept.get("merged_at"):
            return
        pr = pr or {}
        if pr.get("error") and not pr.get("merge_commit"):
            pr = {}         # a failed read keeps the last snapshot, which is from before the merge
        head = str(pr.get("head") or (ans or {}).get("head") or "")
        if merged is not None:
            head = row["head"]
            values = {k: v for k, v in merged.items() if k != "sha"} or _facts(
                store, row, None, head, None)
            values["outside"] = False
        elif kept.get("level") and _same_head(kept.get("reviewed_sha"), head):
            values = {k: kept.get(k) for k in ("level", "reviewed_sha", "ci_state", "rounds")}
            values["outside"] = False
        else:
            passed = _passed_head(row, kept, ans)
            ci = None
            if _same_head((ans or {}).get("head"), passed):
                ci = (ans.get("ci") or {}).get("state")
            elif _same_head(kept.get("reviewed_sha"), passed):
                ci = kept.get("ci_state")
            values = _facts(store, row, None, passed, ci)
            values["outside"] = unasked
        who, at = None, None        # at L4-ship nobody is asked; a yes counts for its own commit
        if values.get("level") != AUTO and _same_head(row.get("approved_head"), head):
            who, at = _approval(store, row, t, kept)
        merge_ledger.save(store, row, **values, approver_id=who, approved_at=at,
                          merged_sha=(merged or {}).get("sha") or pr.get("merge_commit"),
                          merged_at=_stamp(pr.get("merged_at")) or now_utc())
    except Exception as e:  # noqa: BLE001
        _ledger_failed(row, e)


def _changed_lines(patch) -> list[str] | None:
    """A file's patch reduced to its added and removed lines (the `@@` hunk headers and the
    context lines go), or None when there is no patch to read (a binary file, a very large one,
    a bare rename). Idempotent: a reduced patch reduces to itself."""
    if not isinstance(patch, str) or not patch.strip():
        return None
    return [ln for ln in patch.splitlines() if ln.startswith(("+", "-"))]


def _by_name(files) -> dict | None:
    out: dict = {}
    for f in files if isinstance(files, list) else []:
        if not isinstance(f, dict):
            return None
        name = f.get("filename")
        lines = _changed_lines(f.get("patch"))
        if not name or name in out or lines is None:
            return None         # no name, a repeat, or no patch: the changes cannot be compared
        out[name] = (f.get("status"), lines)
    return out or None


def same_changes(before, after) -> bool:
    """True when two lists of a pull request's files ({filename, status, patch}) are the same
    changes: the same files, each with the same status and the same added and removed lines. The
    `@@` hunk headers are left out (a base that moved shifts them). A file with no patch counts
    as changed, and so does an empty, missing or malformed list: a caller never gets a True it
    cannot stand behind."""
    a, b = _by_name(before), _by_name(after)
    return a is not None and b is not None and a == b


def _slim(files) -> list[dict]:
    """The compare's files as the row keeps them: name, status, and the patch reduced to its
    added and removed lines (None when GitHub sent no patch)."""
    out = []
    for f in files if isinstance(files, list) else []:
        if isinstance(f, dict):
            lines = _changed_lines(f.get("patch"))
            out.append({"filename": f.get("filename"), "status": f.get("status"),
                        "patch": None if lines is None else "\n".join(lines)})
    return out


def _load_before(row: dict) -> tuple[str, list]:
    """(head, files) the row saved before the update; ("", []) when it saved none or it is bad."""
    try:
        d = json.loads(row.get("before_files") or "null")
        if isinstance(d, dict) and isinstance(d.get("files"), list):
            return str(d.get("head") or ""), d["files"]
    except (TypeError, ValueError):
        pass
    return "", []


def _sent_before(store, ticket: str, kind: str, head: str) -> bool:
    """True when the ticket was sent back already for this kind on this head. A CI send-back the
    queue has undone since (its own move back to `review`, TR-1652) does not count."""
    want = f"{kind}:{head}"
    sent = False
    for h in store.ticket_history(ticket):          # oldest first
        if h.get("field") == "send_back" and h.get("value") == want:
            sent = True
        elif (kind == "ci_failure" and h.get("field") == "stage" and h.get("value") == "review"
                and h.get("by") == BY):             # only _return_to_review writes this row
            sent = False
    return sent


async def send_back(store, row: dict, kind: str, reason: str) -> None:
    """Return the ticket to its builder: stage `changes` with the reason, two ticket history rows
    (the stage move, then field `send_back` with value `<kind>:<head>`), one more bounce on the
    ticket (TR-1847, `climb`), the row (when it has an id) ends as `sent_back`, and the status
    follows in the ticket system. `kind` is conflict, ci_failure or guardrail. The queue moves on."""
    reason = _plain(reason)
    uid, tid = row["project_uid"], row["ticket"]

    def write():
        t = store.get_ticket(uid, tid)
        if t is not None and t.get("stage") == "review":
            store.update_ticket(tid, stage="changes", stage_reason=reason)
            store.add_ticket_history(tid, uid, "stage", "changes", reason, BY, BY, now_utc())
            store.add_ticket_history(tid, uid, "send_back", f"{kind}:{row.get('head') or ''}",
                                     reason, BY, BY, now_utc())
            climb(store, uid, tid, store.add_bounce(tid, reason))   # a bounce (TR-1847)
        if row.get("id"):
            _withdraw(store, row, "the pull request was sent back to its builder")
            _set(store, row, "sent_back", reason)
        return store.get_ticket(uid, tid) or t

    after = await asyncio.to_thread(write)
    if after is not None:
        await factory_api.write_status(store, uid, after, "changes")


async def _conflict(store, row: dict) -> None:
    """The pull request conflicts with its base: name the files it shares with the pull request
    merged last into this base (the likely cause), then send it back."""
    base = row["base"]
    reason = f"Conflicts with {base}; rebase on {base} and push"
    try:
        last = await asyncio.to_thread(store.merge_queue_last_merged, row["repo"], base,
                                       row["pr"])
        if last is not None:
            mine = await factory_github.pr_files(store, row["repo"], int(row["pr"]))
            theirs = await factory_github.pr_files(store, row["repo"], int(last["pr"]))
            names = sorted({f.get("filename") for f in mine or [] if f.get("filename")}
                           & {f.get("filename") for f in theirs or [] if f.get("filename")})
            if names:
                shown = ", ".join(names[:FILES_SHOWN])
                if len(names) > FILES_SHOWN:
                    shown += f" and {len(names) - FILES_SHOWN} more"
                reason = f"Conflicts with #{last['pr']} in {shown}; rebase on {base} and push"
    except Exception as e:  # noqa: BLE001 - the files are a nicety; the send back is not
        print(f"[tares] merge queue conflict files of {row['id']} not read: "
              f"{type(e).__name__}: {e}", flush=True)
    await send_back(store, row, "conflict", reason)


def _reviewed_failure(ans: dict) -> tuple[str, str] | None:
    """(kind, reason) when a reviewed pull request (open, not a draft, the review approved the
    head) fails on CI or on a blocking guardrail; None otherwise."""
    brief = ans.get("pr") or {}
    if brief.get("merged") or brief.get("draft") or brief.get("state") != "open":
        return None
    if (ans.get("review") or {}).get("state") != "approved" or not ans.get("head"):
        return None
    if (ans.get("ci") or {}).get("state") == "failure":
        why = next((r for r in ans.get("reasons") or [] if r.startswith("CI is failing")),
                   "CI is failing")
        return "ci_failure", why
    for g in ans.get("guardrails") or []:
        if g.get("integration") and not g.get("allow") and not g.get("warn_only"):
            return "guardrail", (f"Blocked by {g['integration']}: "
                                 f"{g.get('reason') or 'no reason given'}")
    return None


async def _back_if_failed(store, row: dict, ans: dict) -> bool:
    """A reviewed pull request that fails goes back to its builder, once per kind and head (again
    only after the queue cleared that send-back). True when it was sent back now."""
    found = _reviewed_failure(ans)
    if found is None:
        return False
    kind, why = found
    if await asyncio.to_thread(_sent_before, store, row["ticket"], kind, row["head"]):
        return False
    await send_back(store, row, kind, why)
    return True


# ── the bounce ladder (TR-1092) ───────────────────────────────────────────────

def _first_line(text, limit: int = REASON_SHOWN) -> str:
    """A reason in one short plain line: spaces folded, no em dash, cut at `limit`."""
    one = " ".join(_plain(text).split()).replace(" ,", ",")
    return one if len(one) <= limit else one[:limit - 3].rstrip() + "..."


def _desk_five(store, uid: str, t: dict, n: int, reason: str) -> None:
    """The one desk item at the last step: the hand-over's person, not blocking. It is not
    written again while the project has an open item with this question."""
    label = factory_mod.label(t)
    said = f"{label} has come back {n} times" + (f": {reason}" if reason else "") + ". What should happen?"
    if any(x["question"] == said for x in store.list_desk("open", uid)):
        return
    store.add_desk_item(
        uid, said,
        f"The review or the merge queue sent {label} back {n} times. The orchestrator tried a hint "
        "or another builder at the third.",
        [], "Look at the reviewer's findings and say what the builder should do",
        "Repeated send-backs mean the builder and the reviewer are not converging.",
        f"What happens to {label}", [label], False, BY, [], now_utc(),
        to_person_id=_person_id(store, uid))


PASSED = "the ticket passed review"


def climb(store, uid: str, tid: str, bounce: dict | None) -> None:
    """What a bounce or a pass does past the ticket's own state (TR-1847), right after the write
    that changed it (`bounce` as store._bounce or store._clear_bounce gives it). A bounce that
    reaches a step of LADDER writes a `ladder` history row for it (value `3` or `5`, the last
    reason with it) and, at the last step, first the one desk item; only in a project a crew has,
    as before. A pass that clears a ticket from the last step withdraws that desk item while it is
    still open: the question it asked is moot. A failure is printed and never undoes the write."""
    if not bounce or not tid:
        return
    try:
        t = store.get_ticket(uid, tid)
        if t is None:
            return
        if bounce["step"] > bounce["was"]:
            if not crew_has(store, store.get_project(uid) or {"id": uid}):
                return
            reason = _first_line(bounce.get("reason") or "")
            for step in LADDER:
                if not bounce["was"] < step <= bounce["step"]:
                    continue
                if step == LADDER[-1]:
                    _desk_five(store, uid, t, bounce["count"], reason)
                store.add_ticket_history(tid, uid, "ladder", str(step), reason or None, BY, BY, now_utc())
        elif bounce["was"] >= LADDER[-1] and bounce["step"] == 0:
            asked = f"{factory_mod.label(t)} has come back "
            for d in store.list_desk("open", uid):
                if d.get("asked_by") == BY and str(d.get("question") or "").startswith(asked):
                    store.close_desk_item(d["id"], "withdrawn", PASSED, now_utc())
    except Exception as e:  # noqa: BLE001 - the review or send-back is recorded whatever this does
        print(f"[tares] merge queue ladder of {tid} failed: {type(e).__name__}: {e}", flush=True)


# ── the tick ──────────────────────────────────────────────────────────────────

def _gather(store) -> dict:
    """What one tick works on, read together: the projects a crew has, the tickets it works on
    (those in review or changes, those of the queue's rows and what they depend on: never a
    finished ticket of its own, TR-1833), the milestone positions, and the open rows."""
    projects = [p for p in store.list_projects(kind="software_factory") if crew_has(store, p)]
    ids = [p["id"] for p in projects]
    ms = {m["id"]: m["position"] for uid in ids for m in store.list_milestones(uid)}
    rows = [r for r in store.merge_queue_open() if r["project_uid"] in ids]
    sent = [r for r in store.merge_queue_sent_back() if r["project_uid"] in ids]
    tickets = store.tickets_in_work(ids, [r["ticket"] for r in rows + sent])
    by_id = {t["id"]: t for ts in tickets.values() for t in ts}
    return {"projects": {p["id"]: p for p in projects}, "tickets": tickets, "by_id": by_id,
            "ms": ms, "rows": rows, "sent": sent,
            "level": {uid: autonomy_of(store, uid) for uid in ids}}


def _load_needed(store, g: dict) -> None:
    """The tickets of the open rows, and the tickets they depend on, that `g` has not read: a row
    `_enter` added this tick names a ticket whose dependencies `_gather` never looked for, and a
    dependency left unread would read as met. One statement, only when something is missing."""
    have = g["by_id"]
    missing = {r["ticket"] for r in g["rows"] if r.get("ticket") and r["ticket"] not in have}
    missing |= {d for r in g["rows"] for d in (have.get(r.get("ticket")) or {}).get("depends_on") or []
                if d not in have}
    if not missing:
        return
    got = store.tickets_by_ids(missing)
    for t in got:
        have[t["id"]] = t
    deps = {d for r in g["rows"] for d in (have.get(r.get("ticket")) or {}).get("depends_on") or []
            if d not in have}
    for t in (store.tickets_by_ids(deps) if deps else []):
        have[t["id"]] = t


def _key(g: dict, row: dict):
    """The queue's order: milestone position, then ticket position, then when it entered."""
    t = g["by_id"].get(row["ticket"]) or {}
    ms = g["ms"].get(t.get("milestone"), _FAR)
    return (ms, t.get("position") or 0, row["entered_at"])


async def _recover(store) -> None:
    """A row still `merging` at the start of a tick is from a tick that died mid-merge: GitHub
    knows whether it merged. Merged is merged; otherwise the row goes back in line."""
    for row in await asyncio.to_thread(store.merge_queue_open):
        if row["state"] != "merging":
            continue
        try:
            pr = await factory_github.read_pr(store, row["repo"], int(row["pr"]))
            if pr.get("error"):
                continue            # GitHub could not be read: the next tick looks again
            t = await asyncio.to_thread(store.get_ticket, row["project_uid"], row["ticket"])
            if pr.get("merged"):
                # the tick that claimed it may have merged it: without a record of what it asked
                # for, who merged it is not known
                await _merged(store, row, t, "GitHub shows the pull request merged", "github",
                              "github", pr, unasked=None)
            else:
                await asyncio.to_thread(_set, store, row, "queued", None)
        except Exception as e:  # noqa: BLE001
            print(f"[tares] merge queue recovery of {row['id']} failed: {type(e).__name__}: {e}",
                  flush=True)


def _settle_question(store, g: dict, row: dict) -> None:
    """A row waiting for its person: read what became of the question."""
    d = store.get_desk_item(row["desk_item"]) if row.get("desk_item") else None
    if d is None:       # the question is gone: ask again rather than wait for nobody
        _set(store, row, "queued", None, desk_item=None, approved_head=None)
        return
    if d["state"] == "open":
        return
    if d["state"] == "withdrawn":
        _set(store, row, "blocked", "The question was withdrawn")
        return
    mine = [x for x in store.list_decisions(row["project_uid"], all_=True)
            if x.get("desk_item") == d["id"]]
    if not mine:
        _set(store, row, "blocked", "The question was answered but no answer was recorded")
        return
    yes, words = judge(mine[0])
    if yes:
        _set(store, row, "queued", None, approved_head=row["head"])
        _note_approval(store, row, (mine[0].get("person") or {}).get("id"), mine[0].get("at"))
    else:
        _set(store, row, "blocked", f"The person said: {words}")


async def _keep_rows(store, g: dict) -> dict[str, dict]:
    """Walk the open rows: ended ones end, a changed head deletes the row, a waiting row reads
    its answer. Returns the fresh merge_ready answer of each row still open, by row id."""
    fresh: dict[str, dict] = {}
    for row in list(g["rows"]):
        if row["state"] == "merging":
            continue
        try:
            t = g["by_id"].get(row["ticket"])
            if t is None or t.get("stage") not in ("review", "merged", "shipped"):
                await asyncio.to_thread(_withdraw, store, row, "the ticket left review")
                await asyncio.to_thread(_set, store, row, "sent_back", "The ticket left review")
                continue
            pr = t.get("pr") or {}
            if (pr.get("repo"), pr.get("number")) != (row["repo"], row["pr"]):
                await asyncio.to_thread(_withdraw, store, row, "the ticket has another pull request")
                await asyncio.to_thread(store.merge_queue_delete, row["id"])
                continue
            if t["stage"] in ("merged", "shipped"):
                if pr.get("merged"):      # the stage alone does not say the pull request merged
                    await asyncio.to_thread(_record_merge, store, row, t, pr)
                await asyncio.to_thread(_set, store, row, "merged", None)
                continue
            ans = await merge_ready(store, f"{row['repo']}#{row['pr']}")
            head = str(ans.get("head") or "")
            brief = ans.get("pr") or {}
            if brief.get("merged"):      # someone else merged it: no error, just the record
                await _merged(store, row, t, "GitHub shows the pull request merged", "github",
                              "github", ans=ans)
                continue
            if not head:
                continue                 # GitHub could not be read: nothing is known, no change
            if brief.get("state") and brief.get("state") != "open":
                await asyncio.to_thread(_withdraw, store, row, "the pull request was closed")
                await asyncio.to_thread(_set, store, row, "sent_back",
                                        "The pull request was closed")
                continue
            if head != row["head"]:
                if row["state"] == "waiting_ci" and row.get("before_files"):
                    fresh[row["id"]] = ans      # Tares's own branch update: _after_update decides
                    continue
                await asyncio.to_thread(_withdraw, store, row, "the pull request has new commits")
                await asyncio.to_thread(store.merge_queue_delete, row["id"])
                g["rows"].remove(row)
                continue
            fresh[row["id"]] = ans
            if row["state"] == "blocked" and row.get("reason") == no_write_reason(row["repo"]):
                # a credential may have been added since: line up again and try the merge; it
                # blocks again (one question for the repo, no new one) when none can write yet
                await asyncio.to_thread(_set, store, row, "queued", None)
            if row["state"] == "waiting_approval":
                if g["level"].get(row["project_uid"]) == AUTO:
                    await asyncio.to_thread(_withdraw, store, row,
                                            "Tares merges this without asking now")
                    await asyncio.to_thread(_set, store, row, "queued", None, approved_head=None)
                else:
                    await asyncio.to_thread(_settle_question, store, g, row)
                    if row["state"] == "waiting_approval":   # TR-1890: still asking, the reason is said
                        await asyncio.to_thread(_set, store, row, "waiting_approval", _refused_reason(ans))
        except Exception as e:  # noqa: BLE001 - one row never stops the others
            print(f"[tares] merge queue row {row['id']} failed: {type(e).__name__}: {e}",
                  flush=True)
    return fresh


def _refused_reason(ans: dict) -> str | None:
    """The gate's reason when GitHub refused it a read (TR-1890), else None. A row that waits for its person's yes
    keeps it as its reason, so the merge queue page says why a yes would not merge yet: the merge reads the gate
    again and goes back in line with it."""
    if ans.get("ready"):
        return None
    return next((str(r) for r in ans.get("reasons") or [] if DENIED_LEAD in str(r)), None)


def _clear_sent_back(store, g: dict) -> None:
    """A sent back row is deleted when its pull request has a new head: the builder answered."""
    for row in g.get("sent", []):
        pr = (g["by_id"].get(row["ticket"]) or {}).get("pr") or {}
        head = str(pr.get("head") or "")
        if (pr.get("repo"), pr.get("number")) == (row["repo"], row["pr"]) and head and \
                not factory_mod.same_commit(head, row["head"]):
            store.merge_queue_delete(row["id"])


# ── back to review after a green rerun (TR-1652) ──────────────────────────────

def _ci_sent_head(store, t: dict | None) -> str:
    """The commit the queue sent the ticket back on for failing CI, when that send-back is still
    why it is in `changes`; "" otherwise. Its latest `stage` history row is the queue's move to
    `changes`, its latest `send_back` row is `ci_failure:<head>`, and both give the reason the
    ticket shows, so a stage set afterwards by anyone else is left alone."""
    if not t or t.get("stage") != "changes" or not t.get("stage_reason"):
        return ""
    last = {h.get("field"): h for h in store.ticket_history(t["id"])}
    moved, sent = last.get("stage") or {}, last.get("send_back") or {}
    kind, _, head = str(sent.get("value") or "").partition(":")
    if (moved.get("by") != BY or moved.get("value") != "changes" or kind != "ci_failure"
            or not moved.get("reason") == sent.get("reason") == t["stage_reason"]):
        return ""
    return head


def _return_to_review(store, g: dict, uid: str, tid: str, head: str) -> dict | None:
    """Move the ticket back to `review` and delete its `sent_back` row; the ticket as it is then.
    None, with nothing written, when a fresh read says the send-back on `head` no longer holds it
    (a stage was set while GitHub was read)."""
    t = store.get_ticket(uid, tid)
    if _ci_sent_head(store, t) != head:
        return None
    store.update_ticket(tid, stage="review", stage_reason=None)
    store.add_ticket_history(tid, uid, "stage", "review", f"CI is green again on {head[:7]}",
                             BY, BY, now_utc())
    for row in store.merge_queue_sent_back():
        if row["ticket"] == tid and factory_mod.same_commit(row["head"], head):
            store.merge_queue_delete(row["id"])
            g["sent"] = [r for r in g.get("sent", []) if r["id"] != row["id"]]
    return store.get_ticket(uid, tid)


async def _back_to_review(store, g: dict) -> None:
    """A ticket the queue sent back for failing CI returns to `review` when CI on that same commit
    is green now. GitHub is read only for a ticket still held by such a send-back on the head of
    its pull request; the ticket in `g` is updated, so `_enter` can queue it in the same pass."""
    for uid in g["projects"]:
        for t in g["tickets"].get(uid, []):
            if t.get("stage") != "changes":
                continue
            try:
                pr = t.get("pr") or {}
                if (not pr.get("repo") or not pr.get("number") or pr.get("merged")
                        or pr.get("state") == "closed"):
                    continue
                head = await asyncio.to_thread(_ci_sent_head, store, t)
                if not head or not factory_mod.same_commit(head, pr.get("head")):
                    continue
                if factory_github.rate_low():
                    return
                ans = await merge_ready(store, f"{pr['repo']}#{pr['number']}")
                brief = ans.get("pr") or {}
                if (brief.get("state") != "open" or brief.get("merged")
                        or not factory_mod.same_commit(head, ans.get("head"))
                        or (ans.get("review") or {}).get("state") != "approved"
                        or (ans.get("ci") or {}).get("state") != "success"):
                    continue
                after = await asyncio.to_thread(_return_to_review, store, g, uid, t["id"], head)
                if after is None:
                    continue
                t.update(stage="review", stage_reason=None)
                await factory_api.write_status(store, uid, after, "review")
            except Exception as e:  # noqa: BLE001 - one ticket never stops the others
                print(f"[tares] merge queue return of {t.get('id')} to review failed: "
                      f"{type(e).__name__}: {e}", flush=True)


def _note(store, p: dict, ans: dict) -> None:
    """What merge_ready just read of a pull request, kept on its row (TR-1833): its head, state,
    draft and base, the review verdict and the CI state on that head. Nothing when GitHub could
    not be read, and no write when the row says it all already."""
    head = str(ans.get("head") or "")
    brief = ans.get("pr") or {}
    if not head:
        return
    cols = {"head": head, "draft": bool(brief.get("draft")),
            "state": "merged" if brief.get("merged") else (brief.get("state") or "open")}
    if brief.get("base"):
        cols["base"] = brief["base"]
    review = (ans.get("review") or {}).get("state")
    review = "none" if review == "stale" else review       # a verdict on an older commit
    if review in ("approved", "changes", "pending", "none"):
        cols.update(review=review, review_head=head)
    ci = (ans.get("ci") or {}).get("state")
    if ci in ("success", "failure", "pending", "none"):
        cols.update(ci=ci, ci_head=head)
    if all(p.get(k) == v for k, v in cols.items()):
        return
    # read from GitHub just now: taken as it is (no time of GitHub's own to compare with)
    store.pull_request_seen(p["repo"], int(p["number"]), at=None, **cols)


async def _enter(store, g: dict, fresh: dict[str, dict]) -> None:
    """Open pull requests of a ticket in review with no open row: a ready one gets a row. They
    come from the pull request table in one statement (TR-1833), read now, so a ticket that
    `_back_to_review` returned to review this tick is among them."""
    found = await asyncio.to_thread(store.pull_requests_to_enter, list(g["projects"]))
    for p in found:
        tid, uid = p["ticket"], p["project_uid"]
        repo, number = p["repo_name"] or p["repo"], int(p["number"])
        try:
            branch = p.get("branch")
            if not branch:
                prev = (g["by_id"].get(tid) or {}).get("pr")
                got = await factory_github.read_pr(store, repo, number, prev)
                branch = got.get("branch")
                if not branch or got.get("error"):
                    continue        # unread: whether it is a milestone branch is not known
                await asyncio.to_thread(
                    store.pull_request_seen, repo, number,
                    at=store._pr_fact_time(got) or now_utc(),
                    **store.pr_facts(got))
            if is_milestone_branch(branch):
                continue
            ans = await merge_ready(store, f"{repo}#{number}")
            await asyncio.to_thread(_note, store, p, ans)
            brief = ans.get("pr") or {}
            if not ans.get("ready") or not ans.get("head") or not brief.get("base"):
                if ans.get("head"):     # reviewed, but CI or a guardrail fails: back it goes
                    await _back_if_failed(store, {
                        "ticket": tid, "project_uid": uid, "head": ans["head"],
                        "repo": repo, "pr": number}, ans)
                continue
            row = await asyncio.to_thread(
                store.merge_queue_add, repo, brief["base"], number, ans["head"], tid, uid)
            g["rows"].append(row)
            fresh[row["id"]] = ans
        except Exception as e:  # noqa: BLE001
            print(f"[tares] merge queue entry of {tid} failed: "
                  f"{type(e).__name__}: {e}", flush=True)


async def _merge(store, row: dict, t: dict, level: str | None = None) -> None:
    """The row is claimed (`merging`): read the gates once more, then merge the commit just
    evaluated. `level` is the autonomy the queue claimed it under."""
    def back(reason: str) -> None:
        _set(store, row, "queued", reason)

    ans = await merge_ready(store, f"{row['repo']}#{row['pr']}")
    head = str(ans.get("head") or "")
    brief = ans.get("pr") or {}
    if brief.get("merged"):
        await _merged(store, row, t, "GitHub shows the pull request merged", "github", "github",
                      ans=ans)
        return
    if not head:
        await asyncio.to_thread(back, "; ".join(ans.get("reasons") or []) or "GitHub could not be read")
        return
    if head != row["head"]:
        await asyncio.to_thread(_withdraw, store, row, "the pull request has new commits")
        await asyncio.to_thread(store.merge_queue_delete, row["id"])
        return
    if not ans.get("ready"):
        await asyncio.to_thread(back, "; ".join(ans.get("reasons") or []))
        return
    # an outside reviewer can take its approval back while CI and the guardrails are read: asked
    # once more, as the last thing before GitHub is (TR-1971)
    gone = await review_gone(store, ans, row["project_uid"], str(t.get("id") or ""))
    if gone:
        await asyncio.to_thread(back, gone)
        return
    method = await asyncio.to_thread(store.get_merge_method, row["project_uid"])
    facts = await asyncio.to_thread(_before_merge, store, row, level, ans)
    res = await factory_github.merge_pr(store, row["repo"], int(row["pr"]), head, method)
    if res["ok"]:
        pr = await factory_github.read_pr(store, row["repo"], int(row["pr"]), t.get("pr"))
        pr = {**pr, "merged": True, "state": "closed"}
        branch = pr.get("branch") or (t.get("pr") or {}).get("branch")
        await asyncio.to_thread(_withdraw, store, row, "a credential can write now")
        await _merged(store, row, t, "Tares merged the pull request", BY, BY, pr, ans=ans,
                      merged={**facts, "sha": res.get("sha") or ""})
        same_repo = str(pr.get("head_repo") or "").lower() == str(row["repo"]).lower()
        if branch and same_repo:      # a fork's branch is not the base repo's to delete
            await factory_github.delete_branch(store, row["repo"], branch)
        return
    # an answer that says no: the merge did not happen (no answer at all may still have merged)
    if res.get("status") in (401, 403, 404, 405, 409, 422, 429):
        await asyncio.to_thread(_refused, store, row)
    if res["no_write"]:
        await asyncio.to_thread(_blocked_for_credential, store, row, t)
    elif res["rate_limited"]:
        await asyncio.to_thread(back, "GitHub's rate limit is spent; trying again later")
    elif res.get("status") == 405:
        await asyncio.to_thread(_blocked_by_rule, store, row, t, res.get("message") or "")
    elif res.get("status") == 409:
        await _merge_moved(store, row, res.get("message") or "")
    else:
        await asyncio.to_thread(back, res.get("message") or f"GitHub answered {res.get('status')}")


async def _merge_moved(store, row: dict, message: str) -> None:
    """GitHub answered 409 (the head moved, or the base did): look at the pull request again."""
    said = message or "GitHub answered 409"
    pr = await factory_github.read_pr(store, row["repo"], int(row["pr"]))
    if pr.get("error"):
        await asyncio.to_thread(_set, store, row, "queued", said)
    elif str(pr.get("head") or "") != row["head"]:
        await asyncio.to_thread(_withdraw, store, row, "the pull request has new commits")
        await asyncio.to_thread(store.merge_queue_delete, row["id"])
    elif pr.get("mergeable") is False:
        await _conflict(store, row)
    else:
        await asyncio.to_thread(_set, store, row, "queued", said)


UPDATING = "bringing the branch up to date"
WAITS = "waits its turn: "
TURN_WHAT = {"waiting_ci": "is being brought up to date", "waiting_approval": "is waiting for approval to merge",
             "queued": "is about to merge"}


def _holds_turn(row: dict, now) -> bool:
    """Whether the row keeps its repo and base's turn: it is waiting for its checks, for the
    person's yes, or (`before_files` still set) has just been brought up to date and goes on to
    merge, and has done so for less than CI_WAIT or ASK_WAIT. A row that waits longer stops
    blocking the others; it stays in the queue and goes on when its checks or its answer come.
    The time counts from the row's last write, so a write that changes its state or its reason
    (a new reason text too) starts the wait again."""
    state = row["state"]
    if state == "waiting_approval":
        limit = ASK_WAIT
    elif state == "waiting_ci" or (state == "queued" and row.get("before_files")):
        limit = CI_WAIT
    else:
        return False
    since = row.get("updated_at")
    return since is None or now - since < limit


async def _branch_ok(store, row: dict, t: dict, ans: dict, turn: dict) -> bool:
    """Whether the queued row may go on to its approval and its claim. False when it waits (GitHub
    has not said whether it merges, or Tares is bringing the branch up to date) or ended (it
    conflicts). A branch that is only behind is updated for a project whose CI is `github` (the
    checks then run on the new commit); with any other CI it merges as it is. Per (repo, base)
    one row is brought up to date at a time (`turn["by"]` names it, and the row keeps the turn
    while it is `waiting_ci` for its checks and, at L3-review, `waiting_approval` for the person's
    yes): the first to merge moves the base and every other run would be thrown away, so a behind
    row keeps its place and waits."""
    brief = ans.get("pr") or {}
    mergeable = brief.get("mergeable")
    if mergeable is None:
        ticks = int(row.get("unknown_ticks") or 0) + 1
        if ticks >= UNKNOWN_LIMIT:
            await asyncio.to_thread(_blocked_unknown, store, row, t)
        else:
            await asyncio.to_thread(_set, store, row, "queued",
                                    "GitHub is still working out whether it merges",
                                    unknown_ticks=ticks)
        return False
    if row.get("unknown_ticks"):
        await asyncio.to_thread(_set, store, row, "queued", None, unknown_ticks=0)
    if mergeable is False and brief.get("mergeable_state") == "dirty":
        await _conflict(store, row)
        return False
    if (ans.get("ci") or {}).get("integration") != "github":
        return True
    cmp = await factory_github.compare(store, row["repo"], row["base"], row["head"])
    if not cmp["ok"]:
        await asyncio.to_thread(_set, store, row, "queued",
                                f"Could not tell whether the branch is behind: {cmp['error']}")
        return False
    if not cmp["behind_by"]:
        return True
    if turn.get("by") and turn["by"] != factory_mod.label(t):
        await asyncio.to_thread(_set, store, row, "queued", f"{WAITS}{turn['by']} {turn['what']}")
        return False
    saved = json.dumps({"head": row["head"], "files": _slim(cmp["files"])})
    await asyncio.to_thread(store.merge_queue_update, row["id"], before_files=saved)
    up = await factory_github.update_branch(store, row["repo"], int(row["pr"]), row["head"])
    if up["ok"]:
        await asyncio.to_thread(_set, store, row, "waiting_ci", UPDATING, before_files=saved)
        turn.update(by=factory_mod.label(t), what=TURN_WHAT["waiting_ci"])
        return False
    await asyncio.to_thread(_set, store, row, "queued", None, before_files=None)
    if up["conflict"]:
        await _conflict(store, row)
    elif up["no_write"]:
        await asyncio.to_thread(_blocked_for_credential, store, row, t)
    elif up["rate_limited"]:
        await asyncio.to_thread(_set, store, row, "queued",
                                "GitHub's rate limit is spent; trying again later")
    else:
        await asyncio.to_thread(_set, store, row, "queued",
                                up.get("message") or f"GitHub answered {up.get('status')}")
    return False


async def _after_update(store, row: dict, t: dict, ans: dict | None) -> None:
    """A `waiting_ci` row, after Tares updated its branch: wait for a new head, then for a check on
    it, then decide whether the update changed what the pull request does. Same changes keep the
    review (the Tares reviewer's pass is written again for the new head; an outside tool's verdict
    is the tool's to give); different changes send the pull request back to the review gate. So do
    the same changes when the reviewer's last verdict, on whichever commit, is not a pass."""
    head = str((ans or {}).get("head") or "")
    if not head or head == row["head"]:
        return                                  # GitHub has not made the commit yet
    pr = await factory_github.read_pr(store, row["repo"], int(row["pr"]), t.get("pr"))
    if pr.get("error") or str(pr.get("head") or "") != head:
        return
    ci_state = ((ans or {}).get("ci") or {}).get("state")
    if ci_state == "pending" or (not pr.get("ci_checks") and ci_state != "none"):
        await asyncio.to_thread(_set, store, row, "waiting_ci",
                                "Waiting for checks on the new commit")
        return
    cmp = await factory_github.compare(store, row["repo"], row["base"], head)
    if not cmp["ok"]:
        await asyncio.to_thread(_set, store, row, "waiting_ci",
                                f"Could not compare the new commit: {cmp['error']}")
        return

    # A review that came only as the `factory/review` status leaves no round to carry, so the
    # status on the new commit, read above, decides before the queue writes its own pass. Any
    # answer but a pass (pending too) sends the pull request out of the queue; once it passes it
    # enters again. No status there: carried, which is what carrying is for.
    def status_only() -> bool:
        return (factory_api.outside_gate(store, row["project_uid"]) is None
                and all(r["by"] == BY for r in factory_mod.crew_rounds(store.ticket_reviews(row["ticket"]))))

    if await asyncio.to_thread(status_only):
        said = pr.get("verdict")
        if said not in (None, "pass"):
            await asyncio.to_thread(_withdraw, store, row,
                                    "the review status on the new commit is not a pass")
            await asyncio.to_thread(
                store.add_ticket_history, row["ticket"], row["project_uid"], "merge_queue",
                "needs_review", f"the review status on the new commit is {said}; it needs a new "
                "review", BY, BY, now_utc())
            await asyncio.to_thread(store.merge_queue_delete, row["id"])
            return
        if pr.get("ci_partial"):    # the status may be there and not read: ask again
            await asyncio.to_thread(_set, store, row, "waiting_ci",
                                    "Could not read the review status on the new commit")
            return

    before_head, before = _load_before(row)
    uid = row["project_uid"]
    if same_changes(before, cmp["files"]):
        against = None          # the reviewer's verdict that ends the carry
        if await asyncio.to_thread(factory_api.outside_gate, store, uid) is None:
            def carry():
                # read now, not before the compare, so a verdict that arrived meanwhile counts; one
                # landing between this read and the write is caught by the review gate
                every = store.ticket_reviews(row["ticket"])
                crew = factory_mod.crew_rounds(every)
                last = factory_mod.reviewer_last(crew)
                if last is not None and last["verdict"] != "pass":
                    return f"the reviewer's last verdict is {last['verdict']}"
                if len(crew) < len(every) and pr.get("verdict") != "pass" and not factory_mod.same_commit(
                        (factory_mod.standing_round(crew) or {}).get("head"), before_head):
                    # an outside tool let the pull request in, and the crew's reviewer was chosen
                    # since: there is no pass of its own to carry (TR-1971)
                    return "the crew's reviewer has not passed the pull request"
                store.add_review(
                    uid, row["ticket"], (t.get("pr") or {}).get("url") or pr.get("url"), head,
                    "pass", f"Same changes against {row['base']} as the reviewed commit "
                    f"{before_head[:7]}; only the base moved", "", BY, [], {},
                    factory_mod.finding_kind, now_utc())
                return None
            against = await asyncio.to_thread(carry)
        if against is None:
            more = {"approved_head": head} if row.get("approved_head") == row["head"] else {}
            await asyncio.to_thread(_set, store, row, "queued", None, head=head,
                                    **more)     # a yes for the reviewed commit stands for the same changes
            return
        gone = "the reviewer no longer passes the pull request"
        why = f"{against}; it needs a new review"
    else:
        gone = "the branch update changed the pull request"
        why = "the branch update changed what this pull request does; it needs a new review"
    await asyncio.to_thread(_withdraw, store, row, gone)
    await asyncio.to_thread(store.add_ticket_history, row["ticket"], uid, "merge_queue",
                            "needs_review", why, BY, BY, now_utc())
    await asyncio.to_thread(store.merge_queue_delete, row["id"])


async def _run_queue(store, g: dict, fresh: dict[str, dict]) -> None:
    """Per (repo, base), in order: a row waits for its dependencies, asks at L3-review, and
    merges when it can take the claim."""
    groups: dict[tuple, list[dict]] = {}
    for row in g["rows"]:
        groups.setdefault((row["repo"], row["base"]), []).append(row)
    for (repo, base), rows in groups.items():
        turn: dict = {}         # the ticket whose branch is being brought up to date, if any
        now = now_utc()
        for row in sorted(rows, key=lambda r: _key(g, r)):
            if "by" not in turn and g["by_id"].get(row["ticket"]) and _holds_turn(row, now):
                turn.update(by=factory_mod.label(g["by_id"][row["ticket"]]),  # the first in line;
                            what=TURN_WHAT[row["state"]])                     # its merge moves the base
        for row in sorted(rows, key=lambda r: _key(g, r)):
            if row["state"] not in ("queued", "waiting_ci"):
                continue
            try:
                if factory_github.rate_low():
                    return
                t = g["by_id"].get(row["ticket"])
                if t is None:
                    continue
                if row["state"] == "waiting_ci":
                    await _after_update(store, row, t, fresh.get(row["id"]))
                    continue
                unmet = [d for d in (g["by_id"].get(x) for x in t.get("depends_on") or [])
                         if d and not factory_mod.delivered(d)]
                if unmet:               # it keeps its place; later rows that do not need it pass
                    names = ", ".join(factory_mod.label(d) for d in unmet)
                    await asyncio.to_thread(_set, store, row, "queued", f"Waiting for {names} to merge")
                    continue
                ans = fresh.get(row["id"])
                if ans is not None and not ans.get("ready"):
                    if await _back_if_failed(store, row, ans):
                        continue
                    await asyncio.to_thread(_set, store, row, "queued",
                                            "; ".join(ans.get("reasons") or []))
                    continue
                if ans is not None and not await _branch_ok(store, row, t, ans, turn):
                    continue
                level = g["level"].get(row["project_uid"], "L3-review")
                if level != AUTO and row.get("approved_head") != row["head"]:
                    await asyncio.to_thread(_ask, store, row, t)
                    if turn.get("by") in (None, factory_mod.label(t)):    # its merge, once the
                        turn.update(by=factory_mod.label(t), what=TURN_WHAT["waiting_approval"])
                    continue
                if not await asyncio.to_thread(store.merge_queue_claim, row["id"],
                                               level != AUTO):
                    continue
                row["state"] = "merging"
                await _merge(store, row, t, level)
                if row["state"] == "merged":      # the next row's dependency on it is met now
                    t["stage"] = "merged"
                    if turn.get("by") == factory_mod.label(t):    # the base moved: the next goes
                        turn.clear()
            except Exception as e:  # noqa: BLE001 - one row never stops the others
                print(f"[tares] merge queue merge of {row['id']} failed: "
                      f"{type(e).__name__}: {e}", flush=True)


async def tick(store) -> None:
    """One pass of the queue; the pull request sync calls it after each refresh. It stands
    down for the tick while GitHub says a credential has under RATE_FLOOR calls left, so the
    sync's own reads are never starved."""
    low = factory_github.rate_low()
    if low:
        left = ", ".join(f"{api}: {n} left" for api, n in sorted(low.items()))
        print(f"[tares] merge queue skipped this round, GitHub's rate limit is low ({left})",
              flush=True)
        return
    await _recover(store)
    g = await asyncio.to_thread(_gather, store)
    fresh = await _keep_rows(store, g)
    await asyncio.to_thread(_clear_sent_back, store, g)
    await _back_to_review(store, g)
    await _enter(store, g, fresh)
    # what changed above is in `g["rows"]` (the same dicts); re-read states the walkers wrote
    g["rows"] = await asyncio.to_thread(store.merge_queue_open)
    await asyncio.to_thread(_load_needed, store, g)
    await _run_queue(store, g, fresh)
