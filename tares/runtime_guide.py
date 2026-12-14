"""What the machine that starts a crew needs, said for the crew's coding runtime (TR-1963).

Setup's terminal steps, the home's first project and the New project page say which coding program the crew
works in and how to install it, sign in to it and plan with it. They say it for the crew the next command
starts or plans with:

  * by default a crew started now, in a crew home of its own: it starts on the factory's runtime, the cell's
    `runtime` slot, which `tares factory runtime` prints as "new crews start on" and which `tares factory
    crew up` and `tares factory spec` use for a crew that has none of its own (tares/crew/launch.py
    planned_runtime). The console cannot tell which crew home a command runs in, so a stopped crew's history
    never chooses the guidance: what the caller's crew last reported on is said apart (`reported`);
  * a crew a page names (`?crew=<id>`, factory_home.asked_crew) keeps the runtime it was started on
    (launch.py: a crew never moves to another one), the one its members' sessions record (`crew_runtime`).

`block(new, reported, pinned)` is the `runtime` part of the onboarding block (tares/crew_onboarding.py) that
GET /api/home and GET /api/factory/setup both carry, so the console says what `tares factory runtime` says.
Signing in to the coding program is a step of its own, apart from connecting the machine to this Tares
(`tares login`): the words keep the two apart.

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


def crew_runtime(rows: list[dict], crew_id: str | None = None) -> str:
    """The runtime a crew of the caller's reported on, from its members' sessions (`rows`, the caller's own
    stations as factory_api.station_states gives them): the orchestrator's, else any member's. With `crew_id`,
    that crew's alone; without, of a person with more than one crew (one stopped, a new one in a crew home of its
    own) the one heard from last. "" when none reported. A session that records no runtime is on Claude Code."""
    if crew_id is not None:
        rows = [r for r in rows if r.get("crew_id") == crew_id]
    if not rows:
        return ""
    lead = [r for r in rows if r.get("role") == "orchestrator"] or rows
    last = max(lead, key=lambda r: str(r.get("last_at") or ""))
    return str(last.get("runtime") or CLAUDE_CODE)


def line(new: str, reported: str = "", pinned: str = "") -> str:
    """Which runtime the guidance is for, and what else is known. `pinned`: the crew the page was opened for, on
    the runtime it was started on (a crew never moves). Else the guidance is for a crew started now, in a crew
    home of its own, which starts on the factory's runtime (`new`), as `tares factory crew up` and
    `tares factory spec` decide it (tares/crew/launch.py planned_runtime); `reported` is what the caller's crew
    reported on before, said apart, since the console cannot tell which crew home a command runs in."""
    if pinned:
        out = f"This crew is on {title(pinned)}: a crew keeps the runtime it was started on."
        return out if pinned == new else f"{out} A new crew starts on {title(new)}, the factory's runtime."
    out = f"A new crew starts on {title(new)}, the factory's runtime."
    if reported and reported != new:
        out += (f" Your crew last reported on {title(reported)}: started again from its own crew home, it stays "
                f"on {title(reported)}, and needs what {title(reported)} needs.")
    return out


def plan(runtime: str) -> dict:
    """How a project is planned on `runtime`: `tares factory spec` opens the person's own coding program in
    the repo (tares/crew/person.py cmd_spec), on every runtime."""
    t = title(runtime)
    return {"command": PLAN_COMMAND, "app": t,
            "text": f"It opens {t} in the repo, which asks you about the project one question at a time.",
            "hand_over": f"Copied. Paste it in {t} to hand the project over."}


def block(new: str, reported: str = "", pinned: str = "") -> dict:
    """The onboarding block's `runtime`. The guidance (`runtime`, its needs and planning) is for the crew the page
    was opened for when it names one (`pinned`, that crew's runtime), else for a crew started now: the factory's
    runtime (`new`, the cell's runtime slot), which `tares factory crew up` and `tares factory spec` start a crew
    with no runtime of its own on. What the caller's crew reported on before (`reported`) is said apart, and never
    chooses the guidance: a stopped crew's history says nothing of the crew home the next command runs in."""
    new = new or DEFAULT
    effective = pinned or new
    guide = known(effective)
    return {"runtime": effective, "title": title(effective), "new": new, "new_title": title(new),
            "crew": pinned or None, "crew_title": title(pinned) if pinned else None,
            "reported": reported or None, "reported_title": title(reported) if reported else None,
            "preview": guide == COPILOT, "line": line(new, reported, pinned),
            "needs": [dict(n) for n in NEEDS[guide]], "also": GH_NEED,
            "check": {"command": DOCTOR_COMMAND, "text": f"Says whether this machine is ready for {title(guide)}."},
            "change": {"command": RUNTIME_COMMAND,
                       "text": "Says what new crews start on and what the crew in this folder is on."},
            "plan": plan(guide)}
