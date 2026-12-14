"""The Start checklist (TR-756): the few steps that take a new cell from empty to working.

`factory_steps(ctx)` is the checklist of the software factory home, and `joiner_steps(ctx)`
(TR-1314) the one it gives a person joining a factory someone else set up. A step is {key, title, gets, done, actions, detail?}: `gets` says what
the person gains, `actions` is a list of buttons (empty once done), each a link inside the console
(`to`), a link out (`href`) or a command to copy (`copy`). Every string is shown as it is, so
tests/test_factory_start.py checks them against tares/words.py.

`ctx` is a StartCtx (or a dict with the same names) made from reads of the store alone, never from
a call a browser made. `checklist` adds the counts and whether the block shows: it hides once
everything is done, and when this person hid it (a setting per person, `start_hidden:<who>`).
"""
from __future__ import annotations

from dataclasses import dataclass, fields

HIDDEN_PREFIX = "start_hidden:"
SETTINGS_LINK = "/settings#tools"
SETUP_LINK = "/setup"
JOIN_SETTINGS_LINK = "/start#settings"
# the page that explains keeping tickets in GitHub Issues
GITHUB_ISSUES_DOCS = "https://docs.glassflow.ai/tares/software-factory/get-started"
INSTALL_COMMAND = "uv tool install tares"
LOGIN_COMMAND = "tares login"
CREW_COMMAND = "tares factory crew up"
LOCAL_PORT = "8787"                     # the port every tares command tries when nothing names one
KEYS_LINK = "/settings?tab=keys"
SPEC_COMMAND = "tares factory spec"     # the name the command line accepts (tares/crew/dispatch.py PORTED)


@dataclass
class StartCtx:
    choices_made: bool = False          # autonomy, releases and builders are saved on the cell
    github_connected: bool = False      # the cell holds a GitHub credential
    setup_text: str = ""                # "You approve each merge, 2 builders, no releases. GitHub connected as example-org"
    cli_version: str = ""               # the version `tares login` reported
    machine_name: str = ""              # the machine that signed in or runs the crew
    crew_up: bool = False               # the orchestrator and the reviewer have both reported
    crew_ran: bool = False              # this person's crew has reported at least once, running or not now
    crew_text: str = ""                 # "Running on <machine>"
    own_settings_set: bool = False      # joiner only: the person saved crew settings of their own
    member_of_project: bool = False     # joiner only: they lead or belong to an open project
    local: bool = False                 # this Tares runs on the machine whose browser asks (factory_home.here)
    auth_on: bool = False               # local only: it was started with sign-in on, so the crew needs a key
    address: str = ""                   # local only: where this Tares listens, http://127.0.0.1:<port>
    here_machine: str = ""              # local only: this machine's name
    here_version: str = ""              # local only: the tares serving this page


def _ctx(ctx, cls=StartCtx):
    if isinstance(ctx, cls):
        return ctx
    known = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in dict(ctx or {}).items() if k in known})


def _step(key: str, title: str, gets: str, done: bool, actions: list[dict],
          detail: str | None = None) -> dict:
    out = {"key": key, "title": title, "gets": gets, "done": bool(done),
           "actions": [] if done else actions}
    if detail:
        out["detail"] = detail
    return out


def _where(step: dict, where: str, command: str | None = None) -> dict:
    """Which half of the journey a step belongs to: `workspace` (done in the console) or `terminal`.
    A terminal step keeps its `command` once done, so /setup can always show how to run the crew."""
    step["where"] = where
    if command:
        step["command"] = command
    return step


def crew_command(address: str = "") -> str:
    """The command that starts the crew. Every tares command looks for Tares at port 8787 when
    nothing names it, so a local Tares on another port is named in the command itself."""
    if address and not address.endswith(":" + LOCAL_PORT):
        return f"TARESD_URL={address} {CREW_COMMAND}"
    return CREW_COMMAND


def login_command(address: str) -> str:
    """Connects the crew to a local Tares started with sign-in on: `tares login` alone signs in
    to Tares Cloud, so the address is named and the key pasted at the prompt."""
    return f"{LOGIN_COMMAND} --cell {address} --key-stdin"


def _local_steps(c: StartCtx) -> list[dict]:
    """The terminal steps when this Tares runs on the machine the crew starts on: installed already
    (it serves this page), no sign-in to Tares Cloud, and a key only when it was started with
    sign-in on."""
    running = _step("install", "Tares is running on this machine", "", True, [],
                    f"tares {c.here_version} on {c.here_machine}, at {c.address}." if c.here_version
                    else f"Running on {c.here_machine}, at {c.address}.")
    out = [_where(running, "terminal")]
    if c.auth_on:
        cmd = login_command(c.address)
        out.append(_where(_step("login", "Give the crew a key",
                                "This Tares was started with sign-in on. Create a key, type this command, then "
                                "paste the key and press Enter.",
                                bool(c.machine_name or c.crew_up or c.crew_ran),
                                [{"label": "Create a key", "to": KEYS_LINK},
                                 {"label": "Copy the command", "copy": cmd}],
                                f"Signed in from {c.machine_name}." if c.machine_name else None),
                          "terminal", cmd))
    cmd = crew_command(c.address)
    out.append(_where(_step("crew", "Start the crew",
                            "It reads your choices from this workspace and asks only what belongs to your machine.",
                            c.crew_up or c.crew_ran, [{"label": "Copy the command", "copy": cmd}], c.crew_text),
                      "terminal", cmd))
    return out


def factory_steps(ctx) -> list[dict]:
    """The four steps of a factory's first run (TR-1312), in order: Set up your factory, done in the
    console on /setup (how the crew works, GitHub, and the integrations), then three commands in a
    terminal. Each ticks from what the cell knows. The factory is set up once the crew has run: a crew
    stopped since (`crew down`) keeps setup done, and the home says it is not running and how to start
    it again; planning
    the first project (SPEC_COMMAND) is what comes next, on the home, not a step of setup: it is a long
    conversation, not something to wait on."""
    c = _ctx(ctx)
    setup = _where(_step("setup", "Set up your factory",
                         "How your crew works, your GitHub, and where tickets, reviews and checks live.",
                         c.choices_made and c.github_connected,
                         [{"label": "Set up your factory", "to": SETUP_LINK}], c.setup_text), "workspace")
    if c.local:
        return [setup, *_local_steps(c)]
    return [
        setup,
        _where(_step("install", "Install Tares", "The command that starts and watches the crew.",
                     bool(c.cli_version or c.machine_name or c.crew_up or c.crew_ran),
                     [{"label": "Copy the command", "copy": INSTALL_COMMAND}],
                     f"Installed: tares {c.cli_version}." if c.cli_version else None), "terminal", INSTALL_COMMAND),
        _where(_step("login", "Connect your machine to Tares", "So the crew on your machine reports here. Signing in to your coding program is separate.",
                     bool(c.machine_name or c.crew_up or c.crew_ran),
                     [{"label": "Copy the command", "copy": LOGIN_COMMAND}],
                     f"Signed in from {c.machine_name}." if c.machine_name else None), "terminal", LOGIN_COMMAND),
        _where(_step("crew", "Start the crew",
                     "It reads your choices from this workspace and asks only what belongs to your machine.",
                     c.crew_up or c.crew_ran, [{"label": "Copy the command", "copy": CREW_COMMAND}],
                     c.crew_text), "terminal", CREW_COMMAND),
    ]


def joiner_steps(ctx) -> list[dict]:
    """The steps of a person joining a factory someone else set up (TR-1314), in order: look at the
    team's crew choices, the terminal steps of `factory_steps`, then join a project. The
    first ticks once they saved crew settings of their own (saving no change keeps the team's), or
    their crew is up."""
    c = _ctx(ctx)
    terminal = [s for s in factory_steps(c) if s["where"] == "terminal"]
    return [
        _where(_step("settings", "Choose how your crew works",
                     "Your team's choices, or stricter ones for your machine.",
                     c.own_settings_set or c.crew_up or c.crew_ran,
                     [{"label": "Review the choices", "to": JOIN_SETTINGS_LINK}]), "workspace"),
        *terminal,
        _where(_step("project", "Join a project",
                     "So the project shows up as yours, with its plan and tickets.",
                     c.member_of_project,
                     [{"label": "See the team's projects", "to": "/projects"}]), "workspace"),
    ]


def hidden(store, who: str) -> bool:
    return bool(store.get_setting(HIDDEN_PREFIX + who))


def hide(store, who: str) -> None:
    store.set_setting(HIDDEN_PREFIX + who, "1")


def unhide(store, who: str) -> None:
    store.set_setting(HIDDEN_PREFIX + who, None)


def checklist(store, steps: list[dict], who: str) -> dict:
    """The block the home shows: the steps, how many are done, and whether to show it."""
    done = sum(1 for s in steps if s["done"])
    pending = done < len(steps)
    mine = pending and hidden(store, who)   # this person hid it, so the page can offer it back
    return {"steps": steps, "done": done, "total": len(steps), "show": pending and not mine, "hidden": mine}
