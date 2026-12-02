# The software factory on Tares

One crew of Claude Code sessions on your machine builds every project you hand it. You plan a
project with Claude, the crew takes it from tickets to pull requests merged on main, and Tares
keeps the plan, the ledger, the reviews and the questions for you. You talk to one session, the
orchestrator.

The crew:

- **orchestrator**: hands out work, answers the others, brings you what needs you. The only one
  you talk to.
- **reviewer**: reviews every pull request to a fixed bar and posts the verdict.
- **builders**: one per milestone and repo of a project, started by the orchestrator. They merge
  their own pull requests once the reviewer passes them and CI is green.
- **releaser**: only if you ask for one. Without it, tickets end at merged on main.

## What you need

- Claude Code, signed in, on a plan that allows background sessions.
- `gh`, signed in (`gh auth login`), with write access to the repos the crew works in.
- `git`.
- Tares: `pip install tares`, or from a checkout `scripts/factory-dev.sh install`, then
  `source .venv/bin/activate`.
- Optional: the Codex CLI, if you want builders to run the Codex challenger on every commit.

If another version of the `tares` plugin is installed from a marketplace, where Claude Code loads
it, it takes the place of this one and the stations run without their skills. `tares factory doctor`
names it; if stations report missing skills, remove it, for example `claude plugin uninstall
tares@tares` (add `--scope project`, run in that project's folder, for a project install).

## 1. Start Tares, or sign in to Tares Cloud

On Tares Cloud there is nothing to start. Sign in once:

```
tares login
```

Your browser opens, you sign in, and you pick the workspace the crew works in (Tares 1.44.0 or
later). This machine gets its own key on it. Every `tares factory` command and every station then
use that workspace and its MCP endpoint, with no environment variables to set; `tares factory
doctor` says it found them through the saved login. `tares login` again switches workspaces (bring
the crew down and up to move it), and `tares logout` removes the key. `TARESD_URL` and
`TARES_AUTH_TOKEN`, when set, win over the saved login. Skip to step 2.

To run Tares on your own machine instead:

```
tares up
```

It serves the console at http://127.0.0.1:8787. On another port, set `TARESD_URL` (for example
`export TARESD_URL=http://127.0.0.1:8797`) in every terminal where you run `tares factory`.

Then, in another terminal, start the MCP endpoint every station shares:

```
tares mcp --transport streamable-http
```

It listens at http://127.0.0.1:8788/mcp. With auth on, start it with `TARES_AUTH_TOKEN` set to your
token. Stations reach Tares only through it, so `crew up`, `spawn` and `spec` stop and say so when
it does not answer. Elsewhere, set `TARES_FACTORY_MCP_URL` to where yours runs. On Tares Cloud the
cell serves it at `https://<cell>.tares-glassflow.com/mcp`, and there is nothing to start.

## 2. Bring up the crew

```
tares factory crew up
```

The crew lives in a folder of its own, `~/factory`, whichever folder you run this from
(`FACTORY_CREW_HOME` moves it). Its stations run there, so Claude Code must trust it once: the
first `crew up` offers to open Claude Code there; pick "Yes, I trust this folder", then `/exit`.

Then it asks how far the crew may go, in a box like Claude Code's: one question per tab, the
recommended answer preselected, ↑/↓ to choose, Enter to select, ←/→ to go back, and a last tab
with all your answers before anything is saved:

- **Merging**: the crew merges once its reviewer approves and tests pass (recommended), or every
  merge waits for your yes.
- **Releasing**: no by default; the crew stops when work is merged to main.
- **Codex check**: a second AI checking every commit; no by default.
- **Builders**: how many may work at the same time.
- **Grants**: anything you always allow the crew, in your own words.

The answers are kept on Tares; a second machine asks nothing. In a script, or with `--yes`, the
same questions come as numbered prompts. The Crew page
(http://127.0.0.1:8787/crew) lists the crew as it starts.

`crew up` also starts the watch in the background, which brings back any station that stops (Claude
Code stops idle sessions after about an hour) and gives a station a permission you allowed in
Tares; its log is `~/factory/watch.log`, and `crew down` stops it. `tares factory doctor` checks everything the crew needs.

If you run the crew in cmux, cmux says "Waiting for you" about a minute after every station's turn ends, with nothing for you to do. Claude
Code has no setting that drops only that notice and keeps the permission one, so the switch is cmux's own: set
`"notifications": {"agentIdleReminder": false}` in `~/.config/cmux/cmux.json`. Permission alerts stay on. It applies to all your cmux
agents, so the factory never writes it; `tares factory doctor` reads the file and tells you when it is still on.

Claude Code has a built-in LSP tool (go to definition, references, callers) that answers only where a language server is wired in, and
only a plugin wires one. `doctor` reads each handed-over repo's languages (Python, TypeScript, JavaScript, Go, Rust) from its manifests (`pyproject.toml`, `package.json`,
`tsconfig.json`, `go.mod`, `Cargo.toml` and the like, at the repo root or one folder down) and says for each whether Claude Code has a server:
the plugin enabled and its binary on your PATH. For a missing one it prints the install command and the plugin that wires it in, for example
`npm install -g pyright` then `claude plugin install pyright-lsp@claude-plugins-official`. `crew up` shows the same list and installs it only
when you answer yes; `--yes` and a closed input install nothing. Builders and the reviewer prefer the LSP tool over grep when it answers.

`tares factory crew freeze` keeps the crew on today's plugin kit: the watch still tells you when the
checkout has a newer one, but moves no station onto it. A station that starts or revives uses a copy
of the kit as it was frozen; a station already running keeps reading the checkout until it restarts.
`tares factory crew unfreeze` lets the stations follow the checkout again.

The crew setting `idle_wake` (on unless false; `set_crew_settings(idle_wake=False)` or the crew's settings API turns it off) swaps the stations' fixed ticks for wakes. The watch, which makes no model call, asks Tares
what each station has to do and sends an idle station one message only when there is something: a
pull request in the review queue without a verdict for the reviewer, changes asked for, a verdict or
failed CI on its own ticket for a builder, a `RELEASE` under Undelivered in the orchestrator's
report for the releaser, a desk answer or a newly handed-over project for the orchestrator. A
station with nothing to do gets a liveness wake after 15 minutes (reviewer), 20 (orchestrator) or
30 (releaser, and a builder while a PR of its is open), then after 30, then every 45; a session
that did something itself starts the count over. A busy or attached station and a halted crew are
not woken, and neither is one stopped on a question or a permission prompt: a restart would lose the prompt, so
the wake (and the pace note) waits until it answers or moves on. Turn the setting off and each station is told once to arm its tick again.

The crew setting `pace` (off by default; `set_crew_settings(pace=True)` or the Crew page) slows the crew before the plan's
limit instead of hitting it and restarting every station at once. The watch reads its own person's plan usage, which
Tares keeps per person (`GET /api/crew/pace`), once a round: another person's crew never paces it. At 85% of the 5-hour window or 90% of the week no new
builder starts (`tares factory spawn builder` refuses and says until when; helpers are not affected) and every station ticks every
45 minutes: each is told once, in its own conversation (with `idle_wake` on the liveness wake simply waits 45 minutes). At 95% of
the window a builder also finishes the step it is on, pushes, writes in its report where it is and waits; with `idle_wake` on it
gets no work wakes meanwhile. A station that stopped while a limit was full is not revived into it; after the reset the watch
revives it in the same conversation with a short prompt, and starts it fresh only when that resume failed. Back below the
thresholds each station is told once to go back to its normal tick. A reading that cannot be had changes nothing. `tares factory crew
status` and the Crew page say when the crew is pacing and until when.

## 3. Plan a project

In the repo the project builds on, or in a folder that holds its repos:

```
tares factory spec "what you want to build"
```

This opens Claude with `/tares:spec`. It interviews you one question at a time and has a second
model attack the plan. Then it writes the plan into a Tares project:

- the spec;
- milestones with checks;
- tickets, each with the repo it changes and what it depends on, and a working doc each;
- an AGENTS.md.

It ends by asking whether to hand the project to the crew. On yes, the orchestrator picks it up.

## Or build it in one session

Some projects don't need a crew. Work on one in your own Claude Code session, still on Tares
(the shared AGENTS.md and memory apply, and the session's record lands on the project):

```
tares factory session <project>        # a planned project
tares factory session "<idea>"         # plan a small one and build it right there
tares factory session                  # asks which
```

It opens Claude with the Tares plugin, bound to the project. A plain `claude` has no Tares tools,
so start sessions that work on a project this way.

- **A planned project**: the session reads its starting prompt and works the ready tickets,
  picking up first any ticket an earlier session left in progress.
- **A project the crew has**: it asks whether to take it over. On yes, Tares keeps your words, the
  crew stops working on it (its builders push what they have and write their progress), and the
  session carries on from their branches and pull requests. Answer no to leave it with the crew.
- **A new idea**: the session asks a few questions, writes a light record (goal, short spec,
  tickets) into a new project and builds it. If the plan turns out big (several repos, many
  tickets), it offers the full spec and the hand-over to the crew instead.

When it is done, the session asks you whether the project is finished and keeps your answer.

## 4. Watch it build, answer its questions

- **Crew page:** who is on the crew, what each member is doing, the projects it holds. Click a
  member for its tickets and its last lines.
- **What it spends:** the Crew page shows how much of your Claude plan is left (the 5-hour and
  weekly limits, with when each resets) and which projects used the current 5-hour window. Each
  station shows how near it is to compacting; click it and **Read it** for its context window by
  category, as `/context` shows it. Settings, Usage has tokens and an estimated API cost per
  project for the last week. The readings come from the crew's machine: each station's status
  line after every reply, `/usage` every 10 minutes from the watch (`FACTORY_PLAN_EVERY` seconds
  changes it, 0 stops it), and `/context` when you ask. None of them makes a model call. You can
  read them yourself with `tares factory plan` and `tares factory context <station>`. The plan's
  limits are there on a Pro or Max login only; with an API key there are tokens and cost.
- **Project page:** the repos, the milestones and tickets with their stage, pull request and
  verdict, the reviews, assumptions and decisions.
- **Questions for you** reach the orchestrator's session, one at a time, with a recommendation.
  Answer there:

  ```
  tares factory crew attach orchestrator
  ```

  Your answer is kept on Tares in your own words. Say it holds from now on, and it becomes a
  standing grant.
- **A permission a station was refused** comes to the desk with the station and the exact
  command. Allow it on the project page or the Crew page: check the sentence that becomes the
  grant, choose this project or every project (a crew station such as the reviewer works for
  every project, so its grant is for every project), and click **Allow for <station>**. The
  crew's watch restarts that station with the permission once it is between turns, in the same
  conversation, and it runs the command again; the station is waiting on that very prompt, so a grant
  that names it restarts it at once. Any other change of grants waits until it has been stopped on a
  prompt for 30 minutes, so the prompt is not lost. No terminal needed. A station you have open with
  `crew attach` waits until you leave it.

## When a project is done

When its last milestone is done, the orchestrator asks you on the desk whether the project is
finished. Your yes marks it done on Tares: the project page says Done with your words, the Crew page
lists it as finished, and the crew stops working on it. You can also mark one done yourself:

```
tares factory finish <project> "your words"
```

Handing it to the crew again opens it. With no project left, stop the crew (below).

## A GitHub token from the cell

The cell can hand a crew a GitHub token for one repository, made from a github.com credential stored
under Settings > GitHub, so a machine needs no GitHub secret of its own to ask for one. How the
stations use it is at the end of this section.

`GET /api/factory/github/token?repo=owner/name`, sent with a person's key (a station's key is its
person's) or the cell's own token, answers `{token, expires_at, kind, login, name, email}` with
`Cache-Control: no-store`. A read-only key and a project key are refused.

- The repository must be named on the hand-over or on a ticket of a project that person can see. A
  pull request link alone does not count.
- A credential must follow the repository. A GitHub App is used before a personal token. A token from
  an App (`kind` `app` or `app_broker`) has at least 10 minutes left and is limited to contents, pull
  requests and checks (write) and metadata (read). A self-held App also limits it to that one
  repository. With Tares Cloud's App the cell asks the token service for those permissions.
- A token from Tares Cloud's App (`kind` `app_broker`) goes to a key that is not an admin only when
  every repository on that credential is named by a project the key's person can see.
- A personal token (`kind` `pat`) goes to an admin key only (or the cell's own token). It is handed
  out as stored and `expires_at` is null.
- A key that no credential following the repository may serve gets `403 repo_not_allowed`.
- `login`, `name` and `email` say who to commit as: the App's bot, or the token's user. A field the
  cell cannot tell is null.
- A person who set **Commit as** to themselves on the factory Setup screen gets their own GitHub user
  token and identity instead (`kind` `user`), through a Tares Cloud connection that follows the
  repository. It needs Tares Cloud, which sets `TARES_GITHUB_USER_LINK_URL`. A person's own key only:
  the cell's own token always gets the bot or a stored token, as above.
- Refusals: `404 no_credential` (no github.com credential), `403 repo_not_allowed` (the repository or
  the key does not qualify), `409 app_permissions_missing` (approve the permissions for the App on
  GitHub), `409 user_not_linked` with a `link_url` (Commit as is you, and no token of yours can be
  asked: no linked account, no email, or no Tares Cloud connection that follows the repository),
  `400` (a `repo` that is not `owner/name`), `502` (GitHub or the token service failed). No other
  token is handed out in place of yours.
- With auth off, only a program that calls the cell by `localhost` or an IP address is answered:
  a request from a browser, or to any other host name, is refused.

The cell lists `github_token` in the capabilities it reports on `/health`.

When it does, the cell holds a GitHub credential and a station's repository has a github.com origin,
the station starts set up to use the token:

- git asks `tares factory git-credential` for `https://github.com/` remotes, in place of the machine's
  own helpers for github.com. A station's git never prompts for a password. Remotes over SSH are not
  affected.
- Commits carry the `name` and `email` the cell answers with, when it knows both.
- `gh` runs through `tares factory gh`. A `gh` that already has a login keeps using it. One without a
  login gets a fresh token for the repository the command names.
- With an App credential, a push that changes files under `.github/workflows/` is refused, because
  the token has no workflows permission.
- The token has no commit statuses, actions or issues permission, so keep `gh` signed in (above) for
  the reviewer's `factory/review` status, `gh run` and `gh issue`.

Otherwise a station starts as before.

## Stop and clean up

- `tares factory crew halt "why"` stops merges, pushes and new sessions until `tares factory crew resume`.
- `tares factory crew down` stops every station. Tares keeps the projects, tickets and answers;
  `tares factory crew up` starts fresh sessions that carry on from them.
- The crew's own files are in `~/factory` (`FACTORY_CREW_HOME` to move it). Deleting that folder
  forgets the stations, not the projects.
