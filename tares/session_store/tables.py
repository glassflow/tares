"""The session store's tables, as SQLAlchemy Core declares them (P-TR-295, Tares 2.0).

Every table of the cell: the session tables, `settings`, the accounts (`people`, `api_keys`,
`project_members`), the projects (`projects`, `project_docs`, `project_skills`, `project_log`,
`docs`, `shared_skills`, `github_credentials`, `model_usage`), the tickets (`tickets`,
`ticket_history`, `ticket_numbers`), the milestones, checks and reviews (`milestones`,
`milestone_check_results`, `milestone_acceptances`, `ticket_checks`, `challenges`, `reviews`,
`review_findings`, `rule_proposals`) and the decisions, questions and crew tables (`assumptions`,
`desk_items`, `decisions`, `handovers`, `grants`, `pending_memory`, `crews`, `spec_questions`,
`signoffs`, `handover_overrides`, `answers`, `waiting_told`) and the merge queue, integration,
secret and guardrail tables (`merge_queue`, `project_merge_method`, `project_required_checks`,
`integration_choices`, `integration_connections`, `integration_keys`, `project_integrations`,
`pending_writeback`, `pr_events`, `pull_requests`, `pull_request_files`, `main_commits`, `main_reads`,
`project_secrets`, `guardrail_rules`, `guardrail_pairs`) and the
repo map and brain tables (`repo_maps`, `repo_map_history`, `brain_repos`, `brain_repo_folders`,
`brain_repo_updates`, `brain_calls`) and the morning status sends (`standup_sends`). The column
types are TEXT, BIGINT, DOUBLE PRECISION and
TIMESTAMPTZ on Postgres; JSON that callers read as text is `Text`.

The revision 0001_baseline makes these tables, column for column and index for index;
tests/test_baseline.py fails when the two differ.

The Store's session methods (store.py, factory_store.py, claude_usage_store.py) read and write
these tables, and nothing else does outside the tests' own seeding, report.py, which
owns `report_weeks`, merge_ledger.py, which owns `merge_records`, and main_commits.py, which owns
`main_commits` and `main_reads`.
"""
from __future__ import annotations

from sqlalchemy import (BigInteger, Boolean, Column, Date, Double, Index, Integer, MetaData, Table,
                        Text, UniqueConstraint, false)

from .types import JSONText, UTCDateTime

metadata = MetaData()

# Which station a Claude Code session plays (factory_store.py)
session_stations = Table(
    "session_stations", metadata,
    Column("session", Text, primary_key=True),
    Column("station", Text),
    Column("role", Text),
    Column("parent", Text),
    Column("project", Text),
    Column("seen_at", UTCDateTime),
    Column("crew_id", Text),
    Column("runtime", Text),   # `codex` for a Codex station's session; empty for Claude Code (TR-1600)
    Column("model", Text),     # the model a Codex station was started on; empty for its account's default
)
Index("session_stations_station_seen_at", session_stations.c.station, session_stations.c.seen_at)
Index("session_stations_project", session_stations.c.project)
# a crew's stations and each one's newest session, walked station to station (TR-1856)
Index("session_stations_crew_station_seen_at", session_stations.c.crew_id, session_stations.c.station,
      session_stations.c.seen_at)

# What a session is doing now (store.py)
session_states = Table(
    "session_states", metadata,
    Column("session", Text, primary_key=True),
    Column("state", Text),
    Column("reason", Text),
    Column("state_at", UTCDateTime),
)

# The sessions that worked in a project (store.py)
project_sessions = Table(
    "project_sessions", metadata,
    Column("project", Text, primary_key=True),
    Column("session", Text, primary_key=True),
    Column("repo", Text),
    Column("linked_at", UTCDateTime),
)
# Not in the old DDL: the lookups by session ("which projects did this session work in") read this
Index("project_sessions_session", project_sessions.c.session)

# One row per model reply (claude_usage_store.py)
session_usage = Table(
    "session_usage", metadata,
    Column("session", Text, primary_key=True),
    Column("message", Text, primary_key=True),
    Column("replied_at", UTCDateTime),
    Column("model", Text),
    Column("project", Text),
    Column("subagent", Text),
    Column("input_tokens", BigInteger),
    Column("output_tokens", BigInteger),
    Column("cache_write_tokens", BigInteger),
    Column("cache_read_tokens", BigInteger),
    Column("cost_usd", Double),                 # DOUBLE PRECISION
    Column("cache_write_1h_tokens", BigInteger),
)

# The index the readers' boundary slice uses (TR-1632): the replies of the first, partial hour of a
# window are read from the raw rows by `replied_at`. Not in the old DDL.
Index("session_usage_replied_at", session_usage.c.replied_at)

# What the replies of one session add up to in one hour, by the project each reply was stamped with
# (TR-1632). The usage readers sum these instead of every reply: `station_rollup`'s spend and
# `usage_by_project`. `hour` is the start of the hour in UTC and `project` is '' for a reply with
# none (a primary key cannot hold NULL). `cost_usd` is NULL while every reply of the bucket is
# unpriced, so a sum over buckets orders as a sum over replies does. A bucket is rebuilt from the
# raw rows in the transaction that writes a reply (claude_usage_hourly.py), never changed by a delta.
session_usage_hourly = Table(
    "session_usage_hourly", metadata,
    Column("session", Text, primary_key=True),
    Column("hour", UTCDateTime, primary_key=True),
    Column("project", Text, primary_key=True, server_default=""),
    Column("replies", BigInteger, nullable=False),
    Column("input_tokens", BigInteger, nullable=False),
    Column("output_tokens", BigInteger, nullable=False),
    Column("cache_write_tokens", BigInteger, nullable=False),
    Column("cache_read_tokens", BigInteger, nullable=False),
    Column("cost_usd", Double),
    Column("unpriced", BigInteger, nullable=False),
    # the session's crew (and so its person) and the project the bucket's replies count for (TR-1857),
    # written as the bucket is built and again when the session's station or project links change
    # (claude_usage_hourly.py), so the Crew page sums a person's week with no join at read time
    Column("crew_id", Text),
    Column("counts_for", Text),
)
Index("session_usage_hourly_hour", session_usage_hourly.c.hour)
# a person's crews over the last 7 days, the Crew page's plan section (TR-1857)
Index("session_usage_hourly_crew_hour", session_usage_hourly.c.crew_id, session_usage_hourly.c.hour)
# a budgeted project's own replies of a month, without reading every project's (TR-1684)
Index("session_usage_hourly_project_hour", session_usage_hourly.c.project, session_usage_hourly.c.hour)

# How far the fill of `session_usage_hourly` has got (TR-1632): one row, `usage_hourly`. `cursor` is
# the last session rebuilt (sessions go in order; null before the first chunk), `ready_at` is set
# once the buckets were checked against the raw rows. The readers use the buckets only when it is set.
session_rollup_state = Table(
    "session_rollup_state", metadata,
    Column("name", Text, primary_key=True),
    Column("cursor", Text),
    Column("ready_at", UTCDateTime),
)

# The status line's and /context's latest readings per session (claude_usage_store.py).
# `status` and `context` hold JSON that callers parse themselves, so they are Text.
session_meters = Table(
    "session_meters", metadata,
    Column("session", Text, primary_key=True),
    Column("status", Text),
    Column("status_at", UTCDateTime),
    Column("context", Text),
    Column("context_at", UTCDateTime),
    Column("context_asked_at", UTCDateTime),
    Column("status_person", Text),
)

# Each person's Claude plan readings (claude_usage_store.py, TR-1857): their newest status line report
# that carried the plan's limits (`at`, `rate_limits` as JSON) and their newest /usage report from the
# factory watch (`usage_at`, `usage_report` as JSON). `person_id` is the person of the credential that sent
# them (`local` for one that names nobody). The Crew page and pacing read one row per person.
plan_readings = Table(
    "plan_readings", metadata,
    Column("person_id", Text, primary_key=True),
    Column("at", UTCDateTime),
    Column("rate_limits", Text),
    Column("usage_at", UTCDateTime),
    Column("usage_report", Text),
)

# What a session's lines add up to (session_ingest.py): written as each claude_code line is
# stored. Station, role, project and state stay in their own tables and are joined by the readers.
# `lines_complete` says whether `session_lines` and the archive hold the session's `line_count`
# lines (TR-1478). `lines_origin` (TR-1606) is 'table' for a session born in `session_lines`, and
# null for a row an older version counted from its event store.
sessions = Table(
    "sessions", metadata,
    Column("session", Text, primary_key=True),
    Column("source", Text),
    Column("started_at", UTCDateTime),
    Column("last_line_at", UTCDateTime),
    Column("line_count", Integer, nullable=False, server_default="0"),
    Column("tool_calls", Integer, nullable=False, server_default="0"),
    Column("coordination_calls", Integer, nullable=False, server_default="0"),
    Column("lines_complete", Boolean, nullable=False, server_default=false()),
    Column("updated_at", UTCDateTime),
    Column("lines_origin", Text),
)
Index("sessions_last_line_at", sessions.c.last_line_at)

# The facts the factory reads from a session's lines, written as each line is stored
# (session_ingest.py, TR-1477). One row per tool call, by its tool_use id, so a resumed session
# that copies old lines, or a batch written twice, adds nothing.
# A protocol message the crew sent (a SendMessage call whose text starts `[TF:<TYPE>]`).
session_messages = Table(
    "session_messages", metadata,
    Column("tool_use_id", Text, primary_key=True),
    Column("source", Text),
    Column("session", Text),
    Column("at", UTCDateTime),
    Column("to_station", Text),
    Column("type", Text),
    Column("text", Text),
)
Index("session_messages_session_at", session_messages.c.session, session_messages.c.at)

# A shell command a session ran (the Bash call) with what it printed once its result arrived.
# The call makes the row; a result sets the exit code, output and time of the row of the call it
# answers and makes none (it does not name its tool). A result that came first is written by the
# fill. The columns can be null (a row from a table this revision found already made).
session_commands = Table(
    "session_commands", metadata,
    Column("tool_use_id", Text, primary_key=True),
    Column("source", Text),
    Column("session", Text),
    Column("at", UTCDateTime),
    Column("command", Text),
    Column("exit_code", Integer),
    Column("output_tail", Text),
    Column("result_at", UTCDateTime),
    # Set by a Codex station's lines only (TR-1595): the folder the command ran in, and how it ended
    # (started, ended, failed, declined, unknown). Empty on a row a Claude Code line made.
    Column("cwd", Text),
    Column("outcome", Text),
)
Index("session_commands_session_at", session_commands.c.session, session_commands.c.at)

# What a person typed, what a session said last, and the files it touched (session_ingest.py,
# TR-1505): written as each line is stored, so the factory's readers do not scan the lines.
# A turn the person typed: a `user` line that passes `turn_fact`'s filters. The key is (session,
# line_key) on purpose: a resumed session copies its old lines under a new session id, and
# `session_lines` keeps both copies, so a read that asks for both sessions lists both. `person` is
# the recording's `tares_person` label (null when it carries none).
session_turns = Table(
    "session_turns", metadata,
    Column("session", Text, primary_key=True),
    Column("line_key", Text, primary_key=True),
    Column("source", Text),
    Column("at", UTCDateTime),
    Column("person", Text),
    Column("text", Text),
)
Index("session_turns_session_at", session_turns.c.session, session_turns.c.at)
Index("session_turns_at", session_turns.c.at)

# The last three things a session said (assistant text that is not a tool call, not empty), by
# line; older rows are deleted in the transaction that adds a newer one.
session_said = Table(
    "session_said", metadata,
    Column("session", Text, primary_key=True),
    Column("line_key", Text, primary_key=True),
    Column("source", Text),
    Column("at", UTCDateTime),
    Column("text", Text),
)
Index("session_said_session_at", session_said.c.session, session_said.c.at)

# A file a session edited or wrote, once, with when it last did. `source` is here so a purge of a
# source can delete its rows.
session_files = Table(
    "session_files", metadata,
    Column("session", Text, primary_key=True),
    Column("path", Text, primary_key=True),
    Column("source", Text),
    Column("last_at", UTCDateTime),
)
Index("session_files_session_last_at", session_files.c.session, session_files.c.last_at)

# A claude_code line as it was stored, one row per line, numbered within its session (TR-1478).
# `seq` comes from `sessions.line_count` in the transaction that adds the line, so it is dense and
# unique per session: the lines of a batch get `line_count - n + 1 .. line_count` in order. It is
# the primary key because a line sent twice is stored twice. `line_key` names the line (its uuid, else
# a hash of its payload) and is not unique. `render` holds the flags the line's text was built with
# (`{"include_thinking": ..., "redact": ...}`), and `payload` the line's JSON text. The text is not kept: it is rebuilt from the payload with those flags.
session_lines = Table(
    "session_lines", metadata,
    Column("session", Text, primary_key=True),
    Column("seq", Integer, primary_key=True, autoincrement=False),
    Column("line_key", Text),
    Column("at", UTCDateTime),
    Column("type", Text),
    Column("labels", Text),
    Column("render", Text),
    Column("payload", Text),
)
Index("session_lines_session_at", session_lines.c.session, session_lines.c.at)

# One gzip JSON-lines part of a session's lines that the hourly archive wrote and checked, and then
# deleted from `session_lines` (TR-1506). `first_seq` to `last_seq` are the numbers the part held,
# `lines` how many rows it holds, `bytes` the size of the file, `md5` its MD5 as a hex string and
# `key` where the archive keeps it. A late line makes a later part: `seq` only grows.
session_archive_parts = Table(
    "session_archive_parts", metadata,
    Column("session", Text, primary_key=True),
    Column("part", Integer, primary_key=True, autoincrement=False),
    Column("first_seq", Integer),
    Column("last_seq", Integer),
    Column("lines", Integer),
    Column("bytes", BigInteger),
    Column("md5", Text),
    Column("key", Text),
    Column("written_at", UTCDateTime),
)

# The factory's figures of one project in one ISO week (report.py, TR-1666): worked out from the
# factory's records and `session_usage`, so a report page reads no raw rows. `week` is the week's
# Monday (UTC) and `project` "" holds what belongs to no project. The Text columns are JSON, their
# shapes in report.py; every duration is in hours. A week with nothing to say has no row.
report_weeks = Table(
    "report_weeks", metadata,
    Column("project", Text, primary_key=True),
    Column("week", Date, primary_key=True),
    Column("merged", Integer),
    Column("start_to_merge", Text),
    Column("stage_hours", Text),
    Column("waited_hours", Double),
    Column("milestones_accepted", Integer),
    Column("reviewed", Integer),
    Column("passed_first", Integer),
    Column("rounds", Text),
    Column("findings", Text),
    Column("questions", Text),
    Column("cost_usd", Double),
    Column("unpriced", Integer),
    Column("cost_by_role", Text),
    Column("updated_at", UTCDateTime),
)

# A short text Tares wrote from its figures, once per kind and key (TR-1645): `milestone` and the
# milestone's id, later `week`. `source` is where it came from (report_words.py), `figures` the JSON
# it was written from. Writing it again replaces the row.
report_texts = Table(
    "report_texts", metadata,
    Column("kind", Text, primary_key=True),
    Column("key", Text, primary_key=True),
    Column("text", Text),
    Column("source", Text),
    Column("figures", Text),
    Column("written_at", UTCDateTime),
)

# What one merge through the queue went through (merge_ledger.py, TR-1672), as it was at the merge.
# The key is the merge queue row's id. A row with no `merged_at` is a merge the queue took on and has
# not seen happen. `level` is the project's autonomy then, `reviewed_sha` the head the gate passed,
# `merged_sha` the commit the merge made, `rounds` the review rounds counted by then, `outside` true
# when somebody else than the queue merged it. A value nobody knew is null.
merge_records = Table(
    "merge_records", metadata,
    Column("queue_row", Text, primary_key=True),
    Column("project", Text),
    Column("ticket", Text),
    Column("repo", Text),
    Column("pr", Integer),
    Column("level", Text),
    Column("reviewed_sha", Text),
    Column("merged_sha", Text),
    Column("rounds", Integer),
    Column("ci_state", Text),
    Column("approver_id", Text),
    Column("approved_at", UTCDateTime),
    Column("merged_at", UTCDateTime),
    Column("outside", Boolean),
)
Index("merge_records_project_merged_at", merge_records.c.project, merge_records.c.merged_at)
# the pass over the default branches looks records up by commit and by number (TR-1681)
Index("merge_records_merged_sha", merge_records.c.merged_sha)
Index("merge_records_pr", merge_records.c.pr)

# The keys GitHub App webhooks are delivered on (/ingest/<key>), one per App credential (TR-1805,
# TR-1807): which integration and credential a key belongs to, and the name its events go under
# (`source`, the 1.x catalog source's name until the catalog goes). The webhook secret stays on the
# credential.
integration_keys = Table(
    "integration_keys", metadata,
    Column("key", Text, primary_key=True),
    Column("integration", Text, nullable=False),
    Column("credential", Text),
    Column("source", Text),
    Column("created_at", UTCDateTime),
)
Index("integration_keys_credential", integration_keys.c.integration, integration_keys.c.credential)

# GitHub pull_request events of the last 30 days (TR-1807): what links a ticket in the work to its pull
# request by its factory/<ref> branch. One row per delivery.
pr_events = Table(
    "pr_events", metadata,
    Column("delivery_id", Text, primary_key=True),
    Column("repo", Text, nullable=False),
    Column("number", Integer, nullable=False),
    Column("branch", Text, nullable=False),
    Column("action", Text),
    Column("at", UTCDateTime, nullable=False),
)
Index("pr_events_repo_branch", pr_events.c.repo, pr_events.c.branch)
Index("pr_events_at", pr_events.c.at)

# A pull request Tares knows of (TR-1833): one row per pull request, marked with the project and the
# ticket it belongs to. `repo` is the repo in lower case (the key, as tickets.pr_repo holds it) and
# `repo_name` as the ticket names it. `state` is open, merged or closed. `review` is the review
# verdict on `review_head` (approved, changes, pending, none) and `ci` the CI state on `ci_head`
# (success, failure, pending, none): each counts for the pull request only while its head is `head`.
# `synced_at` is when the GitHub facts (branch, base, head, state, draft) were last taken, so an older
# delivery or read never overwrites a newer one. The writers: a ticket's pull request written
# (store.update_ticket), GitHub's pull_request deliveries, the reviews, the recorded checks of a
# project on local CI and the merge queue's own reads.
# What a card on the project page shows (TR-1838), kept by the same writers: the title, author, times,
# who merged it and the size, taken with the facts (as new as `synced_at`); `state_seen` once GitHub
# said the state (a link written by hand has none, and its ticket's stage says merged);
# `review_round`, `review_round_verdict` and `review_round_head` the ticket's standing review round
# (factory.standing_round: pass, changes or block, on that commit); `read_at` when Tares last read the
# pull request from GitHub for its ticket and `read_error` why that read failed (NULL when it worked).
# `in_review_since` is when its ticket last moved to review (TR-1849), what the Reviews page shows the
# wait from: set by the move (store.add_ticket_history) and when a ticket already in review links the
# pull request (store.update_ticket); NULL when the ticket never moved to review with a time.
pull_requests = Table(
    "pull_requests", metadata,
    Column("repo", Text, primary_key=True),
    Column("number", BigInteger, primary_key=True),
    Column("repo_name", Text),
    Column("project", Text),
    Column("ticket", Text),
    Column("url", Text),
    Column("branch", Text),
    Column("base", Text),
    Column("head", Text),
    Column("state", Text),
    Column("draft", Boolean),
    Column("review", Text),
    Column("review_head", Text),
    Column("review_at", UTCDateTime),
    Column("ci", Text),
    Column("ci_head", Text),
    Column("ci_at", UTCDateTime),
    Column("synced_at", UTCDateTime),
    Column("linked_at", UTCDateTime),
    Column("updated_at", UTCDateTime),
    Column("title", Text),
    Column("author", Text),
    Column("created_at", UTCDateTime),
    Column("merged_at", UTCDateTime),
    Column("closed_at", UTCDateTime),
    Column("merged_by", Text),
    Column("additions", BigInteger),
    Column("deletions", BigInteger),
    Column("changed_files", BigInteger),
    Column("commits", BigInteger),
    Column("state_seen", Boolean),
    Column("review_round", Integer),
    Column("review_round_verdict", Text),
    Column("review_round_head", Text),
    Column("read_at", UTCDateTime),
    Column("read_error", Text),
    Column("in_review_since", UTCDateTime),
    # written by the facts pass alone (pr_facts.py, TR-1679): the commit a merged pull request left on
    # its base, when the pass last read or tried it, why that try failed (NULL when it worked), and
    # whether pull_request_files holds every file of it (NULL: never read; false: GitHub holds more)
    Column("merge_commit", Text),
    Column("facts_at", UTCDateTime),
    Column("facts_error", Text),
    Column("files_complete", Boolean),
)
Index("pull_requests_project_state", pull_requests.c.project, pull_requests.c.state)
Index("pull_requests_ticket", pull_requests.c.ticket)
Index("pull_requests_repo_merge_commit", pull_requests.c.repo, pull_requests.c.merge_commit)
# the Report reads a project's pull requests by when they merged, were opened or are open now
# (report.pr_figures), and the facts pass orders what is due by when it was last read (TR-1679)
Index("pull_requests_project_merged", pull_requests.c.project, pull_requests.c.merged_at)
Index("pull_requests_project_created", pull_requests.c.project, pull_requests.c.created_at)
Index("pull_requests_facts_at", pull_requests.c.facts_at)

# The files of a pull request as GitHub counted them (TR-1679): a path with the lines it added and
# removed, and `change` (added, deleted, modified, renamed, copied, changed). Keyed like
# pull_requests, and replaced whole by each read.
pull_request_files = Table(
    "pull_request_files", metadata,
    Column("repo", Text, primary_key=True),
    Column("number", BigInteger, primary_key=True),
    Column("path", Text, primary_key=True),
    Column("additions", BigInteger),
    Column("deletions", BigInteger),
    Column("change", Text),
)

# The commits of a repository's default branch, first-parent line only (main_commits.py, TR-1681),
# keyed by the lower-case repository and the sha. `at` is the commit's date, `author` the GitHub
# login, else the git author's name, `subject` the message's first line, `pr` the merged pull
# request into the default branch it came in by (null: none known) and `kind` how it got there:
# queue, pr or push.
main_commits = Table(
    "main_commits", metadata,
    Column("repo", Text, primary_key=True),
    Column("sha", Text, primary_key=True),
    Column("at", UTCDateTime),
    Column("author", Text),
    Column("subject", Text),
    Column("pr", BigInteger),
    Column("kind", Text),
)
Index("main_commits_repo_at", main_commits.c.repo, main_commits.c.at)

# How far main_commits goes for each repository (TR-1681): `repo_name` as it was written,
# `read_from` the date since which every commit of the default branch is kept and `read_to` the last
# read that worked, up to which it is (both null: no read worked yet), `read_at` the last try and
# `error` why that try failed (null: it worked).
main_reads = Table(
    "main_reads", metadata,
    Column("repo", Text, primary_key=True),
    Column("repo_name", Text),
    Column("read_from", UTCDateTime),
    Column("read_to", UTCDateTime),
    Column("read_at", UTCDateTime),
    Column("error", Text),
)

# What the facts pass last did to each repository of a project (TR-1679), kept by the pass as it reads,
# so the Report says when facts were last read and which repositories the cell cannot read from a
# handful of rows, never from the pull request table: `read_at` the last read that worked,
# `refused_at` the last time GitHub refused the repository (the cell cannot read it), `repo_name`
# as GitHub names it.
pull_request_reads = Table(
    "pull_request_reads", metadata,
    Column("project", Text, primary_key=True),
    Column("repo", Text, primary_key=True),
    Column("repo_name", Text),
    Column("read_at", UTCDateTime),
    Column("refused_at", UTCDateTime),
)

# The instance's settings (store.py get_setting / set_setting), the first table moved into the
# session store (TR-1480). `value` is the text the caller stored (often JSON it parses itself).
settings = Table(
    "settings", metadata,
    Column("key", Text, primary_key=True),
    Column("value", Text),
    Column("updated_at", UTCDateTime),
)

# Who is on the cell (store.py create_person and the rest, TR-1608). `emails` is the extra
# addresses as JSON; a person who left keeps the row with `removed_at` set.
people = Table(
    "people", metadata,
    Column("id", Text, primary_key=True),
    Column("name", Text, nullable=False),
    Column("email", Text),
    Column("emails", JSONText),
    Column("github", Text),
    Column("is_admin", Boolean, server_default=false()),
    Column("created_at", UTCDateTime),
    Column("created_via", Text),
    Column("picture", Text),
    Column("removed_at", UTCDateTime),
)

# The cell's scoped credentials (store.py insert_api_key and the rest, TR-1608): only the SHA-256
# of the secret is kept. `scopes` is a JSON list; `project` makes a project key and `person_id` binds
# the key to a person.
api_keys = Table(
    "api_keys", metadata,
    Column("id", Text, primary_key=True),
    Column("name", Text),
    Column("prefix", Text),
    Column("hash", Text),
    Column("scopes", JSONText),
    Column("created_at", UTCDateTime),
    Column("last_used_at", UTCDateTime),
    Column("revoked_at", UTCDateTime),
    Column("project", Text),
    Column("person_id", Text),
)
Index("api_keys_hash", api_keys.c.hash, unique=True)

# Who is on a project besides its lead (store.py add_project_member, TR-1608): reason `manual` (the
# lead or the system added them), `ticket` (they hold one of its tickets) or `self` (they joined a
# team project themselves; the row counts on a team project only). The lead is not a row.
project_members = Table(
    "project_members", metadata,
    Column("project", Text, primary_key=True),
    Column("person_id", Text, primary_key=True),
    Column("added_by", Text),
    Column("added_at", UTCDateTime),
    Column("reason", Text),
)
Index("project_members_person_id", project_members.c.person_id)

# Projects (store.py create_project, TR-1610). `linear` and `github_issues` are JSON the Store
# parses, so they are `JSONText`. `kind` is `software_factory` for a project the factory works in.
# `budget_usd` is the monthly budget (budget.py), NULL for none; `budget_asked_month` ("YYYY-MM")
# and `budget_desk_item` record the desk question the budget raised, so it is asked once.
projects = Table(
    "projects", metadata,
    Column("id", Text, primary_key=True),
    Column("name", Text),
    Column("status", Text),
    Column("created_at", UTCDateTime),
    Column("updated_at", UTCDateTime),
    Column("goal", Text),
    Column("linear", JSONText),
    Column("github_issues", JSONText),
    Column("kind", Text),
    Column("lead_person_id", Text),
    Column("scope", Text),
    Column("icon", Text),
    Column("budget_usd", Double),
    Column("budget_asked_month", Text),
    Column("budget_desk_item", Text),
)

# The docs a project includes (store.py use_doc, remove_doc): a doc of the cell (`docs.id`) can be
# in several projects.
project_docs = Table(
    "project_docs", metadata,
    Column("project", Text, primary_key=True),
    Column("doc", Text, primary_key=True),
    Column("created_at", UTCDateTime),
)
Index("project_docs_doc", project_docs.c.doc)

# The skills a project uses (store.py use_skill, delete_skill): a skill of the cell
# (`shared_skills.name`) can be used by several projects.
project_skills = Table(
    "project_skills", metadata,
    Column("project", Text, primary_key=True),
    Column("skill", Text, primary_key=True),
    Column("created_at", UTCDateTime),
)
Index("project_skills_skill", project_skills.c.skill)

# What happened to a project (created, updated, paused, resumed), newest first when read
project_log = Table(
    "project_log", metadata,
    Column("project", Text),
    Column("logged_at", UTCDateTime),
    Column("action", Text),
    Column("detail", Text),
)
Index("project_log_project", project_log.c.project, project_log.c.logged_at)

# Markdown that belongs to the cell, included by projects through project_docs
docs = Table(
    "docs", metadata,
    Column("id", Text, primary_key=True),
    Column("kind", Text),
    Column("title", Text),
    Column("body", Text),
    Column("made_by", Text),
    Column("updated_by", Text),
    Column("created_at", UTCDateTime),
    Column("updated_at", UTCDateTime),
    Column("owner", Text),
)

# Skills that belong to the cell, used by projects through project_skills
shared_skills = Table(
    "shared_skills", metadata,
    Column("name", Text, primary_key=True),
    Column("description", Text),
    Column("body", Text),
    Column("made_by", Text),
    Column("created_at", UTCDateTime),
    Column("updated_at", UTCDateTime),
    Column("updated_by", Text),
)

# A GitHub token or App stored once and named by sources and MCP servers. `config` is JSON text the
# Store reads leniently (a row with text that is not JSON reads as {}), so it stays `Text`.
github_credentials = Table(
    "github_credentials", metadata,
    Column("name", Text, primary_key=True),
    Column("kind", Text),
    Column("token", Text),
    Column("api_url", Text),
    Column("account", Text),
    Column("created_at", UTCDateTime),
    Column("updated_at", UTCDateTime),
    Column("config", Text),
)

# The model-usage ledger: one row per model interaction, priced when written
model_usage = Table(
    "model_usage", metadata,
    Column("id", Text, primary_key=True),
    Column("ts", UTCDateTime),
    Column("surface", Text),
    Column("agent", Text),
    Column("run_id", Text),
    Column("model", Text),
    Column("calls", Integer),
    Column("input_tokens", BigInteger),
    Column("output_tokens", BigInteger),
    Column("cache_creation_input_tokens", BigInteger),
    Column("cache_read_input_tokens", BigInteger),
    Column("cost_usd", Double),
    Column("key_source", Text),
    Column("provider", Text),
)
Index("ix_model_usage_ts", model_usage.c.ts)

# A project's list of work (store.py). `owner` says where a ticket lives (linear, github, tares);
# `depends_on` is [ticket id], `pr` the pull request as Tares last read it, `pr_repo` and `pr_number`
# its repo and number as columns (pr_columns.py), never part of the ticket a caller reads
tickets = Table(
    "tickets", metadata,
    Column("id", Text, primary_key=True),
    Column("project", Text),
    Column("owner", Text),
    Column("external_id", Text),
    Column("identifier", Text),
    Column("url", Text),
    Column("title", Text),
    Column("status", Text),
    Column("position", Double),
    Column("working_doc", Text),
    Column("created_at", UTCDateTime),
    Column("updated_at", UTCDateTime),
    Column("milestone", Text),
    Column("depends_on", JSONText),
    Column("number", Integer),
    Column("holder", Text),
    Column("stage", Text),
    Column("stage_reason", Text),
    Column("pr", JSONText),
    Column("repo", Text),
    Column("assignee_person_id", Text),
    Column("assignee_raw", Text),
    Column("pr_repo", Text),
    Column("pr_number", BigInteger),
    # the ticket's bounce state (TR-1847), kept by the writes that bounce it or pass it: how many
    # times it came back since its last pass (a review asking for changes or blocking, the merge
    # queue sending it back), the last one's reason, and the ladder step it reached (0, 3 or 5)
    Column("bounce_count", Integer),
    Column("bounce_reason", Text),
    Column("ladder_step", Integer),
    # who holds it (TR-1856): the crew whose station `holder` is, and that station's session
    Column("holder_crew_id", Text),
    Column("holder_session", Text),
)
Index("tickets_pr", tickets.c.pr_repo, tickets.c.pr_number)
Index("tickets_assignee", tickets.c.assignee_person_id)
Index("tickets_project_status_stage", tickets.c.project, tickets.c.status, tickets.c.stage)
Index("tickets_milestone", tickets.c.milestone)
Index("tickets_holder", tickets.c.holder)
# the Tickets board sorts a project's tickets by their last change, and finds its newest (TR-1850)
Index("tickets_project_updated_at", tickets.c.project, tickets.c.updated_at)
# what a crew's builders work on: the Crew page's read (TR-1856)
Index("tickets_holder_crew_session", tickets.c.holder_crew_id, tickets.c.holder_session)

# Every change to a ticket's holder or stage (factory_store.py). No key: two lines can be alike
ticket_history = Table(
    "ticket_history", metadata,
    Column("ticket", Text),
    Column("project", Text),
    Column("changed_at", UTCDateTime),
    Column("field", Text),
    Column("value", Text),
    Column("reason", Text),
    Column("by_station", Text),
    Column("by_role", Text),
    Column("person_id", Text),
    # on a `holder` line (TR-1856): the crew whose station took the ticket, and that station's session
    Column("holder_crew_id", Text),
    Column("holder_session", Text),
)
Index("ticket_history_ticket", ticket_history.c.ticket)
Index("ticket_history_project_field_changed_at", ticket_history.c.project, ticket_history.c.field, ticket_history.c.changed_at)

# The last ticket number a project gave out: numbers are never given twice
ticket_numbers = Table(
    "ticket_numbers", metadata,
    Column("project", Text, primary_key=True),
    Column("last", Integer),
)

# A project's milestones (factory_store.py). `owner` says where one lives (linear, github, tares);
# `checks` is [{check, for}]
milestones = Table(
    "milestones", metadata,
    Column("id", Text, primary_key=True),
    Column("project", Text),
    Column("owner", Text),
    Column("external_id", Text),
    Column("name", Text),
    Column("goal", Text),
    Column("checks", JSONText),
    Column("position", Double),
    Column("created_at", UTCDateTime),
    Column("updated_at", UTCDateTime),
    # when every ticket of the milestone that is not canceled was merged or closed; cleared when
    # that stops being true. Kept by the ticket writes that can change it (TR-1839)
    Column("done_at", UTCDateTime),
    # the day the milestone is due, empty when nobody set one (milestone_targets.py, TR-1868): set
    # in Tares for a Tares milestone, read from the tracker for one in Linear or GitHub
    Column("target", Date),
)
Index("milestones_project_position", milestones.c.project, milestones.c.position)

# Every recorded try of a milestone's acceptance check; the latest of an index counts
milestone_check_results = Table(
    "milestone_check_results", metadata,
    Column("id", Text, primary_key=True),
    Column("project", Text),
    Column("milestone", Text),
    Column("idx", Integer),
    Column("result", Text),
    Column("note", Text),
    Column("by_kind", Text),
    Column("by_name", Text),
    Column("person_id", Text),
    Column("checked_at", UTCDateTime),
)
Index("milestone_check_results_project_milestone", milestone_check_results.c.project, milestone_check_results.c.milestone)

# A person accepted a milestone as it is: one row per milestone
milestone_acceptances = Table(
    "milestone_acceptances", metadata,
    Column("milestone", Text, primary_key=True),
    Column("project", Text),
    Column("by_name", Text),
    Column("person_id", Text),
    Column("accepted_at", UTCDateTime),
)
Index("milestone_acceptances_project", milestone_acceptances.c.project)

# The checks a builder ran on a ticket
ticket_checks = Table(
    "ticket_checks", metadata,
    Column("id", Text, primary_key=True),
    Column("project", Text),
    Column("ticket", Text),
    Column("command", Text),
    Column("result", Text),
    Column("commit_sha", Text),
    Column("broke_test", Text),
    Column("by_station", Text),
    Column("by_session", Text),
    Column("checked_at", UTCDateTime),
    Column("person_id", Text),
)
Index("ticket_checks_ticket_checked_at", ticket_checks.c.ticket, ticket_checks.c.checked_at)

# The challenger's lines, kept as they arrive and looked up by branch
challenges = Table(
    "challenges", metadata,
    Column("source", Text, primary_key=True),
    Column("key_value", Text, primary_key=True),
    Column("event_time", UTCDateTime, primary_key=True),
    Column("event_type", Text, primary_key=True),
    Column("branch", Text, primary_key=True),
    Column("tares_project", Text),
    # the line's payload as it arrived. Text, not JSONText: a line that is not JSON must not fail
    # a write, a copy or a read, so factory_store parses it and reads such a one as {} (TR-1705)
    Column("payload", Text),
)
Index("ix_challenges_branch", challenges.c.source, challenges.c.branch)

# A ticket's review rounds, and each round's findings (numbered on per ticket)
reviews = Table(
    "reviews", metadata,
    Column("id", Text, primary_key=True),
    Column("project", Text),
    Column("ticket", Text),
    Column("round", Integer),
    Column("pr", Text),
    Column("head", Text),
    Column("verdict", Text),
    Column("verified", Text),
    Column("not_verified", Text),
    Column("by_station", Text),
    Column("reviewed_at", UTCDateTime),
    Column("person_id", Text),
)
Index("reviews_project_ticket_round", reviews.c.project, reviews.c.ticket, reviews.c.round)
Index("reviews_reviewed_at", reviews.c.reviewed_at)       # the facts pass reads the new rounds

review_findings = Table(
    "review_findings", metadata,
    Column("id", Text, primary_key=True),
    Column("project", Text),
    Column("ticket", Text),
    Column("review", Text),
    Column("number", Integer),
    Column("severity", Text),
    Column("file", Text),
    Column("line", Integer),
    Column("blocking", Boolean),
    Column("text", Text),
    Column("kind", Text),
    Column("state", Text),
    Column("fixed_in", Text),
    Column("found_at", UTCDateTime),
)
Index("review_findings_project_state", review_findings.c.project, review_findings.c.state)
Index("review_findings_ticket", review_findings.c.ticket)

# A rule offered because a mistake came back; `tickets` is [ticket label]
rule_proposals = Table(
    "rule_proposals", metadata,
    Column("id", Text, primary_key=True),
    Column("repo", Text),
    Column("kind", Text),
    Column("project", Text),
    Column("scope", Text),
    Column("text", Text),
    Column("tickets", JSONText),
    Column("state", Text),
    Column("created_at", UTCDateTime),
    Column("decided_at", UTCDateTime),
)
# the open proposals, for the Crew page's Rules tab (TR-1856)
Index("rule_proposals_state_created_at", rule_proposals.c.state, rule_proposals.c.created_at)

# What a builder assumed instead of asking, and what the person decided; `tickets` is [ticket]
assumptions = Table(
    "assumptions", metadata,
    Column("id", Text, primary_key=True),
    Column("project", Text),
    Column("number", Integer),
    Column("question", Text),
    Column("choice", Text),
    Column("why", Text),
    Column("affects", Text),
    Column("tickets", JSONText),
    Column("state", Text),
    Column("words", Text),
    Column("batch", Text),
    Column("made_by", Text),
    Column("made_role", Text),
    Column("made_at", UTCDateTime),
    Column("decided_at", UTCDateTime),
    Column("person_id", Text),
)
Index("assumptions_state_project", assumptions.c.state, assumptions.c.project)

# The desk: the questions waiting for a person
desk_items = Table(
    "desk_items", metadata,
    Column("id", Text, primary_key=True),
    Column("number", Integer),
    Column("project", Text),
    Column("question", Text),
    Column("context", Text),
    Column("options", JSONText),
    Column("recommendation", Text),
    Column("why", Text),
    Column("blocks", Text),
    Column("tickets", JSONText),
    Column("blocking", Boolean),
    Column("asked_by", Text),
    Column("assumptions", JSONText),
    Column("state", Text),
    Column("reason", Text),
    Column("created_at", UTCDateTime),
    Column("closed_at", UTCDateTime),
    Column("station", Text),
    Column("command", Text),
    Column("person_id", Text),
    Column("to_person_id", Text),
    # the crew whose station asked, and that crew's person, written when it is asked (TR-1835):
    # the waiting list's "From ..." reads them, never the Crew page's roll-up
    Column("crew_id", Text),
    Column("crew_person_id", Text),
)
Index("desk_items_state_project", desk_items.c.state, desk_items.c.project)
# a desk item by its label (D<number>): the question a grant answered (TR-1860)
Index("desk_items_number", desk_items.c.number)

# The person's answers, in their words
decisions = Table(
    "decisions", metadata,
    Column("id", Text, primary_key=True),
    Column("project", Text),
    Column("desk_item", Text),
    Column("question", Text),
    Column("words", Text),
    Column("choice", Text),
    Column("standing", Boolean),
    Column("scope", Text),
    Column("matched", Boolean),
    Column("session", Text),
    Column("granted", Boolean),
    Column("tickets", JSONText),
    Column("decided_at", UTCDateTime),
    Column("via", Text),
    Column("person_id", Text),
)
Index("decisions_project_decided_at", decisions.c.project, decisions.c.decided_at)

# A project handed to the crew or to one session, and what became of it; `repos` is [{path, name}]
handovers = Table(
    "handovers", metadata,
    Column("project", Text, primary_key=True),
    Column("repo", Text),
    Column("handed_by", Text),
    Column("handed_at", UTCDateTime),
    Column("repos", JSONText),
    Column("autonomy", Text),
    Column("finished_at", UTCDateTime),
    Column("finished_words", Text),
    Column("finished_decision", Text),
    Column("finished_by", Text),
    Column("taken_at", UTCDateTime),
    Column("taken_words", Text),
    Column("taken_by", Text),
    Column("released_at", UTCDateTime),
    Column("person_id", Text),
    Column("finished_person_id", Text),
    Column("taken_person_id", Text),
    Column("crew", Text),
    Column("override_reason", Text),
    Column("override_at", UTCDateTime),
    Column("override_person_id", Text),
    # who got the project (TR-1847): `crew` (hand_over) or `session` (one person's own session,
    # `tares factory session`); the crew's routes and the merge queue keep only the crew's
    Column("handed_to", Text),
)

# Standing permissions; `areas` and `consents` are lists. `needs_lead` keeps the default the old DDL
# gave it, as `attempts` does below: the code before revision 0021 reads the same table
grants = Table(
    "grants", metadata,
    Column("id", Text, primary_key=True),
    Column("kind", Text),
    Column("project", Text),
    Column("holder_person_id", Text),
    Column("words", Text),
    Column("given_by", Text),
    Column("given_at", UTCDateTime),
    Column("areas", JSONText),
    Column("consents", JSONText),
    Column("state", Text),
    Column("needs_lead", Boolean, server_default=false()),
)
Index("grants_project", grants.c.project)
# the grants that apply to a caller, a project or the same words, read by index (TR-1860)
Index("grants_kind_project_holder_state", grants.c.kind, grants.c.project, grants.c.holder_person_id,
      grants.c.state)

# Memory lines that could not be written yet; `scope` is a project or `global`
pending_memory = Table(
    "pending_memory", metadata,
    Column("id", Text, primary_key=True),
    Column("scope", Text),
    Column("line", Text),
    Column("attempts", Integer, server_default="0"),
    Column("last_error", Text),
    Column("created_at", UTCDateTime),
    Column("tried_at", UTCDateTime),
)

# One person's crew on one machine
crews = Table(
    "crews", metadata,
    Column("id", Text, primary_key=True),
    Column("name", Text),
    Column("person_id", Text),
    Column("machine", Text),
    Column("first_seen", UTCDateTime),
    Column("last_seen", UTCDateTime),
    # when every station's newest session had ended, NULL while one runs (TR-1856)
    Column("ended_at", UTCDateTime),
    UniqueConstraint("person_id", "name", "machine", name="crews_person_id_name_machine_key"),
)

# Questions the spec session asks a person; numbered per project (Q1, Q2)
spec_questions = Table(
    "spec_questions", metadata,
    Column("project", Text, primary_key=True),
    Column("id", Text, primary_key=True),
    Column("to_person_id", Text),
    Column("repo", Text),
    Column("text", Text),
    Column("asked_by", Text),
    Column("asked_at", UTCDateTime),
    Column("answer", Text),
    Column("answered_by", Text),
    Column("answered_at", UTCDateTime),
    Column("state", Text),
    Column("via", Text),
)
Index("spec_questions_state", spec_questions.c.state)

# Repo owners' sign-offs. Nothing reads or writes them any more; the rows are kept
signoffs = Table(
    "signoffs", metadata,
    Column("project", Text, primary_key=True),
    Column("repo", Text, primary_key=True),
    Column("person_id", Text),
    Column("at", UTCDateTime),
    Column("via", Text),
)

# Every hand-over that went ahead over a refusal, oldest kept. It has no key: two rows may be equal
handover_overrides = Table(
    "handover_overrides", metadata,
    Column("project", Text),
    Column("at", UTCDateTime),
    Column("reason", Text),
    Column("person_id", Text),
    Column("handed_by", Text),
)

# The answers given to what waited for a person
answers = Table(
    "answers", metadata,
    Column("id", Text, primary_key=True),
    Column("item", Text),
    Column("kind", Text),
    Column("project", Text),
    Column("ask", Text),
    Column("choice", Text),
    Column("said", Text),
    Column("via", Text),
    Column("person_id", Text),
    Column("answered_at", UTCDateTime),
)
Index("idx_answers_at", answers.c.answered_at)

# Which waiting items each person was told of, and the Slack message that told them
waiting_told = Table(
    "waiting_told", metadata,
    Column("person_id", Text, primary_key=True),
    Column("item", Text, primary_key=True),
    Column("told_at", UTCDateTime),
    Column("sent", Boolean),
    Column("ask", Text),
    Column("channel", Text),
    Column("ts", Text),
    Column("seq", Integer),
    Column("closed", Text),
)

# Your own deny rules for the crew's guardrails (TR-862): a sentence a station's soft_deny list
# gets, for every project (scope factory, project NULL) or one project. Allow rules are the
# grants (the `grants` table), read in place; there is no allow row here.
guardrail_rules = Table(
    "guardrail_rules", metadata,
    Column("id", Text, primary_key=True),
    Column("scope", Text),
    Column("project", Text),
    Column("kind", Text),
    Column("text", Text),
    Column("created_by", Text),
    Column("created_at", UTCDateTime),
)

# Guardrail pairs (TR-863): a hook point paired with a guardrail integration, for every project
# (scope factory, project_uid NULL) or one project. `settings` is not used any more (it is {},
# TR-1380): a pair runs with the integration's connection at the factory. on_fail says whether a
# guardrail that denies, or does not answer, blocks or only warns.
guardrail_pairs = Table(
    "guardrail_pairs", metadata,
    Column("id", Text, primary_key=True),
    Column("scope", Text),
    Column("project_uid", Text),
    Column("hook", Text),
    Column("integration", Text),
    Column("settings", JSONText),
    Column("on_fail", Text, server_default="block"),
    Column("created_at", UTCDateTime),
    Column("created_by", Text),
)

# The default integration of each slot (TR-839, TR-1380): one row per slot, a pointer to one of
# the slot's connections (below). No row means the slot's built-in default. `settings` is not used
# any more (it is {}): an earlier version kept the integration settings here, and the upgrade moves
# them to a connection.
integration_choices = Table(
    "integration_choices", metadata,
    Column("slot", Text, primary_key=True),
    Column("name", Text),
    Column("settings", JSONText),
    Column("updated_at", UTCDateTime),
    Column("updated_by", Text),
)

# The integrations the factory has connected (TR-1380): one row per slot and integration, with its
# integration settings, secrets included. Credentials live only here. memory, monitoring and
# runtime keep one connection each.
integration_connections = Table(
    "integration_connections", metadata,
    Column("slot", Text, primary_key=True),
    Column("name", Text, primary_key=True),
    Column("settings", JSONText),
    Column("updated_at", UTCDateTime),
    Column("updated_by", Text),
)

# A project's own choice for the tickets, review and ci slots: the name of a connected integration
# plus the project's own fields. It holds no secret and no address (TR-1380); those come from the
# factory's connection.
project_integrations = Table(
    "project_integrations", metadata,
    Column("project_uid", Text, primary_key=True),
    Column("slot", Text, primary_key=True),
    Column("name", Text),
    Column("settings", JSONText),
    Column("updated_at", UTCDateTime),
    Column("updated_by", Text),
)

# A status change a ticket system refused or could not be reached for (TR-845). One row per ticket
# and integration, the status wanted last; the row is retried on each refresh and goes when the
# write lands. While a row exists a sync leaves the ticket's status alone.
pending_writeback = Table(
    "pending_writeback", metadata,
    Column("ticket", Text, primary_key=True),
    Column("integration", Text, primary_key=True),
    Column("status", Text),
    Column("attempts", Integer),
    Column("last_error", Text),
    Column("updated_at", UTCDateTime),
)

# A project's secrets (TR-775): the value sealed with the cell's TARES_SECRETS_KEY, never in the
# clear; who set it and when; who last fetched it for a command and when.
project_secrets = Table(
    "project_secrets", metadata,
    Column("project", Text, primary_key=True),
    Column("name", Text, primary_key=True),
    Column("value", Text),
    Column("set_by", Text),
    Column("set_at", UTCDateTime),
    Column("used_by", Text),
    Column("used_at", UTCDateTime),
)

# The commands a project's local ci integration wants recorded as passing on a pull request's head
# (TR-854): one row per project, the commands as a JSON list.
project_required_checks = Table(
    "project_required_checks", metadata,
    Column("project", Text, primary_key=True),
    Column("commands", JSONText),
    Column("updated_at", UTCDateTime),
    Column("updated_by", Text),
)

# The merge queue (TR-856): one row per pull request Tares itself will merge, in order per
# (repo, base). state: queued, waiting_ci, waiting_approval, merging, merged, sent_back, blocked.
# before_files (TR-858) is the files (and head) the pull request had before its branch was last
# brought up to date, as JSON text the caller writes and reads; unknown_ticks is how many ticks in
# a row GitHub could not say whether it merges.
merge_queue = Table(
    "merge_queue", metadata,
    Column("id", Text, primary_key=True),
    Column("repo", Text),
    Column("base", Text),
    Column("pr", Integer),
    Column("head", Text),
    Column("ticket", Text),
    Column("project_uid", Text),
    Column("state", Text),
    Column("reason", Text),
    Column("desk_item", Text),
    Column("approved_head", Text),
    Column("entered_at", UTCDateTime),
    Column("updated_at", UTCDateTime),
    Column("before_files", Text),
    Column("unknown_ticks", Integer),
)
Index("idx_merge_queue_repo", merge_queue.c.repo, merge_queue.c.base)
Index("merge_queue_project_uid_state", merge_queue.c.project_uid, merge_queue.c.state)
Index("merge_queue_updated_at", merge_queue.c.updated_at)  # the facts pass reads the changed rows

# How a project's pull requests are merged: squash, merge or rebase. No row means squash.
project_merge_method = Table(
    "project_merge_method", metadata,
    Column("project", Text, primary_key=True),
    Column("method", Text),
    Column("updated_at", UTCDateTime),
    Column("updated_by", Text),
)

# A map of one GitHub repo (TR-681), shared by every project that names it
repo_maps = Table(
    "repo_maps", metadata,
    Column("repo", Text, primary_key=True),
    Column("body", Text),
    Column("updated_at", UTCDateTime),
    Column("updated_by", Text),
)

# A dated line for each change of a repo map; no primary key, as the old DDL made it
repo_map_history = Table(
    "repo_map_history", metadata,
    Column("repo", Text),
    Column("changed_at", UTCDateTime),
    Column("by_station", Text),
    Column("project", Text),
    Column("note", Text),
)

# The repos a cell connected to the brain (TR-1197, ee): owner/name in lowercase, the id of the
# repo source lore made for it, and how far its index is. The ee routes in
# ee/tares_ee/brain/repos.py read and write it; the table exists on every cell. `place` is the
# place in the control plane's queue while an index job waits, and `job_started_at` when the cell
# asked for it (NULL until it did, so a repo is asked for once) (TR-1198). `sync_failures` and
# `sync_error` say how the keep-up sync of a ready repo is doing; a success clears both (TR-1201).
brain_repos = Table(
    "brain_repos", metadata,
    Column("repo", Text, primary_key=True),
    Column("repo_source_id", Text),
    Column("state", Text),
    Column("files_done", Integer, server_default="0"),
    Column("files_total", Integer, server_default="0"),
    Column("indexed_commit", Text),
    Column("last_synced", UTCDateTime),
    Column("error", Text),
    Column("added_by", Text),
    Column("added_at", UTCDateTime),
    Column("place", Integer),
    Column("job_started_at", UTCDateTime),
    Column("sync_failures", Integer, server_default="0"),
    Column("sync_error", Text),
)

# The decision folders an admin chose for a connected repo (TR-1209, ee): one row per folder, with
# who chose it and when. The files in them are the repo's decisions in the brain.
brain_repo_folders = Table(
    "brain_repo_folders", metadata,
    Column("repo", Text, primary_key=True),
    Column("path", Text, primary_key=True),
    Column("chosen_by", Text),
    Column("chosen_at", UTCDateTime),
)

# Each first index and each later update of a connected repo (TR-1463, ee): when, which commit, how
# many files it changed or deleted, the repo's file count after it, and whether it worked (and why
# not). The newest 50 per repo are kept; the Repos page shows the last one and a history.
brain_repo_updates = Table(
    "brain_repo_updates", metadata,
    Column("id", Text, primary_key=True),
    Column("repo", Text),
    Column("at", UTCDateTime),
    Column("kind", Text),
    Column("ok", Integer),
    Column("indexed_commit", Text),
    Column("files_changed", Integer),
    Column("files_deleted", Integer),
    Column("files_total", Integer),
    Column("error", Text),
)
Index("idx_brain_repo_updates_repo", brain_repo_updates.c.repo, brain_repo_updates.c["at"])

# Every question, search and document read a cell sent to the brain (TR-1200, ee): who asked (the
# station and person the call came with, `via` mcp or console), what, which repos it used, how long
# it took and the tokens lore reported. The daily caps count the ask rows. `repos` is a JSON string
# the Store parses itself: a text that is not JSON reads as no repos.
brain_calls = Table(
    "brain_calls", metadata,
    Column("id", Text, primary_key=True),
    Column("at", UTCDateTime),
    Column("tool", Text),
    Column("deep", Integer, server_default="0"),
    Column("question", Text),
    Column("repos", Text),
    Column("duration_ms", Integer),
    Column("input_tokens", Integer),
    Column("output_tokens", Integer),
    Column("ok", Integer),
    Column("error", Text),
    Column("station", Text),
    Column("person_id", Text),
    Column("via", Text),
)


# Every morning status that went out (TR-1858), by the timer (`trigger` timer) or by "Send one now"
# (`trigger` now, and `person_id` who pressed it): the range it covers, where it went (`slack_channel`;
# `email_to` a list of {person_id, email} as sent), what failed (`failures`, a list of {to, error}), and
# the markdown that went out. A report that could not be put together has no `text` and says why in
# `reason`. Kept forever; the Crew page's Standup tab reads the newest by `sent_at`, a page at a time.
standup_sends = Table(
    "standup_sends", metadata,
    Column("id", Text, primary_key=True),
    Column("sent_at", UTCDateTime, nullable=False),
    Column("trigger", Text),
    Column("person_id", Text),
    Column("since", UTCDateTime),
    Column("until", UTCDateTime),
    Column("slack_channel", Text),
    Column("email_to", JSONText),
    Column("failures", JSONText),
    Column("text", Text),
    Column("reason", Text),
)
Index("standup_sends_sent_at", standup_sends.c.sent_at)
