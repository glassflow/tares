"""Shared types for integrations: the one PR reference, verdicts, CI state, decisions, launch
specs, ticket references, and the form fields an integration declares for its settings."""
from __future__ import annotations

import enum
from dataclasses import dataclass, field

FIELD_KINDS = ("text", "secret", "url", "select", "bool", "mapping")
VERDICT_STATES = ("approved", "changes", "pending", "stale", "none")
CI_STATES = ("success", "failure", "pending", "none")


@dataclass
class Field:
    """One setting an integration asks for. `kind` is one of FIELD_KINDS. A `select` field lists
    its choices in `options`. A `mapping` field holds a dict from fixed keys (listed in
    `options`) to a text value, for example the statuses of a Jira workflow."""
    name: str
    label: str
    kind: str = "text"
    required: bool = False
    help: str = ""
    options: list[str] = field(default_factory=list)


@dataclass
class PRRef:
    """The one pull request reference every review, CI, guardrail and merge function takes.
    `repo` is `owner/name`, `head` is the commit SHA, `base` is the branch the PR merges into."""
    repo: str
    number: int
    head: str
    base: str = ""
    url: str = ""
    ticket: str = ""
    project_uid: str = ""


@dataclass
class Verdict:
    """A review gate's answer for one head. `state` is one of VERDICT_STATES; `stale` means the
    verdict was for an older head. `findings` is a list of plain sentences. An outside tool also gives
    `review_id`, its own id of the review the answer rests on, and `cause`, one word on why there is
    no approval when `state` alone does not say (`running`, `skipped`, `dismissed`, ...). `unread` is one
    plain sentence when the review's findings could not be read: `findings` then only stands for them,
    and a later answer on the same review that reads them all takes its place. `askable` says that the
    tool is done with this head without a decision, and may decide when it is asked for a fresh review
    (ReviewGate.request_review)."""
    state: str
    head: str = ""
    by: str = ""
    summary: str = ""
    findings: list[str] = field(default_factory=list)
    url: str = ""
    review_id: str = ""
    cause: str = ""
    unread: str = ""
    askable: bool = False


@dataclass
class ReviewRequest:
    """A request for a fresh review that is on the pull request (ReviewGate.request_review): its link, and
    the commit the pull request had right after it was posted. The tool reviews that one, which is another
    than the one asked for when a push came in between."""
    url: str
    head: str


REPO_CHECK_STATES = ("reviewed", "seen", "unverified", "unreadable", "denied", "invalid")


@dataclass
class RepoCheck:
    """What a review tool's connection test found on one repository (TR-1972), or on the workspace when
    `repo` is empty. `state` is one of REPO_CHECK_STATES: `reviewed` (a finished review with a decision
    was seen there lately), `seen` (the tool left something there, no such review), `unverified` (nothing
    shows it), `unreadable` (GitHub did not answer), `denied` (GitHub refuses the credential) and
    `invalid` (the settings are wrong). Only `reviewed` is a passed test. All of it is what the tool left
    there, which stays when the tool is removed: no state says that it is installed now. `message` says
    what was seen, when, and what to do."""
    repo: str
    state: str
    message: str = ""
    url: str = ""


DENIED_LEAD = "GitHub refused a CI read: the credential lacks"
"""How a CIState's summary begins when GitHub refused a CI read for want of a permission (TR-1890): the state is
`pending` (nothing is known), and merge_ready says the CI could not be read rather than that it is not finished."""


@dataclass
class CIState:
    """A CI source's answer for one head. `state` is one of CI_STATES; `failing` names the
    failing required checks; `summary` is one plain sentence on why, when the state alone does not
    say (empty when it does). `unread` is one plain sentence on the part of CI the source could not
    read (refused, no answer, more than it reads), empty when it read everything: the state is then
    never success or none, and a `pending` is not CI running but CI not read (TR-1862)."""
    state: str
    head: str = ""
    failing: list[str] = field(default_factory=list)
    url: str = ""
    summary: str = ""
    unread: str = ""


@dataclass
class Decision:
    """A guardrail's answer. `allow` False blocks the action with `reason`; with `warn_only`
    set the reason is shown and the action goes ahead. `integration` names who decided."""
    allow: bool
    reason: str = ""
    integration: str = ""
    warn_only: bool = False


@dataclass
class LaunchSpec:
    """What a runtime needs to start a station: the `command` (argument list), the environment
    `env`, the integration `settings` it was built from (never secrets in plain text), and the
    `placeholders` the caller fills in at launch."""
    command: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    settings: dict = field(default_factory=dict)
    placeholders: dict[str, str] = field(default_factory=dict)


@dataclass
class TicketRef:
    """A ticket in a ticket system: its id there, its url, its status and its identifier (ENG-12,
    GH-7; empty for a milestone)."""
    id: str
    url: str = ""
    status: str = ""
    identifier: str = ""


class Status(str, enum.Enum):
    """The four stages every ticket system maps onto."""
    todo = "todo"
    in_progress = "in_progress"
    in_review = "in_review"
    done = "done"
