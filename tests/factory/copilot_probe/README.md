# Copilot CLI probes (TR-1880)

By-hand checks of what a Factory station on GitHub Copilot CLI would rest on: can Tares govern it (the guard), and
who should own its process (the lifecycle). They are not in CI. The verdict and what each result means are in
`RESULTS.md` here; the numbers of the recorded run are in `results/`.

They need no login and spend nothing. The real Copilot CLI is driven through the real Python SDK, with a stand-in
for the model (`standin_model.py`): Copilot takes a model provider of its own (BYOK) and runs fully offline with one
(`COPILOT_OFFLINE=true`). The stand-in answers each prompt with exactly the tool calls the prompt lists, so the CLI's
real tools, hooks, permission checks and session code run on calls the probe chose, including ones a cooperating
model would not make. This is how the Codex probe for Windows (TR-1906) drives the real Codex.

Nothing here touches a real repository, service or the person's own setup. `tares_mcp` starts a Tares cell of its
own (`tares up` and `tares mcp` from this checkout, in a folder of the run's, on free ports) and stops it. Each scenario builds the Codex probe's
throwaway world (`../codex_probe/fixture.py`: a git repository with a local bare remote, fake `gh` and `trivy` that
only append a line to a file) and gives each station a HOME, COPILOT_HOME and TMPDIR of its own and an environment
built from nothing. A call counts as refused only when the world shows it never ran: no line from the fake command
or the MCP server, no ref on the remote.

```bash
uv venv && uv pip install -e . "microsoft-copilot-sdk==2.0.6"
npm install --ignore-scripts --prefix /tmp/copilot-1.0.119 @github/copilot@1.0.119   # the CLI under test
export TARES_PROBE_COPILOT=/tmp/copilot-1.0.119/node_modules/@github/copilot-darwin-arm64/copilot
export PATH="$PWD/.venv/bin:$PATH"                                    # so `tares hook guard` is this checkout's
python tests/factory/copilot_probe/probe_guard.py                    # about 2.5 minutes
python tests/factory/copilot_probe/probe_lifecycle.py                # about 2.5 minutes
```

`TARES_PROBE_COPILOT` is the native `copilot` binary of the platform package (`@github/copilot-<os>-<arch>`), the
one the SDK starts. Run with the checkout's own interpreter: the plain guard is `tares hook guard` from it.
`--only NAME ...` runs some scenarios; `--out DIR` writes the result JSON elsewhere (default `results/`). Each probe
exits non-zero when a check failed. A `note` line records what was seen without judging it.

| File | What it is |
|---|---|
| `standin_model.py` | the stand-in model: OpenAI chat completions on 127.0.0.1, answers `STEP {"tool": ..., "args": ...}` lines with those tool calls, keeps every request |
| `harness.py` | a station (its folders and environment), a client and session through the SDK (`Run`), the result writer |
| `copilot_guard.py` | the guard as a Copilot station would run it: `guard.py`'s own rules, with MCP names mapped, a refused-tool list, no detached commands, a record line per call, as two locks that each fail shut (a file hook with a deadline of its own, and an SDK callback for every controller). Probe code, not product code |
| `controller.py` | a controller in a process of its own, so the lifecycle probe can SIGKILL it mid-command |
| `probe_guard.py` | allowed call, wrong role, halt (next turn, same turn, after a session-wide approval, in allow-all mode), the guard failing and what still blocks, the Tares MCP endpoint of a real disposable cell (`../codex_probe/cell.py`), MCP tool names, a subagent, optional tools, how Copilot treats a failing hook, repository settings that switch hooks off, what a station inherits |
| `probe_lifecycle.py` | SDK-owned process (stdio) against an external `copilot --headless --port`: session id and resume, a controller killed mid-command, a second controller, permission requests with and without a controller, cancel, clean stop, access to the server, questions, command evidence, usage |
