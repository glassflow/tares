"""A milestone's target date (TR-1868): the day its work should be done by.

`milestones.target` holds it, empty when nobody set one; nothing guesses one. A Tares milestone's
date is set in Tares (the milestone API, `write_milestone`). A milestone that lives in Linear or
GitHub Issues has its date set there: the sync of its project copies it, a cleared one included.
This module is the one place that says what reads as a date.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timezone

log = logging.getLogger("tares.milestones")

_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def parse(value) -> date | None:
    """A target date as given to Tares: a day written YYYY-MM-DD, or None for null and an empty
    string. ValueError for anything else."""
    if value is None or value == "":
        return None
    if isinstance(value, str) and _DAY.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:        # the right shape, but no such day
            pass
    raise ValueError(f"target must be a date written YYYY-MM-DD, not {str(value)[:40]!r}")


def from_tracker(value, milestone: str) -> date | None:
    """The day a tracker gives for a milestone: a day (Linear's `targetDate`), or a moment
    (GitHub's `dueOn`), of which the UTC day counts. None when there is none, and when the value
    does not read as either, which is said in the log; `milestone` names it there."""
    try:
        if isinstance(value, str) and "T" in value:
            at = datetime.fromisoformat(value)
            return (at.astimezone(timezone.utc) if at.tzinfo else at).date()
        return parse(value)
    except (ValueError, OverflowError):    # a moment at the edge of the calendar can overflow
        log.warning("%s: its date does not read, so it has none: %r", milestone, str(value)[:40])
        return None
