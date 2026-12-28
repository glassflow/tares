"""HTTP routes for the integration slots (TR-842), registered by the daemon.

The software factory has seven slots (tickets, review, ci, memory, monitoring, guardrails,
runtime). Credentials live only at the factory (TR-1380): the factory connects each integration
with its integration settings, secrets and addresses included, and marks one connection per slot
as the default. A project may pick one connected integration for tickets, review and ci and add
its own plain fields (a branch, a mapping), never a secret or an address. The connections live in
tares/factory_store.py and which one applies in tares/integrations/resolve.py; this module is the
HTTP face of both.

  GET    /api/factory/integrations                  every slot: what is installed, the default, its connections, what applies
  PUT    /api/factory/integrations/{slot}           admin: connect an integration with its integration settings and
                                                    make it the default (body `default` false keeps the old default)
  PUT    /api/factory/integrations/{slot}/default   admin: {name}, make a connected integration the default
  DELETE /api/factory/integrations/{slot}/connections/{name}
                                                    admin: remove a connection; 422 while it is the default, a project
                                                    uses it or a guardrail pair uses it, naming what does
  POST   /api/factory/integrations/{slot}/test      admin: try an integration without saving
  GET    /api/factory/integrations/effective        what applies per slot, names only (the get_integrations tool)
  GET    /api/projects/{uid}/integrations/{slot}    admin or the project's lead: its own choice and what applies
  PUT    /api/projects/{uid}/integrations/{slot}    admin or the project's lead: a connected integration and its plain fields
  DELETE /api/projects/{uid}/integrations/{slot}    admin or the project's lead: back to the factory's default
  POST   /api/projects/{uid}/integrations/{slot}/test   admin or the project's lead; for a review tool that can
                                                    look, `repos` has what it found on each of the project's
                                                    repositories (types.RepoCheck) and `ok` is true only when it
                                                    was seen reviewing on all of them
  GET    /api/projects/{uid}/required-checks        the commands the local ci integration requires
  PUT    /api/projects/{uid}/required-checks        admin or the project's lead: {commands: [...]}
  PUT    /api/factory/integrations/tickets/linear/cloud
                                                    the control plane: the Tares Cloud sign-in of the Linear
                                                    connection, after a sign-in or a renewal (410: not connected)
  DELETE /api/factory/integrations/tickets/linear/cloud
                                                    the control plane: that sign-in was disconnected
  GET    /api/factory/github/token?repo=owner/name  a person's key, stations included: a GitHub token for one
                                                    repository and who to commit as (github_crew_token.py);
                                                    a person who commits as themselves gets their own user token

An integration is connected when it has a connection, takes no integration settings, or is the
slot's default. memory, monitoring and runtime keep exactly one connection: connecting another
replaces the old one.

A request that carries X-Tares-Station (a crew station) may use only the `effective` read, which
never holds integration settings, and the GitHub token, the one response here that holds a secret.
No other response holds a secret value: a read shows each secret as "" and says in `secrets`
whether one is set. A project write that carries a secret or an address is
422 ("set it where the integration is connected, in the factory's integrations"), and so is one
that names an integration that is not connected. A save or a test at the factory that changes the
address and leaves a stored secret blank is 422: the old secret never goes to a new address. A
test fills any field it does not post from what is saved.
"""
from __future__ import annotations

import asyncio

from fastapi import Body, HTTPException, Request
from fastapi.responses import JSONResponse

from . import factory as factory_mod
from . import github_crew_token, licence, outbound
from . import linear as _linear
from .factory_api import caller
from .factory_store import FactoryStore, PROJECT_SLOTS
from .integrations import registry, resolve
from .integrations.registry import SLOTS
from .integrations.types import REPO_CHECK_STATES
from .deps import Deps

TEST_SECONDS = 10
TEST_REPOS = 10                # how many of a project's repositories one test looks at
MAX_VALUE = 4096


def kind_ok(refuse, f, v) -> None:
    """A posted value fits its field's kind (None clears a secret). `refuse(422, ...)` names the field."""
    if v is None and f.kind == "secret":
        return
    bad = None
    if f.kind == "bool":
        bad = None if isinstance(v, bool) else "true or false"
    elif f.kind == "mapping":
        if not isinstance(v, dict):
            bad = "an object"
        elif f.options and set(v) - set(f.options):
            bad = f"an object with keys from {', '.join(f.options)}"
        elif any(not isinstance(x, str) for x in v.values()):
            bad = "an object of text values"
    elif f.kind == "select":
        if not isinstance(v, str) or (f.options and v not in f.options and v != ""):
            bad = f"one of {', '.join(f.options)}"
    elif not isinstance(v, str):
        bad = "text"
    elif len(v) > MAX_VALUE:
        bad = f"at most {MAX_VALUE} characters"
    if bad:
        refuse(422, f"{f.name} must be {bad}")


def required_ok(refuse, schema: dict, merged: dict) -> None:
    """Every required field of the schema has a value in `merged`, else `refuse(422, ...)`."""
    for f in schema.values():
        if f.required and merged.get(f.name) in (None, "", {}):
            refuse(422, f"{f.name} is required ({f.label})")


def may_write_project_of(h, request: Request, p: dict) -> None:
    """An admin, or the person who leads the project; anyone else is 403."""
    if h.is_admin(request):
        return
    me = h.current_person(request)
    if me and me["id"] == p.get("lead_person_id"):
        return
    raise HTTPException(status_code=403, detail="this needs an admin or the project's lead")


def _field(f) -> dict:
    return {"name": f.name, "label": f.label, "kind": f.kind, "required": bool(f.required),
            "help": f.help, "options": list(f.options)}


def _available(slot: str) -> list[dict]:
    allowed = licence.ee_allowed()
    return [{"name": c.name, "title": c.title or c.name, "ee": bool(c.ee),
             "allowed": (not c.ee) or allowed,
             # a preview that is off (TR-1883): listed, and set only by a request that carries "preview": true
             "preview": bool(c.preview),
             # its connection test says what it found on each of a project's repositories (TR-1972)
             "checks_repos": hasattr(c, "check_repos"),
             "settings_schema": [_field(f) for f in c.settings_schema]}
            for c in registry.available(slot)]


def _title(slot: str, name: str) -> str:
    cls = registry.get(slot, name)
    return (cls.title or name) if cls else name


def register(app, h: Deps):
    store = h.store
    def refuse(code: int, message: str):
        raise HTTPException(status_code=code, detail=message)

    def no_station(request: Request):
        if caller(request)["station"]:
            refuse(403, "a crew station reads integrations through the get_integrations tool")

    def slot_of(slot: str, project: bool = False) -> str:
        if project:
            if slot not in PROJECT_SLOTS:
                refuse(422, f"a project can choose its own for {', '.join(PROJECT_SLOTS)} only "
                            f"(got {slot!r})")
        elif slot not in SLOTS:
            refuse(404, f"there is no slot {slot!r}; the slots are {', '.join(SLOTS)}")
        return slot

    def may_write_project(request: Request, p: dict) -> None:
        """An admin, or the person who leads the project."""
        may_write_project_of(h, request, p)

    def choice_of(slot: str, uid: str | None):
        """The row that decides the slot for this scope, redacted: the project's own when it has
        one, else the factory's."""
        row = store.get_project_choice(uid, slot) if uid and slot in PROJECT_SLOTS else None
        return row or store.get_choice(slot)

    def applying(slot: str, uid: str | None) -> dict:
        """What applies to the slot. The reason a stored default is "not installed" is left out: a
        slot whose default is not installed on this cell (the default is a name, not a guarantee that
        the class is registered) would tell a cell that picked the default that it is missing."""
        row = choice_of(slot, uid)
        eff = resolve.effective(slot, uid, store=store)
        reason = eff.reason
        if reason == resolve.NOT_INSTALLED and row and row["name"] == resolve.DEFAULTS[slot]:
            reason = ""
        return {"integration": eff.integration, "title": _title(slot, eff.integration),
                "source": eff.source, "reason": reason, "settings": eff.settings}

    def entry(slot: str, uid: str | None = None) -> dict:
        row = store.get_project_choice(uid, slot) if uid else store.get_choice(slot)
        out = {"slot": slot, "available": _available(slot), "choice": row,
               "effective": applying(slot, uid)}
        conns = store.list_connections(slot)
        if uid:
            # a project lead sees which integrations it may pick, not their settings
            out["connections"] = [{"name": c["name"], "default": c["default"]} for c in conns]
        else:
            out["connections"] = conns
        return out

    def preview_said(slot: str, name: str, body: dict) -> None:
        """A preview that is off is chosen only by a request that says the preview is on (TR-1883): the same
        rule for a connect and for a new default, so no way of setting the slot skips it. 422 with the
        integration's own sentence otherwise."""
        cls = registry.get(slot, name)
        if cls is not None and cls.preview and body.get("preview") is not True:
            refuse(422, cls.preview)

    # ── validation of a write or a test ──
    def checked(slot: str, body: dict, uid: str | None, test: bool = False):
        """(class, name, settings, stored, schema) for a request body, or a 422 naming what is
        wrong. At the factory the settings are the posted ones reconciled with the integration's
        stored connection (a blank secret keeps the stored one). A save replaces the non-secret
        fields; a test (`test=True`) takes the stored ones for any field it does not post, so it
        tries what is saved. Either way a changed address with a secret left blank is refused: the
        old secret never goes to a new address. For a project (`uid`) the integration must be
        connected and a secret or an address is refused; the settings returned are the connection's
        overlaid with the posted plain fields, which is what runs and what a required field is
        checked against."""
        name = str(body.get("name") or "").strip()
        if not name:
            refuse(422, "name is required: the integration to use")
        posted = body.get("settings")
        if posted is None:
            posted = {}
        if not isinstance(posted, dict):
            refuse(422, "settings must be an object")
        cls = registry.get(slot, name)
        if cls is None:
            refuse(422, f"{name!r} is not installed for {slot}; "
                        f"installed: {', '.join(c.name for c in registry.available(slot)) or 'none'}")
        if cls.ee and not licence.ee_allowed():
            h.licence_required(f"{cls.title or name} needs an enterprise licence")
        schema = {f.name: f for f in cls.settings_schema}
        for k, v in posted.items():
            f = schema.get(k)
            if f is None:
                refuse(422, f"{name} has no integration setting {k!r}; "
                            f"it takes {', '.join(schema) or 'none'}")
            kind_ok(refuse, f, v)
        if uid:
            for k in posted:
                why = FactoryStore.project_field_refusal(slot, name, k)
                if why:
                    refuse(422, why)
            if not store.is_connected(slot, name):
                refuse(422, f"{name} is not connected: connect it in the factory's integrations first")
            stored = store.stored_settings(slot, name, uid)
            base = store.stored_settings(slot, name)
            return cls, name, {**base, **posted}, stored, schema
        stored = store.stored_settings(slot, name, uid)
        secret = {f.name for f in cls.settings_schema if f.kind == "secret"}
        moved = [f for f in cls.settings_schema if f.kind == "url"
                 and (posted.get(f.name) or "") not in ("", stored.get(f.name))]
        carried = [f for f in cls.settings_schema if f.kind == "secret"
                   and posted.get(f.name, "") == "" and stored.get(f.name) not in (None, "")]
        if moved and carried:
            refuse(422, f"re-enter the secret when changing the address: {carried[0].name} "
                        f"is stored for the old {moved[0].name}")
        try:
            merged = FactoryStore._merge_integration_settings(secret, posted, stored)
        except ValueError as e:
            refuse(422, str(e))
        if test:
            kept = {k: v for k, v in stored.items() if k in schema and k not in secret}
            merged = {**kept, **merged}
        return cls, name, merged, stored, schema

    # ── what is installed and chosen ──
    @app.get("/api/factory/integrations")
    def list_integrations(request: Request):
        no_station(request)
        licence.current(store)         # ee_allowed() is False until the first check
        return {"slots": [entry(slot) for slot in SLOTS]}

    @app.get("/api/factory/integrations/effective")
    def effective_integrations(request: Request, project: str = ""):
        """Every slot's integration, by name and title, for the factory or for one project. No
        integration settings. A crew station may read this."""
        licence.current(store)
        uid = None
        if project.strip():
            uid = h.project_or_404(h.resolve_project(project.strip()))["id"]
        out = []
        for slot in SLOTS:
            a = applying(slot, uid)
            out.append({"slot": slot, "integration": a["integration"], "title": a["title"],
                        "source": a["source"], "reason": a["reason"]})
        return {"project": uid, "slots": out}

    @app.get("/api/factory/monitoring/headers")
    def monitoring_headers(request: Request):
        """The headers a crew station's Claude Code sends to the monitoring backend (TR-866), for
        its `otelHeadersHelper`. A key never rides in a station's environment, so the helper
        fetches it here at start with the crew's own key. The credential decides, never a header
        the client sets: this holds the cell's monitoring secret, so it needs the admin scope, which
        the crew's person-bound key carries. `{}` while monitoring is
        off. Never cached."""
        h.require_admin(request)
        eff = resolve.effective("monitoring", None, store=store)
        cls = registry.get("monitoring", eff.integration)
        cfg = cls(store).exporter_config() if cls else {}
        return JSONResponse({"headers": dict((cfg or {}).get("headers") or {})},
                            headers={"Cache-Control": "no-store"})

    @app.get("/api/factory/github/token")
    async def github_token(request: Request, repo: str = ""):
        """A GitHub token for `repo` (owner/name) and who to commit as, for the crew, stations
        included. Needs the ingest scope and, but for the system credential, a key with a person;
        the repository must be one a project they can see names. A personal token goes to an admin
        key only. A person who commits as themselves gets their own user token, or 409
        `user_not_linked`. Never cached."""
        try:
            answer = await github_crew_token.token_for_repo(store, h, request, repo)
        except github_crew_token.Refused as e:
            return JSONResponse(e.body, status_code=e.status)
        return JSONResponse(answer, headers={"Cache-Control": "no-store"})

    def home_changed() -> None:
        """Home keeps its answer for a few seconds (factory_home.CACHE_SECONDS): forget it, so the runtime it
        says the crew starts on, and its tools, follow a change made here on the next read (TR-1963)."""
        from . import factory_home
        factory_home.clear_cache()

    @app.put("/api/factory/integrations/{slot}")
    async def put_integration(slot: str, request: Request, body: dict = Body(...)):
        no_station(request)
        h.require_admin(request)
        slot_of(slot)
        await asyncio.to_thread(licence.current, store)
        cls, name, merged, stored, schema = await asyncio.to_thread(checked, slot, body, None)
        preview_said(slot, name, body)
        required_ok(refuse, schema, merged)
        make_default = body.get("default")
        if make_default is not None and not isinstance(make_default, bool):
            refuse(422, "default must be true or false")
        kept = None
        if hasattr(cls, "before_save"):
            # the integration checks the credential and says what it keeps of it (Linear asks who
            # a key belongs to, TR-1878); a refusal is the integration's own sentence
            try:
                kept = await asyncio.wait_for(cls(store).before_save(merged, stored, body.get("settings") or {}), TEST_SECONDS)
            except asyncio.TimeoutError:
                refuse(422, f"{cls.title or name} gave no answer within {TEST_SECONDS} seconds")
            except ValueError as e:
                refuse(422, str(e))
        await asyncio.to_thread(store.set_choice, slot, name, body.get("settings"),
                                h.by(request, body), default=make_default is not False, kept=kept)
        home_changed()
        return await asyncio.to_thread(entry, slot)

    @app.put("/api/factory/integrations/{slot}/default")
    def put_default(slot: str, request: Request, body: dict = Body(...)):
        no_station(request)
        h.require_admin(request)
        slot_of(slot)
        licence.current(store)
        preview_said(slot, str(body.get("name") or "").strip(), body)
        try:
            store.set_default(slot, str(body.get("name") or ""), h.by(request, body))
        except ValueError as e:
            refuse(422, str(e))
        home_changed()
        return entry(slot)

    @app.delete("/api/factory/integrations/{slot}/connections/{name}")
    def delete_connection(slot: str, name: str, request: Request):
        no_station(request)
        h.require_admin(request)
        slot_of(slot)
        licence.current(store)
        try:
            gone = store.delete_connection(slot, name)
        except ValueError as e:
            refuse(422, str(e))
        if not gone:
            refuse(404, f"{name} is not connected for {slot}")
        home_changed()
        return {**entry(slot), "deleted": True}

    # ── the Tares Cloud sign-in of the tickets slot's Linear connection (TR-1878) ──
    @app.put("/api/factory/integrations/tickets/linear/cloud")
    def put_linear_cloud(request: Request, body: dict = Body(...)):
        """From the control plane: {token, expires_at, account, scopes, sign_in: true} after a
        sign-in with the GlassFlow Linear app, the same without sign_in after a renewal, or
        {error, account} when Linear refused to renew it. A sign-in connects Linear on the slot,
        replacing a saved key. It becomes the default only when nothing was chosen for the slot
        yet (a first sign-in, as the connect form says); otherwise the default stays as it is. A
        renewal for a slot that no longer holds a sign-in is 410, and the control plane then
        disconnects its record."""
        no_station(request)
        h.require_admin(request)
        body = body if isinstance(body, dict) else {}
        # a first sign-in on a slot nothing was chosen for becomes the default, as the connect
        # form it was started from says ("It becomes the default"); otherwise it is added beside
        first = bool(body.get("sign_in")) and store.get_connection("tickets", "linear") is None
        try:
            _linear.set_cloud_connection(store, body)
        except _linear.NotConnected as e:
            refuse(410, str(e))
        except _linear.LinearError as e:
            refuse(422, str(e))
        if first and store.get_choice("tickets") is None:
            store.set_default("tickets", "linear", "tares-cloud")
        return _linear.public_connection(store)

    @app.delete("/api/factory/integrations/tickets/linear/cloud")
    def delete_linear_cloud(request: Request):
        """From the control plane: it disconnected this workspace and revoked the token at Linear.
        The sign-in goes from the slot. The projects that picked Linear move to the default, and
        the connection goes too unless it is the default. Done here, once the disconnect is done,
        so a disconnect cancelled on Tares Cloud changes nothing on the cell."""
        no_station(request)
        h.require_admin(request)
        _linear.clear_cloud_connection(store)
        return _linear.public_connection(store)

    # ── the connection test ──
    def repos_of(uid: str) -> list[str]:
        """The project's repositories, each once: those handed over (a folder's name when it has no
        owner/name), those its tickets name, and those of its pull requests."""
        found: dict[str, str] = {}
        handed = (store.get_handover(uid) or {}).get("repos") or []
        for name in [*(r.get("name") or factory_mod.folder_name(r.get("path") or "") for r in handed),
                     *(t.get("repo") for t in store.list_tickets(uid)), *sorted(store.project_pr_repos(uid))]:
            if name:
                found.setdefault(str(name).lower(), str(name))
        return list(found.values())

    async def test_repos(cls, merged: dict, uid: str | None) -> dict:
        """The connection test of a review tool that says what it found on each repository (TR-1972).
        `state` is the worst one found."""
        repos = await asyncio.to_thread(repos_of, uid) if uid else []
        if uid and not repos:
            return {"ok": False, "state": "unverified", "repos": [], "message":
                    "This project has no repository yet. Hand one over to the crew, then check again."}
        found = await asyncio.wait_for(cls(store).check_repos(merged, repos[:TEST_REPOS]), TEST_SECONDS)
        worst = max(found, key=lambda r: REPO_CHECK_STATES.index(r.state))
        recent = sum(r.state == "reviewed" for r in found)
        title = cls.title or cls.name
        message = worst.message if not uid or len(found) == 1 else (
            f"A recent review by {title} was seen on {recent} of {len(found)} repositories.")
        if len(repos) > TEST_REPOS:
            message += f" Only the first {TEST_REPOS} of {len(repos)} were checked."
        return {"ok": bool(uid) and recent == len(found) == len(repos), "state": worst.state, "message": message[:1000],
                "repos": [{"repo": r.repo, "state": r.state, "message": r.message[:1000], "url": r.url}
                          for r in found] if uid else []}

    async def run_test(request: Request, slot: str, body: dict, uid: str | None):
        licence.current(store)
        cls, name, merged, _, schema = checked(slot, body, uid, test=True)
        required_ok(refuse, schema, merged)
        urls = [f for f in cls.settings_schema if f.kind == "url"]
        secrets = [f for f in cls.settings_schema if f.kind == "secret"]
        for f in urls:
            v = merged.get(f.name)
            if not v:
                continue
            try:
                outbound.valid_url(v)
                await outbound.refuse_internal(v)
            except ValueError as e:
                refuse(422, f"{f.name}: {e}")
        try:
            if hasattr(cls, "check_repos"):
                return await test_repos(cls, merged, uid)
            # a test with no key posted tries the slot's saved credential (Linear: its Tares
            # Cloud sign-in), at the factory and for a project alike, since the credential is the
            # slot's; every other integration tests bare
            bare = not hasattr(cls, "kept_settings")
            ok, message = await asyncio.wait_for(
                (cls() if bare else cls(store)).check_connection(merged), TEST_SECONDS)
        except asyncio.TimeoutError:
            ok, message = False, f"no answer within {TEST_SECONDS} seconds"
        except Exception as e:         # a test never fails the request
            ok, message = False, f"the test failed: {type(e).__name__}"
        message = str(message or "")
        for f in secrets:              # a message must not echo a secret it was given
            v = merged.get(f.name)
            if isinstance(v, str) and len(v) >= 4:
                message = message.replace(v, "***")
        return {"ok": bool(ok), "message": message[:1000]}

    @app.post("/api/factory/integrations/{slot}/test")
    async def test_integration(slot: str, request: Request, body: dict = Body(...)):
        no_station(request)
        h.require_admin(request)
        slot_of(slot)
        return await run_test(request, slot, body, None)

    # ── a project's own choice ──
    def project_of(uid: str, request: Request, slot: str, write: bool) -> dict:
        no_station(request)
        p = h.project_or_404(h.resolve_project(uid))
        slot_of(slot, project=True)
        if write:
            may_write_project(request, p)
        return p

    @app.get("/api/projects/{uid}/integrations/{slot}")
    def get_project_integration(uid: str, slot: str, request: Request):
        p = project_of(uid, request, slot, True)     # settings are for an admin or the lead
        licence.current(store)
        return entry(slot, p["id"])

    @app.put("/api/projects/{uid}/integrations/{slot}")
    def put_project_integration(uid: str, slot: str, request: Request, body: dict = Body(...)):
        p = project_of(uid, request, slot, True)
        licence.current(store)
        _, name, merged, _, schema = checked(slot, body, p["id"])
        required_ok(refuse, schema, merged)
        try:
            store.set_project_choice(p["id"], slot, name, body.get("settings"), h.by(request, body),
                                    require_connected=True)
        except ValueError as e:
            refuse(422, str(e))
        return entry(slot, p["id"])

    @app.delete("/api/projects/{uid}/integrations/{slot}")
    def delete_project_integration(uid: str, slot: str, request: Request):
        p = project_of(uid, request, slot, True)
        cleared = store.clear_project_choice(p["id"], slot)
        licence.current(store)
        return {**entry(slot, p["id"]), "cleared": cleared}

    # ── the commands the local ci integration requires ──
    @app.get("/api/projects/{uid}/required-checks")
    def get_required_checks(uid: str, request: Request):
        p = h.project_or_404(h.resolve_project(uid))
        return {"project": p["id"], "commands": store.get_required_checks(p["id"])}

    @app.put("/api/projects/{uid}/required-checks")
    def put_required_checks(uid: str, request: Request, body: dict = Body(...)):
        no_station(request)
        p = h.project_or_404(h.resolve_project(uid))
        may_write_project(request, p)
        try:
            commands = store.set_required_checks(p["id"], body.get("commands"),
                                                 h.by(request, body))
        except ValueError:
            refuse(422, "commands is a list of command strings")
        return {"project": p["id"], "commands": commands}

    @app.post("/api/projects/{uid}/integrations/{slot}/test")
    async def test_project_integration(uid: str, slot: str, request: Request,
                                       body: dict = Body(...)):
        p = project_of(uid, request, slot, True)
        return await run_test(request, slot, body, p["id"])
