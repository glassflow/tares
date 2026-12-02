"""The Crew page's Grants tab (TR-1860): GET /api/factory/crew/grants.

What the crew may do without asking again, from the grants table alone: each grant's words, where it
holds, when it was given or who it waits for, and the question it answered when its words are only a
desk label. It follows the person dropdown: the viewer's own (the default for a person, with a crew or
not) adds their personal grants and lets them revoke what POST /api/grants/{gid}/revoke allows;
another person's adds that person's personal grants, read only; All crews has no personal grants and
only an admin changes it. A private project the viewer cannot see shows none of its grants. A page is
50 grants, newest first, read in one statement of the grants table plus one of the desk items for the
questions; no docs, no decisions, no crew or session.

Run: .venv/bin/python tests/test_crew_grants_tab.py
"""
import asyncio
import hashlib
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="tares-crew-grants-tab-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-grants-tab"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"

import httpx  # noqa: E402
from sqlalchemy import event  # noqa: E402

from tares import words  # noqa: E402

P = F = 0
ROOT_H = {"Authorization": f"Bearer {TOKEN}"}


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def ago(days: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


async def main():
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store
    mk = lambda: httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", headers=ROOT_H)

    statements: list = []

    @event.listens_for(store.sessions_db.engine, "before_cursor_execute")
    def _seen(conn, cursor, sql, params, context, many):
        statements.append(" ".join(sql.split()).lower())

    def key(kid, person, scopes=("read", "ingest")):
        token = f"nvf_{kid}_{kid}-secret-for-the-test"
        store.insert_api_key(kid, kid, f"nvf_{kid}", hashlib.sha256(token.encode()).hexdigest(),
                             list(scopes), person_id=person)
        return {"Authorization": f"Bearer {token}"}

    async with app.router.lifespan_context(app):
        async with mk() as cx:
            print("== a cell with no grants ==")
            r = await cx.get("/api/factory/crew/grants")
            a = r.json()
            ck("the tab answers", r.status_code == 200, r.text[:200])
            ck("nothing allowed yet: no grants, none in all", a["grants"] == [] and a["total"] == 0
               and a["next_before"] is None, a)
            ck("the cell's own credential sees its own view, and may add", a["title"] == "What you allowed"
               and a["editable"] is True and a["can_add"] is True, a)

            mia = store.create_person("Mia Lund", "mia@example.com")["id"]
            bo = store.create_person("Bo Berg", "bo@example.com")["id"]
            mia_h, bo_h = key("mia", mia), key("bo", bo)
            store.create_project("uc_x", "project-x", lead_person_id=mia)
            store.create_project("uc_secret", "project-secret")
            store.set_project_scope("uc_secret", "private")
            store.add_project_member("uc_secret", mia)
            item = store.add_desk_item(None, "Should the crew squash every pull request it merges?", "", ["A", "B"],
                                       "A", "Keeps history short.", "", [], False, "crew-orchestrator", [],
                                       datetime.now(timezone.utc), None, None)
            label = item["label"]
            g_old = store.add_grant_row("team", "Alex may merge any pull request once CI is green", given_at=ago(4))
            g_desk = store.add_grant_row("team", f"{label} A", given_at=ago(3))
            g_x = store.add_grant_row("project", "Kim may push to the release branch <b>now</b>", project="uc_x",
                                      given_by=bo, given_at=ago(2))
            g_sec = store.add_grant_row("project", "may deploy the secret service", project="uc_secret",
                                        given_by=mia, given_at=ago(1.5))
            g_mia = store.add_grant_row("personal", "may use my laptop's docker", holder=mia, given_by=mia,
                                        given_at=ago(1))
            g_bo = store.add_grant_row("personal", "may run my GPU box", holder=bo, given_by=bo, given_at=ago(0.5))
            g_wait = store.add_grant_row("project", "may touch acme/web", project="uc_x", given_by=bo,
                                         state="waiting", needs_lead=True, given_at=ago(0.2))
            store.add_grant_row("team", "never shown again", state="revoked", given_at=ago(0.1))

            print("== your own grants ==")
            statements.clear()
            r = await cx.get("/api/factory/crew/grants", headers=mia_h)
            seen = list(statements)
            a = r.json()
            ids = [g["id"] for g in a["grants"]]
            ck("Mia's own view by default: titled What you allowed, hers to change", r.status_code == 200
               and a["person"] == mia and a["title"] == "What you allowed" and a["editable"] is True, a)
            ck("the team's, the projects' she can see and her personal ones, in effect and waiting, newest first",
               ids == [g_wait["id"], g_mia["id"], g_sec["id"], g_x["id"], g_desk["id"], g_old["id"]], ids)
            ck("all of them counted", a["total"] == 6 and a["next_before"] is None, a["total"])
            by = {g["id"]: g for g in a["grants"]}
            ck("where each holds",
               [by[i]["scope_text"] for i in ids] == ["In project-x", "Only on your machine", "In project-secret",
                                                      "In project-x", "For every project", "For every project"],
               [by[i]["scope_text"] for i in ids])
            ck("when each was given, or who it waits for",
               by[g_old["id"]]["state_text"] == "given 4 days ago" and by[g_wait["id"]]["state"] == "waiting"
               and by[g_wait["id"]]["state_text"].startswith("waiting"), [by[i]["state_text"] for i in ids])
            ck("a grant that answers a desk question carries the question",
               by[g_desk["id"]].get("question") == "Should the crew squash every pull request it merges?", by[g_desk["id"]])
            ck("the others carry none", all("question" not in by[i] for i in ids if i != g_desk["id"]))
            ck("she may revoke what she gave, holds or leads, and nothing else",
               {i for i in ids if by[i]["can_revoke"]} == {g_mia["id"], g_sec["id"], g_x["id"], g_wait["id"]},
               {i: by[i]["can_revoke"] for i in ids})
            ck("a person who is not an admin gets no Add a grant: it makes a grant for every project, an admin's",
               a["can_add"] is False, a["can_add"])
            found = words.offenders_in(a, ("text", "question", "title"))
            ck("no forbidden word or dash outside a person's words", found == [], found)
            ck("one statement of the grants table", sum(1 for s in seen if " grants" in s and "from grants" in s) == 1,
               [s for s in seen if "grants" in s])
            ck("one of the desk items, for the questions of this page alone",
               sum(1 for s in seen if "from desk_items" in s) == 1, [s for s in seen if "desk_items" in s])
            ck("no docs, no decisions and no session read (the crews and people only as the dropdown reads them)",
               not [s for s in seen if any(f"from {t}" in s or f"join {t}" in s for t in (
                   "docs", "project_docs", "decisions", "session_stations", "sessions"))],
               [s for s in seen if "docs" in s or "decisions" in s or "session" in s])

            mia_read = key("mia-read", mia, scopes=("read",))
            r = await cx.get("/api/factory/crew/grants", headers=mia_read)
            a = r.json()
            ck("a key of Mia's that may only read: her view, titled hers, but nothing to add or revoke",
               r.status_code == 200 and a["person"] == mia and a["title"] == "What you allowed"
               and a["editable"] is False and a["can_add"] is False
               and not any(g["can_revoke"] for g in a["grants"]), a)
            r = await cx.get("/api/factory/crew/grants", params={"person": "all"}, headers=mia_read)
            ck("... and All crews read only too", r.json()["editable"] is False and r.json()["can_add"] is False)

            print("== a link to one crew, and the cell's own credential ==")
            from sqlalchemy import text as sql_text
            with store.sessions_db.begin() as conn:
                conn.execute(sql_text("INSERT INTO crews (id, name, person_id, machine) VALUES ('c_bo', 'bo', :p, 'bo-mbp')"),
                             {"p": bo})
            r = await cx.get("/api/factory/crew/grants", params={"crew": "c_bo"}, headers=mia_h)
            a = r.json()
            people = (await cx.get("/api/factory/crew/people", params={"crew": "c_bo"}, headers=mia_h)).json()
            named = next((x["name"] for x in people["people"] if x["id"] == people["person"]), None)
            ck("a link to Bo's crew (?crew=) shows Bo's grants, under the name the dropdown gives him",
               r.status_code == 200 and a["person"] == bo == people["person"] and named == "Bo Berg"
               and a["title"] == f"What {named} allowed" and g_bo["id"] in [g["id"] for g in a["grants"]]
               and g_mia["id"] not in [g["id"] for g in a["grants"]] and a["editable"] is False, (a["title"], people))
            a = (await cx.get("/api/factory/crew/grants")).json()
            ck("the cell's own credential on a cell with people sees the team's view, as the dropdown does",
               a["person"] == "all" and a["title"] == "What the team allowed"
               and (await cx.get("/api/factory/crew/people")).json()["person"] == "all", (a["person"], a["title"]))

            print("== another person's grants ==")
            r = await cx.get("/api/factory/crew/grants", params={"person": bo}, headers=mia_h)
            a = r.json()
            ids = [g["id"] for g in a["grants"]]
            ck("titled with their name and read only", a["person"] == bo and a["title"] == "What Bo Berg allowed"
               and a["editable"] is False and a["can_add"] is False, a)
            ck("exactly the team's grants, the projects' Mia can see and Bo's personal ones, in effect and waiting",
               ids == [g_wait["id"], g_bo["id"], g_sec["id"], g_x["id"], g_desk["id"], g_old["id"]], ids)
            ck("their personal grants instead of hers", g_bo["id"] in ids and g_mia["id"] not in ids, ids)
            ck("nothing to revoke there", not any(g["can_revoke"] for g in a["grants"]))
            ck("their machine, in words",
               next(g for g in a["grants"] if g["id"] == g_bo["id"])["scope_text"] == "Only on Bo Berg's machine")
            r = await cx.get("/api/factory/crew/grants", headers=bo_h)
            ids = [g["id"] for g in r.json()["grants"]]
            ck("a private project Bo cannot see shows none of its grants", g_sec["id"] not in ids
               and g_x["id"] in ids, ids)
            r = await cx.get("/api/factory/crew/grants", params={"person": "p_nobody"}, headers=bo_h)
            ck("a person the cell does not know: the viewer's own view", r.json()["person"] == bo, r.json()["person"])

            print("== all crews ==")
            r = await cx.get("/api/factory/crew/grants", params={"person": "all"}, headers=mia_h)
            a = r.json()
            ids = [g["id"] for g in a["grants"]]
            ck("What the team allowed: no personal grant", a["title"] == "What the team allowed"
               and g_mia["id"] not in ids and g_bo["id"] not in ids and g_x["id"] in ids, (a["title"], ids))
            ck("read only for someone who is not an admin", a["editable"] is False and a["can_add"] is False
               and not any(g["can_revoke"] for g in a["grants"]), a)
            r = await cx.get("/api/factory/crew/grants", params={"person": "all"})
            a = r.json()
            ck("an admin adds and revokes there", a["editable"] is True and a["can_add"] is True
               and all(g["can_revoke"] for g in a["grants"]), a)

            print("== revoke and add go through the routes that exist ==")
            r = await cx.post(f"/api/grants/{g_x['id']}/revoke", headers=mia_h)
            ck("the lead revokes a grant of her project", r.status_code == 200, r.text[:200])
            r = await cx.get("/api/factory/crew/grants", headers=mia_h)
            ck("it is gone from the tab", g_x["id"] not in [g["id"] for g in r.json()["grants"]])
            r = await cx.post(f"/api/grants/{g_old['id']}/revoke", headers=bo_h)
            ck("one she may not revoke is refused (403), as the tab said", r.status_code == 403, r.status_code)
            r = await cx.post("/api/grants", json={"words": "may restart staging", "scope": "all"})
            ck("an admin adds a team grant", r.status_code == 201, r.text[:200])
            r = await cx.get("/api/factory/crew/grants", headers=mia_h)
            ck("it is the newest", r.json()["grants"][0]["text"] == "may restart staging"
               and r.json()["grants"][0]["state_text"] == "given today", r.json()["grants"][0])

            print("== a deleted project's grants ==")
            store.create_project("uc_gone", "project-gone")
            g_gone = store.add_grant_row("project", "may ship the gone project", project="uc_gone", given_at=ago(0.05))
            before = (await cx.get("/api/factory/crew/grants", headers=mia_h)).json()
            store.delete_project("uc_gone")
            after = (await cx.get("/api/factory/crew/grants", headers=mia_h)).json()
            ck("a grant of a project that is deleted is neither listed nor counted",
               g_gone["id"] in [g["id"] for g in before["grants"]] and g_gone["id"] not in [g["id"] for g in after["grants"]]
               and after["total"] == before["total"] - 1, (before["total"], after["total"]))

            print("== a grant with no day ==")
            from sqlalchemy import text as sql_text
            nd = store.add_grant_row("team", "given on no day")
            with store.sessions_db.begin() as conn:
                conn.execute(sql_text("UPDATE grants SET given_at = NULL WHERE id = :i"), {"i": nd["id"]})
            r = await cx.get("/api/factory/crew/grants", headers=mia_h)
            ck("it is listed last, with no day said", r.status_code == 200 and r.json()["grants"][-1]["id"] == nd["id"]
               and r.json()["grants"][-1]["state_text"] == "", r.text[:300])

            print("== a page at a time ==")
            for i in range(60):
                store.add_grant_row("team", f"bulk grant {i}", given_at=ago(10 + i / 100))
            r = await cx.get("/api/factory/crew/grants", headers=mia_h)
            a = r.json()
            ck("a page of 50, and how many there are", len(a["grants"]) == 50 and a["total"] == 67
               and a["next_before"], (len(a["grants"]), a["total"]))
            r = await cx.get("/api/factory/crew/grants", params={"before": a["next_before"]}, headers=mia_h)
            b = r.json()
            ck("the next page has the rest, none twice", len(b["grants"]) == 17 and b["total"] == 67
               and not ({g["id"] for g in a["grants"]} & {g["id"] for g in b["grants"]})
               and b["next_before"] is None, (len(b["grants"]), b["total"], b["next_before"]))
            ck("older ones come later, the one with no day last", b["grants"][-2]["text"] == "bulk grant 59"
               and b["grants"][-1]["id"] == nd["id"], b["grants"][-2:])
            for i in range(40):
                store.add_grant_row("team", f"no day {i}")
            with store.sessions_db.begin() as conn:
                conn.execute(sql_text("UPDATE grants SET given_at = NULL WHERE words LIKE 'no day %'"))
            seen, before, pages = [], None, 0
            while pages < 5:
                r = await cx.get("/api/factory/crew/grants", params={"before": before} if before else {}, headers=mia_h)
                seen += [g["id"] for g in r.json()["grants"]]
                before, pages = r.json()["next_before"], pages + 1
                if not before:
                    break
            ck("pages walk through the grants with no day too, each once", len(seen) == 107 and len(set(seen)) == 107,
               (len(seen), len(set(seen)), pages))
            r = await cx.get("/api/factory/crew/grants", params={"before": "not a time"}, headers=mia_h)
            ck("a cursor that is not one is refused", r.status_code == 400, r.status_code)

            print("== Settings has no What you allowed ==")
            r = await cx.get("/api/factory/settings")
            ck("the Settings page holds no grants", "grants" not in r.json()["crew"], sorted(r.json()["crew"]))

    print(f"\n{P} passed, {F} failed")
    sys.exit(1 if F else 0)


asyncio.run(main())
