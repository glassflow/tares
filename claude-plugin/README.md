# Tares plugin for Claude Code

One install wires Claude Code to Tares in **both directions**:

- **Read-back (MCP):** connects the session to Tares's MCP endpoint over HTTP (`mcp_url`) so the
  agent can query your data plane. Every session shares that one endpoint; the plugin starts no
  MCP process of its own.
- **Capture (hooks):** ships this session's transcript into Tares's `claude_code` source as it
  progresses — via a small hook (`scripts/ship.py`) that POSTs new transcript lines to
  `{tares_url}/ingest/claude_code`.

Both wires are configured once on install (`tares_url`, `mcp_url`, optional auth `access_token`,
and a `stream_sessions` toggle). Challenger sessions (below) add `challenger_mode`, `challenger_backend`,
`codex_bin`, `codex_sandbox`, `xai_api_key` and `grok_model`.

## Prerequisites

- A Tares MCP endpoint at `mcp_url`. Local: run `tares mcp --transport streamable-http` next to
  `tares up` and keep the default `http://127.0.0.1:8788/mcp`. Tares Cloud: built in, at
  `https://<cell>.tares-glassflow.com/mcp`; nothing to install.

**On Tares Cloud, sign in once with `tares login`.** It opens your browser, you pick one of your
workspaces, and this machine gets its own key on it. Sessions then ship to that workspace with that
key, and the MCP connection presents it, with no `tares_url` or `access_token` to set. The one
setting left is `mcp_url`: `tares login` prints the workspace's address to paste there (`/plugin`,
tares, Configure). The key is only ever sent to that workspace: session shipping uses it while
`tares_url` and `access_token` are left as they came, and the MCP connection presents it only when
`mcp_url` is that workspace's `/mcp`. `tares logout` removes the key.
- `tares` 1.56.0 or newer on PATH (`uv tool install tares`): every hook, the status line and the MCP header
  helper start through `tares hook <name>`, so no `python3` or `bash` is needed on PATH. With an older tares (no `tares hook`)
  the hooks do nothing and the session start says to upgrade it; the guard does not run until you do.
- A Tares daemon reachable at `tares_url`.

Tested with Claude Code 2.1.296. The MCP connection relies on its expansion of `${VAR:-}` and
`${user_config.*}` in HTTP server URLs and headers, and on `headersHelper`.

**No setup on Tares.** The shipper posts each session's lines to the cell's Claude Code intake
(the runtime integration), so installing the plugin is the only step.

## Try it (development)

```bash
claude --plugin-dir ./claude-plugin
```

Then start a session and do some work — new transcript lines flow to Tares on each prompt/tool use
and at session end. Check the console: **Entities** (keyed by `session`), or query the `claude_code`
source.

To prove the shared MCP endpoint end to end (real Claude Code sessions with this plugin, each under
its own station identity, against a throwaway Tares; costs a few Haiku calls), run
`bash scripts/check-shared-mcp.sh` from the repo root.

## Distribute (marketplace)

Put `marketplace.example.json` at a repo's `.claude-plugin/marketplace.json` (pointing at this plugin
dir), then users run:

```bash
/plugin marketplace add <owner>/<repo>
/plugin install tares@<marketplace-name>
```

They're prompted for `tares_url` + token on install; the token is stored in the OS keychain.

## Challenger sessions

Say "make this a challenger session" (or type `/tares:challenger`) at the start of a session.
Claude calls the `set_session_flow` MCP tool; the shipper sees that call in the transcript, marks
the session locally and on Tares, and from then on:

- when Claude leaves plan mode, the OpenAI Codex CLI on your laptop (or Grok, below) critiques the plan and Claude
  gets the findings before you see the plan (advisory; only `[P1]` counts as blocking on a plan);
- after every `git commit` Claude makes, Codex reviews the commit. `[P1]`/`[P2]` findings block
  Claude until it fixes and amends (strict, the default) or come back as context (`challenger_mode`
  = `advise`). Errors, timeouts and inconclusive reviews never block. Consecutive failed rounds are
  capped at 8 and the fix loop at 5 turn ends;
- every review lands on the session's timeline in Tares next to the transcript.

`/tares:challenger off` turns it off mid-session. `/tares:challenger-waive [n|all]` suppresses a
disputed finding. `touch .git/tares-challenger-skip` disables the hooks for a repository. State and
history live under `.git/` (`tares-challenger-*`), never in the working tree.

Needs `codex` on PATH (`npm install -g @openai/codex && codex login`) or the `codex_bin` option;
reviews are billed to your OpenAI account and Tares never calls Codex. If reviews come back
INCONCLUSIVE inside an already sandboxed session, set `codex_sandbox` to `danger-full-access`.

To have Grok challenge instead of Codex, set `challenger_backend` to `grok` and give it an xAI key
(`xai_api_key`, or `XAI_API_KEY` in the environment). Grok gets one API call per review: the
commit's patch plus the full text of each changed file, or the plan. It cannot run the project's
commands, so it reasons from the code only. A reply has to end on `VERDICT: CLEAN` to pass; one
without findings or a verdict line is INCONCLUSIVE, and one that says `VERDICT: FINDINGS` but
names no `[P1]` or `[P2]` line the plugin can read blocks like a P2, with Grok's text as the
finding. `grok_model` defaults to `grok-4.6`; a
non-reasoning model invents findings, so keep a reasoning one. Reviews are billed to your xAI
account (about 2 US cents for a small commit). Grok raises real but minor `[P2]` findings often
enough that `challenger_mode` = `advise` is the calmer start.

The mechanism follows [andreidavid/codex-review](https://github.com/andreidavid/codex-review)
(MIT): post-commit review, priority-tagged findings, the blocking fix loop, plan critique, state in
`.git/`. This plugin reimplements it in Python, gates it on the session mark, and records the
exchange in Tares.

## Spec a project

Type `/tares:spec <what you want to build>` (or ask Claude to spec a new project). Claude
brainstorms it with you first, then writes everything a later session needs to build it into a
new Tares project:

- the spec, the plan, the AGENTS.md of the build and a starting prompt (docs, kept in Tares)
- the tickets, in order, each with a working doc (context, steps, files, how to verify)

The tickets live in Tares, in Linear or in GitHub Issues, as you choose. For Linear or GitHub,
the session links the project with `link_tickets` (the Linear project, or the repo and an issue
label), then `write_milestone` and `write_ticket` create the milestones and tickets there, and Tares
keeps its ticket list in sync (it polls about once a minute). Working docs stay in Tares either way.
Connect Linear or GitHub once in the Tares console first: the cell's own connection does the
writing, so the session needs no Linear or GitHub tools of its own. A ticket's status, assignee and
dependencies change in Linear or GitHub.

The spec session's whole recording lands on the project. A later session told
`Work on Tares project "<name>"` reads the starting prompt, the tickets and their working docs
with `list_docs`, `get_doc`, `list_tickets` and `get_ticket`.

Creating projects and writing docs needs an admin key in `access_token` on a secured instance.

## How capture works

Every Claude Code hook receives `transcript_path` on stdin. `ship.py` reads the new bytes since a
per-session offset (kept in `${CLAUDE_PLUGIN_DATA}`), POSTs the complete new lines as NDJSON, and only
advances the offset on success (so failures retry). Each hook sends at most 768 KB, so a long backlog
goes out over the next few hooks, and a request refused for its size or too slow to answer is tried again smaller. A single line larger than that goes out alone. A line over 8 MB is
skipped, with a note in its place. `SessionEnd` sends what is left, for up to 10 s, after it records the end. It runs on `UserPromptSubmit`, `PostToolUse`
(async, non-blocking) and `SessionEnd` (flush). Local *or* remote — it just posts to `tares_url`.

A crew station's guard (`hooks/guard.py`) sends nothing itself. For each command it refuses, and each one it
lets through because of a grant, it keeps one line in `$FACTORY_HOME/guard-spool/<station>.jsonl`, with the
tokens and passwords it recognises taken out. The station's next hook here sends those lines, while
`stream_sessions` is on, and Tares shows them in the Report's Guardrails section.

## Notes / caveats (prototype)

- **Push-only source.** The `claude_code` source is fed by this plugin over `/ingest` (`config.push:
  true`, set automatically on first run). Local file tailing was removed — the plugin covers local
  and remote alike. Capture is forward-only (sessions from install onward; no backfill of old files).
- Secrets are redacted **server-side** by the `claude_code` connector before storage (the PII guard).
- `sensitive` config (the token) is passed to hook/MCP processes only as
  `CLAUDE_PLUGIN_OPTION_access_token`; the URL is also available as `${user_config.tares_url}`.
