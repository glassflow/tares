# The crew's machine interface

`tares factory <command> --json` prints JSON for a program to read. This folder holds the schemas
(JSON Schema, draft 2020-12). `tests/test_crew_contract.py` validates what the real commands print
against them, and `tests/fixtures/crew_contract/` holds a sample of each.

| Command | Prints | Schema |
|---|---|---|
| `status --json` (also `crew status`) | one document | `status.json` |
| `roster --json` | one document | `roster.json` |
| `desk --json` (also `crew desk`) | one document | `desk.json` |
| `events --json [--follow] [--since <cursor>]` | one document per line | `events.json` |
| `doctor --json` | one document | `doctor.json` |
| `projects --json` | one document | `projects.json` |
| `setup --json` | one document | `setup.json` |
| `setup --progress --json` | one document | `setup.json` |
| `setup --repos [--credential <name>] [--via app] --json` | one document | `setup.json` |
| `setup apply - [--json]` (also `setup --apply -`), the operations on stdin | one document | `setup_apply.json` |
| `crew setup --questions` | one document | `setup_questions.json` |
| `crew setup --answers <file> --json` | one document | `setup_answers.json` |
| `settings <station>` | Claude Code's settings file, no `schema_version` | `settings.json` |
| `crew watch --restart --json` | one document | `watch.json` |
| `tares login --json` (not a factory command) | one document per line: `step: open`, then `step: done` | `login.json` |
| `tares login --show [--json]` | one document | `login.json` |
| `tares logout --json` | one document | `logout.json` |
| `tares capabilities --json` (not a factory command) | one document | `capabilities.json` |
| `crew up --yes`, `crew down`, `crew halt`, `crew resume`, `crew freeze`, `crew unfreeze`, `crew update`, `crew restart`, and a station's `restart`, `revive`, `retire`, each with `--json` | one document | `result.json` |
| `tidy --json` | nothing on success; the error shape on a refusal | `error.json` |
| any of them, when it fails with `--json` | one document | `error.json` |

A command run without `--json` prints its text, unchanged. For the commands of `result.json`, `notes` are the lines the text mode prints on stderr, for a person, not for parsing; with `--json` they are collected and sent in the one document when the command ends (`crew update` and `restart` can take minutes). When one of these commands fails with a refusal or a non-zero exit after it printed lines, the error document carries those lines as `notes` beside `error`; the key is absent when nothing was printed, and no other command sets it. `crew up --json` without `--yes` is `usage` (exit 2); with `--yes` it stops with `setup_needed` (exit 1) while a setup question is outstanding: read it with `crew setup --questions` and answer it with `crew setup --answers`. `tidy --json` shapes failures only: on success it prints nothing on stdout, as
`tidy` does without it.

`settings <station>` prints the Claude Code settings file a station launches with. Claude Code reads that file, so
it has no `schema_version`; `settings.json` describes the keys the crew relies on and allows the rest. A change to
its shape raises the number in `schema_version.json` all the same.

`roster --json` for a crew on Codex has the same shape: `turn` is what the station's app-server says (`done`,
`working`, `blocked`, or `gone`), `claude_code` is empty, and two optional fields, `runtime` (`codex`) and `codex`
(the version it was started on), say what the station runs. `doctor --json` for such a crew has the ids
`codex`, on Linux `codex_sandbox`, `codex_login` (and `codex_login_env` when CODEX_ACCESS_TOKEN or CODEX_API_KEY is set), and per station
`codex_<station>`, `codex_home_<station>`, `codex_guard_<station>` and `codex_mcp_<station>`, and none of Claude
Code's.

On a cell that gives GitHub tokens (capability `github_token`), when a project folder of the crew is on
github.com, `doctor --json` also has one `github_console` check: `ok` when the cell's token reaches every such
repository, `warn` when it does but a token names nobody to commit as or a project folder has no github.com
origin, `fix` when a repository is not reached. At `ok`, no check asks for `gh auth login` or a global git
identity.

`doctor --json` exits 1 when any check is at level `fix`, and still prints its document: read `checks`, not the
exit code alone. The schema files are published with the package (`tares/crew/schemas/`), so an app can generate
its types from them.

## Rules

- stdout holds the JSON and nothing else: compact, UTF-8, one document per line, LF line ends, on every
  platform. Notes for a person (a station named twice, the crew on another Tares) stay on stderr.
- Every document has `schema_version` as its first key. It is the number in `schema_version.json`. A change
  that keeps old readers working (a new optional field) keeps the number; any other change raises it. `tests/test_schema_compat.py` enforces this rule: it compares the schemas with those of the newest release tag and fails on a breaking change when the number was not raised. It also catches a name removed from `required` (a reader that relied on it being present) and a changed `const`; keep such a field or value unless you raise the number.
- Callers ignore keys they do not know, and branch on `error.code`, never on `error.message`.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | The command ran. `status --json` and `roster --json` say 0 for a crew with no stations too. |
| 1 | The command ran and failed. With `--json` stdout holds `{"schema_version": 1, "error": {"code": "...", "message": "..."}}`; without it the same message is a line on stderr. |
| 2 | A usage error or a refusal before the command ran: an unknown argument, a cursor that is not one, `events` without `--json`. The message is text on stderr; with `--json`, a usage error of a command that has JSON is the error shape. |

`error.code` is one of: `error` (a refusal with no more specific name), `usage`, `bad_cursor`,
`station_locked`, `claude_not_found`, `sessions_unreadable`, `job_state_unreadable`, `setup_needed`, `tares_error`
(a call to Tares failed), `not_signed_in` (no Tares is configured: no saved `tares login`, no address set, and nothing at
the local default), `crew_home_untrusted` (Claude Code has not trusted the crew home; `error.folder` is that folder, an optional string only this code sets), `team_requires_challenger` (`crew up` of a crew on Codex: the team requires the challenger, which no Codex station runs, so no station was started). `tares login` adds `login_timeout`, `login_refused`, `cell_too_old`, `cell_unreachable`, `key_refused`, `key_lacks_admin`, `keychain_unreadable` and (for `tares logout`) `logout_failed`: the saved login is deleted but the key was not removed on the cell. `setup` also uses `cell_too_old` (the cell answers 404: it is older than the route), `key_refused` (401) and adds `forbidden` (403: the key may not read the setup, which is for an admin). A bug with `--json` is `error` with the exception named. The code is a name that matches `^[a-z][a-z0-9_]*$`, not a closed list: a caller treats a code it does not know like `error`.

## login and logout

`tares login --json` prints one document per line (like `events`): first `{"login": {"step": "open", "url", "expires_in"}}`
as soon as the sign-in page address is ready, then `{"login": {"step": "done", ...}}` once the key is saved. The key
is never printed, on stdout or stderr. A failure is the error shape and exit 1; notes for a person go to stderr.
`tares login --show --json` and `tares logout --json` print one document. `--show` cannot be combined with
`--cloud` or `--no-browser` (a usage error, exit 2).
`tares login --cell <address> --key-stdin [--json]` connects to a Tares that is not Tares Cloud with a key the person
made: it reads the key as one line from standard input (never from an argument; `--cell` without `--key-stdin` is a
usage error, exit 2), checks `/health` and the key, saves the login with `cloud` null and prints the same `done`
document. `cell_unreachable` carries the connection or certificate error, `key_refused` is a 401 or 403 and
`key_lacks_admin` a key without the admin scope or a project key (the cell says so at `/api/whoami`; a cell that answers 404 there is trusted on the key check alone and the `done` document carries `scope_checked` false; any other answer there that is not a scopes list is `cell_unreachable`). `tares logout` after such a login deletes the saved login and
leaves the key on the cell (`key_removed` false).

## setup

`setup --json` hands a program what the console's Setup screen shows, so an app can draw the same screen. It prints
`{"schema_version": 1, "setup": <the cell's GET /api/factory/setup document>}`: the steps (`steps[]`, each with its
`slot`, `name`, `why` and `state`), the integrations connected and available in each step, and the settings form of each
(`form.fields[]`, a field with its `name`, `label`, `kind`, `required`, `value`, `saved`, `options`, `rows`, `help` and
`placeholder`). `progress` is `{set, total, text}`. The cell owns the shape: the crew passes the document on as it came,
the schema names the keys an app is likely to read and closes none of them, and a caller ignores every key it does not
know. A secret field never has a `value`: `saved` says whether the cell holds one.

- `setup --progress --json` prints `{"progress": {set, total, text, projects}}` (GET `/api/factory/setup/progress`):
  how far setup is, and how many factory projects the cell has.
- `setup --repos [--credential <name>] [--via app] --json` prints `{"repos": ["owner/name", ...]}`, the repositories
  GitHub lets the cell see (GET `/api/factory/setup/github/repos`, which the GitHub Issues form's repository picker
  reads). `--via` is `app` by default; any other value makes the cell list every github.com credential instead of
  its GitHub App connections, and the command passes it on as given. `repos` is a list of strings, sorted. `--credential` names a GitHub credential stored on the cell; without
  it the cell uses its GitHub App connections, else every github.com credential. An empty list can mean GitHub is
  still listing: ask again in a minute. When GitHub refuses the listing, the command fails with `tares_error` and
  GitHub's reason in `message`, never an empty list.
- It needs a key that may read the setup (an admin's). Failures are the error shape: `not_signed_in` (no Tares is
  configured, exit 1), `cell_too_old` (the cell answers 404), `key_refused` (401), `forbidden` (403), `tares_error`
  (any other answer, or none). Exactly one of the three forms per call; a bad mix (`--progress` with `--repos`,
  `--credential` or `--via` without `--repos`, an unknown argument) is `usage`, exit 2. Without `--json` it is a usage
  line on stderr, exit 2, as for `events`.

## setup apply

`setup apply -` saves what the console's Setup screen saves, so a program can finish setup without a browser. `setup
--apply -` is the same command. It reads one line of JSON from stdin, as UTF-8, never from an argument, because the
settings can hold secrets. It prints JSON with and without `--json`.

```json
{"ops": [{"op": "save", "slot": "tickets", "name": "linear", "settings": {"api_key": "<key>"}, "default": true},
         {"op": "keep", "slot": "review", "name": "tares"},
         {"op": "default", "slot": "ci", "name": "github"}]}
```

| `op` | Takes besides `op`, `slot` and `name` | What the cell does |
|---|---|---|
| `save` | `settings` (an object, optional), `default` (true or false, optional) | PUT `/api/factory/integrations/{slot}`: connects the integration with these settings. It becomes the default unless `default` is false |
| `keep` | nothing | PUT `/api/factory/setup/{slot}/keep`: keeps the current default, which `name` must be, and marks the step set |
| `default` | nothing | PUT `/api/factory/integrations/{slot}/default`: makes a connected integration the default |

- The whole input is checked before anything is sent: stdin that is not one line of JSON, anything but an object with
  the one key `ops` holding a list, an unknown `op`, an unknown `slot`, an empty `name`, a key the operation does not
  take or a value of the wrong type is `bad_input` (the error shape, exit 2). The message never quotes the input.
- Then the operations are applied in order, and a failed one does not stop the rest. The document is
  `{"schema_version": 1, "ok", "results": [{"index", "op", "slot", "name", "ok", "status", "code", "detail"}]}`, one
  row per operation. Exit 0 when all of them were applied, else 1.
- A row's `code`: `admin_required` (403: the key is not an admin's, or a station asked), `key_refused` (401),
  `licence_required` (402: the integration needs a licence), `cell_too_old` (404 or 405: the cell lacks the route),
  `forbidden` (a 403 that gives no reason, so something other than Tares sent it), `tares_error` (any other answer, an
  answer that does not confirm the save, or none; with no answer, whether it was saved is not known).
- `detail` is built from the HTTP status and the cell's `detail` when that is a string, with every settings value of 4
  characters or more replaced by `***`, here and in the failed row's `name`. Nothing else of an answer is printed.
- A command line other than the two forms is `usage`, exit 2. A Tares that does not answer at the start is the error
  shape, exit 1 (`not_signed_in` or `error`), and nothing was sent.

## capabilities

`tares capabilities --json` prints one document, and exits 0, so an app can ask what this engine and the Tares it is
signed in to can do before it relies on either:
`{"schema_version": 1, "engine", "commands": [...], "cell": {"url", "version", "capabilities": [...]}}`.

- `engine` is the version `tares --version` shows.
- `commands` is the fixed list `COMMANDS` in `tares/crew/capabilities.py`: the dotted names of the machine commands
  of this engine, the ones in the table above (`factory.status`, `factory.crew.up`, `login`, `capabilities`, ...). A
  station's `restart`, `revive` and `retire` are `factory.restart`, `factory.revive` and `factory.retire`. An app
  checks that a name is listed before it calls the command, and a name that is missing means this engine is too
  old for it.
- `cell` is what the cell's `/health` says (`version`, and its `capabilities` list; `[]` when it lists none). The
  address is the one in `TARES_FACTORY_URL` or `TARESD_URL`, else the one `tares login` saved. Not signed in (no such
  address; the local default does not count): `url` and `version` are `null` and `capabilities` is `[]`. An address
  that does not answer within a few seconds, or answers an error or something that is not JSON: `url` is the
  address, `version` is `null` and `capabilities` is `[]`. Neither is an error: the command still exits 0. Only
  the address is taken from the saved login: the key is not used, sent or printed. A bug is the usual `error` document, exit 1.

**The rule:** a new machine command (a command with `--json` and a schema here) adds its dotted name to `COMMANDS` in
the same pull request. `tests/test_crew_capabilities.py` enforces it: it lists every command the CLI registers (the
`tares factory` commands in `tares/crew/dispatch.py` and the top-level words of `tares/cli.py`), each either
mapped to a dotted name or left out with a reason, and it fails for a registered command that is neither, and
for a name in `COMMANDS` no registered command has.

## events

`events.jsonl` in the crew home is the log every crew command appends to. `events --json` sends it as a
stream: `{"schema_version": 1, "cursor": "<file id>:<offset>", "event": {"at", "station", "event", ...}}`
per line. An event has `at`, `station` and `event`; the rest is optional: `detail` for most events, `tool` and
`reason` for a `guard-deny` line. Callers ignore keys they do not know.

- Without `--follow` it sends what the file holds (from `--since`) and stops. With `--follow` it keeps
  reading as the file grows, until the reader goes away.
- `cursor` is opaque: keep the last one and give it back as `--since` after a reconnect, and nothing older is
  sent again. It is the file's id (`os.stat().st_ino`, on every platform) and the byte offset after the line.
- Without `--since` it starts at the beginning of the file as it is now.
- A file that was truncated is read again from its start; a file that was rotated (another id) is read from
  its start, after the old file is read to its end (the old file is kept open between polls, so a line
  written just before the rename is still sent). A `--since` cursor of another file, or past the end of this
  one, starts at the beginning too: a line may then arrive twice.
- Three cases lose or miss lines, and a caller that cannot accept that reads the file itself:
  - A file truncated and written past the old offset between two polls (0.25 s) looks like a file that
    only grew: the lines before the old offset are not seen.
  - After a reconnect, a file removed and made again that got the same id and is not smaller than the
    cursor's offset is read from the cursor, not from its start.
  - On Windows an open file cannot be renamed, so the file is closed between polls and the last line
    written just before a rotation can be missed.
- Only complete lines are sent: a line still being written is waited for. A line that is not a JSON object
  is skipped.
