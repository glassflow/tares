"""The review slot: who says a pull request may merge."""
from __future__ import annotations

from .base import Integration
from .types import PRRef, Verdict

# The review gates whose verdict the crew's reviewer station gives (TR-857). For any other gate (an
# outside tool such as CodeRabbit or Qodo) the crew reviewer is skipped: Tares reads the gate's
# verdict instead. `tares+input` is the Tares reviewer with the person's own input (M7).
CREW_REVIEWED_GATES = ("tares", "tares+input")


class GateUnreadable(RuntimeError):
    """The gate's verdict could not be read. `cause` is `denied` (a credential lacks access),
    `transient` (no answer, a server error, a spent rate limit), `partial` (only part of it came) or
    `error`. The message is for a person and holds no secret."""

    def __init__(self, cause: str, message: str):
        super().__init__(message)
        self.cause = cause


class ReviewGate(Integration):
    """`approval_wait` is how many seconds an approval must have stood, from when Tares first saw it,
    before a pull request merges on it (TR-1971). For a tool that takes approvals back shortly after it
    gives them; its verdicts must carry `review_id`, since each approval has a wait of its own.
    `review_wait_minutes` is how long an outside tool may take before a person is asked, when its
    `wait_minutes` setting is empty (TR-1973, tares/review_wait.py)."""
    slot = "review"
    approval_wait: int = 0
    review_wait_minutes: int = 30

    # An outside tool may also define `async def check_repos(self, settings, repos) -> list[RepoCheck]`
    # (TR-1972): what its connection test found, on the workspace for no `repos`, else one entry for each
    # `owner/name`. The connection test route asks it in place of `check_connection`.

    # One whose verdicts can be `askable` also defines
    # `async def request_review(self, pr, code: str, earlier: list[dict]) -> str` (TR-1977): ask the tool for one
    # fresh review of `pr.head` and give the link of the request, "" when it is not needed (any more, or as long
    # as an earlier request may still bring it). The request carries `code`; one with it that is there already is
    # given, never repeated. `earlier` are the review_requests rows of the pull request's other commits. Raises
    # GateUnreadable when it could not be asked. tares/review_request.py calls it.

    async def verdict(self, pr: PRRef) -> Verdict:
        """The gate's verdict for `pr.head`. Returns a Verdict; `state` is `none` when the gate
        has not looked at the PR and `stale` when it only looked at an older head. Raises when
        the gate cannot be reached (GateUnreadable when it can say why)."""
        raise NotImplementedError

    async def findings(self, pr: PRRef) -> list[str]:
        """The gate's open findings for `pr`, one plain sentence each. Returns an empty list
        when there are none. Raises when the gate cannot be reached."""
        raise NotImplementedError
