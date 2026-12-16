"""merge_ready (TR-855): one answer to "may this pull request merge?".

It combines three things the project's integrations decide: the review gate's verdict on the
head (`review`), the CI source's state for it (`ci`) and the guardrails' decisions before a merge
(`guardrails`). `merge_ready(store, pr_ref)` returns

    {ready, reasons, head, pr, ticket, project, review, ci, guardrails}

`ready` is True only when the pull request is open and not a draft, the review gate approved the
current head, CI is `success` (or `none`, a project with no CI) and no guardrail blocks. `reasons`
is a list of plain sentences, one per thing that holds the merge back; it is empty exactly when
`ready` is True. A guardrail that only warns adds nothing to `reasons`; it is listed in
`guardrails` with `warn_only` true.

The pull request must belong to a ticket (its ticket names the project, so which integrations
apply). Nothing here raises: an empty or bad reference, no ticket, a failed GitHub read, a
review gate or CI source that cannot be reached, a bad `required` list, all come back as
`ready` False with a reason. Nothing merges here; the merge queue (merge_queue.py) does that.

The time of each part (`pr_read`, `review`, `ci`, `pr_files`, `guardrails`) is reported on
`tares_route_phase_seconds` (TR-1476), so a slow answer shows which part it waited for.
"""
from __future__ import annotations

import asyncio
from . import factory as factory_mod
from . import factory_github
from . import metrics
from .envelope import now_utc
from .integrations import hooks, registry, resolve
from .integrations.review import CREW_REVIEWED_GATES, GateUnreadable
from .integrations.types import DENIED_LEAD, PRRef


ROUTE = "merge_ready"      # the label its phases carry on tares_route_phase_seconds (TR-1476)


def _answer(ready: bool, reasons: list[str], **more) -> dict:
    return {"ready": ready, "reasons": reasons, "head": more.pop("head", ""),
            "pr": more.pop("pr", None), "ticket": more.pop("ticket", None),
            "project": more.pop("project", None), "review": more.pop("review", None),
            "ci": more.pop("ci", None), "guardrails": more.pop("guardrails", [])}


def no_ticket(repo: str, number: int) -> dict:
    """The answer for a pull request no ticket has. The route gives it too for a PR whose ticket
    is in a project the caller cannot see, so the two cannot be told apart."""
    return _answer(False, [f"No ticket has {repo}#{number} as its pull request, so Tares "
                           "does not know which project's rules apply"],
                   pr={"repo": repo, "number": number})


async def merge_ready(store, pr_ref: str, source: str | None = None) -> dict:
    """The answer for the pull request `pr_ref` (a PR URL or `owner/repo#12`). `source` is the
    cell's Claude Code source name, which the local CI integration reads the sessions from."""
    parsed = factory_github.parse_pr(pr_ref)
    if parsed is None:
        said = str(pr_ref or "").strip()
        return _answer(False, [("The pull request reference is empty" if not said else
                                f"{said[:80]!r} is not a pull request reference")
                               + ": give a PR URL or owner/repo#12"])
    repo, number = parsed
    t = await asyncio.to_thread(store.ticket_for_pr, repo, number)
    if t is None:
        return no_ticket(repo, number)
    uid = t["project"]
    base = {"ticket": factory_mod.label(t), "project": uid}
    with metrics.phase(ROUTE, "pr_read"):
        pr = await factory_github.read_pr(store, repo, number, prev=t.get("pr"))
    head = str(pr.get("head") or "").strip()
    brief = {"repo": repo, "number": number, "url": pr.get("url") or "",
             "state": pr.get("state"), "draft": bool(pr.get("draft")),
             "merged": bool(pr.get("merged")), "base": pr.get("base") or "",
             # TR-858: GitHub's own answer on whether it merges (None while it works it out)
             "mergeable": pr.get("mergeable"), "mergeable_state": pr.get("mergeable_state")}
    if pr.get("error"):
        # read_pr keeps the ticket's last snapshot (head, state, draft) when a read fails; none of
        # that is a fresh answer, so a failed read stops here whatever it kept
        return _answer(False, [f"GitHub could not be read for {repo}#{number}: {pr['error']}"],
                       pr={"repo": repo, "number": number, "url": brief["url"]}, **base)
    reasons: list[str] = []
    if pr.get("merged"):
        reasons.append("The pull request is already merged")
    elif pr.get("state") and pr.get("state") != "open":
        reasons.append("The pull request is closed")
    elif pr.get("draft"):
        reasons.append("The pull request is a draft")
    if not head:
        reasons.append("The pull request has no head commit")
    short = head[:7]
    ref = PRRef(repo=repo, number=number, head=head, base=pr.get("base") or "",
                url=pr.get("url") or "", ticket=t["id"], project_uid=uid)

    # ── the review gate ──
    review = {"integration": "", "state": "none", "head": head, "by": "", "summary": "",
              "findings": [], "url": "", "cause": ""}
    try:
        eff = resolve.effective("review", uid, store=store)
        review["integration"] = eff.integration
        cls = registry.get("review", eff.integration)
        mark = await before_read(store, t, cls)
        with metrics.phase(ROUTE, "review"):
            v = await cls(store).verdict(ref)
        review.update({"state": v.state, "by": v.by, "summary": v.summary,
                       "findings": list(v.findings), "url": v.url, "cause": v.cause})
        # an outside tool says why it has no approval; the crew's reviewer gives no cause
        why = f": {v.summary}" if v.cause and v.summary else ""
        if v.state == "approved" and v.head and head and not factory_mod.same_commit(v.head, head):
            review["state"] = "stale"
            reasons.append(f"The review was for an older commit; {short} is not reviewed yet")
        elif v.state == "approved":
            held = await approval_hold(store, t, eff.integration, cls, v, head, mark)
            if held:
                reasons.append(held)
        elif v.state == "changes":
            who = v.by or eff.integration or "The review"
            first = (v.findings[0] if v.findings else "") or v.summary or "see the findings"
            reasons.append(f"{who} asked for changes on {short}: {str(first)[:160]}")
        elif v.state == "stale":
            reasons.append(f"The review was for an older commit; {short} is not reviewed yet")
        elif v.state == "pending":
            reasons.append(f"The review of {short} is still pending{why}")
        else:
            reasons.append(f"{short} is not reviewed yet{why}")
    except GateUnreadable as e:
        review.update({"state": "error", "cause": e.cause, "summary": str(e)})
        reasons.append(f"The review gate could not be read: {e}")
    except Exception as e:  # noqa: BLE001 - one slot failing must not hide the other two
        review["state"] = "error"
        reasons.append(f"The review gate could not be read: {type(e).__name__}: {e}")

    # ── CI ──
    ci = {"integration": "", "state": "none", "head": head, "failing": [], "summary": "", "url": ""}
    try:
        eff = resolve.effective("ci", uid, store=store)
        ci["integration"] = eff.integration
        cls = registry.get("ci", eff.integration)
        inst = cls(store, source=source) if eff.integration == "local" else cls(store)
        with metrics.phase(ROUTE, "ci"):
            c = await inst.state(ref, [])
        unread = str(getattr(c, "unread", "") or "")
        ci.update({"state": c.state, "failing": list(c.failing), "summary": c.summary or unread,
                   "url": c.url})
        if c.state == "failure":
            names = ", ".join(c.failing)
            reasons.append(f"CI is failing on {short}" + (f": {names}" if names else "") +
                           (f" ({c.summary})" if c.summary and not names else ""))
        elif c.state == "pending" and c.summary.startswith(DENIED_LEAD):   # TR-1890: refused, not unfinished
            reasons.append(f"CI could not be read on {short}: {c.summary}")
        elif c.state == "pending" and unread:
            # not "not finished": a refused read stays refused, and waiting does not change it (TR-1862)
            reasons.append(f"CI could not be read in full on {short}: {unread}")
        elif c.state == "pending":
            reasons.append(f"CI is not finished on {short}" + (f": {c.summary}" if c.summary else ""))
    except ValueError as e:
        ci["state"] = "error"
        reasons.append(f"The project's required checks are not valid: {e}")
    except Exception as e:  # noqa: BLE001
        ci["state"] = "error"
        reasons.append(f"CI could not be read: {type(e).__name__}: {e}")

    # ── guardrails ──
    rails: list[dict] = []
    try:
        with metrics.phase(ROUTE, "pr_files"):
            files = await factory_github.pr_files(store, repo, number)
        with metrics.phase(ROUTE, "guardrails"):
            decisions = await hooks.run("pre_merge", uid, {
                "repo": repo, "pr": number, "number": number, "head": head, "base": ref.base,
                "files": [{"path": f.get("filename") or "", "additions": int(f.get("additions") or 0),
                           "deletions": int(f.get("deletions") or 0)} for f in files or []],
                "ticket": base["ticket"], "url": ref.url,
                "review": {"state": review["state"], "by": review["by"]},
                "ci": {"state": ci["state"], "failing": list(ci["failing"])}}, ticket=t["id"])
        for d in decisions or []:
            rails.append({"allow": bool(d.allow), "reason": d.reason,
                          "integration": d.integration, "warn_only": bool(d.warn_only)})
            if not d.allow and not d.warn_only:
                reasons.append(f"Blocked by {d.integration or 'a guardrail'}: {d.reason or 'no reason given'}")
    except Exception as e:  # noqa: BLE001 - a guardrail that cannot be reached blocks
        rails.append({"allow": False, "reason": f"{type(e).__name__}: {e}",
                      "integration": "", "warn_only": False})
        reasons.append(f"The guardrails could not be checked: {type(e).__name__}: {e}")
    return _answer(not reasons, reasons, head=head, pr=brief, review=review, ci=ci,
                   guardrails=rails, **base)


async def before_read(store, t: dict, cls) -> tuple:
    """What `approval_hold` needs from before the gate `cls` is asked about `t`."""
    if not getattr(cls, "approval_wait", 0):
        return ()
    from . import factory_api       # here: factory_api imports this module
    return await asyncio.to_thread(factory_api.rounds_mark, store, t["id"])


async def approval_hold(store, t: dict, name: str, cls, v, head: str, mark: tuple) -> str:
    """Why the approval `v` of an outside gate is not old enough to merge `t`'s pull request on, or ""
    (TR-1971). A gate with no `approval_wait` never holds one.

    The wait runs from the ticket's review round: the tool's review id, the full head and when Tares
    first saw it, so reading it again and a restart change nothing. An approval with no such round is
    being seen for the first time and gets one now. Another approval, also of the same commit, has
    another id and so a round and a wait of its own; so has one that was withdrawn and given again.
    `mark` is `before_read`: an answer that another one overtook starts nothing, and holds."""
    wait = int(getattr(cls, "approval_wait", 0) or 0)
    if not wait:
        return ""
    from . import factory_api       # here: factory_api imports this module

    def seen():
        with store._swrite:         # a fresh read, after any write that is under way
            last = factory_mod.standing_round(store.ticket_reviews(t["id"]))
        if (last and last["gate"] == name and last["verdict"] == "pass" and not last["withdrawn_at"]
                and v.review_id and last["source_id"] == v.review_id
                and str(last["head"] or "").lower() == head.lower()):
            return last["at"]
        return None

    at = await asyncio.to_thread(seen)
    if at is None:
        await factory_api.keep_verdict(store, t, t.get("pr") or {}, head, name, v, mark)
        at = await asyncio.to_thread(seen)
    by, short = v.by or name, head[:7]
    if at is None:
        return f"{by}'s approval of {short} is not on the ticket yet, so its {wait} second wait has not started"
    if (now_utc() - at).total_seconds() < wait:
        return f"{by} approved {short}; Tares merges once the approval has stood for {wait} seconds"
    return ""


async def review_gone(store, ans: dict, t: dict) -> str:
    """Why the approval in `ans`, a ready answer of merge_ready for the ticket `t`, no longer stands, or
    "" (TR-1971). An approval that replaced the one in `ans` has to stand for its own wait first.
    Only an outside review gate is asked again: the crew's own rounds are on this cell. Every doubt is
    a reason: a gate that cannot be read, another gate chosen since, anything but an approval of this
    very commit. GitHub has no merge that depends on a review, so a verdict taken back in the moment
    between this read and the merge call is not seen."""
    uid = t["project"]
    was, head, pr = (ans.get("review") or {}).get("integration") or "", ans.get("head") or "", ans.get("pr") or {}
    try:
        name = (await asyncio.to_thread(resolve.effective, "review", uid, store=store)).integration
        if name in CREW_REVIEWED_GATES and (not was or was in CREW_REVIEWED_GATES):
            return ""
        if name != was:
            return "The project's reviewer changed while the pull request was about to merge"
        cls = registry.get("review", name)
        mark = await before_read(store, t, cls)
        v = await cls(store).verdict(
            PRRef(repo=pr.get("repo") or "", number=int(pr.get("number") or 0), head=head,
                  base=pr.get("base") or "", url=pr.get("url") or "", ticket=t["id"], project_uid=uid))
        if v.state == "approved" and (not v.head or factory_mod.same_commit(v.head, head)):
            return await approval_hold(store, t, name, cls, v, head, mark)
        return (f"{v.by or name} no longer approves {head[:7]}"
                + (f": {v.summary}" if v.cause and v.summary else ""))
    except Exception as e:  # noqa: BLE001 - no answer is no approval
        return f"The review gate could not be read: {e if isinstance(e, GateUnreadable) else type(e).__name__}"
