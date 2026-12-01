"""Errors the crew code raises. Bash dies with `tares factory: <message>`; `.line` is that text."""
from .paths import ME


class CrewError(Exception):
    """A refusal bash would make with `die`. str(error) is the message without the `tares factory: ` prefix.
    `code` is the stable name the error shape carries with --json (schemas/error.json)."""

    code = "error"

    @property
    def message(self) -> str:
        return str(self)

    @property
    def line(self) -> str:
        return f"{ME}: {self}"


class LooserThanTeam(CrewError):
    """Tares refused a person's setting that is looser than the team's. The message is the server's, and
    `setting` the one it refused."""

    def __init__(self, message: str, setting: str):
        super().__init__(message)
        self.setting = setting


class TeamRequiresChallengerError(CrewError):
    """The team requires the challenger, and no challenger runs on a crew on Codex (TR-1853): `crew up` starts no
    station of it."""

    code = "team_requires_challenger"


class CrewHomeUntrusted(CrewError):
    """Claude Code has not trusted the crew home. `folder` is the home as the system writes it, so a caller can
    open Claude Code there."""

    code = "crew_home_untrusted"

    def __init__(self, message: str, folder: str):
        super().__init__(message)
        self.folder = folder


class NotSignedInError(CrewError):
    """No Tares to talk to and none configured: no saved `tares login`, no address in the environment or
    crew.json, and nothing answers at the local default."""

    code = "not_signed_in"


class StationLockedError(CrewError):
    """Another live factory command holds the station's lock."""

    code = "station_locked"

    def __init__(self, station: str, holder: str):
        self.station = station
        self.holder = holder
        super().__init__(f"another factory command (pid {holder}) is starting or stopping {station}; try again in a minute")


class NotBetweenTurnsError(CrewError):
    """A wake found the station in a turn (or attached) when it came to stop it, so it was left running."""

    code = "not_between_turns"


class GuardOffError(CrewError):
    """A Codex station's guard was found not to run, or not alone (TR-1594): the station was stopped. `why`
    is what was seen, `turn` the turn that showed it when a comparison did."""

    code = "guard_off"

    def __init__(self, station: str, why: str, turn: str = ""):
        self.station, self.why, self.turn = station, why, turn
        super().__init__(f"{station} was stopped, since its guard cannot be relied on: {why}")


class NeverComparedError(CrewError):
    """A Codex station's conversation cannot be loaded, and what its last turn ran was never compared with the
    guard's record (TR-1593): nothing starts it in a new conversation by itself. `thread` is the conversation,
    `why` what stopped the load."""

    code = "never_compared"

    def __init__(self, station: str, thread: str, why: str):
        self.station, self.thread, self.why = station, thread, why
        super().__init__(
            f"the conversation of {station} cannot be loaded ({why}), and what its last turn ran was never compared "
            f"with the guard's record. It is not started in a new conversation by itself: `tares factory revive "
            f"{station} --fresh` starts it in a new one without that comparison")


class LimitHeldError(NotBetweenTurnsError):
    """A Codex station whose last turn the account's limit ended is held until the limit resets (TR-1597): no
    wake, grant, kit or pace note is handed to it meanwhile. A kind of NotBetweenTurnsError, so every caller
    that would try again later does."""

    code = "limit_held"


class ClaudeNotFoundError(CrewError):
    """No usable `claude` binary: none on PATH or in the known install folders, and CLAUDE_BIN is not set."""

    code = "claude_not_found"

    def __init__(self):
        super().__init__("claude not found on PATH (set CLAUDE_BIN to its path)")


class SessionListUnreadableError(CrewError):
    """`claude agents --json` failed or printed something that is not a list. A list that cannot be read is
    never taken for an empty one: that would make every station look stopped."""

    code = "sessions_unreadable"


class JobStateUnreadableError(CrewError):
    """A session's state.json exists but is not a JSON object (a half-written file, say)."""

    code = "job_state_unreadable"


class UsageError(CrewError):
    """A command line that cannot be run as given (for example `crew up --json` without `--yes`)."""

    code = "usage"


class SetupNeededError(CrewError):
    """`crew up --json --yes` found setup questions that need a person's answer; --yes would take the
    recommended settings without asking, which a program should not do silently."""

    code = "setup_needed"
