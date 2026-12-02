# Tares enterprise licence, see ee/LICENSE
"""How many round trips to Postgres each route makes, counted on the wire (TR-1828, TR-1829).

A route's time on a cloud cell is mostly its round trips to the database: at 2 ms each, one after
another, 100 of them are 200 ms of waiting. A statement counter in the app sees only the statements;
this test puts a proxy (`tests/pg_wire.py`) between the app and Postgres and counts every request the
app sends and waits on, which includes a pool's ping, BEGIN and COMMIT.

The cell is the factory seed (`factory_seed.seed`, the row counts of the real factory cell). One person
who signs in with an admin key reads every route in ROUTES: the console's routes (the ROUTES of
`test_factory_page_times.py`, plus a few the console opens that it does not time) and the routes the
crew calls (CREW_ROUTES). Each route is called twice, with the in-process caches cleared before each
call, and the lower count is kept, so that a background job's statements do not land in a route's
count. Per route it records:

- statements: what SQLAlchemy runs on the session store's engine for that request;
- round trips: what the proxy counted, by kind (ping, begin, commit, rollback, statement);
- tables: the session store's tables the statements name after FROM or JOIN.

The reads run with TARES_READS_STRICT=1: an ask a route's scope does not cover (tares/read_sets.py)
raises, so the route answers 500 and fails, and a loop that reads per row cannot hide behind a wide
statement.

Two projects of both cells, the anchor and one other, have a monthly budget their spend is close to,
kept by the budget's pass (TR-1684), so Home, the project pages and the report have budgets to show.
After the reads, the routes in WRITES are called: a write the console makes, counted like a read.

The rules:
- BUDGET holds each route's (statements, round trips). Over either fails. Far under fails too, so the
  budget follows the code: a route more than SLACK under its round trips asks for the budget to be lowered.
- Each group has a budget too (GROUP_BUDGET): the routes the crew polls 10, the ones it calls per
  ticket or launch 18, the console's 30. OVER_GROUP names a route over it, with why.
- No pool ping: a route whose round trips hold a ping fails.
- Round trips are the statements plus 2 for each transaction block (its BEGIN and COMMIT), nothing else.
- The growth run: the same routes on a second cell (GROWN: 4 times the projects, every one handed over,
  20 more people). A route that makes more statements or round trips on the grown cell fails, unless
  GROWS names it with the reason it grows; an entry in GROWS for a route that no longer grows fails. A
  route that makes fewer there is printed: a branch the grown cell's data does not reach.

- SAME_ON_GROWN: the routes that must make exactly the same statements on the grown cell, compared
  with IN lists folded (`statement_shape`): the Projects list and Home (TR-1831), the routes the
  crew polls every minute (TR-1846, TR-1847), and what shows or changes a budget (TR-1684).

- The waiting list of a project's page (TR-1832): the statements `factory_home.project_waiting` runs
  inside the project routes (WAITING), held to WAITING_BUDGET on both cells, each one naming its
  project, so the list costs the same however many projects the cell has.

- The Report's health lines (TR-1676): every Report route answers with lines, and the whole factory's
  with lines for more projects on the grown cell, from the same statements (SAME_ON_GROWN): the page
  reads the lines the last pass saved as one setting.

Postgres only: without TARES_TEST_PG it prints a line and passes. The two cells are seeded and read in
two child processes at once (`--cell factory` and `--cell grown`), each writing its counts to a file.
`--record` prints BUDGET and GROWS as measured, for a PR that moves a count (it says why).

Run: TARES_TEST_PG=postgresql://... PYTHONPATH=tests/pg_harness .venv/bin/python ee/tests/test_factory_round_trips.py
"""
import asyncio
import collections
import json
import os
import re
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))

SLACK = 0.10          # a route this far under its budget's round trips asks for the budget to be lowered
SLACK_MIN = 2         # and by at least this many

# Routes of the console that test_factory_page_times does not time, which TR-1828 counts.
MORE_CONSOLE_ROUTES = [
    ("project_tickets_list", "/api/factory/tickets?project={p}&limit=25", lambda d: d["tickets"]),
    ("reviews_project", "/api/factory/reviews?project={p}", lambda d: isinstance(d, dict)),
    ("report_plain", "/api/factory/report", lambda d: isinstance(d, dict)),
    ("report_mine", "/api/factory/report?scope=mine", lambda d: isinstance(d, dict)),
    ("report_outside_csv", "/api/factory/report/outside-queue.csv",
     lambda d: isinstance(d, str) and d.startswith("Committed at (UTC),")),
    ("report_rewrite", "POST /api/factory/report/paragraph/rewrite", lambda d: d["segments"]),
    ("factory_integrations", "/api/factory/integrations", lambda d: isinstance(d, dict)),
]

# The routes the crew calls (TR-1827's table "Called by the crew").
CREW_ROUTES = [
    ("crew_context_asks", "/api/crew/context/asks", lambda d: "asks" in d),
    ("crew_settings", "/api/crew/settings", lambda d: isinstance(d, dict)),
    ("crew_desk", "/api/desk", lambda d: isinstance(d, (dict, list))),
    ("crew_grants", "/api/grants", lambda d: isinstance(d, (dict, list))),
    ("crew_projects", "/api/crew/projects", lambda d: isinstance(d, (dict, list))),
    ("crew_projects_progress", "/api/crew/projects?progress=1", lambda d: isinstance(d, (dict, list))),
    ("crew_pace", "/api/crew/pace", lambda d: "level" in d),
    ("crew_monitoring_headers", "/api/factory/monitoring/headers", lambda d: isinstance(d, dict)),
    ("crew_launch", "/api/factory/stations/{station}/launch?role=builder&project={p}", lambda d: d["command"]),
    ("crew_review_queue", "/api/review-queue", lambda d: isinstance(d, (dict, list))),
    ("crew_ticket_messages", "/api/projects/{p}/tickets/{t}/messages", lambda d: isinstance(d, (dict, list))),
    ("crew_ticket", "/api/projects/{p}/tickets/{t}", lambda d: isinstance(d, dict)),
    ("crew_tickets", "/api/projects/{p}/tickets", lambda d: isinstance(d, (dict, list))),
    ("crew_brief", "/api/projects/{p}/tickets/{t}/brief", lambda d: isinstance(d, dict)),
    ("crew_builder_brief", "/api/projects/{p}/tickets/{t}/builder-brief", lambda d: isinstance(d, dict)),
    ("crew_my_work", "/api/crew/my-work", lambda d: isinstance(d, dict)),
    ("crew_standup", "/api/crew/standup", lambda d: isinstance(d, dict)),
    ("crew_milestones", "/api/projects/{p}/milestones", lambda d: isinstance(d, dict)),
    ("crew_project_docs", "/api/projects/{p}/docs", lambda d: isinstance(d, (dict, list))),
    ("crew_crew", "/api/crew", lambda d: isinstance(d, (dict, list))),
    ("crew_desk_answered", "/api/desk/answered", lambda d: isinstance(d, (dict, list))),
    ("crew_merge_ready", "/api/factory/merge-ready", lambda d: isinstance(d, (dict, list))),
    ("crew_release_ready", "/api/factory/release-ready", lambda d: isinstance(d, (dict, list))),
    ("crew_integrations_effective", "/api/factory/integrations/effective", lambda d: isinstance(d, dict)),
    ("crew_project", "/api/projects/{p}", lambda d: isinstance(d, dict)),
    ("crew_project_crew", "/api/projects/{p}/crew", lambda d: isinstance(d, dict)),
]

# Routes that write, called with PUT after every read: {name: the body, from the cell's budgets}.
# Each call sends what is already there, so the three tries do the same work.
WRITES = {"budget_put": lambda budgets, ids: {"budget_usd": budgets[ids["p"]]}}
WRITE_ROUTES = [("budget_put", "/api/projects/{p}/budget", lambda d: d["budget"]["spent_usd"])]

# The budget of each group of routes (TARES-2-DB-PLAN.md 1.3): the routes the crew polls, the ones it
# calls once per ticket or launch, and every other one (the console's).
POLLED = {"crew_context_asks", "crew_settings", "crew_desk", "crew_grants", "crew_projects", "crew_pace",
          "crew_monitoring_headers", "crew_review_queue", "crew_my_work", "crew_standup", "crew_crew"}
PER_TICKET = {"crew_ticket", "crew_brief", "crew_builder_brief", "crew_launch"}
GROUP_BUDGET = {"polled": 10, "per_ticket": 18, "console": 30}
# Routes over their group's budget on the factory seed, each with the reason: the plan's numbers came
# from a seed that never entered these branches (TR-1830 says so in its report).
OVER_GROUP = {
    "crew_my_work": "11 statements: the caller, the four small sets (projects, settings, people, hand-overs), "
                    "and one statement of only the person's rows for each part (their open tickets, what those "
                    "depend on, the working docs of the held ones, the done milestones not accepted, the desk "
                    "and the spec questions), each run whatever the person has, so the call is the same on "
                    "every cell (TR-1847)",
    "crew_builder_brief": "18 tables and the caller: the repo map, the desk, the protocol messages and "
                          "the doc body come on top of the plan's sixteen",
}


def group_of(name: str) -> str:
    return "polled" if name in POLLED else "per_ticket" if name in PER_TICKET else "console"


# The project page's waiting list (factory_home.project_waiting, TR-1832): the routes it is measured
# in, and how many statements it may run there. Each builder reads its own project's rows: the open
# spec questions, the grants waiting, the open desk (whom an item is from is on the item, TR-1835),
# the stations stopped at a prompt and the merge queue's asks.
WAITING = {"project": "p", "project_big": "bp"}
WAITING_BUDGET = {"project": 5, "project_big": 5}

# Routes that make exactly the same statements and round trips on the grown cell (TR-1831): a page
# that reads only the projects' own rows and one grouped count of their tickets, never a ticket row,
# whatever the number of projects and tickets.

# Routes allowed to make more round trips on the grown cell, each with why. Empty since TR-1830: every
# route reads each table once, whatever the size of the cell.
GROWS: dict = {}

# Routes whose statements on the grown cell must be exactly those of the factory cell, in the same
# order (TR-1846, TR-1847): what the crew reads every minute does not grow with the cell. A list of
# ids bound into an IN (...) counts as one value: its length follows the caller's own rows (the
# projects they lead), not the cell.
# Projects reads the projects, their hand-overs, members and people, and one grouped count of the
# tickets; Home reads no project row (TR-1831).
# The Tickets board and its List, of every project and of one (TR-1850), read the page's rows and
# what they depend on in one statement, never every ticket; the Reviews page reads the pull requests
# in review with their tickets (TR-1849). The Report, of the whole factory and of the caller's own
# projects, reads the weekly rows, merges and decisions of its range, and only its merges' tickets (TR-1867),
# the health lines the last full pass saved as one setting (TR-1676), and one kept paragraph (TR-1675).
# A budget (TR-1684) is shown from the spend the pass keeps, on Home, the project pages and the
# report; setting one reads that project's replies alone. The report reads each of its sections in the
# same statements: the commits outside the queue are counted grouped (TR-1681).
SAME_ON_GROWN = {"projects", "home", "crew_projects", "crew_projects_progress", "crew_my_work", "report_mine",
                 "report", "report_plain", "report_rewrite", "report_outside_csv",
                 "tickets", "tickets_list", "project_tickets", "project_tickets_list", "reviews", "reviews_project",
                 "project", "project_big", "budget_put"}

# The routes read on a cell with a model, so the Report's weekly paragraph reads its kept text: the
# model is a stand-in, and the paragraph is written once before the route is counted. The write itself runs
# in the background, off the request, so its statements are not counted here: the request only reads the kept text.
WITH_MODEL = {"report", "report_plain", "report_mine", "report_rewrite"}

# The Crew page's reads of session_stations (TR-1856), measured with EXPLAIN ANALYZE (ee/tests/pg_rows.py):
# the crew lines and the Rules tab read none of its rows ("none"); an opened crew reads one row per station
# name the crew has had ("stations"), and at most ENTRIES_PER_STATION index entries per name (the walk from
# name to name, and each name's newest), never the crew's sessions. Checked on both cells: the grown cell's
# crews have had no fewer sessions. The Claude plan beside the crew lines reads none either (TR-1857): the
# chosen person's crews' week comes from the hourly totals, each labelled with its crew and project.
ROWS = {"crew": "none", "crew_person": "none", "crew_all": "none", "crew_rules": "none", "crew_open": "stations",
        "crew_people": "none", "crew_autonomy": "none", "crew_autonomy_person": "none", "crew_autonomy_team": "none",
        "crew_grants_tab": "none", "crew_grants_all": "none"}
ENTRIES_PER_STATION = 3
# The routes whose reads are printed table by table, rows and index entries from EXPLAIN ANALYZE (TR-1857)
EXPLAINED = {"crew", "crew_person", "crew_all", "home"}

# The tables a Crew page read may name, and nothing else (TR-1859): the person dropdown reads the crews and
# the people; the Autonomy tab chooses its person by the dropdown's rule (the same crews and people) and
# reads the settings (the cell's default and the chosen person's own); the caller's key is every route's.
# TR-1853: and the factory's runtime choice, for the Second check row on a factory whose crews start on Codex.
_AUTONOMY = {"api_keys", "crews", "people", "settings", "integration_choices", "integration_connections"}
ONLY_TABLES = {"crew_people": {"api_keys", "crews", "people"},
               "crew_autonomy": _AUTONOMY, "crew_autonomy_person": _AUTONOMY, "crew_autonomy_team": _AUTONOMY,
               # TR-1858: the Standup tab reads the setting and the newest standup sent; its list reads only the
               # standups sent, with the name of who pressed Send one now
               "crew_standup_tab": {"api_keys", "people", "settings", "standup_sends"},
               "crew_standup_sends": {"api_keys", "people", "standup_sends"}}

# The Crew tab makes none of the standup's reads since its standup line went (TR-1858): no ticket history (the
# scan of the last day), no ticket, milestone or hand-over of the open projects, no desk, no standup sent.
CREW_TAB = ("crew", "crew_person", "crew_all")
NOT_ON_CREW_TAB = {"ticket_history", "tickets", "milestones", "handovers", "desk_items", "standup_sends",
                   # TR-1857: the plan is the person's one saved reading, never a search of the meters, and their
                   # crews' week is the hourly totals by crew, never the stations' or the project links' rows
                   "session_meters", "project_sessions", "session_usage"}
# Home reads neither the Claude plan nor the 7-day usage (TR-1857): no saved reading, and the meters and the
# hourly totals once each, the stations' roll-up of "Your crew" (twice before: the plan's search of the meters
# and the week by project)
NOT_ON_HOME = {"plan_readings"}
HOME_ONCE = ("session_meters", "session_usage_hourly")

# The Report's routes, whose health lines are counted: {route: whether it is the whole factory's, which
# has a line for every project and so more of them on the grown cell}.
HEALTH = {"report": True, "report_plain": True, "report_mine": False}

_VALUE = r"%\(\w+\)s(?:::[A-Z]+)?"
_IN_LIST = re.compile(rf"\bIN \(\s*{_VALUE}(?:\s*,\s*{_VALUE})*\s*\)")
_BIND = re.compile(r"%\((\w+?)(?:_\d+)*\)s")


def statement_shape(sql: str) -> str:
    """A statement with each IN list of bound values folded into one and its bind names numbered
    away, so two statements that read the same rows of a bigger or smaller list compare equal."""
    one = " ".join(sql.split())
    return _BIND.sub(r"%(\1)s", _IN_LIST.sub("IN (%(list)s)", one))


# Routes that read a table in more than one statement, against rule 2 ("one statement per table per
# request"): {route: {table: (statements, why)}}. A route reading a table more often than named here fails.
REPEATS: dict = {
    "home": {"projects": (2, "the private projects the caller cannot see, and the budgeted projects, each by its own filter (TR-1684)")},
    "budget_put": {"projects": (2, "the project's row to check who may change it, and its budget row again once the new budget is written (TR-1684)"),
                   "settings": (2, "the deleted private projects the replies leave out, and the kept spend (report.budgets) it adds this project's month to")},
    "project": {"merge_queue": (2, "every open row for the tickets' turns, and the project's own rows waiting for approval for its waiting list (TR-1832)"),
                "tickets": (2, "the project's tickets (a set), and the Milestones box's current milestone's own tickets, by milestone (TR-1839)")},
    "project_big": {"merge_queue": (2, "every open row for the tickets' turns, and the project's own rows waiting for approval for its waiting list (TR-1832)"),
                    "tickets": (2, "the project's tickets (a set), and the Milestones box's current milestone's own tickets, by milestone (TR-1839)")},
    "project_merge_queue": {"merge_queue": (3, "the open rows (a set), the rows sent back and the merged rows: three filters, of every project")},
    "project_docs": {"docs": (2, "the list holds each doc's size, not its body; the body is read alone, by id")},
    "project_doc_open": {"docs": (2, "the list holds each doc's size, not its body; the body is read alone, by id")},
    "ticket_big": {"docs": (2, "the list holds each doc's size, not its body; the body is read alone, by id")},
    "doc": {"docs": (2, "the list holds each doc's size, not its body; the body is read alone, by id")},
    "crew_builder_brief": {"docs": (2, "the list holds each doc's size, not its body; the body is read alone, by id")},
    "crew_project_docs": {"docs": (3, "the list holds each doc's size, not its body; each of the two bodies is read alone, by id")},
    "settings": {"api_keys": (2, "the caller's statement (before the route's scope is known), and the list of keys")},
    "people": {"api_keys": (2, "the caller's statement (before the route's scope is known), and the list of keys")},
    "settings_keys": {"api_keys": (2, "the caller's statement (before the route's scope is known), and the list of keys")},
    "report": {"merge_records": (2, "the week's merges, and which queue rows have a record"),
               "main_commits": (2, "the commits counted grouped, and those outside the queue listed (TR-1681)")},
    "report_plain": {"merge_records": (2, "the week's merges, and which queue rows have a record"),
                     "main_commits": (2, "the commits counted grouped, and those outside the queue listed (TR-1681)")},
    "report_mine": {"merge_records": (2, "the week's merges, and which queue rows have a record"),
                    "main_commits": (2, "the commits counted grouped, and those outside the queue listed (TR-1681)")},
    "report_rewrite": {"merge_records": (2, "the week's merges, and which queue rows have a record"),
                       "main_commits": (2, "the commits counted grouped, and those outside the queue listed (TR-1681)")},
    "crew_member": {"session_lines": (2, "how many lines the session has, and the page of them"),
                    "sessions": (2, "the crew's newest sessions with their lines (TR-1856: the station found by its crew's index), and the session's own line count before its page")},
    "crew_tool": {"session_lines": (2, "how many lines the session has, and the page of them"),
                  "sessions": (2, "the crew's newest sessions with their lines (TR-1856: the station found by its crew's index), and the session's own line count before its tool call")},
    "settings_usage_model": {"model_usage": (5, "five sums: in all, by surface, by key, by provider and by day")},
    "crew_my_work": {"tickets": (2, "the person's open tickets, then the tickets they depend on, by id (TR-1847)")},
    "crew_brief": {"tickets": (2, "the project's tickets, and the tickets of the pull request's repo (a rule-2 miss the report names)"),
                   "review_findings": (2, "the ticket's findings, and the recurring ones of the project (a rule-2 miss the report names)")},
}

# (statements, round trips) of each route on the factory seed, Postgres. Filled from a run with --record
# (TR-1830, the read layer). TR-1831: Projects, Home and the Tickets board read no waiting list and no
# stations roll-up for the projects' states.
BUDGET: dict = {
    "whoami": (1, 1),
    "licence": (2, 2),
    "health": (1, 1),
    "capabilities": (2, 2),
    "brain": (5, 5),
    "setup_progress": (10, 10),
    # TR-1857: Home reads neither the Claude plan nor the 7-day usage by project (18 before);
    # TR-1684 adds the one read of the budgeted projects
    "home": (15, 15),
    "answers": (5, 5),
    "answer_item": (5, 5),
    "projects": (7, 7),
    # TR-1838: the Pull requests box reads the project's rows of the pull request table (one more);
    # TR-1839: the Milestones box reads its current milestone's own tickets (one more); TR-1835: the
    # waiting list reads only what waits, and no milestone checks
    "project": (21, 21),
    "project_big": (21, 21),
    "milestone_summary": (12, 12),
    "other_project_summary": (7, 7),
    # TR-1838: the tab reads its pull requests with their tickets in one statement, no ticket list
    # and no reviews
    "project_github": (5, 5),
    "project_people": (5, 5),
    "project_secrets": (4, 4),
    "project_calls": (7, 7),
    "project_milestones": (8, 8),
    "project_merge_queue": (16, 16),
    "project_docs": (7, 7),
    "project_doc_open": (7, 7),
    # TR-1850: the board reads its counts, its page and the page's dependencies in one statement, and
    # milestones only of the projects on the page (11 before: every ticket and milestone of the cell)
    "project_tickets": (10, 10),
    "ticket": (13, 13),
    "ticket_big": (17, 17),
    "tickets": (10, 10),
    "tickets_list": (10, 10),
    "reviews": (10, 10),
    # TR-1679: two more statements, the pull request figures of the scope (the rows of the range, one
    # statement, each part served by an index) and the per-repository reads the pass keeps (a row per
    # project and repository). TR-1675: with a model set, the report reads its kept weekly paragraph
    # (one more of each)
    # TR-1681: "outside the queue" adds three statements to the Report on every cell: how each
    # repo's reads stand, the counts of the range grouped, and the commits it lists
    "report": (18, 22),
    # TR-1856: the Crew tab reads the crews and people, never the stations; one crew opened reads its
    # stations' newest sessions by index; the Rules tab reads the open proposals. TR-1858: no standup line,
    # so no ticket history, tickets, milestones, hand-overs or desk (14 before). TR-1857: the plan is the person's
    # one saved reading and their crews' hourly totals, the same count as the search and the join it replaces;
    # All crews of more than one person reads no plan, only the caller's own pacing when the caller has crews
    # among them: their settings and their one saved reading (9 before)
    "crew": (9, 9),
    "crew_person": (9, 9),
    "crew_all": (8, 8),
    "crew_open": (9, 9),
    "crew_rules": (4, 4),
    # TR-1859: the person dropdown above the tabs reads the crews and people; the Autonomy tab the same,
    # to choose its person by the dropdown's rule, the settings, and (TR-1853) the runtime choice in one
    "crew_people": (3, 3),
    "crew_autonomy": (5, 5),
    "crew_autonomy_person": (5, 5),
    "crew_autonomy_team": (5, 5),
    # TR-1860: the Grants tab reads one page of the grants, and the questions of only that page's desk labels
    # (integ review) the person is chosen as the dropdown chooses it, from the crews and people: one more
    "crew_grants_tab": (6, 6),
    "crew_grants_all": (6, 6),
    # TR-1858: the Standup tab reads the setting and the newest standup sent; its list one page, in one statement
    "crew_standup_tab": (3, 3),
    "crew_standup_sends": (2, 2),
    # TR-1856 (review): with the crew's id the station is found through that crew's newest sessions, one
    # row per station name, in two statements, instead of the roll-up of every session of the cell in one
    "crew_member": (12, 14),
    "crew_tool": (11, 13),
    "docs": (5, 5),
    "doc": (6, 6),
    "people": (5, 5),
    "brain_available": (4, 4),
    "brain_available_folders": (5, 5),
    "brain_folders": (5, 5),
    "brain_updates": (4, 4),
    "brain_decisions": (2, 2),
    # TR-1860: no grants docs read for What you allowed, which moved to the Crew page's Grants tab
    "settings": (10, 10),
    "people_list": (2, 2),
    "settings_providers": (2, 2),
    "settings_usage": (1, 1),
    "settings_usage_model": (6, 6),
    "settings_keys": (5, 5),
    "projects_list": (7, 7),
    "areas": (3, 3),
    "slack_channels": (2, 2),
    "setup": (12, 12),
    "setup_github_repos": (2, 2),
    "github_integrations": (3, 3),
    "github_install_link": (3, 3),
    "me_slack": (3, 3),
    "slack_bot_token": (2, 2),
    "slack_signing_secret": (2, 2),
    "project_tickets_list": (10, 10),
    "reviews_project": (10, 10),
    "report_plain": (18, 22),
    # TR-1845: "mine" reads the project members instead of every ticket of the cell (12 before,
    # served from that walk); of tickets the report reads only its merges' (TR-1867). TR-1675 adds
    # the one kept-paragraph read to each Report route; TR-1679 adds the two statements of "report" above.
    # TR-1681: the same three statements more
    "report_mine": (19, 23),
    "report_rewrite": (18, 22),
    # TR-1681: the file of the commits outside the queue reads the repos' reads, the visible projects and
    # every listed commit in one statement; it is asked for on its own, never with the page
    "report_outside_csv": (6, 6),
    "factory_integrations": (4, 4),
    "crew_context_asks": (4, 4),
    "crew_settings": (2, 2),
    "crew_desk": (5, 5),
    # TR-1860: the grants that apply and the ones waiting for consent in one statement, by index (the
    # whole grants table before)
    "crew_grants": (3, 3),
    # TR-1846: no ticket, no review and no milestone without progress (9 before); progress adds one
    # count of the tickets and the milestones
    "crew_projects": (6, 6),
    "crew_projects_progress": (8, 8),
    "crew_pace": (4, 4),
    "crew_monitoring_headers": (3, 3),
    "crew_launch": (7, 7),
    "crew_review_queue": (10, 10),
    "crew_ticket_messages": (6, 6),
    "crew_ticket": (12, 12),
    "crew_tickets": (8, 8),
    "crew_brief": (16, 16),
    "crew_builder_brief": (19, 19),
    # TR-1847: the same 11 on every cell (9 to 11 before, by what the person had), none of them a
    # ticket history or a whole table of work
    "crew_my_work": (11, 11),
    "crew_standup": (9, 9),
    "crew_milestones": (11, 11),
    "crew_project_docs": (6, 6),
    "crew_crew": (8, 8),
    "crew_desk_answered": (5, 5),
    "crew_merge_ready": (1, 1),
    "crew_release_ready": (1, 1),
    "crew_integrations_effective": (4, 4),
    "crew_project": (6, 6),
    "crew_project_crew": (8, 8),
    # TR-1684: the project, its budget row, the settings, this month's replies and the kept spend
    "budget_put": (8, 12),
}


def routes():
    import test_factory_page_times as pt
    return pt.ROUTES + MORE_CONSOLE_ROUTES + CREW_ROUTES + WRITE_ROUTES


# ── the cell in a child process ────────────────────────────────────────────────────────────────

def grown_shape(base: dict) -> dict:
    """The factory shape with 4 times the projects (and their tickets and milestones), every project
    with tickets handed over, and 20 more people."""
    import copy
    s = copy.deepcopy(base)
    t, mix = s["tables"], s["mix"]
    for k in ("projects", "tickets", "milestones"):
        t[k] *= 4
    mix["project_status"] = {k: v * 4 for k, v in mix["project_status"].items()}
    # the 2 projects of other kinds stay 2: the rest of the 4 times are factory projects
    mix["project_status"]["active"] -= 6
    t["projects"] -= 6
    mix["projects_with_tickets"] *= 4
    t["handovers"] = mix["projects_with_tickets"]
    mix["handovers_finished"] = t["handovers"]      # every finished project with tickets, and the open ones
    t["people"] += 20
    return s


import contextvars as _cv
WAITING_SEEN: _cv.ContextVar = _cv.ContextVar("waiting_seen", default=None)


def set_budgets(store, uid: str) -> dict:
    """A budget a little over this month's spend for `uid` and for one other open factory project
    that spent, kept by the budget's pass: {project: budget in dollars}."""
    from tares import budget
    open_ = [p["id"] for p in store.list_projects(kind="software_factory", status_not_in=("done", "later"))]
    for u in open_:
        store.set_project_budget(u, 1)
    status = budget.month_status(store, store.budget_projects())
    uids = [uid, min(u for u in open_ if u != uid and status[u]["spent_usd"] > 0)]
    budgets = {u: round(max(status[u]["spent_usd"], 0.9) / 0.9, 2) for u in uids}
    for u in open_:
        store.set_project_budget(u, budgets.get(u))
    budget.run_pass(store)
    return budgets


async def budgets_shown(cx, ids: dict) -> dict:
    """The budgets the pages show: {page: {project: (spent, state)}}."""
    home = (await cx.get("/api/home")).json()["budgets"]
    rep = (await cx.get("/api/factory/report")).json()["sections"]["budget"]["rows"]
    out = {"home": {r["project"]["id"]: (r["spent_usd"], r["state"]) for r in home},
           "report": {r["project"]: (r["spent_usd"], r["state"]) for r in rep}, "project": {}}
    for uid in sorted(out["home"]):
        got = (await cx.get(f"/api/factory/projects/{uid}")).json()["budget"]
        out["project"][uid] = (got["spent_usd"], got["state"])
    return out


def table_names() -> set:
    from tares.session_store import tables
    return set(tables.metadata.tables)


_NAMED = re.compile(r'\b(?:FROM|JOIN)\s+"?([a-z_][a-z0-9_]*)"?', re.I)


_TOP_FROM = re.compile(r'\bFROM\s+"?([a-z_][a-z0-9_]*)"?', re.I)


def main_tables(sql: str) -> set:
    """The tables a statement reads as its own: the ones after a FROM outside any parentheses, and
    those of a parenthesised select that stands in for a table (after FROM) or is a part of a UNION.
    A table only joined, or read in a scalar subquery, is not counted: the caller's statement reads
    the key and its person in one (TR-1828)."""
    depth, flat, groups, start = 0, [], [], 0
    for i, ch in enumerate(sql):
        if ch == "(":
            if depth == 0:
                start = i
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                groups.append((start, i))
                flat.append("0")       # a group stands as one token that is not a table's name
                continue
        flat.append(ch if depth == 0 and ch not in "()" else " ")
    out = set(_TOP_FROM.findall("".join(flat)))
    for a, b in groups:
        before = sql[:a].rstrip().upper()
        after = sql[b + 1:].lstrip().upper()
        inner = sql[a + 1:b]
        if inner.lstrip().upper().startswith(("SELECT", "WITH", "(")) and (
                before == "" or before.endswith(("FROM", "UNION ALL", "UNION")) or after.startswith("UNION")):
            out |= main_tables(inner)
    return out


def tables_of(statements: list, known: set) -> list:
    return sorted({m.group(1) for s in statements for m in _NAMED.finditer(s) if m.group(1) in known})


async def read_cell(which: str, out_path: str) -> None:
    import pg_wire
    os.environ["TARES_READS_STRICT"] = "1"      # an ask outside a route's scope fails the route
    target = os.environ["TARES_TEST_PG"]
    wire = pg_wire.start(target)
    import sitecustomize                         # tests/pg_harness: every Store's schema goes through the proxy
    sitecustomize.DSN = wire.dsn
    import contextvars
    import httpx
    import test_factory_page_times as pt
    import factory_seed as fs
    import fake_lore
    from sqlalchemy import event
    from tares import session_store

    pt.guard_network()
    lore = fake_lore.FakeLore()
    pt.fake_services(lore)
    from tares.daemon import make_app
    fs.freeze_clock()
    app = make_app()
    store = pt.STORE = app.state.store
    counter: contextvars.ContextVar = contextvars.ContextVar("round_trip_statements", default=None)
    waiting: contextvars.ContextVar = contextvars.ContextVar("waiting_statements", default=None)
    explained: contextvars.ContextVar = contextvars.ContextVar("explained_statements", default=None)

    def seen(conn, cursor, statement, parameters, context, executemany):
        got = counter.get()
        if got is not None:
            got.append(statement)
        e = explained.get()
        if e is not None:
            e.append((statement, parameters))
        w = waiting.get()
        if w is not None:
            w.append((statement, repr(parameters)))

    # the project page's waiting list, measured inside its route (WAITING)
    from tares import factory_home as fh
    real_waiting = fh.project_waiting

    def counted_waiting(*a, **kw):
        got = waiting.get()
        token = waiting.set([] if got is None else got)
        try:
            return real_waiting(*a, **kw)
        finally:
            spent = waiting.get()
            waiting.reset(token)
            took = WAITING_SEEN.get()
            if took is not None:
                took.extend(spent)
    fh.project_waiting = counted_waiting

    known = table_names()
    root = {"Authorization": f"Bearer {pt.TOKEN}"}
    result = {"cell": which, "routes": {}}
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", headers=root,
                                     timeout=120) as cx:
            r = await cx.post("/api/keys", json={"name": "sam-laptop", "scopes": ["admin"],
                                                 "person": {"email": "sam-times@example.com", "name": "Sam"}})
            assert r.status_code in (200, 201), r.text
            sam = {"Authorization": f"Bearer {r.json()['secret']}"}
        t0 = time.time()
        shape = fs.SHAPE if which == "factory" else grown_shape(fs.SHAPE)
        made = fs.seed(store, shape=shape, log=lambda *_: None)
        result["seed_seconds"] = round(time.time() - t0)
        result["rows"] = {k: v for k, v in fs.counts(store, shape).items()
                          if k in ("projects", "tickets", "handovers", "people", "desk_items", "reviews",
                                   "review_findings", "merge_queue", "docs", "milestones", "sessions")}
        from sqlalchemy import func, select
        from tares.session_store.tables import handovers
        with store.sessions_db.read() as c:
            result["rows"]["handovers_finished"] = c.execute(
                select(func.count()).select_from(handovers).where(handovers.c.finished_at.is_not(None))).scalar()
        caches = pt.caches()
        # the station table's rows are what the Crew page's reads are measured in (ROWS): its index-only
        # scans read no heap once the table is vacuumed, as autovacuum leaves it on a cell
        import pg_rows
        with store.sessions_db.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
            c.exec_driver_sql("VACUUM (ANALYZE) session_stations")

        async def quiet_wire(still: float = 0.3, longest: float = 30.0) -> None:
            """Return once the proxy has carried no round trip for `still` seconds (at most `longest`)."""
            end = time.time() + longest
            last, since = wire.counts()["round_trips"], time.time()
            while time.time() < end:
                await asyncio.sleep(0.05)
                now = wire.counts()["round_trips"]
                if now != last:
                    last, since = now, time.time()
                elif time.time() - since >= still:
                    return

        event.listen(store.sessions_db.engine, "before_cursor_execute", seen)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", headers=sam,
                                     timeout=300) as cx:
            ids = await pt.fixtures(cx, made)
            # the crew's autonomy, which a station's launch spec needs (the seed sets none)
            r = await cx.put("/api/crew/settings", json={"autonomy": "L4-ship"})
            assert r.status_code == 200, r.text[:300]
            budgets = await asyncio.to_thread(set_budgets, store, ids["p"])
            result["budgets"] = {"set": budgets, "shown": await budgets_shown(cx, ids)}
            from tares import report_words
            written = asyncio.Event()     # a paragraph's write waits here while its route is counted

            async def said(kind, facts, **kw):
                await written.wait()
                return report_words.TEMPLATES[kind](facts), "model"
            report_words.figures_text = said
            for name, template, has in routes():
                method, _, path = template.format(**ids).rpartition(" ")
                if name in WITH_MODEL:
                    os.environ["ANTHROPIC_API_KEY"] = "not-a-" + "key"
                    written.set()
                    await cx.get("/api/factory/report" + ("?" + path.split("?")[1] if "?" in path else ""))
                else:
                    os.environ.pop("ANTHROPIC_API_KEY", None)
                best = None
                seen: set = set()
                for attempt in range(3):
                    # two tries, and a third when they differ: a background job's statement on the wire
                    # lands in one try, never in the lowest of three
                    if attempt == 2 and len(seen) == 1:
                        break
                    for _, clear in caches:
                        clear()
                    # wait until nothing else is on the wire: the daemon's start-up jobs and a job a
                    # call started run on their own connections, and the proxy counts every round
                    # trip it carries, so a call measured while they still write takes their BEGINs,
                    # COMMITs and statements as its own (whoami, the first route, read 36 for 2)
                    await quiet_wire()
                    stmts: list = []
                    here: list = []
                    in_waiting: list = []
                    w_token = WAITING_SEEN.set(in_waiting)
                    loop_token = session_store.ON_LOOP_HERE.set(here)
                    token = counter.set(stmts)
                    if name in WITH_MODEL:
                        written.clear()
                    before = wire.counts()
                    try:
                        if name in WRITES:
                            resp = await cx.put(path, json=WRITES[name](budgets, ids))
                        else:
                            resp = await cx.request(method or "GET", path)
                    finally:
                        counter.reset(token)
                        WAITING_SEEN.reset(w_token)
                        session_store.ON_LOOP_HERE.reset(loop_token)
                    await asyncio.sleep(0.02)
                    trips = wire.since(before, wire.counts())
                    # the pool's ping is a SELECT 1 on the wire, as is /health's own statement: the
                    # pings are what reached Postgres beyond the statements the app ran
                    trips["ping"] = trips["ping"] + trips["statement"] - len(stmts)
                    trips["statement"] = len(stmts)
                    written.set()
                    if method == "POST":     # accepted, and answers with what the page shows meanwhile
                        bad = None if resp.status_code == 202 and has(resp.json()) else \
                            f"status {resp.status_code}: {resp.text[:200]}"
                    else:
                        bad = pt.answers_with_content(resp, has)
                    on_loop = sorted(set(here))
                    rec = {"path": path, "status": resp.status_code, "bad": bad, "on_loop": on_loop,
                           "statements": len(stmts),
                           "round_trips": trips["round_trips"], "wire": trips, "tables": tables_of(stmts, known),
                           "per_table": dict(collections.Counter(
                               t for x in stmts for t in main_tables(x) if t in known))}
                    # the statements of a table read more than once, to name them when a check fails
                    rec["repeated"] = {t: [" ".join(x.split())[:160] for x in stmts if t in main_tables(x)]
                                       for t, n in rec["per_table"].items() if n > 1}
                    if name in SAME_ON_GROWN:
                        rec["shapes"] = [statement_shape(x) for x in stmts]
                    if name in HEALTH and resp.status_code == 200:
                        rec["health_lines"] = len(resp.json()["sections"]["health"]["rows"])
                    if name in WAITING:
                        uid = ids[WAITING[name]]
                        rec["waiting"] = {"statements": len(in_waiting),
                                          "unnamed": [" ".join(x.split())[:160] for x, params in in_waiting
                                                      if uid not in params],
                                          "tables": sorted({t for x, _ in in_waiting for t in main_tables(x) if t in known})}
                    seen.add((rec["round_trips"], rec["statements"]))
                    if best is None or (rec["round_trips"], rec["statements"]) < (best["round_trips"], best["statements"]):
                        best = rec
                if name in ROWS or name in EXPLAINED:
                    for _, clear in caches:
                        clear()
                    await quiet_wire()
                    # the routes before this one wrote to the table: vacuumed again, an index-only scan
                    # reads no heap, as on a cell autovacuum keeps
                    with store.sessions_db.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
                        c.exec_driver_sql("VACUUM session_stations")
                    stmts = []
                    token = explained.set(stmts)
                    try:
                        await cx.get(path)
                    finally:
                        explained.reset(token)
                    with store.sessions_db.engine.connect() as c:
                        best["session_stations"] = pg_rows.table_reads(c, stmts, "session_stations")
                        if name in EXPLAINED:
                            best["reads"] = {t: pg_rows.table_reads(c, stmts, t)
                                             for t in tables_of([x for x, _ in stmts], known)}
                            best["read_statements"] = [" ".join(x.split()) for x, _ in stmts]
                        if ROWS.get(name) == "stations":
                            best["station_names"] = c.exec_driver_sql(
                                "SELECT count(DISTINCT station) FROM session_stations WHERE crew_id = %(c)s",
                                {"c": ids["crew"]}).scalar()
                result["routes"][name] = best
                print(f"  [{which}] {name:<28} {best['statements']:>4} statements {best['round_trips']:>4} round trips",
                      flush=True)
    # the app's own places: the test's seed and fixtures write from its coroutine on purpose
    result["on_loop_anywhere"] = {w: n for w, n in session_store.ON_LOOP.items()
                                  if "factory_seed.py" not in w and "test_factory_" not in w}
    wire.stop()
    with open(out_path, "w") as f:
        json.dump(result, f, indent=1, default=str)


# ── the parent: two cells, then the rules ──────────────────────────────────────────────────────

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def run_cells() -> dict:
    tmp = tempfile.mkdtemp(prefix="tares-round-trips-")
    procs = {}
    for which in ("factory", "grown"):
        out = os.path.join(tmp, f"{which}.json")
        procs[which] = (subprocess.Popen([sys.executable, os.path.abspath(__file__), "--cell", which, out]), out)
    cells = {}
    for which, (proc, out) in procs.items():
        code = proc.wait()
        if code != 0 or not os.path.exists(out):
            ck(f"the {which} cell was seeded and read", False, f"exit {code}")
            continue
        with open(out) as f:
            cells[which] = json.load(f)
    return cells


def record(cells: dict) -> None:
    base, grown = cells["factory"]["routes"], cells.get("grown", {}).get("routes", {})
    print("BUDGET = {")
    for name, r in base.items():
        print(f'    "{name}": ({r["statements"]}, {r["round_trips"]}),')
    print("}")
    print("GROWS = {")
    for name, r in base.items():
        g = grown.get(name)
        if g and (g["statements"], g["round_trips"]) != (r["statements"], r["round_trips"]):
            print(f'    "{name}": "{r["round_trips"]} round trips on the factory cell, {g["round_trips"]} on the grown one",')
    print("}")


def check(cells: dict) -> None:
    base = cells["factory"]
    print(f"factory cell: {base['rows']} (seeded in {base['seed_seconds']} s)")
    if "grown" in cells:
        print(f"grown cell: {cells['grown']['rows']} (seeded in {cells['grown']['seed_seconds']} s)")
    ck("the factory cell has 21 projects handed over, 14 of them finished",
       base["rows"]["handovers"] == 21 and base["rows"]["handovers_finished"] == 14, str(base["rows"]))
    for which, cell in cells.items():
        made = cell["budgets"]
        uids, shown = set(made["set"]), made["shown"]
        ck(f"the {which} cell has two budgeted projects with spend, shown on Home, their pages and the report",
           len(uids) == 2 and all(set(shown[page]) >= uids and all(shown[page][u][0] > 0 for u in uids)
                                  for page in ("home", "report", "project")), str(made))
    names = [r[0] for r in routes()]
    ck("ROUTES names each route once", len(names) == len(set(names)))
    ck("BUDGET names only routes of ROUTES", set(BUDGET) <= set(names), str(sorted(set(BUDGET) - set(names))))
    ck("GROWS names only routes of ROUTES", set(GROWS) <= set(names), str(sorted(set(GROWS) - set(names))))
    ck("SAME_ON_GROWN names only routes of ROUTES, none of them in GROWS",
       SAME_ON_GROWN <= set(names) and not SAME_ON_GROWN & set(GROWS), str(sorted(SAME_ON_GROWN - set(names))))
    ck("the groups name only routes of ROUTES", (POLLED | PER_TICKET | set(OVER_GROUP)) <= set(names),
       str(sorted((POLLED | PER_TICKET | set(OVER_GROUP)) - set(names))))
    print(f"\n  {'route':<28} {'statements':>10} {'trips':>6} {'ping':>5} {'blocks':>6}  {'budget':>9}  tables")
    for name in names:
        r = base["routes"].get(name)
        if r is None:
            ck(f"{name} was read", False)
            continue
        w = r["wire"]
        b = BUDGET.get(name)
        print(f"  {name:<28} {r['statements']:>10} {r['round_trips']:>6} {w['ping']:>5} {w['begin']:>6}  "
              f"{(str(b[0]) + '/' + str(b[1])) if b else '-':>9}  {len(r['tables'])}: {', '.join(r['tables'])}")
    print()
    for name in names:
        r = base["routes"].get(name)
        if r is None:
            continue
        w = r["wire"]
        ck(f"{name} answers 200 with content", r["bad"] is None, f"{r['path']} {r['bad']}")
        ck(f"{name} makes no pool ping", w["ping"] == 0, f"{w['ping']} pings in {r['round_trips']} round trips")
        ck(f"{name} runs no statement on the event loop", not r["on_loop"], "; ".join(r["on_loop"]))
        ck(f"{name}: round trips are its statements plus 2 per transaction block",
           r["round_trips"] == r["statements"] + w["begin"] + w["commit"] + w["rollback"]
           and w["begin"] == w["commit"] + w["rollback"],
           f"{r['round_trips']} round trips, {r['statements']} statements, wire {w}")
        b = BUDGET.get(name)
        if b is None:
            ck(f"{name} has a budget", False, f"measured ({r['statements']}, {r['round_trips']}); --record prints them")
            continue
        ck(f"{name}: {r['statements']} statements within {b[0]}", r["statements"] <= b[0])
        ck(f"{name}: {r['round_trips']} round trips within {b[1]}", r["round_trips"] <= b[1])
        floor = b[1] - max(SLACK_MIN, int(b[1] * SLACK))
        ck(f"{name}: {r['round_trips']} round trips not far under {b[1]}", r["round_trips"] >= floor,
           f"lower its budget to ({r['statements']}, {r['round_trips']})")
        repeats = {t: n for t, n in (r.get("per_table") or {}).items()
                   if n > 1 and re.fullmatch(r"[a-z_][a-z0-9_]*", t)}
        allowed = REPEATS.get(name, {})
        over = {t: n for t, n in repeats.items() if n > allowed.get(t, (1,))[0]}
        ck(f"{name} reads each table once (rule 2), but for REPEATS", not over,
           f"read more than once: {over}; REPEATS allows {dict((t, v[0]) for t, v in allowed.items())}; "
           + " | ".join(f"{t}: " + " || ".join((r.get("repeated") or {}).get(t, [])) for t in over))
        stale = {t for t, v in allowed.items() if repeats.get(t, 1) < v[0]}
        ck(f"{name}: REPEATS is not above what it reads", not stale,
           f"lower or remove REPEATS[{name!r}] for {sorted(stale)}: {repeats}")
        group = group_of(name)
        if name in OVER_GROUP:
            ck(f"{name} is still over its group's budget, as OVER_GROUP says",
               r["round_trips"] > GROUP_BUDGET[group], "remove it from OVER_GROUP")
        else:
            ck(f"{name}: {r['round_trips']} round trips within the {group} budget {GROUP_BUDGET[group]}",
               r["round_trips"] <= GROUP_BUDGET[group])
    print("\n  the tables the person dropdown and the Autonomy tab read (TR-1859)")
    for which, cell in cells.items():
        for name, allowed in ONLY_TABLES.items():
            got = set((cell["routes"].get(name) or {}).get("tables") or [])
            ck(f"[{which}] {name} reads only {', '.join(sorted(allowed))}", got and got <= allowed, sorted(got))
    print("\n  the Crew tab makes none of the standup's reads (TR-1858)")
    for which, cell in cells.items():
        for name in CREW_TAB:
            got = set((cell["routes"].get(name) or {}).get("tables") or [])
            ck(f"[{which}] {name} names none of {', '.join(sorted(NOT_ON_CREW_TAB))}", got and not got & NOT_ON_CREW_TAB,
               sorted(got & NOT_ON_CREW_TAB))
    print("\n  Home reads no Claude plan and no usage (TR-1857)")
    for which, cell in cells.items():
        got = set((cell["routes"].get("home") or {}).get("tables") or [])
        ck(f"[{which}] home names none of {', '.join(sorted(NOT_ON_HOME))}", got and not got & NOT_ON_HOME,
           sorted(got & NOT_ON_HOME))
        per = (cell["routes"].get("home") or {}).get("per_table") or {}
        for t in HOME_ONCE:
            ck(f"[{which}] home reads {t} in one statement, the stations' roll-up", per.get(t, 0) <= 1, per.get(t))
    print("\n  what the Crew tab and Home read, table by table (TR-1857; printed, EXPLAIN ANALYZE)")
    for which, cell in cells.items():
        for name in sorted(EXPLAINED):
            r = cell["routes"].get(name) or {}
            for t, got in sorted((r.get("reads") or {}).items()):
                print(f"  [{which}] {name:<10} {t:<22} {got['statements']:>2} statements {got['rows']:>6} rows "
                      f"{got['entries']:>6} index entries")
            if which == "factory":
                for x in r.get("read_statements") or []:
                    print(f"      {name}: {x[:220]}")
    print("\n  the Crew page's reads of session_stations (TR-1856)")
    for which, cell in cells.items():
        for name, kind in ROWS.items():
            r = cell["routes"].get(name) or {}
            got = r.get("session_stations")
            if got is None:
                ck(f"[{which}] {name}: its reads of session_stations were measured", False)
                continue
            print(f"  [{which}] {name:<14} {got['rows']:>5} rows {got['entries']:>5} index entries  "
                  + "; ".join(got["scans"]))
            if kind == "none":
                ck(f"[{which}] {name} reads no row of session_stations", got["rows"] == 0 and got["entries"] == 0,
                   got["scans"])
            else:
                n = r.get("station_names") or 0
                ck(f"[{which}] {name} reads one session_stations row per station name of the crew ({n})",
                   0 < got["rows"] <= n, got)
                ck(f"[{which}] {name} reads at most {ENTRIES_PER_STATION} index entries per station name",
                   got["entries"] <= ENTRIES_PER_STATION * n + 1, got)
    if base.get("on_loop_anywhere"):
        print("\n  statements on the event loop during the run (a route's or a background job's), by where:")
        for where, n in sorted(base["on_loop_anywhere"].items(), key=lambda x: -x[1]):
            print(f"    {n:>5}  {where}")
    for name in sorted(WITH_MODEL):
        r = base["routes"].get(name) or {}
        ck(f"{name} reads one kept paragraph (TR-1675)", (r.get("per_table") or {}).get("report_texts") == 1,
           str(r.get("per_table")))
    print("\n  the project page's waiting list (TR-1832)")
    for name, budget in WAITING_BUDGET.items():
        r = base["routes"].get(name) or {}
        w = r.get("waiting")
        if w is None:
            ck(f"{name}: its waiting list was measured", False)
            continue
        print(f"  {name:<28} {w['statements']:>4} statements: {', '.join(w['tables'])}")
        ck(f"{name}: the waiting list runs {w['statements']} statements, within {budget}", w["statements"] <= budget)
        ck(f"{name}: the waiting list's budget is not above what it runs", w["statements"] >= budget,
           f"lower WAITING_BUDGET[{name!r}] to {w['statements']}")
        ck(f"{name}: every statement of the waiting list names the project", not w["unnamed"], w["unnamed"])
        g = (cells.get("grown") or {}).get("routes", {}).get(name, {}).get("waiting")
        if g is not None:
            ck(f"{name}: the waiting list runs as many statements on the grown cell",
               g["statements"] == w["statements"], f"{w['statements']} on the factory cell, {g['statements']} on the grown one")
    grown = cells.get("grown")
    print("\n  the Report's health lines (TR-1676)")
    for name, whole in HEALTH.items():
        a = (base["routes"].get(name) or {}).get("health_lines")
        b = ((grown or {}).get("routes", {}).get(name) or {}).get("health_lines")
        print(f"  {name:<28} {a} lines on the factory cell, {b} on the grown one")
        ck(f"{name} answers with health lines", bool(a), f"{a} lines")
        if grown is not None and whole:
            ck(f"{name} has health lines for more projects on the grown cell", bool(a) and bool(b) and b > a,
               f"{a} lines on the factory cell, {b} on the grown one")
    if grown is None:
        return
    print("\n  growth: factory cell / grown cell (round trips)")
    for name in names:
        r, g = base["routes"].get(name), grown["routes"].get(name)
        if r is None or g is None:
            continue
        grows = g["statements"] > r["statements"] or g["round_trips"] > r["round_trips"]
        if (r["statements"], r["round_trips"]) != (g["statements"], g["round_trips"]):
            note = GROWS.get(name, "not in GROWS" if grows else
                             "fewer on the grown cell: a branch its data does not reach")
            print(f"  {name:<28} {r['round_trips']:>5} / {g['round_trips']:<5}  {note}")
        if name in SAME_ON_GROWN:
            a, b = r.get("shapes") or [], g.get("shapes") or []
            first = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
            ck(f"{name} makes exactly the same statements on the grown cell (SAME_ON_GROWN)", a == b,
               f"{len(a)} on the factory cell, {len(b)} on the grown one; the first that differs: "
               f"{(a[first:first + 1] or ['none'])[0][:300]} || {(b[first:first + 1] or ['none'])[0][:300]}")
        if name in GROWS:
            ck(f"{name} still grows, as GROWS says", grows, "remove it from GROWS")
        else:
            ck(f"{name} makes no more round trips on the grown cell", not grows,
               f"{r['statements']}/{r['round_trips']} on the factory cell, {g['statements']}/{g['round_trips']} on the grown one")


def main() -> int:
    if not os.environ.get("TARES_TEST_PG"):
        print("skipped: the round trips are counted on Postgres only (TARES_TEST_PG is not set)")
        return 0
    cells = run_cells()
    if "factory" not in cells:
        return 1
    if "--record" in sys.argv:
        record(cells)
    check(cells)
    print(f"\n{P} passed, {F} failed")
    return 1 if F else 0


if __name__ == "__main__":
    if "--cell" in sys.argv:
        i = sys.argv.index("--cell")
        sys.path.insert(0, HERE)
        sys.path.insert(0, os.path.join(REPO, "tests"))
        asyncio.run(read_cell(sys.argv[i + 1], sys.argv[i + 2]))
        sys.exit(0)
    sys.path.insert(0, HERE)
    sys.exit(main())
