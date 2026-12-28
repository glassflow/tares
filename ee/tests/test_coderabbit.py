# Tares enterprise licence, see ee/LICENSE
"""The CodeRabbit review gate (TR-1970): what it answers for what GitHub holds.

GitHub is a fake transport. `fixtures/coderabbit_github.json` holds sanitized public payloads
(captured 16 Dec 2026 for TR-1969): the shapes, states, times and commit relations are GitHub's and
CodeRabbit's own, the names, ids, SHAs and prose are made up. Cases not captured are built from
them here and say so. Covered: approved, changes with findings, pending, stale, dismissed (with an
older approval on the same commit too), skipped, rate limited, an approval without a finished
review, look-alike accounts and apps, another pull request with the same commit, several pages,
failed and partial reads, a push while reading, two cells with different credentials, no token in
any message, and the registration with and without a licence.

Run: .venv/bin/python ee/tests/test_coderabbit.py
"""
import asyncio
import copy
import json
import os
import sys
import tempfile
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import licensed  # noqa: E402

import httpx  # noqa: E402

from tares import factory_github as fg  # noqa: E402
from tares import licence  # noqa: E402
from tares.integrations import registry, resolve  # noqa: E402
from tares.integrations.review import GateUnreadable  # noqa: E402
from tares.integrations.types import VERDICT_STATES, PRRef  # noqa: E402
from tares_ee.integrations import coderabbit as cr  # noqa: E402

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "coderabbit_github.json")) as f:
    CAPTURED = json.load(f)
REPO, N = "acme/widgets", 41
TOKEN = "ghp_secretsecretsecret"


class Cell:
    """The two credential reads the gate makes of a cell's store."""
    def __init__(self, *tokens, api=None):
        self.creds = [{"name": f"c{i}", "kind": "token", "token": t, "api_url": api} for i, t in enumerate(tokens)]

    def list_github_credentials(self):
        return self.creds

    def get_github_credential(self, name):
        return next((c for c in self.creds if c["name"] == name), None)


class GitHub(httpx.AsyncBaseTransport):
    """One pull request. `may` is the tokens that can read it; `fail` maps a part of the path to a
    status, an exception or a body; `seen` keeps the calls."""
    def __init__(self, case, may=(TOKEN,), fail=None, per_page=None):
        self.c, self.may, self.fail, self.per, self.seen = case, may, fail or {}, per_page, []

    async def handle_async_request(self, req):
        u = urlsplit(str(req.url))
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        self.seen.append((req.method, u.path, q))
        if req.headers["authorization"].removeprefix("Bearer ") not in self.may:
            return httpx.Response(404, json={"message": "Not Found"})
        for part, what in self.fail.items():
            if u.path.endswith(part):
                what = what(q) if callable(what) else what
                if isinstance(what, Exception):
                    raise what
                if isinstance(what, httpx.Response):
                    return what
                if what is not None:
                    return httpx.Response(what, json={"message": "no"})
        root, key = f"/repos/{REPO}", None
        if u.path == f"{root}/pulls/{N}":
            return httpx.Response(200, json=self.c["pull"])
        if u.path == f"{root}/pulls/{N}/reviews":
            rows = self.c["reviews"]
        elif u.path == f"{root}/pulls/{N}/comments":
            rows = self.c["comments"]
        elif u.path == f"{root}/commits/{self.c['pull']['head']['sha']}/check-runs":
            rows, key = self.c["check_runs"], "check_runs"
        else:
            return httpx.Response(404, json={"message": "Not Found"})
        per, page = self.per or int(q["per_page"]), int(q["page"])
        cut, more = rows[(page - 1) * per:page * per], page * per < len(rows)
        return httpx.Response(200, headers={"link": '<x>; rel="next"'} if more else {},
                              json={"total_count": len(rows), key: cut} if key else cut)


def case(name) -> dict:
    return copy.deepcopy(CAPTURED[name])


def ask(c, cell=None, head=None, number=N, repo=REPO, **kw):
    """(the Verdict or the GateUnreadable, the fake)."""
    gh = GitHub(c, **kw)
    fg._transport = gh
    ref = PRRef(repo=repo, number=number, head=head or c["pull"]["head"]["sha"],
                url=f"https://github.com/{repo}/pull/{number}")
    try:
        return asyncio.run(cr.CodeRabbitReview(cell or Cell(TOKEN)).verdict(ref)), gh
    except GateUnreadable as e:
        return e, gh


def is_(v, state, cause=""):
    return getattr(v, "state", None) == state and v.cause == cause


def review(c, state, at, rid, **more):
    """A review in the captured shape, on the head unless `more` says otherwise."""
    r = copy.deepcopy(next(x for x in CAPTURED["approved_clean"]["reviews"] if x["state"] == "APPROVED"))
    return {**r, "state": state, "submitted_at": at, "id": rid, "commit_id": c["pull"]["head"]["sha"],
            "html_url": f"https://github.com/{REPO}/pull/{N}#pullrequestreview-{rid}", **more}


def of_pr(*numbers, repo=REPO):
    """GitHub's list of the pull requests a check run is for."""
    return [{"number": n, "url": f"https://api.github.com/repos/{repo}/pulls/{n}"} for n in numbers]


def link(number, repo=REPO):
    """CodeRabbit's own link on a check run, when it names the pull request."""
    return f"https://app.coderabbit.ai/change-stack/{repo}/pull/{number}"


NO_LINK = "https://coderabbit.ai?utm_source=cr_app&utm_medium=github"

print("captured payloads")
v, _ = ask(case("approved_clean"))        # a pull request from a fork: no list from GitHub, and a link without a number
ck("an approval whose finished check names no pull request does not open the gate, and says so",
   is_(v, "none", "approved_unreviewed") and "which pull request" in v.summary, v)
for _r in CAPTURED["approved_clean"]["check_runs"]:
    _r["pull_requests"] = of_pr(N)        # as GitHub gives it for a branch of the repository itself
c = case("approved_clean")
v, gh = ask(c)
ok = next(r for r in c["reviews"] if r["state"] == "APPROVED")
ck("a formal approval and a finished check on the head: approved", is_(v, "approved"), v)
ck("it names the head, the review's id and its link",
   (v.head, v.review_id, v.url, v.by) == (c["pull"]["head"]["sha"], str(ok["id"]), ok["html_url"], "CodeRabbit"), v)
ck("it only reads", {m for m, _, _ in gh.seen} == {"GET"}, gh.seen)
ck("the pull request is read last", gh.seen[-1][1].endswith(f"/pulls/{N}"), gh.seen)
ck("an approval reads no comments", not any(p.endswith("/comments") for _, p, _ in gh.seen), gh.seen)

v, _ = ask(case("changes_then_approved_same_head"))
ck("changes asked for, then approved on the same head: approved", is_(v, "approved"), v)
v, _ = ask(case("bot_dismissed_changes_then_approved"))
ck("older requests dismissed by CodeRabbit, then an approval: approved", is_(v, "approved"), v)

c = case("changes_requested_inline")
v, _ = ask(c)
ck("changes on the head, with an approval of an older one: changes", is_(v, "changes"), v)
ck("one finding per line comment, with its file, line and link",
   len(v.findings) == 2 and v.findings[0].startswith(f"src/queue.py:{c['comments'][0]['line']}: ")
   and c["comments"][0]["html_url"] in v.findings[0], v.findings)
ck("a finding is plain text", "The retry counter is never reset." in v.findings[0]
   and not any(x in " ".join(v.findings) for x in ("<", "**", "Prompt for AI", "@coderabbitai")), v.findings)
for hunk, want in (("@@ -80,6 +85,7 @@ def f():\n a\n-b\n+c\n d\n+e", "src/queue.py:88: "), ("@@ -0,0 +1 @@\n+a", "src/queue.py:1: "),
                   ("", "src/queue.py: ")):
    c["comments"][0].update(line=1, original_line=1, diff_hunk=hunk)
    v, _ = ask(c)
    ck(f"GitHub says line 1: the comment's diff decides ({want.strip()})", v.findings[0].startswith(want), v.findings[0])

c = case("approval_withdrawn_same_head")
v, _ = ask(c)
ck("an approval CodeRabbit withdrew on the same head: dismissed, not approved", is_(v, "none", "dismissed"), v)

v, _ = ask(case("approved_by_command_rate_limited"))
ck("an approval by command on a commit whose review was rate limited does not open the gate",
   is_(v, "none", "approved_unreviewed") and "rate limited" in v.summary, v)
v, _ = ask(case("approved_commit_status_mode"))
ck("an approval with only a commit status does not open the gate, and says which setting to turn on",
   is_(v, "none", "approved_unreviewed") and "review_progress" in v.summary, v)
v, _ = ask(case("approved_old_head_only"))
ck("approvals of older heads and a green check on this one do not open the gate", is_(v, "none", "no_decision"), v)
v, _ = ask(case("review_in_progress_old_approval"))
ck("a review running on a new head: pending", is_(v, "pending", "running"), v)

print("decisions built from the captured shapes")
base = case("approved_clean")
at = "2026-12-16T10:0{}:00Z"
c = {**copy.deepcopy(base), "reviews": [review(base, "APPROVED", at.format(1), 11), review(base, "DISMISSED", at.format(2), 12)]}
v, _ = ask(c)
ck("a dismissed newest decision does not bring back an older approval of the same commit", is_(v, "none", "dismissed"), v)
c["reviews"] = [review(base, "APPROVED", at.format(1), 11), review(base, "CHANGES_REQUESTED", at.format(2), 12)]
v, _ = ask(c)
ck("changes asked for after an approval of the same commit: changes", is_(v, "changes") and v.review_id == "12", v)
ck("no line comments: one finding that points at the review",
   len(v.findings) == 1 and "pullrequestreview-12" in v.findings[0] and "no comment on a line" in v.findings[0], v.findings)
c["reviews"].append(review(base, "COMMENTED", at.format(3), 13))
v, _ = ask(c)
ck("a comment after it changes nothing", is_(v, "changes") and v.review_id == "12", v)
c["reviews"] = [review(base, "COMMENTED", at.format(1), 11)]
v, _ = ask(c)
ck("only comments and a green check: not approved", is_(v, "none", "no_decision"), v)
c["reviews"] = [review(base, "CHANGES_REQUESTED", at.format(1), 11)]
v, _ = ask(c, fail={"/comments": 502})
ck("comments that cannot be read: still changes, and it says so",
   is_(v, "changes") and "could not be read" in v.findings[0], v)
ck("and it marks the findings as not read", "could not read" in v.unread, v)
v, _ = ask(c)
ck("a review that has no line comment is read whole", v.unread == "" and is_(v, "changes"), v)

c = copy.deepcopy(base)
c["check_runs"].append({**c["check_runs"][0], "id": 99, "status": "in_progress", "conclusion": None,
                        "started_at": "2026-12-31T00:00:00Z", "output": {"title": "Review in progress"}})
v, _ = ask(c)
ck("an approval while CodeRabbit reviews the commit again: pending", is_(v, "pending", "running"), v)
for conclusion, title, cause in (("skipped", "Review paused", "skipped"), ("neutral", "Review rate limited", "rate_limited"),
                                 ("cancelled", "Review cancelled", "cancelled"), ("neutral", "Review failed", "failed"),
                                 ("failure", "Review failed", "failed")):
    c = copy.deepcopy(base)
    c["check_runs"] = [{**c["check_runs"][0], "conclusion": conclusion, "output": {"title": title}}]
    v, _ = ask(c)
    ck(f"an approval over {title!r} ({conclusion}): held", is_(v, "none", "approved_unreviewed") and title in v.summary, v)
    v, _ = ask({**c, "reviews": []})
    ck(f"{title!r} ({conclusion}) with no approval: {cause}", is_(v, "none", cause), v)
c = {**copy.deepcopy(base), "reviews": [], "check_runs": []}
ck("no sign of CodeRabbit: not started", is_(ask(c)[0], "none", "not_started"))
c["pull"]["draft"] = True
ck("a draft it has not looked at: draft", is_(ask(c)[0], "none", "draft"))
c["pull"]["draft"] = False
c["reviews"] = [review(base, "APPROVED", at.format(1), 11, commit_id="b" * 40)]
v, _ = ask(c)
ck("only an older head was approved, no check yet: stale", is_(v, "stale", "old_head") and v.review_id == "11", v)

print("which pull request a check is for")
for label, prs, url, opens in (
        ("GitHub lists this one", of_pr(N), NO_LINK, True),
        ("CodeRabbit's link names this one, GitHub lists none (a fork)", [], link(N) + "?scope=x", True),
        ("both name this one", of_pr(N), link(N), True),
        ("GitHub lists two, CodeRabbit's link names this one", of_pr(N, 22), link(N), True),
        ("GitHub lists another one", of_pr(22), NO_LINK, False),
        ("CodeRabbit's link names another one", [], link(22), False),
        ("GitHub lists two, CodeRabbit's link names the other", of_pr(N, 22), link(22), False),
        ("GitHub lists two and nothing says which", of_pr(N, 22), NO_LINK, False),
        ("the two disagree", of_pr(22), link(N), False),
        ("the same number in another repository", of_pr(N, repo="acme/other"), NO_LINK, False),
        ("a link to another repository", [], link(N, "acme/other"), False),
        ("a link on another site", [], link(N).replace("app.coderabbit.ai", "app.coderabbit.ai.example.com"), False),
        ("a number that only starts the same", [], link(f"{N}2"), False),
        ("nothing names one", [], NO_LINK, False),
        ("the fields are missing", None, None, False)):
    c = copy.deepcopy(base)
    for r in c["check_runs"]:
        r.update(pull_requests=prs, details_url=url)
    v, _ = ask(c)
    ck(f"{label}: {'approved' if opens else 'held'}",
       is_(v, "approved") if opens else is_(v, "none", "approved_unreviewed"), v)

print("reviews that overlap")
T1, T2 = "2026-12-16T08:00:00Z", "2026-12-16T08:01:00Z"


def two(first, second):
    """The approval with two check runs: `first` started before `second`."""
    c = copy.deepcopy(base)
    row = c["check_runs"][0]
    going = {"status": "in_progress", "conclusion": None, "completed_at": None, "output": {"title": "Review in progress"}}
    c["check_runs"] = [{**row, **(going if x == "running" else {}), **more, "id": 8000000100 + i, "started_at": at_}
                       for i, (at_, (x, more)) in enumerate(((T1, first), (T2, second)))]
    return c


mine, theirs, unknown = ({"pull_requests": of_pr(N)}, {"pull_requests": of_pr(22)},
                         {"pull_requests": [], "details_url": NO_LINK})
ck("the later review finished, the earlier one runs: pending",
   is_(ask(two(("running", mine), ("done", mine)))[0], "pending", "running"))
ck("the earlier review finished, the later one runs: pending",
   is_(ask(two(("done", mine), ("running", mine)))[0], "pending", "running"))
for first, second in ((("running", unknown), ("done", mine)), (("done", mine), ("running", unknown))):
    ck("one that runs and names no pull request could be this one's: pending",
       is_(ask(two(first, second))[0], "pending", "running"))
for first, second in ((("running", theirs), ("done", mine)), (("done", mine), ("running", theirs))):
    ck("one that runs for another pull request does not hold this one", is_(ask(two(first, second))[0], "approved"))
ck("both finished: approved", is_(ask(two(("done", mine), ("done", mine)))[0], "approved"))

print("reviews with a field missing")
for state in ("CHANGES_REQUESTED", "DISMISSED"):
    for label, gone in (("no time", {"submitted_at": None}), ("an unreadable time", {"submitted_at": "soon"}),
                        ("no commit", {"commit_id": None}), ("no state", {"state": None})):
        c = copy.deepcopy(base)
        c["reviews"] = [review(base, "APPROVED", at.format(1), 11), {**review(base, state, at.format(2), 12), **gone}]
        v, _ = ask(c)
        ck(f"an approval, then {state} with {label}: unreadable, not approved",
           isinstance(v, GateUnreadable) and v.cause == "partial", v)
c = copy.deepcopy(base)
c["reviews"] = [review(base, "APPROVED", at.format(1), 11), review(base, "CHANGES_REQUESTED", at.format(2), 12)]
del c["reviews"][1]["submitted_at"]
v, _ = ask(c)
ck("the field left out altogether: the same", isinstance(v, GateUnreadable) and v.cause == "partial", v)
c["reviews"] = [review(base, "APPROVED", None, 11)]
ck("a single decision needs no order: approved", is_(ask(c)[0], "approved"))
c["reviews"] = [review(base, "CHANGES_REQUESTED", at.format(1), 11, commit_id=None), review(base, "APPROVED", at.format(2), 12)]
ck("a row without a commit that is older than the decision changes nothing", is_(ask(c)[0], "approved"))
c["reviews"] = [review(base, "APPROVED", at.format(1), 11), review(base, "COMMENTED", None, 12),
                review(base, "CHANGES_REQUESTED", None, 13, commit_id="b" * 40)]
ck("a comment or another commit's review without a time changes nothing", is_(ask(c)[0], "approved"))
c["reviews"] = [review(base, "CHANGES_REQUESTED", at.format(2), 12), review(base, "APPROVED", at.format(1), 11)]
ck("complete rows go by time, whatever their order", is_(ask(c)[0], "changes"))
c["reviews"] = [review(base, "APPROVED", at.format(2), 12), review(base, "CHANGES_REQUESTED", at.format(2), 11)]
ck("and by id within one second", is_(ask(c)[0], "approved"))

print("identity")
for label, user in (("a person with the bot's name", {"login": "coderabbitai", "id": 5, "type": "User"}),
                    ("another bot with the same login", {"login": "coderabbitai[bot]", "id": 5, "type": "Bot"}),
                    ("no user", None)):
    c = copy.deepcopy(base)
    for r in c["reviews"]:
        r["user"] = user
    ck(f"{label} does not approve", ask(c)[0].state != "approved")
c = copy.deepcopy(base)
for r in c["reviews"]:
    r["user"]["login"] = "renamed[bot]"
ck("the account is known by its id, also after a rename", is_(ask(c)[0], "approved"))
c = copy.deepcopy(base)
for r in c["check_runs"]:
    r["app"] = {"id": 15368, "slug": "github-actions"}
ck("a check named CodeRabbit by another app is no review", is_(ask(c)[0], "none", "approved_unreviewed"))

print("scope")
v, _ = ask(base, number=42)
ck("another pull request with the same commit is not answered from this one", isinstance(v, GateUnreadable), v)
c = copy.deepcopy(base)
c["pull"]["number"] = 42
ck("GitHub answering with another pull request is an error", ask(c)[0].cause == "error")
c = copy.deepcopy(base)
c["pull"]["base"]["repo"]["full_name"] = "acme/other"
ck("and so is another repository", ask(c)[0].cause == "error")
ck("a short SHA is refused", ask(base, head=base["pull"]["head"]["sha"][:12])[0].cause == "error")
c = copy.deepcopy(base)
moved = GitHub(c)
old = c["pull"]["head"]["sha"]
c["check_runs"], keep = [], c["check_runs"]
moved.fail = {"/check-runs": httpx.Response(200, json={"total_count": len(keep), "check_runs": keep})}
c["pull"]["head"]["sha"] = "c" * 40
v, _ = ask(c, head=old, fail=moved.fail)
ck("a push while the review is read: pending, never approved", is_(v, "pending", "head_moved"), v)

print("pages and failed reads")
c = copy.deepcopy(base)
c["reviews"] = [review(base, "COMMENTED", at.format(0), i) for i in range(1, 250)] + [review(base, "APPROVED", at.format(5), 900)]
v, gh = ask(c)
ck("the decision on the third page counts", is_(v, "approved") and v.review_id == "900"
   and [q["page"] for _, p, q in gh.seen if p.endswith("/reviews")] == ["1", "2", "3"], v)
c["reviews"].append(review(base, "DISMISSED", at.format(6), 901))
ck("and so does a dismissal there", is_(ask(c)[0], "none", "dismissed"))
v, _ = ask(c, fail={"/reviews": lambda q: 502 if q["page"] == "3" else None})
ck("a page that fails closes the gate", isinstance(v, GateUnreadable) and v.cause == "transient", v)
v, _ = ask(base, per_page=1, fail={"/reviews": lambda q: httpx.Response(200, headers={"link": '<x>; rel="next"'}, json=[])})
ck("pages without end close the gate", isinstance(v, GateUnreadable) and v.cause == "partial", v)
v, _ = ask(base, fail={"/check-runs": httpx.Response(200, json={"total_count": 9, "check_runs": base["check_runs"]})})
ck("fewer checks than GitHub counts close the gate", isinstance(v, GateUnreadable) and v.cause == "partial", v)
for label, body in (("an object for the list", httpx.Response(200, json={"message": "x"})),
                    ("text", httpx.Response(200, text="<html>"))):
    v, _ = ask(base, fail={"/reviews": body})
    ck(f"{label} closes the gate", isinstance(v, GateUnreadable) and v.cause == "partial", v)
left = [httpx.ConnectTimeout("x")]
v, gh = ask(base, fail={"/reviews": lambda q: left.pop() if left else None})
ck("no answer is tried once more", is_(v, "approved") and sum(p.endswith("/reviews") for _, p, _ in gh.seen) == 2, v)
v, gh = ask(base, fail={"/reviews": httpx.ReadTimeout("x")})
ck("and then given up", v.cause == "transient" and len(gh.seen) == 2, gh.seen)
for label, r in (("429", httpx.Response(429, json={})),
                 ("a 403 with no calls left", httpx.Response(403, headers={"x-ratelimit-remaining": "0"}, json={})),
                 ("a secondary limit", httpx.Response(403, json={"message": "You have exceeded a secondary rate limit"}))):
    v, gh = ask(base, fail={"/reviews": r})
    ck(f"{label}: a rate limit, not tried again", v.cause == "transient" and "rate limit" in str(v) and len(gh.seen) == 1, v)
v, _ = ask(base, fail={"/check-runs": 403})
ck("refused checks name the permission and what can hold it",
   v.cause == "denied" and "Checks: read" in str(v) and "fine-grained" in str(v), v)
v, _ = ask(base, fail={"/reviews": 403})
ck("refused reviews name the permission", v.cause == "denied" and "Pull requests: read" in str(v), v)

print("credentials")
v, _ = ask(base, Cell())
ck("no credential: denied", v.cause == "denied", v)
v, gh = ask(base, Cell(TOKEN, api="https://github.example.com/api/v3"))
ck("a GitHub Enterprise credential is not used, and nothing is asked", v.cause == "denied" and not gh.seen, v)
v, _ = ask(base, Cell("ghp_other", TOKEN))
ck("a credential that cannot see the repository is passed over", is_(v, "approved"), v)
ck("a cell that may read the repository: approved", is_(ask(base, Cell(TOKEN))[0], "approved"))
v, _ = ask(base, Cell("ghp_other"))
ck("another cell, without access, right after it: denied", isinstance(v, GateUnreadable) and v.cause == "denied", v)
said = [str(ask(base, Cell(TOKEN), fail={"/reviews": x})[0]) for x in (401, 403, 404, 500, httpx.ConnectError(TOKEN))]
ck("no message holds the token", not any(TOKEN in s for s in said), said)

print("plain text")
ck("nested and unclosed folds go", cr.plain("a <details>x<details>y</details>z</details> b <details>c") == "a b")
ck("links keep their words, images go", cr.plain("[here](http://x) ![i](http://y) `code`") == "here `code`")
ck("comparisons survive", cr.plain("if a < b and c > d") == "if a < b and c > d")
ck("invisible characters go", cr.plain("a‮b​c") == "a b c")
ck("long text is cut", len(cr.plain("x" * 5000)) == cr.FINDING_MAX)

print("registration")


class Choice:
    def get_choice(self, slot):
        return {"name": "coderabbit", "settings": {}}


registry.load(refresh=True)
ck("the installed package registers it as the review slot's coderabbit", registry.get("review", "coderabbit") is cr.CodeRabbitReview)
from tares.store import Store  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    cell = Store(os.path.join(d, "cell"))
    ck("no cell has it connected before an admin connects it", not cell.is_connected("review", "coderabbit"))
    cell.close()
licence._cache = None
got = resolve.effective("review", None, store=Choice())
ck("without a licence the slot is the Tares reviewer, and says why",
   (got.integration, got.reason) == ("tares", resolve.NEEDS_LICENCE), got)
licensed.install_test_root()
os.environ["TARES_LICENSE"] = licensed.test_licence()
licence._cache = ("x", 0.0, licence.state(os.environ["TARES_LICENSE"], 1, source="env"))
ck("with one it is CodeRabbit", resolve.effective("review", None, store=Choice()).integration == "coderabbit")
ck("every state it gives is one of the slot's", {"approved", "changes", "pending", "stale", "none"} == set(VERDICT_STATES))

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
