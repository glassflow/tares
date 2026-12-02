"""Linear (TR-408): the connection of the tickets slot, and the sync that keeps a project's tickets current.

When a project uses Linear, Linear owns its tickets. Sessions create and change them in Linear
with Linear's own tools; Tares keeps a record of each (tickets table, owner 'linear') and notices
changes by polling, since a local cell has no public address for Linear's webhooks. Each change
is also an event on the `linear` source, so it shows on the timeline and triggers can react.

The credential lives on the tickets slot's Linear connection (TR-1878), the one a person sees and
disconnects on the Tickets step. Its stored settings hold one of two:

* `api_key`: a personal API key, pasted in the slot's form (every install). Saving it asks Linear
  who it belongs to (`account`, kept with `connected_at`).
* `cloud`: on Tares Cloud, a token from the GlassFlow Linear app. The control plane runs the
  sign-in, holds the app's secret, renews the token before its 24 hours run out and hands each
  new one to the slot (`set_cloud_connection`). The cell never renews it itself. A renewal for a
  slot that no longer has a sign-in is refused (`NotConnected`), and the control plane then drops
  its own record and revokes the token at Linear.

There is no other Linear connection on the cell: every call here uses the slot's credential.

The sync only reads from Linear; Tares also writes to it: status moves, new issues and their
order (tares/integrations/builtin/tickets_linear.py). A ticket with a status change waiting to
reach Linear (a pending_writeback row, TR-845) keeps the status Tares gave it until the write
lands. A connection that can only read gets its writes refused with Linear's "Invalid scope"
error: `query` notes that on the connection (`write_refused_at`), `public_connection` says so
with the way to fix it, and saving a new credential clears it (TR-1243). A sign-in the control
plane says was granted without `write` is marked the same way at once.
"""
from __future__ import annotations

import asyncio
import math
import time
from datetime import datetime, timezone

import httpx

from . import milestone_targets
from . import team as team_mod
from .envelope import Envelope, now_utc


API_URL = "https://api.linear.app/graphql"

SOURCE_NAME = "linear"
MAX_ISSUES = 1000             # per project per sync; a factory project is far smaller

RECONNECT = "connect Linear again on the Tickets step of Integrations"

# what the console shows for a connection Linear refused a write on, by the kind of connection
WRITE_REFUSED = {
    "cloud": "Linear lets Tares only read. Connect Linear again to give it write access.",
    "api_key": "Linear lets Tares only read with this key. Connect with a key that has write access.",
}

# Linear's rate limit is waited out here, for every call: at most MAX_WAIT seconds each time (and
# at least 1), RATE_DEFAULT_WAIT when Linear names no wait, and RATE_RETRIES tries again at most.
MAX_WAIT = 60
RATE_DEFAULT_WAIT = 10
RATE_RETRIES = 3
MAX_PAGES = 100               # per list `pages` reads; far past what a factory project holds

# tests swap in an httpx.MockTransport with recorded responses
_transport: httpx.AsyncBaseTransport | None = None


class LinearError(RuntimeError):
    """Linear refused or failed; the message is meant for a person."""


def _client(timeout: float = 20) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, transport=_transport)


# ── the connection: the tickets slot's Linear connection ─────────────────────

SLOT, NAME = "tickets", "linear"
# the keys of the slot's settings Tares writes itself, never a form: kept across a form save
KEPT = ("cloud", "account", "connected_at", "write_refused_at")


class NotConnected(LinearError):
    """A renewal for a slot that has no Tares Cloud sign-in (it was disconnected meanwhile)."""


def _settings(store) -> dict:
    return store.stored_settings(SLOT, NAME) or {}


def get_connection(store) -> dict | None:
    """The slot's credential: {kind, token, account, connected_at, ...}, or None. A pasted key wins
    over a sign-in; saving one is refused while a sign-in is kept, so the two never meet."""
    s = _settings(store)
    key = str(s.get("api_key") or "").strip()
    refused = s.get("write_refused_at")
    if key:
        conn = {"kind": "api_key", "token": key, "account": s.get("account") or {},
                "connected_at": s.get("connected_at")}
    elif isinstance(s.get("cloud"), dict):
        conn = {**s["cloud"], "kind": "cloud"}
    else:
        return None
    if refused:
        conn["write_refused_at"] = refused
    return conn


def _usable(conn: dict | None) -> bool:
    return bool(conn and conn.get("token") and conn.get("kind") in ("api_key", "cloud"))


def _is_write(gql: str) -> bool:
    return gql.lstrip().lower().startswith("mutation")


def _scope_refused(text: str) -> bool:
    return "invalid scope" in (text or "").lower()


def _same_token(token: str):
    def check(stored: dict) -> bool:
        key = str(stored.get("api_key") or "").strip()
        cloud = stored.get("cloud") if isinstance(stored.get("cloud"), dict) else {}
        return (key or cloud.get("token")) == token
    return check


def _note_write_refused(store, token: str) -> None:
    """Linear refused a write for its scope: keep that on the slot so its step can say so, but only
    while the slot still holds the credential the write used (a key saved meanwhile is a new
    connection). Cleared by a write that goes through, and when a new credential is saved."""
    conn = get_connection(store)
    if _usable(conn) and conn.get("token") == token and not conn.get("write_refused_at"):
        store.patch_connection(SLOT, NAME, {"write_refused_at": now_utc().isoformat()},
                               when=_same_token(token))


def _clear_write_refused(store, token: str) -> None:
    conn = get_connection(store)
    if _usable(conn) and conn.get("token") == token and conn.get("write_refused_at"):
        store.patch_connection(SLOT, NAME, {"write_refused_at": None}, when=_same_token(token))


def public_connection(store) -> dict:
    """What the console may see: never a token. A Tares Cloud sign-in Linear refused to renew is
    not connected, and says why."""
    conn = get_connection(store)
    out = {"connected": _usable(conn)}
    if conn:
        out.update({"kind": conn.get("kind"), "account": conn.get("account") or {},
                    "connected_at": conn.get("connected_at"), "error": conn.get("error")})
        if _usable(conn) and conn.get("write_refused_at"):
            out["write_error"] = WRITE_REFUSED.get(conn.get("kind"), WRITE_REFUSED["cloud"])
    return out


def _grants_write(scopes) -> bool | None:
    """Whether the scopes Linear granted a sign-in include write; None when not given."""
    if scopes is None:
        return None
    words = scopes if isinstance(scopes, list) else str(scopes).replace(",", " ").split()
    return any(str(w).strip().lower() in ("write", "admin") for w in words)


def set_cloud_connection(store, body: dict, by: str = "tares-cloud") -> dict:
    """What the control plane hands over: {token, expires_at, account, scopes?, sign_in?} after a
    sign-in or a renewal, or {error, account} when Linear refused to renew it. A sign-in
    (`sign_in` true) connects Linear on the tickets slot, replacing a pasted key; a renewal or an
    error only updates a sign-in the slot still holds, and raises NotConnected otherwise.
    connected_at is kept across renewals."""
    sign_in = bool(body.get("sign_in"))
    account = body.get("account") if isinstance(body.get("account"), dict) else {}
    holder: dict = {}

    def build(stored: dict) -> dict | None:
        prev = stored.get("cloud") if isinstance(stored.get("cloud"), dict) else None
        if not sign_in and prev is None:
            return None
        prev = prev or {}
        keep = None if sign_in else prev.get("connected_at")
        if body.get("error"):
            cloud = {"token": None, "account": account or prev.get("account") or {},
                     "error": str(body["error"])[:300], "connected_at": keep}
        else:
            cloud = {"token": token, "expires_at": int(body.get("expires_at") or 0),
                     "account": account, "connected_at": keep or now_utc().isoformat()}
        changes = {"cloud": cloud}
        if sign_in:
            # one credential: the sign-in takes the place of a key, and of what was known of it
            changes.update(api_key=None, account=None, connected_at=None, write_refused_at=None)
            if _grants_write(body.get("scopes")) is False:
                changes["write_refused_at"] = now_utc().isoformat()
        holder["cloud"] = cloud
        return changes

    token = str(body.get("token") or "").strip()
    if not body.get("error") and not token:
        raise LinearError("token is required (use DELETE to clear the connection)")
    if not store.patch_connection(SLOT, NAME, build, by=by, create=sign_in):
        raise NotConnected("Linear is not connected with the Linear app on the Tickets step")
    return {"kind": "cloud", **holder["cloud"]}


def clear_cloud_connection(store) -> bool:
    """The control plane disconnected this workspace and revoked the token: the sign-in goes from
    the slot. A slot left with no credential moves the projects that picked it to the default and
    is removed too, unless it is the default (it then shows as not connected). True when there was
    a sign-in."""
    had: dict = {}

    def build(stored: dict) -> dict | None:
        if not isinstance(stored.get("cloud"), dict):
            return None
        had["yes"] = True
        return {"cloud": None, "write_refused_at": None}

    store.patch_connection(SLOT, NAME, build)
    if had and not str(_settings(store).get("api_key") or "").strip():
        # the disconnect is done: the projects that picked it follow the default from here
        store.clear_project_picks_of(SLOT, NAME)
        try:
            store.delete_connection(SLOT, NAME)
        except ValueError:
            pass        # the default, or a project picks it: it stays, not connected
    return bool(had)


def _auth_header(conn: dict) -> str:
    # Linear takes a personal API key as is, an OAuth token as a bearer token
    return conn["token"] if conn.get("kind") == "api_key" else f"Bearer {conn['token']}"


async def _sleep(seconds: float) -> None:
    """The wait before a rate limited request is sent again. Tests replace it."""
    await asyncio.sleep(seconds)


def _rate_limited(r: httpx.Response) -> bool:
    """True when Linear refused the request for its rate limit before running it: HTTP 429, or
    (Linear answers 400 or 200 as well) a GraphQL error whose extensions.code is RATELIMITED."""
    if r.status_code == 429:
        return True
    try:
        body = r.json()
    except ValueError:
        return False
    errors = body.get("errors") if isinstance(body, dict) else None
    if not isinstance(errors, list):
        return False
    return any(isinstance(e, dict) and isinstance(e.get("extensions"), dict)
               and str(e["extensions"].get("code") or "").upper() == "RATELIMITED"
               for e in errors)


def _wait_of(headers) -> float:
    """Seconds to wait after a rate limit answer: `Retry-After`, else until
    `X-RateLimit-Requests-Reset` (epoch milliseconds), else RATE_DEFAULT_WAIT; at least 1 and at
    most MAX_WAIT. A header that is not a number is the same as no header."""
    def number(raw) -> float | None:
        try:
            v = float(raw)
        except (TypeError, ValueError):
            return None
        return None if math.isnan(v) else v

    wait = number(headers.get("retry-after"))
    if wait is None:
        reset = number(headers.get("x-ratelimit-requests-reset"))
        wait = RATE_DEFAULT_WAIT if reset is None else reset / 1000 - time.time()
    return min(float(MAX_WAIT), max(1.0, wait))


async def query(store, gql: str, variables: dict | None = None, conn: dict | None = None) -> dict:
    """Run a GraphQL query with the cell's connection (or `conn`, to test one before saving).
    A rate limited request (HTTP 429, or a RATELIMITED error) is waited out and sent again, alone,
    at most RATE_RETRIES times: Linear refuses it before it runs, so even a mutation is not made
    twice. Anything else that goes wrong is not retried. Raises LinearError."""
    saved = await asyncio.to_thread(get_connection, store) if conn is None and store is not None else None
    conn = conn or saved
    if not conn:
        raise LinearError("Linear is not connected; connect it on the Tickets step of Integrations")
    if not _usable(conn):
        raise LinearError(conn.get("error") or f"the Linear connection stopped working; {RECONNECT}")
    if conn.get("kind") == "cloud" and int(conn.get("expires_at") or 0) < time.time():
        # Tares Cloud renews it hours ahead; an expired one means the renewal did not reach us
        raise LinearError(f"the Linear sign-in expired and was not renewed; {RECONNECT}")
    for attempt in range(RATE_RETRIES + 1):
        try:
            async with _client() as cx:
                r = await cx.post(API_URL, json={"query": gql, "variables": variables or {}},
                                  headers={"Authorization": _auth_header(conn),
                                           "Content-Type": "application/json"})
        except httpx.HTTPError as e:
            raise LinearError(f"cannot reach Linear: {type(e).__name__}") from e
        if not _rate_limited(r):
            break
        if attempt == RATE_RETRIES:
            raise LinearError("Linear is rate limiting this connection; try again in a few minutes")
        await _sleep(_wait_of(r.headers))
    if r.status_code in (400, 401, 403) and "authentication" in r.text.lower():
        raise LinearError("Linear did not accept the credential; check the key or connect "
                          "again on the Tickets step")
    if r.status_code >= 400:
        # Linear answers a write its scope does not allow with HTTP 400 and the error in the body
        if _is_write(gql) and conn is saved and _scope_refused(r.text):
            await asyncio.to_thread(_note_write_refused, store, conn["token"])
        raise LinearError(f"Linear answered {r.status_code}: {r.text[:200]}")
    try:
        body = r.json()
    except ValueError as e:
        raise LinearError(f"Linear answered {r.status_code} with something that is not JSON") from e
    if not isinstance(body, dict):
        raise LinearError(f"Linear answered {r.status_code} with something Tares cannot read")
    if body.get("errors"):
        errors = body["errors"] if isinstance(body["errors"], list) else [body["errors"]]
        msg = "; ".join(str(e.get("message") if isinstance(e, dict) else e) for e in errors)
        if "authentication" in msg.lower():
            raise LinearError("Linear did not accept the credential; check the key or connect "
                              "again on the Tickets step")
        if _is_write(gql) and conn is saved and _scope_refused(msg):
            await asyncio.to_thread(_note_write_refused, store, conn["token"])
        raise LinearError(f"Linear: {msg}")
    if _is_write(gql) and conn is saved:
        await asyncio.to_thread(_clear_write_refused, store, conn["token"])
    return body.get("data") or {}


async def pages(store, gql: str, variables: dict, path: tuple, missing: str | None = None):
    """The nodes of a paged Linear list, page by page, until Linear says there is no next page.
    `gql` takes `$after`; `path` names the connection inside the answer, for example
    ("project", "issues"). When the answer has no such connection nothing is yielded, or
    LinearError(`missing`) is raised when a message is given. Raises LinearError too when Linear
    promises another page and gives no cursor, or when the list runs past MAX_PAGES pages."""
    after = None
    for _ in range(MAX_PAGES):
        conn = await query(store, gql, {**variables, "after": after})
        for key in path:
            conn = conn.get(key) if isinstance(conn, dict) else None
        if not isinstance(conn, dict):
            if missing:
                raise LinearError(missing)
            return
        yield list(conn.get("nodes") or [])
        info = conn.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            return
        after = info.get("endCursor")
        if not after:
            raise LinearError("Linear says there is another page but gave no way to read it")
    raise LinearError(f"Linear has more than {MAX_PAGES} pages of this list; nothing was changed")


_VIEWER = "query { viewer { id name email organization { name urlKey } } }"


async def _account(store, conn: dict) -> dict:
    v = (await query(store, _VIEWER, conn=conn)).get("viewer") or {}
    org = v.get("organization") or {}
    return {"name": v.get("name"), "email": v.get("email"), "org": org.get("name"),
            "url_key": org.get("urlKey")}


async def account_of_key(key: str) -> dict:
    """Who a personal API key belongs to; raises LinearError when Linear does not accept it."""
    key = (key or "").strip()
    if not key:
        raise LinearError("paste a Linear API key (Linear: Settings, Security and access, "
                          "Personal API keys)")
    return await _account(None, {"kind": "api_key", "token": key})


# ── Linear projects ───────────────────────────────────────────────────────────

_PROJECT_FIELDS = "id name url slugId"


def _project_ref(ref: str) -> str:
    """A project id, slug id, URL (…/project/<name>-<slugid>/…) or name, as given."""
    ref = (ref or "").strip()
    if "linear.app/" in ref and "/project/" in ref:
        slug = ref.split("/project/", 1)[1].split("/", 1)[0].split("?", 1)[0]
        return slug.rsplit("-", 1)[-1]
    return ref


async def find_project(store, ref: str) -> dict:
    """{id, name, url} of the Linear project `ref` names. Raises LinearError."""
    key = _project_ref(ref)
    if not key:
        raise LinearError("name the Linear project: its URL, id or name")
    try:
        p = (await query(store, f"query($id: String!) {{ project(id: $id) {{ {_PROJECT_FIELDS} }} }}",
                         {"id": key})).get("project")
        if p:
            return {"id": p["id"], "name": p["name"], "url": p["url"]}
    except LinearError as e:
        if "credential" in str(e) or "connected" in str(e) or "reach" in str(e):
            raise
    found = (await query(store, "query($n: String!) { projects(first: 5, filter: { name: "
                                f"{{ eqIgnoreCase: $n }} }}) {{ nodes {{ {_PROJECT_FIELDS} }} }} }}",
                         {"n": ref.strip()})).get("projects", {}).get("nodes") or []
    if not found:
        raise LinearError(f"no Linear project {ref!r} that this connection can see")
    p = found[0]
    return {"id": p["id"], "name": p["name"], "url": p["url"]}


async def list_projects(store, q: str = "") -> list[dict]:
    flt = ', filter: { name: { containsIgnoreCase: $q } }' if q.strip() else ""
    gql = (f"query{'($q: String!)' if flt else ''} {{ projects(first: 50{flt}, orderBy: updatedAt) "
           f"{{ nodes {{ {_PROJECT_FIELDS} }} }} }}")
    data = await query(store, gql, {"q": q.strip()} if flt else {})
    return [{"id": p["id"], "name": p["name"], "url": p["url"]}
            for p in (data.get("projects") or {}).get("nodes") or []]


# ── the sync ─────────────────────────────────────────────────────────────────

_ISSUES = """query($id: String!, $after: String) {
  project(id: $id) {
    issues(first: 50, after: $after, includeArchived: false) {
      nodes { id identifier title url sortOrder updatedAt state { name type }
              projectMilestone { id } assignee { email name }
              inverseRelations(first: 20) { nodes { type issue { id } } } }
      pageInfo { hasNextPage endCursor }
    }
  }
}"""

# a Linear project's milestones, in Linear's order (TR-411)
_MILESTONES = """query($id: String!, $after: String) {
  project(id: $id) {
    projectMilestones(first: 100, after: $after) {
      nodes { id name description sortOrder targetDate }
      pageInfo { hasNextPage endCursor }
    }
  }
}"""


def blockers_of(issue: dict) -> list[str]:
    """The Linear ids of the issues that block this one (a "blocks" relation pointing at it)."""
    rel = ((issue.get("inverseRelations") or {}).get("nodes")) or []
    return [r["issue"]["id"] for r in rel
            if str(r.get("type") or "").lower() == "blocks" and (r.get("issue") or {}).get("id")]


async def fetch_milestones(store, linear_project_id: str) -> list[dict]:
    """Every milestone of the Linear project, in Linear's order, all pages."""
    out: list[dict] = []
    async for nodes in pages(store, _MILESTONES, {"id": linear_project_id},
                             ("project", "projectMilestones")):
        out.extend(nodes)
    return out

# Linear's workflow state types -> a ticket's status
_STATUS = {"backlog": "todo", "unstarted": "todo", "triage": "todo", "started": "in_progress",
           "completed": "done", "canceled": "canceled", "duplicate": "canceled"}


def status_of(state: dict | None) -> str:
    return _STATUS.get(str((state or {}).get("type") or "").lower(), "todo")


async def fetch_issues(store, linear_project_id: str) -> list[dict]:
    """Every issue of the Linear project. Never a partial list: the sync cancels any ticket it
    did not see, so a list cut short would cancel tickets that are still in the project."""
    out, after = [], None
    while True:
        data = await query(store, _ISSUES, {"id": linear_project_id, "after": after})
        proj = data.get("project")
        if proj is None:
            raise LinearError("the linked Linear project is gone, or this connection can no "
                              "longer see it")
        page = proj["issues"]
        out.extend(page.get("nodes") or [])
        if not page["pageInfo"]["hasNextPage"]:
            return out
        if len(out) >= MAX_ISSUES:
            raise LinearError(f"the Linear project has more than {MAX_ISSUES} issues; "
                              "nothing was changed")
        after = page["pageInfo"]["endCursor"]


def _env(project: dict, link: dict, issue: dict, change: str, text: str, detail: dict) -> Envelope:
    ident = issue.get("identifier") or issue.get("id")
    return Envelope(
        source=SOURCE_NAME, source_type="event_stream", key_value=ident,
        event_type=f"ticket_{change}", text=text, event_time=now_utc(),
        payload={"change": change, "ticket": ident, "project": project["name"],
                 "project_id": project["id"],
                 "linear_project": link.get("name"), "issue": issue, **detail},
        labels={"ticket": ident, "project": project["name"],
                "linear_project": link.get("name") or ""})


async def sync_project(store, uid: str) -> list[Envelope]:
    """Bring a project's Linear tickets up to date and return one event per change. Records
    the sync's time or error on the project's link. Raises LinearError (after recording it)."""
    project = await asyncio.to_thread(store.get_project, uid)
    link = await asyncio.to_thread(store.get_project_linear, uid)
    if project is None or not link:
        return []
    try:
        issues = await fetch_issues(store, link["id"])
        milestones = await fetch_milestones(store, link["id"])
        if not issues and any(t["owner"] == "linear" for t in await asyncio.to_thread(store.list_tickets, uid)):
            raise LinearError("Linear returned no issues for this project; nothing was changed")
    except LinearError as e:
        await asyncio.to_thread(store.set_project_linear, uid, {**link, "error": str(e)})
        raise
    ms_ids = await asyncio.to_thread(_sync_milestones, store, uid, milestones)
    have = {t["external_id"]: t for t in await asyncio.to_thread(store.list_tickets, uid) if t["owner"] == "linear"}
    seen, out = set(), []
    people: dict = {}
    nameless = [i for i in issues if isinstance(i.get("assignee"), dict)
                and not str(i["assignee"].get("email") or "").strip()]
    team = team_mod.get()
    team.assignee_warn_nameless(project, len(nameless))
    for iss in issues:
        seen.add(iss["id"])
        status = status_of(iss.get("state"))
        mapped = team.assignee_from_linear(store, iss.get("assignee"), people)   # None: not synced
        pos = float(iss.get("sortOrder") or 0)
        ident = iss.get("identifier") or iss["id"]
        ms = ms_ids.get((iss.get("projectMilestone") or {}).get("id") or "")
        cur = have.get(iss["id"])
        if cur is None:
            who = {} if mapped is None else {"assignee_person_id": mapped[0],
                                             "assignee_raw": mapped[1]}
            # find-or-insert in one locked step: a write_ticket may have adopted it since the read
            await asyncio.to_thread(store.adopt_ticket, uid, "linear", iss["id"], iss.get("title") or ident, status, ident,
                               iss.get("url"), position=pos, milestone=ms, **who)
            if mapped is not None:
                team.assignee_sync_join(store, project, mapped[0], status)
            out.append(_env(project, link, iss, "created",
                            f"{ident} added in Linear: {iss.get('title')}", {"status": status}))
            continue
        changes: dict = {}
        if cur["title"] != iss.get("title"):
            changes["title"] = iss.get("title")
            out.append(_env(project, link, iss, "renamed",
                            f"{ident} renamed in Linear: {cur['title']} -> {iss.get('title')}",
                            {"from": cur["title"], "to": iss.get("title")}))
        moved = None
        if cur["status"] != status:
            # written apart from the rest: a status change of this ticket waiting to reach Linear
            # (TR-845) must not be undone by what Linear still says
            moved = _env(project, link, iss, "status",
                         f"{ident} moved to {(iss.get('state') or {}).get('name') or status} "
                         f"in Linear", {"from": cur["status"], "to": status})
            out.append(moved)
        if cur["position"] != pos:
            changes["position"] = pos
            out.append(_env(project, link, iss, "reordered", f"{ident} reordered in Linear",
                            {"from": cur["position"], "to": pos}))
        if cur["identifier"] != ident or cur["url"] != iss.get("url"):
            changes.update(identifier=ident, url=iss.get("url"))
        if cur["milestone"] != ms:
            changes["milestone"] = ms
        if mapped is not None and (cur["assignee_person_id"], cur["assignee_raw"]) != mapped:
            changes.update(assignee_person_id=mapped[0], assignee_raw=mapped[1])
            team.assignee_sync_join(store, project, mapped[0], status)
        why = f"Linear marked it {(iss.get('state') or {}).get('name') or status}"
        if changes:
            await asyncio.to_thread(store.update_ticket, cur["id"], why=why, **changes)
        if moved is not None and not await asyncio.to_thread(store.update_ticket, cur["id"], why=why, status=status,
                                                         unless_pending=True):
            out.remove(moved)      # a status change is waiting to reach Linear: Tares's stands
    # blocking relations become dependencies, once every issue has its ticket
    by_ext = {t["external_id"]: t for t in await asyncio.to_thread(store.list_tickets, uid) if t["owner"] == "linear"}
    for iss in issues:
        t = by_ext.get(iss["id"])
        if t is None:
            continue
        deps = [by_ext[b]["id"] for b in blockers_of(iss) if b in by_ext and b != iss["id"]]
        if sorted(deps) != sorted(t["depends_on"]):
            await asyncio.to_thread(store.update_ticket, t["id"], depends_on=deps)
    for ext, cur in have.items():
        if ext in seen or cur["status"] == "canceled":
            continue
        # gone from the project in Linear (moved, deleted, archived): canceled here, not dropped,
        # so its working doc stays reachable
        await asyncio.to_thread(store.update_ticket, cur["id"], status="canceled", why="it left the Linear project")
        await asyncio.to_thread(store.pending_writeback_clear, cur["id"])     # nothing left in Linear to write to
        out.append(_env(project, link,
                        {"id": ext, "identifier": cur["identifier"], "title": cur["title"]},
                        "removed", f"{cur['identifier']} left the Linear project",
                        {"from": cur["status"], "to": "canceled"}))
    await asyncio.to_thread(store.set_project_linear, uid, {**link, "synced_at": now_utc().isoformat(), "error": None,
                                   "issues": len(issues)})
    return out


def _sync_milestones(store, uid: str, milestones: list[dict]) -> dict[str, str]:
    """Linear's project milestones mirrored on the project (name, order and target date from
    Linear; goal from its description until someone writes one on Tares; checks always Tares's).
    A milestone gone from Linear goes here too, its tickets keep going without one. Returns
    {Linear id: milestone id}."""
    have = {m["external_id"]: m for m in store.list_milestones(uid) if m["owner"] == "linear"}
    ids: dict[str, str] = {}
    for lm in milestones:
        name = (lm.get("name") or "").strip() or "Milestone"
        pos = float(lm.get("sortOrder") or 0)
        cur = have.get(lm["id"])
        if cur is None:
            # a Tares milestone of the same name (written before the link) becomes this one
            same = store.get_milestone(uid, name)
            if same and same["owner"] != "linear":
                store.update_milestone(same["id"], owner="linear", external_id=lm["id"],
                                       position=pos)
                ids[lm["id"]] = same["id"]
                continue
            ids[lm["id"]] = store.adopt_milestone(
                uid, "linear", lm["id"], name, None, None, pos,
                " ".join(str(lm.get("description") or "").split())[:500])
            continue
        ids[lm["id"]] = cur["id"]
        clash = store.get_milestone(uid, name)
        if cur["name"] != name and not (clash and clash["id"] != cur["id"]):
            store.update_milestone(cur["id"], name=name)   # a rename onto another's name waits
        if cur["position"] != pos:
            store.update_milestone(cur["id"], position=pos)
    # every mirrored row, the new and the adopted ones too, takes Linear's date, none included
    held = {m["id"]: m["target"] for m in store.list_milestones(uid)}
    for lm in milestones:
        day = milestone_targets.from_tracker(lm.get("targetDate"), f"Linear milestone {lm['id']}")
        if held.get(ids[lm["id"]]) != day:
            store.update_milestone(ids[lm["id"]], target=day)
    for ext, cur in have.items():
        if ext not in ids:
            store.delete_milestone(cur["id"])
    return ids


def iso(dt) -> str:
    return dt.isoformat() if isinstance(dt, datetime) else str(dt or "")


__all__ = ["LinearError", "get_connection", "public_connection", "account_of_key",
           "clear_cloud_connection", "NotConnected",
           "set_cloud_connection", "find_project", "list_projects", "sync_project",
           "status_of", "timezone"]
