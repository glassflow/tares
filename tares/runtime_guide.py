"""What the machine that starts a crew needs, said for the crew's coding runtime (TR-1963).

Setup's terminal steps, the home's first project and the New project page say which coding program the crew
works in and how to install it, sign in to it and plan with it. They say it for the crew's runtime:

  * a crew that has reported keeps the runtime it was started on (tares/crew/launch.py: a crew never moves
    to another one), so its own runtime is the one its members' sessions record (`crew_runtime`);
  * a crew that has not reported yet starts on the factory's runtime, the cell's `runtime` slot, which is what
    `tares factory runtime` prints as "new crews start on".

`block(new, crew)` is the `runtime` part of the onboarding block (tares/crew_onboarding.py) that GET /api/home
and GET /api/factory/setup both carry, so the console says what `tares factory runtime` says. Signing in to the
coding program is a step of its own, apart from connecting the machine to this Tares (`tares login`): the
words keep the two apart.

GitHub Copilot CLI is a preview that is off (tares/crew/copilot.py PREVIEW_ENV): a crew starts on it only on
a machine where TARES_COPILOT_PREVIEW=1, so its needs start with switching the preview on there.

Every string is shown as it is: tests/test_runtime_guide.py checks them against tares/words.py.
"""
from __future__ import annotations

CLAUDE_CODE = "claude_code"
CODEX = "codex"
COPILOT = "github_copilot"
DEFAULT = CLAUDE_CODE
TITLES = {CLAUDE_CODE: "Claude Code", CODEX: "Codex", COPILOT: "GitHub Copilot CLI"}
# what the crew's sessions record for a member on each runtime: a Claude Code session records none
# (tares/factory_api.py RECORDED_RUNTIMES)
RECORDED = (CODEX, COPILOT)

PREVIEW_ENV = "TARES_COPILOT_PREVIEW"   # tares/crew/copilot.py PREVIEW_ENV, kept equal by the tests
PLAN_COMMAND = "tares factory spec"     # tares/start_steps.py SPEC_COMMAND
RUNTIME_COMMAND = "tares factory runtime"
DOCTOR_COMMAND = "tares factory doctor"
GH_NEED = "gh, signed in with write access to your repos. Also uv, git, jq and curl."

# What each runtime needs on the machine, in order. `command` is copied as it is; `text` says what it is for.
NEEDS = {
    CLAUDE_CODE: [
        {"key": "install", "title": "Install Claude Code", "command": "curl -fsSL https://claude.ai/install.sh | bash",
         "text": "On a Claude plan that allows background sessions."},
        {"key": "sign_in", "title": "Sign in to Claude Code", "command": "claude",
         "text": "Start it once and sign in. Your crew uses this sign-in, not your Tares one."},
    ],
    CODEX: [
        {"key": "install", "title": "Install Codex", "command": "npm install -g @openai/codex@0.171.0",
         "text": "Codex 0.171.0 or newer."},
        {"key": "sign_in", "title": "Sign in to Codex", "command": "codex login",
         "text": "Sign in with ChatGPT. Your crew uses this sign-in, not your Tares one."},
    ],
    COPILOT: [
        {"key": "preview", "title": "Switch the Copilot preview on", "command": f"export {PREVIEW_ENV}=1",
         "text": "A crew on GitHub Copilot CLI is a preview. Set this in the terminal you start the crew from, "
                 "for every tares command there, or in your shell profile."},
        {"key": "install", "title": "Install GitHub Copilot CLI", "command": "npm install -g @github/copilot@1.0.119",
         "text": "Version 1.0.119 or newer. Tares needs its Copilot SDK too: uv tool install \"tares[copilot]\"."},
        {"key": "sign_in", "title": "Sign in to GitHub Copilot CLI", "command": "copilot login",
         "text": "With a GitHub account that has Copilot. Your crew uses this sign-in, not your Tares one."},
    ],
}


def title(runtime: str) -> str:
    return TITLES.get(runtime or DEFAULT, runtime)


def known(runtime: str) -> str:
    """`runtime` when it is one of the three, else the default: a name this Tares does not know is said as
    Claude Code's guidance would be wrong, so it is said by name only in the line."""
    return runtime if runtime in TITLES else DEFAULT


def crew_runtime(rows: list[dict]) -> str:
    """The runtime the caller's own crew is on, from its members' sessions (`rows`, the caller's own
    stations as factory_api.station_states gives them): the orchestrator's, else any member's, and of a
    person with more than one crew (one stopped, a new one in a crew home of its own) the one heard from last.
    "" for a crew that has not reported. A session that records no runtime is on Claude Code."""
    if not rows:
        return ""
    lead = [r for r in rows if r.get("role") == "orchestrator"] or rows
    last = max(lead, key=lambda r: str(r.get("last_at") or ""))
    return str(last.get("runtime") or CLAUDE_CODE)


def line(new: str, crew: str) -> str:
    """Which runtime a new crew starts on, and which one the caller's crew is on."""
    if not crew:
        return f"Your crew starts on {title(new)}, the factory's runtime."
    if crew == new:
        return f"Your crew is on {title(crew)}. A crew keeps the runtime it was started on."
    return (f"Your crew is on {title(crew)}: a crew keeps the runtime it was started on. A new crew starts on "
            f"{title(new)}, in a crew home of its own.")


def plan(runtime: str) -> dict:
    """How a project is planned on `runtime`: `tares factory spec` opens the person's own coding program in
    the repo (tares/crew/person.py cmd_spec), on every runtime."""
    t = title(runtime)
    return {"command": PLAN_COMMAND, "app": t,
            "text": f"It opens {t} in the repo, which asks you about the project one question at a time.",
            "hand_over": f"Copied. Paste it in {t} to hand the project over."}


def block(new: str, crew: str = "") -> dict:
    """The onboarding block's `runtime`: what new crews start on (`new`, the cell's runtime slot), what the
    caller's crew is on (`crew`, "" before it reports), and for the one that counts (`runtime`: the crew's,
    else the new one) its needs, its planning and how to check the machine."""
    new = new or DEFAULT
    effective = crew or new
    guide = known(effective)
    return {"runtime": effective, "title": title(effective), "new": new, "new_title": title(new),
            "crew": crew or None, "crew_title": title(crew) if crew else None,
            "preview": guide == COPILOT, "line": line(new, crew),
            "needs": [dict(n) for n in NEEDS[guide]], "also": GH_NEED,
            "check": {"command": DOCTOR_COMMAND, "text": f"Says whether this machine is ready for {title(guide)}."},
            "change": {"command": RUNTIME_COMMAND,
                       "text": "Says what new crews start on and what the crew in this folder is on."},
            "plan": plan(guide)}
