# Working on Tares

For contributors and coding agents working in this repository. The product docs live at
https://docs.glassflow.ai/tares; this file is about the repo itself.

## Layout

- `tares/` the package: `daemon.py` (`make_app()`, which builds the app from routers and adds the
  console's catch-all last), `routes/` (one APIRouter per area: health, sessions, auth, settings,
  slack, projects, docs, tickets, milestones, standup, home, console), `deps.py` (the `Deps` every
  router and route module is given: the store, the projects and the caller helpers), `guard.py`
  (the auth guard), `cli.py` (`tares up`, `tares mcp`),
  `store.py` (every read and write, on the session store; its readers answer from `read_sets.py`, where
  each table is a set read once per request at the scope a route declares with `read_sets.route(...)`,
  and nothing read outlives the request but Home, kept 5 seconds per caller in `factory_home.py`), `session_store/` (SQLite or Postgres:
  `tables.py` declares every table, the Alembic revisions make them, starting from `0001_baseline`;
  a revision that has shipped is never edited: a table change edits `tables.py`, adds a new revision
  (a store already stamped with the old one is only brought up by a new one), records the new file's
  hash in `tests/revisions_frozen.json` and adds it to `REVISIONS` in `tests/test_baseline.py`;
  `tests/test_revisions_frozen.py` fails on an edited or unrecorded revision, TR-1876), `providers.py` and `models.py` (the model provider layer the
  standup, milestone and report summaries call), `mcp*.py` (the MCP proxy),
  `factory_projects.py` (a project's row and its lifecycle).
- `ui/` the console, a Vite + React app. The daemon serves `ui/dist` and the wheel bundles it.
- `ee/` the enterprise code, the package `tares_ee`, under `ee/LICENSE`. It is loaded through the
  `tares.ee` entry point group and never imported by `tares/`.
- `tests/` plain scripts. `demo/` the demo stack. `skills/` the install skill agents use.

## Tests

Tests are plain Python scripts, not pytest. Run one with `python tests/test_x.py`; it exits
non-zero on failure. CI runs the tests named in `tests/ci_list.txt`
in parallel shards (`tests/ci_run.py`). A new test adds its line
there, in its sorted place (byte order, `LC_ALL=C sort`); never list tests in ci.yml.
The console's browser suites (`ui/tests/*.e2e.cjs`) are named in `ui/tests/e2e_suites.txt`, same rule (sorted,
one name per line); the `e2e` job runs them in shards (`tests/ci_e2e.py`, one port per suite). Run one by hand with
`cd ui && npm run build && TARES_E2E_PORT=<free port> node tests/<name>.e2e.cjs`.
Browser suites locally: `cd ui && npm ci && npm run build && npx playwright install chromium`, then from the repo root
`python tests/ci_e2e.py` (all) or `python tests/ci_e2e.py --list` (names).
ee tests: `python tests/ci_run.py --suite ee` (the list is `ee/tests/ci_list.txt`).
A licensed scratch daemon: `python ee/tests/licensed.py serve --port 8799 --data-dir $(mktemp -d) [--auth] [--licence expired]`.
`python tests/factory/otel_bg_probe.py file` (or `env`) is a by-hand check, not in CI, that a `claude --bg` station sends its OTLP logs, traces and metrics
to a local receiver; it needs the `claude` CLI.
`scripts/migrate_to_2.py` (the one-time 1.61.0 to 2.0 move, not in the wheel) runs through uv in an environment of
its own, and so does its test, `scripts/tests/test_migrate_to_2.py`; `tests/test_migrate_to_2_script.py` runs it from the
CI list with `uv run --with-editable .` (CI's test job installs uv; without uv the wrapper says so and passes).
A Python test CI should not run goes in `tests/ci_skip.txt` as `name: reason`; `test_ci_list` fails for a
`tests/test_*.py` in neither file.
CI tests do not gate on wall-clock time: on a shared runner the same code reads very differently from run to
run. Speed is judged by counts in CI (statements, round trips, git calls, process starts, requests) and by
measuring on a cell. A test that still measures a time prints it through `timing()` in `tests/_timing.py`,
marked "timing, not a gate"; `--enforce-timing` (or `TARES_ENFORCE_TIMING=1`, which the browser suites read)
makes it a check, for a run by hand on a quiet machine. A check that a timeout fires (a hang, a cap) keeps
a bound far above what it waits for, or checks the order of events instead.

```bash
uv venv && uv pip install -e .
python tests/test_cli.py
```

After you change entry points in `pyproject.toml`, re-run `pip install -e .` (or
`uv pip install -e .`) so the installed metadata updates.

## Console

```bash
cd ui && npm ci && npx tsc --noEmit && npm run build   # produces ui/dist
```

Rebuild after any change under `ui/src`; the daemon serves whatever is in `ui/dist`.
`TARES_UI_DIST` points the daemon at another build directory.

## Console design

The look-and-feel rules the console shares with the Tares desktop app live in one place, the
[paper look-and-feel contract](https://github.com/glassflow/arche-design/blob/main/skills/glassflow-paper-design/CONTRACT.md)
in glassflow/arche-design: the tokens, the kit, the nine rules (colour, square corners, no page
shadow, the selected-item bar, kit controls, time, motion, no em dash, status words), which check
enforces each, and how a change is tagged and synced. This section holds only what is specific to
the console: its folders, its registers and baselines, and the exact commands of its gate. A rule
changes in the contract, not here.

The console is paper: cream surfaces, brown ink, amber for action only. Its type voices are in the
comment at the top of `ui/src/styles.css`. Copy from the edition screens (`ui/src/editions`), never
from the legacy components directly under `ui/src/components`, whose inline styles predate the kit.
`ui/src/pages` holds only the component gallery (`pages/dev`); the platform and AI SRE consoles are
deleted (TR-1820).

- **Build from the kit.** Import from `@/components/edition` (barrel `index.ts`): `Button`,
  `Input`, `Select`, `Textarea`, `Checkbox`, `Switch`, `Dialog`, `Panel`, `ListSection`, `ListRow`,
  `StatusLabel`, `EmptyState`, `Loading`, `Skeleton`, `Stat`, `Tabs`, `LinkTabs`, `Banner`, `Toaster`.
  A tab row whose tabs each have an address (`?tab=`, a path) is `LinkTabs`, a row of links; `Tabs` is for
  panels that switch inside one view with no address of their own. Look at
  `/dev/components` (`ui/src/pages/dev/Components.tsx`) before writing a component. A new shared
  component goes in `components/edition`, with a gallery section and a check in
  `ui/tests/component-gallery.e2e.cjs` in the same PR. `components/ui` holds the primitives the kit
  wraps; screens do not import them. The field controls (`Checkbox`, `Input`, `Select`, `Switch`,
  `Tabs`, `Textarea`) have no copy there: import them from `@paper-kit/ui/*`.
- **The edition primitives are re-exports.** `Button`, `Checkbox`, `Dialog`, `Field`, `Input`,
  `Select`, `StatusLabel`, `Switch`, `Tabs` and `Textarea` in `ui/src/components/edition` are one-line
  `export * from "@paper-kit/<Name>"` over the shared kit vendored in `ui/paper-kit/`. A change to one
  is made in arche-design, tagged and synced (`npm run paper:sync`), never in the console.
- **Registers and baselines** (rule: controls come from the kit). An edition file
  (`ui/src/editions`, `components/edition`, `ui/src/ee`) may break `kit-only` only while it is in
  the register (`ui/eslint-rules/kit-register.mjs`) with its reason: a value computed at run time
  (a bar's width), a control the kit has no primitive for yet, a native picker kept on purpose, or a
  legacy panel waiting for its move. The legacy components (the files directly under
  `ui/src/components`, such as the usage, licence and sign-in panels) are frozen at their count
  in `ui/kit-contract.baseline.json`. A file that gets
  cleaner lowers its count in the same PR with `npm run kit-baseline`, which never raises one
  without `--raise` and a reason in the PR.
- **Colour.** The roles are listed under Colour budget in `.impeccable.md`, and the utilities come
  from `ui/src/paper/paper-theme.css` (vendored, never edited by hand). A colour or motion token
  is added in arche-design and synced; a value only the console reads goes in the console-only
  `:root` block of `ui/src/styles.css`. No `--kit-*` outside the token block.
  `npm run token-contract` runs through `ui/eslint-token-contract.config.mjs`; it scans every string
  in `ui/src` (CSS holds the definitions and is exempt).
- **Words.** Edition screens use the words in `ui/src/editions/WORDS.md`. The legacy components are
  checked too, each held at its count in `ui/words-contract.baseline.json`: add none, and when you
  remove some, `npm run words-baseline` lowers the count in the same PR.
- **Time** comes from `ui/src/lib/time.ts`: a UTC stamp (`formatStampUTC`) with "3h ago" in its
  tooltip (`formatDistance`), a day as `Nov 12, 2026` (`formatDayUTC`), a length in words
  (`ageWords`, `spanWords`, `durationWords`). A grouped
  number is `formatCount` from `ui/src/lib/number.ts`. The legacy usage panels keep their locale calls at
  the count in `ui/time-contract.baseline.json`, lowered with `npm run time-baseline`. Tests:
  `npm run test:time`.
- **Motion** reads the classes in `ui/src/paper/paper-motion.css` (vendored; rule in
  `.impeccable.md`). Overlays, banners (`Collapse`), lists (`ListSection`), statuses and tabs in the
  kit already move; a screen adds none of its own. Script-driven motion reads `ui/src/lib/motion.ts`.
  Every e2e suite takes Chromium from `ui/tests/browser.cjs`, which asks for reduced motion, so a
  check never reads something halfway in. `npm run motion-contract` also fails on a raw time in CSS,
  on `motion.ts` drifting from the tokens and on a suite that loads playwright itself.
- **Embedded in the Tares desktop.** The desktop opens the console with `?embed=desktop&theme=light|dark`
  (`ui/src/embed.ts`, and the boot script in `ui/index.html` before first paint). Embedded, the console
  draws no header of its own (brand, cell name, workspace switcher, ask field, account menu) and no
  theme switch or sign out anywhere: the desktop shows the cell, owns the sign-in and sets the theme.
  The menu stays, with the ask button at its top on a cell with a Second Brain; a page's header actions (`useHeaderSlots().actions`) sit in a
  row above the page, and below 768px a slim bar keeps Menu and the ask button. `theme` wins over a choice saved
  in a browser visit and is never saved; without it the console follows the OS. Both values are kept in
  `sessionStorage` for the tab, so a move inside the console keeps the mode; `?embed=` with another
  value leaves it. No user-agent sniffing. A browser visit without the params is unchanged.
  `ui/tests/embedded.e2e.cjs` checks both. A screen that adds chrome of its own to the header checks
  it in embedded mode too.
- **Before you push** a console change:
  `cd ui && npx tsc --noEmit && npm run lint && npm run token-contract && npm run test:words &&
  npm run test:time && npm run design-contract && npm run motion-contract && npm run test:closure &&
  npm run build`, and the gallery suite when you touched `components/edition`. `test:closure`
  (`ui/tests/factory-closure.cjs`) walks the imports from `ui/src/main.tsx` and fails when an
  import reaches `ui/src/pages` outside `pages/dev`, `ui/src/editions/sre` or the edition chooser,
  so the deleted platform and AI SRE consoles stay gone. `design-contract` runs through
  `ui/eslint-design-contract.config.mjs`. An exception goes in the register with a reason, never in
  an `eslint-disable` comment (inline config is off).
- A change to one of these conventions changes this section in the same PR, and the check that
  enforces it when there is one.

## Environment contract

Every knob is a `TARES_*` variable read at start. The ones you will meet most:

| Variable | Meaning |
|---|---|
| `TARES_HOME` | data directory (default `~/.tares`); `--data-dir` overrides. The daemon keeps `tares.sqlite` and the default archive there; `taresd` alone uses the current directory when it is unset |
| `TARES_STATE_DSN` | a Postgres DSN: the session store (every table of the cell) lives there instead of `tares.sqlite` |
| `TARES_DB_POOL` | the session store's Postgres pool as `size,overflow` (default `10,10`); with PgBouncer in front, its `max_client_conn` must allow size plus overflow for each cell |
| `TARES_HOST`, `TARES_PORT` | daemon bind address (127.0.0.1:8787) |
| `TARES_MCP_HOST`, `TARES_MCP_PORT`, `TARES_MCP_TRANSPORT` | the MCP endpoint (127.0.0.1:8788, streamable-http) |
| `TARESD_URL` | where `tares-mcp` finds the daemon |
| `TARES_AUTH_TOKEN` | turns auth on; also the token `tares-mcp` presents |
| `TARES_KEYRING` | `on` lets `tares login` keep its key in the OS keychain (macOS Keychain, Windows Credential Manager, Linux Secret Service) instead of `login.json`; off by default, because the plugin's MCP header helper and `ship.py` still read the file |
| `ANTHROPIC_API_KEY` | model key for the cell's summaries (standup, milestones, report); a key saved in the console wins |
| `ANTHROPIC_AUTH_TOKEN` | a bearer token instead of the key, for a gateway that wants `Authorization: Bearer`; beats the key when both are set |
| `ANTHROPIC_BASE_URL` | an Anthropic-compatible gateway (LiteLLM, Portkey, a Bedrock or Vertex proxy) instead of api.anthropic.com; `TARES_ANTHROPIC_BASE` is the old name, still read |
| `OPENAI_API_KEY`, `OPENAI_BASE_URL` | seed an OpenAI provider entry; a provider saved in the console wins |
| `TARES_PLATFORM_PROVIDER_URL`, `TARES_PLATFORM_PROVIDER_KEY`, `TARES_PLATFORM_PROVIDER_NAME` | seed a provider entry the deployment hands the cell (Tares Cloud's LiteLLM with a per-cell key); the default unless a console choice or `TARES_MODEL_PROVIDER` says otherwise; not editable in the console |
| `TARES_PLATFORM_PROVIDER_KIND`, `TARES_PLATFORM_PROVIDER_MODEL` | the platform entry's kind, `openai_compatible` (default) or `anthropic` (a Messages API gateway: the URL has no `/v1`, since calls go to `<url>/v1/messages`; the key is sent as `x-api-key`; any other value logs a warning and keeps the default), and the model it runs summaries on (default: the first the endpoint lists, or `TARES_MODEL` on Anthropic) |
| `TARES_MODEL_PROVIDER` | id of the default provider (`anthropic`, `openai`, or a saved endpoint's id) when none is chosen in the console |
| `TARES_MODEL` | model the summaries use on the default provider; `TARES_AGENT_MODEL` is the old name, still read |
| `TARES_ARCHIVE_URL` | where the hourly job archives sessions idle for a week: `file:///path` or `s3://bucket/prefix/`; unset gives `<data dir>/archive/` on SQLite and nothing on Postgres |
| `TARES_ARCHIVE_ENDPOINT`, `TARES_ARCHIVE_REGION`, `TARES_ARCHIVE_ACCESS_KEY_ID`, `TARES_ARCHIVE_SECRET_ACCESS_KEY` | the S3 endpoint, region and keys for the archive (needs the `archive-s3` extra); unset, boto3's own credential chain applies |
| `TARES_MAX_DB_SIZE` | storage limit `/api/usage`, `/health` and the metrics measure against: the session store (`tares.sqlite` and its WAL, or the tables of the cell's Postgres schema) plus the archive; unset = the volume the data directory sits on |
| `TARES_INGEST_PAUSE_PCT` | share of the limit at which ingest is refused (507); default 95 |
| `TARES_SLACK_BOT_TOKEN`, `TARES_SLACK_SIGNING_SECRET` | the Slack surface |
| `TARES_PROVIDER_PUBLIC_ONLY` | `1` refuses a model provider or gateway URL typed into the console that points at an internal address, when it is saved and on every call; for a deployment that hosts cells for other people. Off by default, so a self-hosted cell can use Ollama or vLLM on its own network. URLs from the environment are not checked |
| `TARES_WEBHOOK_ALLOW_PRIVATE` | let an integration's URL point at an internal address (loopback, private, link-local); off by default |
| `TARES_TRACING_ENABLED` | station telemetry on/off: where the crew stations' Claude Code sends its OTLP logs, traces and metrics (the monitoring choice saved on the cell wins over it) |
| `TARES_TRACING_PROVIDER`, `TARES_TRACING_ENDPOINT` | the station telemetry backend: `rius` (endpoint preset) or `otlp` (any OTLP/HTTP endpoint) |
| `TARES_TRACING_API_KEY`, `TARES_TRACING_HEADERS` | bearer key, or `k=v,k2=v2` headers, the stations send to that backend |
| `TARES_GITHUB_API_URL`, `TARES_GITHUB_WEB_URL` | where GitHub is, as a pair: the API address (`https://api.acme.ghe.com`, or `https://ghe.example.com/api/v3` for Enterprise Server) and the web address (`https://acme.ghe.com`). Default github.com. A credential saved with its own API address keeps it. Enterprise Server needs 3.19 or newer (`github_hosts.GHES_MINIMUM`; `tests/test_github_graphql_schema.py` checks every query against that release's schema) |
| `TARES_GITHUB_USER_LINK_URL` | Tares Cloud's POST route that answers a person's own GitHub user token (`<app>/api/github/user-token`), not a page; set, with `TARES_GITHUB_CONNECT_URL` ending in `/api/github/connect`, a person can set "Commit as" to themselves. The cell sends a broker credential's secret there only when the address has the origin of that credential's `token_url` (else 502, nothing sent) and never follows a redirect; the token is never stored or logged. Unset, the crew commits as the Tares bot |
| `TARES_PUBLIC_URL` | the address people reach the cell at, for a GitHub App's webhook URL and the links in Slack; default the request's own |
| `TARES_FACTORY_MCP_URL` | the crew's shared MCP endpoint, set by `tares factory` for stations and the spec session; the plugin connects there (default: local Tares gives 127.0.0.1:8788/mcp, a remote one its own `/mcp`) |
| `TARES_FACTORY_CRED_FILE` | path of the crew's token file, read by the plugin's MCP header helper (`claude-plugin/scripts/mcp_headers.py`); same file as `TARES_FACTORY_TOKEN_FILE` |
| `TARES_METRICS_TOKEN` | when set, `/metrics` wants `Authorization: Bearer <token>` and answers 401 without it; unset keeps it public (the cell's auth token is not accepted there) |
| `TARES_INSTANCE_NAME` | the instance name stations put on their telemetry (`service.name`); default the hostname |
| `TARES_SECRETS_KEY` | turns on project secrets (TR-775): any long random string, from the cell's environment only; the values are sealed with a key made from it, so a changed one leaves stored secrets unreadable until they are set again |
| `TARES_COPILOT_PREVIEW` | `1` switches on the preview of a crew on GitHub Copilot CLI on this machine (TR-1881): `tares factory runtime github_copilot`, `crew up` and every start of a station on Copilot are refused without it, before anything is written. Off by default (empty, `0`, `false`, `no`, `off`); the console's Setup page does not offer the runtime |
| `TARES_FAKE_COPILOT_SDK` | test hook: a Python file that stands in for the Copilot SDK a Copilot station's controller talks through (`tares/crew/copilot_sdk.py`: the same `connect` and `version`); `tests/factory/fake_copilot_sdk.py` is the one the suites name. With it set, a start does not ask for the real SDK to be installed |
| `TARES_FAKE_COPILOT_SESSION` | test hook: JSON merged into the options a Copilot station's controller opens its session with (`tares/crew/copilot_controller.py`); `tests/test_crew_copilot_live.py` points the real CLI at a stand-in model with it, and `tests/test_crew_copilot_station.py` sets the permission mode to allow-all with it (what a station asks is `tests/test_crew_copilot_asks.py`) |
| `TARES_COPILOT_QUOTA_EVERY` | test hook: the seconds between two reads of the Copilot account's quota by a station's controller (`tares/crew/copilot_controller.py`; 300 when unset, never under 1). `tests/test_crew_copilot_evidence.py` sets it to 1 so a changed quota is read at once (TR-1885). |
| `TARES_COPILOT_MCP_RETRY` | test hook: the seconds between two asks of Tares by a Copilot station's controller while Tares does not take the station (`tares/crew/copilot_controller.py`, `tares/crew/copilot_mcp.py`; 10 when unset, never under 0.2). `tests/test_crew_copilot_mail.py` sets it to 0.3 (TR-1886). |
| `FAKE_COPILOT_QUOTA` | test hook of `tests/factory/fake_copilot.py`: a file with what `account.getQuota` answers (`{"quotaSnapshots": {...}}`), read at every call; unset, or no such file, nobody is signed in and the read fails (TR-1885). |
| `FAKE_COPILOT_USAGE` | test hook of `tests/factory/fake_copilot.py`: JSON with the tokens every model reply of the stand-in reports in its `assistant.usage` (`inputTokens`, `outputTokens`, `cacheReadTokens`, ...) (TR-1885). |
| `TARES_PLUGIN_DIR` | test hook: the Claude Code plugin `tares factory` and `python -m tares.crew` use instead of the one in the install or checkout |
| `TARES_FAKE_STRAYS_DIR` | test hook: a folder whose `ps-table.json` (a list of process rows: pid, ppid, started, cmdline, session, cwd, crew) is the process table the strays scan reads (`tares factory doctor`, `crew status`, the watch); without the file the table is empty. `TARES_FAKE_PS_DIR` does the same when this is unset |
| `TARES_FAKE_PS_DIR` | test hook: a folder a suite's fake `ps` (`tests/factory/fake-ps`) answers from, with `ps/<pid>.<field>` files and a `ps-list` file; the Python engine reads processes with psutil, which cannot see a fake `ps` on PATH, so with this set it reads those files instead of the machine's processes, and runs the `sort-hook` file once between `crew update`'s two spare checks; the strays scan (`tares/crew/strays.py`) reads `ps-table.json` there (a list of rows: pid, ppid, started, cmdline, session, cwd, crew), and an empty table when the file is missing |
| `TARES_READS_STRICT` | test hook: `1` makes a read a route's scope does not cover (`tares/read_sets.py`) raise instead of running its own statement; the round-trip test runs with it |
| `TARES_READS_TRACE` | test hook: `1` prints to stderr every set a request reads, every read outside its scope and every statement outside a set, with the code that made it |
| `TARES_URL_LOG` | test hook: a file the Python crew engine appends each Tares request URL to, one per line; the idle wake scenarios read the file to check which addresses the watch asked for |

`grep -rhoE "TARES_[A-Z_]+" tares/*.py | sort -u` is the authoritative list.

## Crew on Windows

The crew checks are parity scenarios (`tests/factory/parity.py`, run by `tests/test_parity.py`): each one runs the Python
engine alone and compares what it prints and writes with the result recorded once from the bash engine, stored in
`tests/factory/parity_expected/<scenario>.txt`. A deliberate change to what a crew command prints or writes fails its
scenario; re-record it with `python tests/factory/parity.py --record <scenario>` and say why in the PR.
`python tests/factory/parity.py '*'` runs them all; `--coverage --require-full` checks that every recorded check label
(`tests/factory/parity_labels.json`) has a scenario. The spare-session scenarios (`cc_*`) list the machine's real Claude
processes, so on a machine with real spare sessions they can differ; run them alone (`PARITY_JOBS=1`).

The `windows-crew` workflow runs the `tests/test_crew_*.py` scripts and the parity scenarios on Windows (`python tests/ci_windows.py`, which fails if it ran no test), split over 4 shards (`--shard N --of 4`) to stay inside the job limit. Its `windows-crew` job is green only when every shard is, and a red run is a real break: read it. A new crew test is picked up by its name; one that cannot run there goes in the skip list in `tests/ci_windows.py`, with its reason. It never runs on a push to main (TR-1235). The shards run on a release tag `v*` (rc included), on a manual run (`gh workflow run windows-crew.yml --ref <ref>`), and on a PR that carries the label `windows-crew`; a PR without the label still gets the `windows-crew` check, green because the shards were skipped on purpose, so it can stay a required check.

## CI cost

One push to a crew PR is hours of runner time, and main gets many merges, so the heavy checks run when asked for (TR-1233, TR-1235):

| Event | Light Linux set (`console`, `test (sqlite)`, `wheel`, `secrets`) | Rest of the Linux set (`test` postgres and mit, `test-ee`, `e2e`, `wheel-clean`) | Linux parity | `parity-macos` | `windows-crew` |
|---|---|---|---|---|---|
| Push to main | yes | no | no | no | no |
| Draft PR | yes | no | yes | no | no (check green, skipped) |
| PR marked ready, and every push to it | yes | yes | yes | no | no (check green, skipped) |
| PR with label `macos-parity` | yes | as above | yes | yes, on every push until the label is removed | no |
| PR with label `windows-crew` | yes | as above | yes | no | yes, on every push until the label is removed |
| Release tag `v*` (rc too) | yes | yes | yes | yes | yes |
| Manual run (`workflow_dispatch`) | ci.yml: yes | ci.yml: yes | yes | yes | yes |

- A push to a `factory-modular/*` branch starts no run; its PR runs cover it.
- The release (`release.yml`, `docker-publish.yml`) does not wait for the tag's heavy suites: they run beside it. A red one on a tag means a fix release, never a re-pushed tag.
- Run the heavy suites by hand on any branch: `gh workflow run parity-macos.yml --ref <branch>` and `gh workflow run windows-crew.yml --ref <branch>`.
- `fresh-install.yml` installs the latest release from PyPI the way a user does (`uv tool install tares`) every six hours, on Linux and macOS, and checks that `tares up` answers. A library release can break a fresh install of a Tares version that was fine when it shipped (2.1.5); a failing scheduled run opens an issue, and the fix is a cap on that library in `pyproject.toml` and a patch release. Run it by hand with `gh workflow run fresh-install.yml`.

## Release

Final releases are held while the file `RELEASE_BLOCK` exists; `scripts/check_release_block.sh`
enforces it in `release.sh`, `release.yml` and `docker-publish.yml`. Release candidates (`-rc.N`) pass.

`scripts/release.sh <version>` bumps `pyproject.toml`, commits and tags. Pushing the tag runs
`release.yml` (PyPI) and `docker-publish.yml` (`ghcr.io/glassflow/tares:<version>`). Changes do not
edit `CHANGELOG.md`: each adds a file under `changelog.d/` in its PR, and `scripts/release.sh` collects
them into a new `CHANGELOG.md` section and commits it with the bump. `CHANGELOG_SUMMARY="..."
scripts/release.sh <version>` gives the section its summary paragraph.

## Changelog

Add a file under changelog.d/, never edit CHANGELOG.md. It is `changelog.d/<ticket>.md`, the first line is
`Added`, `Changed` or `Fixed`, the rest is the entry (see `changelog.d/README.md`). CI asks for one on a PR
that changes `tares/` or `ui/src/`; the label `no changelog` skips that check.

## Writing rules

- No em dashes in any rendered string: console copy, CLI output, docs, README. Use a comma, a
  colon or a new sentence.
- Plain language. Name the observable symptom, then the cause.
- Keep commits short, no attribution trailers.
