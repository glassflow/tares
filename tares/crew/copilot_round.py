"""What the watch does once a round for a crew on GitHub Copilot CLI, apart from keeping its stations up.

  record   what each station did since the last look is sent to Tares (`copilot_record`, TR-1885). First: the
           record is of what happened before anything in this round hands a station more work.
  asks     what a station asks the person goes to the desk, and their answer back (`copilot_asks`, TR-1884).
  mail     what a station sent another one (the Tares tool `send_to_station`) is taken from its record into
           the crew's mailbox, and each station between turns is handed what waits for it, once
           (`copilot_mail`, TR-1886). After `record` and `asks`: a message never goes ahead of a person's answer.

The pace is its own step of the watch (`pace`, with `copilot_pace`), after this one.

Each part is tried whatever became of the one before, and none raises: a part that fails is said and tried
again next round. A crew on any other runtime runs none of this.
"""
from __future__ import annotations

import os
import sys

from . import copilot_asks, copilot_mail, copilot_record, proc
from .client import TaresClient
from .errors import CrewError
from .paths import ME, CrewPaths

PARTS = [("record", copilot_record.step), ("asks", copilot_asks.step),
         ("mail", copilot_mail.step)]   # (name, fn(client, paths, say))


def _say(msg: str) -> None:
    print(f"{ME}: {msg}", file=sys.stderr, flush=True)


def step(paths: CrewPaths, env=None) -> None:
    """One round for a Copilot crew: every part of PARTS, in order."""
    if not proc.crew_on_copilot(paths):
        return
    client = TaresClient(paths, dict(os.environ if env is None else env))
    try:
        try:
            client.tares_on()   # this round's Tares, asked once
        except CrewError:
            pass
        for name, part in PARTS:
            try:
                part(client, paths, _say)
            except CrewError as e:
                _say(f"the Copilot round's {name} part did not finish: {e}")
    finally:
        client.close()
