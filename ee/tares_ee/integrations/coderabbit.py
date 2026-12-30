# Tares enterprise licence, see ee/LICENSE
"""CodeRabbit Cloud as a review gate (TR-1970).

`CodeRabbitReview(store).verdict(pr)` reads GitHub with the cell's own credentials and answers for
one repository, one pull request and one full commit SHA. It only reads (`request_review`, below, is
the one thing that writes), and it keeps nothing between calls, so a result read with one cell's
credentials can never answer for another cell.

What opens the gate (the contract verified in TR-1969), all of it on the exact head:
  - a formal `APPROVED` review by CodeRabbit's account, known by its numeric user id and not by its
    name. It must be CodeRabbit's newest decision on that commit: a later request for changes
    replaces it, and a dismissed newest decision leaves none, whatever stood before it. Rows whose
    order is not certain close the gate (newest_decision);
  - a check run by CodeRabbit's app that finished with `success` on that commit, for this pull
    request (pull_of): two pull requests can share a commit. An approval alone
    does not say the commit was reviewed: `@coderabbitai approve` and "approve skipped reviews" give
    the same empty `APPROVED` review on a commit whose review was skipped, paused or rate limited;
  - no CodeRabbit review running on that commit, whichever started first. One that names no pull
    request may be this one's and counts.
A pull request merges on it only once the approval has stood for `approval_wait` seconds (merge_ready).

A green check, a summary or a comment without the formal approval never opens it. What GitHub
cannot show: an approval someone asked for by command after a finished review looks like any other.
Only CodeRabbit's own settings stop that (`allow_author_approval: false` in the organisation's
global overrides).

After it asked for changes, CodeRabbit can finish its review of the fix with no decision, because its
earlier comments are still open: seen on 29 Dec 2026, ten minutes long, while `@coderabbitai full review`
brought the approval with the same comments open (TR-1977). `request_review` posts that command.

V1 reads github.com only. The user id below belongs to another account on any other GitHub.

Text from CodeRabbit is data: it is stripped to plain text, cut short and never decides anything.
"""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone

import httpx

from tares import factory_github as fg
from tares import github_hosts
from tares.envelope import now_utc
from tares.integrations.review import GateUnreadable, ReviewGate
from tares.integrations.types import Field, PRRef, RepoCheck, Verdict

BOT_USER_ID = 136622811        # coderabbitai[bot] on github.com
APP_ID = 347564                # the GitHub App `coderabbitai`
CHECK_NAME = "CodeRabbit"
TITLE = "CodeRabbit"
WAIT_MINUTES = 30              # CodeRabbit's public reviews took 5 minutes at the median, 23 at most (TR-1969)

PER_PAGE = 100
MAX_PAGES = 20                 # more than this is not read, and the gate says so
TRIES = 2                      # one more try after no answer or a 5xx
CHECK_PULLS = 5                # the pull requests a repository's connection test looks at, the last ones that changed
CHECK_SECONDS = 8              # for one repository; the route allows a few more
RECENT_DAYS = 30               # a review older than this does not show that CodeRabbit works there now
FINDING_MAX = 600
# The command has to be alone on its line. The comment says which commit it is for, so a request that is
# there already is found again
ASK_COMMAND = "@coderabbitai full review"
ASK = (ASK_COMMAND + "\n\nTares asks for this once for commit {head}: CodeRabbit ended its review of it "
       "without a decision.\n\n{mark}")
ASK_MARK = "<!-- tares:full-review {head} {code} -->"
_ASKED = re.compile(r"^<!-- tares:full-review [0-9a-f]+ ([0-9a-f]{32}) -->$")
ASK_PENDING_MINUTES = 20       # a full review started 4.5 minutes after it was asked for when a push came first
FINDINGS_MAX = 50

_FULL_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_DECISIONS = ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")
_NO_DECISION = ("COMMENTED", "PENDING")
# the link CodeRabbit puts on its check run, when it names the pull request. Only the app that owns a
# check run can write it. In every one of 60 public runs that had both, it named the pull request
# GitHub lists (TR-1970)
_PULL_LINK = re.compile(r"^https://app\.coderabbit\.ai/change-stack/([\w.-]+/[\w.-]+)/pull/([1-9]\d*)(?:[?#]|$)")
_DETAILS = re.compile(r"<details\b(?:(?!<details\b).)*?</details\s*>", re.S | re.I)
# control characters and the invisible ones that reorder or hide text
_UNSEEN = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f​-‏‪-‮⁠-⁩﻿]")


def plain(text, limit: int = FINDING_MAX) -> str:
    """CodeRabbit's markdown as one line of plain text. Folded sections go with everything in them
    (they hold prompts for AI agents), and so do comments, images, tags and emphasis."""
    s = re.sub(r"<!--.*?(?:-->|$)", " ", str(text or "")[:60_000], flags=re.S)
    for _ in range(20):                                  # innermost first, so nested ones go too
        s, n = _DETAILS.subn(" ", s)
        if not n:
            break
    s = re.split(r"<details\b", s, maxsplit=1, flags=re.I)[0]          # one that never closes
    s = re.sub(r"!\[[^\]\n]*\]\([^)\n]*\)", " ", s)
    s = re.sub(r"\[([^\]\n]+)\]\([^)\n]*\)", r"\1", s)
    s = re.sub(r"</?[A-Za-z][^<>]{0,1000}>", " ", s)
    s = " ".join(_UNSEEN.sub(" ", s.replace("**", "")).split())
    return s if len(s) <= limit else s[:limit - 1].rstrip() + "…"


def _int(v) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def _by_coderabbit(item: dict) -> bool:
    user = item.get("user") or {}
    return user.get("id") == BOT_USER_ID and user.get("type") == "Bot"


def _line(c: dict) -> int:
    """The line a comment is on, 0 when that is not known. GitHub now and then answers 1 for every
    comment (seen on 16 Dec 2026, right again a second later), so a 1 is believed only when the
    comment's diff, which ends at its line, says so too."""
    line = _int(c.get("line")) or _int(c.get("original_line"))
    if line != 1:
        return line
    hunk = str(c.get("diff_hunk") or "").split("\n")
    at = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)", hunk[0])
    return int(at.group(1)) - 1 + sum(not x.startswith("-") for x in hunk[1:]) if at else 0


def _sha(v) -> str:
    return str(v or "").strip().lower()


def _time(v) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(v or ""))
    except ValueError:
        return None
    return at if at.tzinfo else None


def _when(r: dict) -> datetime | None:
    return _time(r.get("submitted_at"))


def _day(at: datetime) -> str:
    at = at.astimezone(timezone.utc)
    return f"{at:%b} {at.day}, {at.year}"


def _upper(s: str) -> str:
    return s[:1].upper() + s[1:]


def newest_decision(reviews: list[dict], head: str) -> dict | None:
    """CodeRabbit's newest formal decision on `head`, dismissed ones included. GitHub rewrites a
    dismissed review's state in place, so a dismissed newest decision is returned as it is and
    nothing older stands in for it.

    Raises GateUnreadable when the rows do not say which one is newest: one that may be a decision on
    this commit has no time or id, or the newest has no commit or state."""
    mine = [r for r in reviews if _by_coderabbit(r) and r.get("state") not in _NO_DECISION
            and _sha(r.get("commit_id")) in ("", head)]
    if not mine:
        return None
    if len(mine) > 1 and not all(_when(r) and _int(r.get("id")) for r in mine):
        raise GateUnreadable("partial", "GitHub's answer does not say which of CodeRabbit's reviews is the newest")
    last = max(mine, key=lambda r: (_when(r), _int(r.get("id")))) if len(mine) > 1 else mine[0]
    if last.get("state") not in _DECISIONS or _sha(last.get("commit_id")) != head:
        raise GateUnreadable("partial", "GitHub's answer about CodeRabbit's newest review was not complete")
    return last


def pull_of(run: dict, repo: str) -> int:
    """The pull request of `repo` a check run is for, 0 when that is not certain. GitHub lists every
    pull request with the run's branch, and none for a fork; CodeRabbit's link names the one it
    reviewed. The link decides unless GitHub's list leaves it out; without a link the list must hold
    exactly one."""
    listed = run.get("pull_requests") or []
    if not isinstance(listed, list) or not all(isinstance(p, dict) for p in listed):
        return 0
    here = f"{github_hosts.API_GITHUB_COM}/repos/{repo}/pulls/".lower()
    numbers = [_int(p.get("number")) if str(p.get("url") or "").lower() == f"{here}{p.get('number')}" else 0
               for p in listed]
    m = _PULL_LINK.match(str(run.get("details_url") or ""))
    if m:
        number = int(m.group(2)) if m.group(1).lower() == repo.lower() else 0
        return number if not numbers or number in numbers else 0
    return numbers[0] if len(numbers) == 1 else 0


def check_state(runs: list[dict], repo: str, number: int) -> tuple[str, str]:
    """(state, title) of CodeRabbit's check runs on one commit, for one pull request. `running` when
    any that is or may be this pull request's has not finished, `reviewed` when one that is its own
    finished with success, else the newest one's `skipped`, `limited`, `failed`, `cancelled` or
    `unnamed` (a success that names no pull request); `other` when every run is another pull
    request's; `none` without a run. `title` is the words of the run that decided."""
    if not runs:
        return "none", ""
    of = [(r, pull_of(r, repo)) for r in runs]
    of = sorted(((r, n) for r, n in of if n in (0, number)),
                key=lambda x: (str(x[0].get("started_at") or ""), _int(x[0].get("id"))))
    if not of:
        return "other", ""

    def title(r: dict) -> str:
        return plain((r.get("output") or {}).get("title"), 160)

    going = [r for r, _ in of if r.get("status") != "completed"]
    if going:
        return "running", title(going[-1])
    newest = of[-1][0]
    if any(n == number and r.get("conclusion") == "success" for r, n in of):
        return "reviewed", title(newest)
    conclusion, words = newest.get("conclusion"), title(newest)
    if conclusion == "neutral" and "rate limit" in words.lower():
        return "limited", words
    return {"skipped": "skipped", "cancelled": "cancelled", "success": "unnamed"}.get(conclusion, "failed"), words


def reviews_done(runs: list[dict], repo: str, number: int) -> int:
    """How many reviews of the commit CodeRabbit finished for this pull request. Its own is one; a full
    review someone asked for is a run of its own (seen on four pull requests, 29 Dec 2026)."""
    return sum(r.get("status") == "completed" and r.get("conclusion") == "success" and pull_of(r, repo) == number
               for r in runs)


def full_review_ran(runs: list[dict], repo: str, number: int, sent: datetime) -> bool:
    """Whether the full review requested at `sent` ran on the commit these check runs are on. CodeRabbit reviews a
    commit on its own first, and that review can start after the request too. So it is the run that started
    after the request and after another review of this pull request that finished. Only finished reviews count: a
    cancelled or failed check next to CodeRabbit's own review is no sign of a second one. Seen in this order on
    eight pull requests, 29 and 30 Dec 2026. On a ninth, with a push right before the request, one run did both.
    That one is not told from CodeRabbit's own review, so a later commit waits longer and is never asked for twice."""
    done = sorted(at for r in runs if r.get("status") == "completed" and r.get("conclusion") == "success"
                  and pull_of(r, repo) == number and (at := _time(r.get("started_at"))))
    return any(at >= sent and at > done[0] for at in done)


def code_of(comment: dict) -> str:
    """The code of the request a comment is, "" for any other comment: the command first, the mark with the
    code last, and not a bot's. Only Tares knows a code before its request is on the pull request, so who
    wrote it need not be asked: the token may have been replaced since."""
    lines = str(comment.get("body") or "").strip().splitlines()
    mark = _ASKED.match(lines[-1].strip()) if len(lines) > 1 and lines[0].strip() == ASK_COMMAND else None
    return mark.group(1) if mark and (comment.get("user") or {}).get("type") != "Bot" else ""


# why CodeRabbit did not review the commit, by check_state
_NOT_REVIEWED = {
    "skipped": ("skipped", "CodeRabbit skipped this commit"),
    "limited": ("rate_limited", "CodeRabbit's review limit stopped the review of this commit"),
    "cancelled": ("cancelled", "CodeRabbit's review of this commit was cancelled"),
    "failed": ("failed", "CodeRabbit's review of this commit ended with an error"),
    "unnamed": ("unnamed_check", "a CodeRabbit check finished on this commit, but neither GitHub nor CodeRabbit "
                                 "says which pull request it is for"),
}


class _Denied(Exception):
    pass


class CodeRabbitReview(ReviewGate):
    name = "coderabbit"
    title = TITLE
    ee = True
    approval_wait = 60         # it withdrew its own approval 13 s and 40 s after giving it (TR-1969)
    review_wait_minutes = WAIT_MINUTES
    # not empty: an integration without settings counts as connected on every cell, and a project's
    # lead could then pick this one before an admin connected it
    settings_schema: list = [
        Field("wait_minutes", "Minutes to wait for a review", "select",
              help="How long CodeRabbit may take on a new commit before Tares asks a person. "
                   f"Left empty, {WAIT_MINUTES}.",
              options=["15", "30", "45", "60", "90", "120", "240"])]

    def __init__(self, store=None):
        self.store = store

    async def check_connection(self, settings: dict) -> tuple[bool, str]:
        found = (await self.check_repos(settings, []))[0]
        return found.state == "reviewed", found.message

    # ── the connection test (TR-1972) ─────────────────────────────────────────
    async def check_repos(self, settings: dict, repos: list[str]) -> list[RepoCheck]:
        """What CodeRabbit left on each of `repos`. GitHub does not tell another app's credential, or a
        person's token, whether the CodeRabbit app is installed. Its reviews, checks and check suites
        stay after the app is removed, so they are told as what was seen and when, never as an app
        that is installed now; nothing found is `unverified`, never "not installed". Without `repos`, what can be said of the workspace: never more than `unverified`."""
        minutes = str(settings.get("wait_minutes") or "")
        field = self.settings_schema[0]
        if minutes and minutes not in field.options:
            bad = f"{field.label} must be one of {', '.join(field.options)}."
            return [RepoCheck(r, "invalid", bad) for r in repos or [""]]
        if repos:
            return list(await asyncio.gather(*(self._check_repo(r) for r in repos)))
        creds = await asyncio.to_thread(self.store.list_github_credentials) if self.store else []
        if not any((c.get("api_url") or github_hosts.api_url()).rstrip("/") == github_hosts.API_GITHUB_COM
                   for c in creds):
            return [RepoCheck("", "denied", "This workspace has no GitHub.com credential, so Tares cannot read "
                                            "CodeRabbit's reviews. Add one in Settings, GitHub.")]
        return [RepoCheck("", "unverified", "This workspace has a GitHub credential. That does not show that "
                          "CodeRabbit reviews a repository: check each project's repositories in the project's "
                          "Settings, under Review.")]

    async def _check_repo(self, repo: str) -> RepoCheck:
        if not re.match(r"^[\w.-]+/[\w.-]+$", repo):
            return RepoCheck(repo, "invalid", "Tares does not know which GitHub repository this is. Hand it over "
                                              "as owner/name.")
        try:
            return await asyncio.wait_for(self._with_credential(repo, lambda cx: self._seen(cx, repo)), CHECK_SECONDS)
        except asyncio.TimeoutError:
            return RepoCheck(repo, "unreadable", "GitHub did not answer in time. Try again in a moment.")
        except GateUnreadable as e:
            return RepoCheck(repo, "denied" if e.cause == "denied" else "unreadable", f"{_upper(str(e))}.")

    async def _seen(self, cx, repo: str) -> RepoCheck:
        """What CodeRabbit left on the repository's last pull requests and commits."""
        base = f"{github_hosts.API_GITHUB_COM}/repos/{repo}"
        pulls = self._json(await self._get(cx, f"{base}/pulls", repo, "pr", {
            "state": "all", "sort": "updated", "direction": "desc", "per_page": CHECK_PULLS}), list)
        pulls = [p for p in pulls if isinstance(p, dict) and _int(p.get("number"))
                 and _FULL_SHA.match(_sha((p.get("head") or {}).get("sha")))]

        async def of(p: dict) -> tuple[dict, list[datetime], dict | None, str]:
            """(the pull request, when CodeRabbit left something on it, its newest decision on any commit,
            the state of its check on the commit it decided on, else on the last one)."""
            ours = [r for r in await self._pages(cx, f"{base}/pulls/{p['number']}/reviews", repo, "pr")
                    if _by_coderabbit(r)]
            last = max((r for r in ours if r.get("state") in ("APPROVED", "CHANGES_REQUESTED") and _when(r)
                        and _FULL_SHA.match(_sha(r.get("commit_id")))), key=_when, default=None)
            runs = await self._runs(cx, repo, _sha(last["commit_id"] if last else p["head"]["sha"]))
            state = check_state(runs, repo, p["number"])[0]
            left = [*map(_when, ours), *(_time(r.get("started_at")) for r in runs if state not in ("none", "other"))]
            return p, left, last, state

        read = await asyncio.gather(*(of(p) for p in pulls))
        now = datetime.now(timezone.utc)
        decided, there = [], []        # (when, pull request, review); (pull request, what was seen, when)
        for p, left, last, check in read:
            if last and check == "reviewed":
                decided.append((_when(last), p, last))
            elif left:
                there.append((p, "a decision without a finished check (reviews.review_progress must be on)"
                              if last and check in ("none", "other") else
                              "a finished check and no approval or request for changes (reviews.auto_approvals.enabled "
                              "must be on)" if check == "reviewed" else
                              _NOT_REVIEWED[check][1] if check in _NOT_REVIEWED else
                              "a review that is still going" if check == "running" else "a comment and no decision",
                              max((at for at in left if at), default=None)))
        now_there = "GitHub does not tell Tares whether the app is installed there now."
        recent = [d for d in decided if now - d[0] <= timedelta(days=RECENT_DAYS)]
        if recent:
            at, p, last = max(recent, key=lambda d: d[0])
            approved = any(r["state"] == "APPROVED" for _, _, r in recent)
            return RepoCheck(repo, "reviewed",
                             f"CodeRabbit {'approved' if last['state'] == 'APPROVED' else 'asked for changes on'} pull "
                             f"request #{p['number']} on {_day(at)}."
                             f" {now_there}" + ("" if approved else " Tares has not seen it approve one here yet: "
                                "reviews.auto_approvals.enabled must be on."), str(last.get("html_url") or ""))
        test = ("Open a small pull request that is not a draft, wait for CodeRabbit's review, then check again.")
        if there:
            p, what, at = there[0]
            return RepoCheck(repo, "seen", f"CodeRabbit was seen on this repository, with no finished review that "
                             f"decides. On pull request #{p['number']}{f' on {_day(at)}' if at else ''}: {what}. "
                             f"{now_there} {test}",
                             github_hosts.pr_url(repo, p["number"]))
        # GitHub opens a check suite on each new commit for every app installed there that may write checks,
        # and keeps it when the app is removed
        for ref in [_sha(p["head"]["sha"]) for p in pulls[:1]] + ["HEAD"]:
            got = self._json(await self._get(cx, f"{base}/commits/{ref}/check-suites", repo, "check-runs",
                                             {"app_id": APP_ID, "per_page": 1}), dict)
            suites = [s for s in got.get("check_suites") or [] if isinstance(s, dict)
                      and (s.get("app") or {}).get("id") == APP_ID]
            if suites:
                at = _time(suites[0].get("created_at"))
                on = f" of {_day(at)}" if at else ""
                return RepoCheck(repo, "seen", f"The CodeRabbit app had access to this repository at a commit{on}, and "
                                               f"Tares has seen no review by it. {now_there} {test}")
        sign = (f". Its last review Tares can see is from {_day(max(d[0] for d in decided))}." if decided else
                "; GitHub shows no sign of it.")
        return RepoCheck(repo, "unverified", f"Tares cannot tell whether CodeRabbit is installed here{sign} Install the CodeRabbit app on this repository on GitHub. {test}")

    # ── the interface ─────────────────────────────────────────────────────────
    async def verdict(self, pr: PRRef) -> Verdict:
        repo, number, head = self._asked(pr)
        got = await self._read(repo, number, head)
        return self._judge(got, head, str(getattr(pr, "url", "") or "") or github_hosts.pr_url(repo, number))

    async def findings(self, pr: PRRef) -> list[str]:
        return (await self.verdict(pr)).findings

    async def request_review(self, pr: PRRef, code: str, earlier: list[dict]) -> str:
        """Ask CodeRabbit on the pull request for a full review of `pr.head` (TR-1977) and give the comment's
        link, "" when it is not needed. A request that is there with this `code` is given, not repeated. Right
        before the comment is sent everything is read again, the head last: a decision, a new commit or a
        review that runs meanwhile needs no request. The comment is sent once: whether GitHub took it when
        no answer came is seen by the next call.

        CodeRabbit reviews the commit it finds when it starts, not the one the comment names. Seen on 30 Dec
        2026 with a push right before the comment: its own review of the new commit came first, without a
        decision, and the full one three minutes later. So a request for one of the `earlier` commits (rows of
        review_requests) that never ran (full_review_ran) is on its way to this one, and Tares waits for it. With a push
        right after the comment CodeRabbit gave the request up instead ("Review failed"), hence the limit.

        A person's token writes it. CodeRabbit does nothing on a command from a bot, which a GitHub App is
        (29 Dec 2026: the same comment on the same commit started a review only when a person wrote it)."""
        repo, number, head = self._asked(pr)
        comments = f"{github_hosts.API_GITHUB_COM}/repos/{repo}/issues/{number}/comments"
        # a GitHub App's token is not a person's (GitHub starts those with `ghs_`)
        people = [tok for tok, api in await fg._tokens(self.store, repo)
                  if api == github_hosts.API_GITHUB_COM and not tok.startswith("ghs_")]
        if not people:
            raise GateUnreadable("denied", "CodeRabbit only acts on a person's comment, and this workspace has no "
                                           "GitHub.com personal access token (Settings, GitHub)")

        async def ask(cx) -> str:
            there = {code_of(c): c for c in await self._pages(cx, comments, repo, "pr")}
            if code in there:
                return str(there[code].get("html_url") or "") or github_hosts.pr_url(repo, number)
            since = now_utc() - timedelta(minutes=ASK_PENDING_MINUTES)
            runs: dict[str, list[dict]] = {}          # commit -> its check runs
            for r in earlier:
                # one whose answer got lost is not on record, but it is on the pull request. GitHub's time for it
                # comes first: the check runs it is compared with do not use this machine's clock
                sent = r["code"] in there and _time(there[r["code"]].get("created_at"))
                at = r["asked_at"] or (r["code"] in there and (sent or since))
                if not at or at < since:
                    continue
                on = [e["head"] for e in earlier if e["tried_at"] >= r["tried_at"]]     # where it can have run
                for of in on:
                    if of not in runs:
                        runs[of] = await self._with_credential(repo, lambda any_cx: self._runs(any_cx, repo, of))
                if not any(full_review_ran(runs[of], repo, number, sent or at) for of in on):
                    return ""
            if not self._judge(await self._read(repo, number, head), head, "").askable:
                return ""
            try:
                r = await cx.post(comments, json={"body": ASK.format(head=head, mark=ASK_MARK.format(head=head, code=code))})
            except httpx.HTTPError as e:
                raise GateUnreadable("transient", f"GitHub did not answer ({type(e).__name__})") from None
            fg.note_rate(github_hosts.API_GITHUB_COM, r)
            if r.status_code == 201:
                return str(self._json(r, dict).get("html_url") or "") or github_hosts.pr_url(repo, number)
            if fg._refused(r):
                raise _Denied(f"GitHub refused the comment on {repo} (HTTP {r.status_code}): the personal access token "
                              "needs the permission Pull requests: write")
            raise GateUnreadable("transient", f"GitHub answered HTTP {r.status_code} to the comment")

        return await self._with_credential(repo, ask, people)

    # ── the answer ────────────────────────────────────────────────────────────
    def _judge(self, got: dict, head: str, url: str) -> Verdict:
        def say(state: str, cause: str, summary: str, at: dict | None = None, findings=(), unread="",
                askable=False) -> Verdict:
            return Verdict(state, head=head, by=TITLE, summary=summary, findings=list(findings),
                           url=str((at or {}).get("html_url") or "") or url,
                           review_id=str((at or {}).get("id") or ""), cause=cause, unread=unread, askable=askable)

        pull, reviews = got["pull"], got["reviews"]
        if _sha((pull.get("head") or {}).get("sha")) != head:
            return say("pending", "head_moved", "The pull request got a new commit while its review was read")
        last = newest_decision(reviews, head)
        decided = (last or {}).get("state")
        check, title = check_state(got["runs"], *got["of"])
        said = f" ({title})" if title else ""
        if decided == "CHANGES_REQUESTED":
            return say("changes", "", *self._asked_for(last, got["comments"]), unread="" if got["comments"] is not None
                       else "CodeRabbit's line comments, which Tares could not read on GitHub yet")
        if check == "running":
            return say("pending", "running", f"CodeRabbit is reviewing this commit{said}", last)
        if decided == "APPROVED" and check == "reviewed":
            return say("approved", "", "CodeRabbit reviewed and approved this commit", last)
        if decided == "APPROVED":
            why = (f"{_NOT_REVIEWED[check][1]}{said}" if check in _NOT_REVIEWED else
                   "CodeRabbit's check on it is for another pull request" if check == "other" else
                   "no finished CodeRabbit check is on it (reviews.review_progress must be on)")
            return say("none", "approved_unreviewed",
                       f"CodeRabbit approved this commit without a finished review: {why}. "
                       "Ask for one with @coderabbitai full review", last)
        if decided == "DISMISSED":
            return say("none", "dismissed", "CodeRabbit's decision on this commit was dismissed; it needs a new "
                       "review", last)
        if check in _NOT_REVIEWED:
            cause, words = _NOT_REVIEWED[check]
            return say("none", cause, f"{words[0].upper()}{words[1:]}{said}")
        if check == "reviewed":
            return say("none", "no_decision", "CodeRabbit finished its review without approving this commit or asking "
                       "for changes. Open findings or a failing pre-merge check can hold its approval; "
                       "reviews.auto_approvals.enabled must be on",
                       askable=pull.get("state") == "open" and not pull.get("draft")
                       and reviews_done(got["runs"], *got["of"]) < 2 and any(       # else it had its full review
                           _by_coderabbit(r) and r.get("state") == "CHANGES_REQUESTED"
                           and _sha(r.get("commit_id")) not in ("", head) for r in reviews))
        if pull.get("draft"):
            return say("none", "draft", "The pull request is a draft, which CodeRabbit does not review by default")
        older = [r for r in reviews if _by_coderabbit(r) and r.get("state") in _DECISIONS]
        if older:
            return say("stale", "old_head", "CodeRabbit reviewed an older commit; this one has no review yet",
                       max(older, key=lambda r: str(r.get("submitted_at") or "")))
        return say("none", "not_started", "CodeRabbit has not reported on this commit")

    @staticmethod
    def _asked_for(review: dict, comments: list[dict] | None) -> tuple[str, dict, list[str]]:
        """(summary, the review, its findings) for a request for changes. One finding per comment the
        review put on a line; with none, one that points at the review, so a missing detail never
        reads as a clean review."""
        link = str(review.get("html_url") or "")
        found = []
        for c in comments or []:
            if not _by_coderabbit(c) or c.get("pull_request_review_id") != review.get("id"):
                continue
            text = plain(c.get("body"))
            where = plain(c.get("path"), 300)
            line = _line(c)
            if where and line:
                where += f":{line}"
            found.append(f"{where + ': ' if where else ''}{text or 'see the comment'} "
                         f"({c.get('html_url') or link})")
        more = len(found) - FINDINGS_MAX
        if more > 0:
            found = found[:FINDINGS_MAX] + [f"{more} more findings are in the review ({link})"]
        if found:
            n = len(found) if more <= 0 else more + FINDINGS_MAX
            return f"CodeRabbit asked for changes: {n} finding{'' if n == 1 else 's'}", review, found
        body = plain(review.get("body"), 300)
        why = ("its line comments could not be read" if comments is None else "it put no comment on a line")
        return (f"CodeRabbit asked for changes; {why}", review,
                [f"CodeRabbit asked for changes and {why}" + (f". It says: {body}" if body else "")
                 + f". Read the review ({link})"])

    # ── GitHub ────────────────────────────────────────────────────────────────
    def _asked(self, pr: PRRef) -> tuple[str, int, str]:
        if self.store is None:
            raise RuntimeError("the CodeRabbit review gate needs the cell's store")
        repo, number, head = str(pr.repo or "").strip(), int(pr.number or 0), _sha(pr.head)
        if not re.match(r"^[\w.-]+/[\w.-]+$", repo) or number < 1 or not _FULL_SHA.match(head):
            raise GateUnreadable("error", "CodeRabbit's review is read for a repository, a pull request number and "
                                          "a full commit SHA")
        return repo, number, head

    async def _read(self, repo: str, number: int, head: str) -> dict:
        """Everything the answer needs, read with one credential: a credential GitHub refuses any
        part to is passed over for the next one. Raises GateUnreadable when none can read it all."""
        return await self._with_credential(repo, lambda cx: self._read_all(cx, repo, number, head))

    async def _with_credential(self, repo: str, read, tokens: list[str] | None = None):
        """What `read(client)` answers with the first of `tokens` GitHub does not refuse, by default every
        GitHub.com credential."""
        if tokens is None:
            tokens = [tok for tok, api in await fg._tokens(self.store, repo) if api == github_hosts.API_GITHUB_COM]
        if not tokens:
            raise GateUnreadable("denied", "no GitHub.com credential on this Tares can read the review "
                                           "(Settings, GitHub)")
        refused = ""
        for tok in tokens:
            async with httpx.AsyncClient(timeout=8, transport=fg._transport, headers=fg._headers(tok)) as cx:
                try:
                    return await read(cx)
                except _Denied as e:
                    refused = str(e)
        raise GateUnreadable("denied", refused)

    async def _read_all(self, cx, repo: str, number: int, head: str) -> dict:
        base = f"{github_hosts.API_GITHUB_COM}/repos/{repo}"
        reviews = await self._pages(cx, f"{base}/pulls/{number}/reviews", repo, "pr")
        runs = await self._runs(cx, repo, head)
        comments: list[dict] | None = []
        if (newest_decision(reviews, head) or {}).get("state") == "CHANGES_REQUESTED":
            try:      # the decision stands without its details; what is missing is said
                comments = await self._pages(cx, f"{base}/pulls/{number}/comments", repo, "pr")
            except (GateUnreadable, _Denied):
                comments = None
        # the pull request last: a push during the reads above shows as another head
        pull = self._json(await self._get(cx, f"{base}/pulls/{number}", repo, "pr"), dict)
        if (_int(pull.get("number")) != number
                or str(((pull.get("base") or {}).get("repo") or {}).get("full_name") or "").lower() != repo.lower()):
            raise GateUnreadable("error", f"GitHub answered with another pull request than {repo}#{number}")
        return {"reviews": reviews, "runs": runs, "comments": comments, "pull": pull, "of": (repo, number)}

    async def _runs(self, cx, repo: str, head: str) -> list[dict]:
        """CodeRabbit's check runs on the commit, known by its app."""
        url = f"{github_hosts.API_GITHUB_COM}/repos/{repo}/commits/{head}/check-runs"
        return [r for r in await self._pages(cx, url, repo, "check-runs",
                                             {"check_name": CHECK_NAME, "filter": "all"}, "check_runs")
                if (r.get("app") or {}).get("id") == APP_ID and r.get("name") == CHECK_NAME
                and _sha(r.get("head_sha")) == head]

    async def _pages(self, cx, url: str, repo: str, what: str, params: dict | None = None,
                     key: str = "") -> list[dict]:
        """Every entry of a list GitHub gives in pages. A page that fails, or more pages than
        MAX_PAGES, raises: part of the list is never taken for all of it."""
        out: list[dict] = []
        for page in range(1, MAX_PAGES + 1):
            r = await self._get(cx, url, repo, what, {**(params or {}), "per_page": PER_PAGE, "page": page})
            got = self._json(r, dict if key else list)
            items = got.get(key) if key else got
            if not isinstance(items, list) or not all(isinstance(x, dict) for x in items):
                raise GateUnreadable("partial", "GitHub's answer about the review was not complete")
            out += items
            if 'rel="next"' not in r.headers.get("link", "") and len(items) < PER_PAGE:
                if key and _int(got.get("total_count")) > len(out):
                    raise GateUnreadable("partial", "GitHub gave only part of the checks on this commit")
                return out
        raise GateUnreadable("partial", f"GitHub holds more than the {MAX_PAGES * PER_PAGE} entries Tares reads for "
                                        "one pull request")

    @staticmethod
    def _json(r, kind: type):
        try:
            got = r.json()
        except ValueError:
            got = None
        if not isinstance(got, kind):
            raise GateUnreadable("partial", "GitHub's answer about the review was not complete")
        return got

    async def _get(self, cx, url: str, repo: str, what: str, params: dict | None = None):
        """A 200 from GitHub. Raises _Denied when this credential may not read it, GateUnreadable for
        a spent rate limit and, after TRIES, for no answer or a server error. Messages never hold the
        token or GitHub's own text."""
        said = ""
        for n in range(TRIES):
            if n:
                await asyncio.sleep(0.2)
            try:
                r = await cx.get(url, params=params)
            except httpx.HTTPError as e:
                said = f"GitHub did not answer ({type(e).__name__})"
                continue
            fg.note_rate(github_hosts.API_GITHUB_COM, r)
            if r.status_code == 200:
                return r
            if r.status_code == 429 or fg._unread("", r)["limited"]:
                raise GateUnreadable("transient", "GitHub's rate limit is spent; the review is read again later")
            if fg._refused(r):
                more = (". A fine-grained personal token cannot hold Checks; use the Tares GitHub App or a classic "
                        "token" if what == "check-runs" else "")
                raise _Denied(fg.denied_read(r.status_code, repo, what) + more)
            said = f"GitHub answered HTTP {r.status_code}"
            if r.status_code < 500:
                break
        raise GateUnreadable("transient", f"{said}; the review is read again later")
