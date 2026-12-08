"""The GitHub Copilot account's quota, as a crew on Copilot CLI reads it and the pace step takes it (TR-1885).

A crew on GitHub Copilot CLI has no Claude plan and no Codex windows. Its limit is the Copilot account's quota:
the station's controller asks Copilot for it (`account.getQuota`, which asks no model), the crew's watch sends
the answer here (PUT /api/crew/copilot-limits), and this file keeps the reading and turns it into the plan
`tares.factory.pace_now` takes, so the whole pace pipeline stays the one every crew has. Nothing here reads
Claude's plan or Codex's limits, and a Copilot crew is never paced from them.

What Copilot gives (SDK `microsoft-copilot-sdk` 2.0.6): `quotaSnapshots`, one snapshot per quota type
(`premium_interactions`, `chat`, `completions`; the names are Copilot's own and may change), each with
`entitlementRequests`, `usedRequests`, `remainingPercentage`, `overage`, `isUnlimitedEntitlement`,
`usageAllowedWithExhaustedQuota`, `overageAllowedWithExhaustedQuota` and `resetDate`. Copilot states no
length for the period.

One quota paces the crew: `premium_interactions`, the requests an agent's turns are counted against. It is
the limit `copilot_premium`: the crew slows at 90% used, and at 100% the account is at its limit until the
reset date. Every other quota is kept and shown under a name of its own, which the pace step does not know. A
quota that does not stop the account is shown and never paces: one that is unlimited, and one the account
may keep using once it is used up (overage), because nothing stops at 100% there.

A reading is one of four things, and each is said (`reading` in what GET /api/crew/pace answers):

  ok           quota arrived, less than MAX_AGE ago
  none         no reading has arrived
  stale        the last one is older than MAX_AGE: it is not used, and the pace is unknown
  unsupported  the account gave no quota that can stop it: there is nothing to pace by

Unknown never slows the crew, and unknown is never read as 0% used: a snapshot without `remainingPercentage`
is not a limit, and a reading that is missing or old says so instead of saying the account has room.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

PLAN_SETTING = "copilot_plan"        # `copilot_plan:<person>`: the reading of that person's crews that was read last
SOURCE = "copilot account.getQuota"
PACES = "premium_interactions"       # the quota an agent's turns are counted against
KIND = "copilot_premium"             # the limit it is, as `tares.factory.PACE_SLOW` names it
MAX_AGE = timedelta(minutes=30)      # an older reading is not trusted
MAX_QUOTAS = 20                      # of one reading that are kept

READINGS = ("ok", "none", "stale", "unsupported")


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _when(v) -> datetime | None:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    if not isinstance(v, str) or not v:
        return None
    try:
        t = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _age(v) -> float | None:
    """A number of seconds from 0 to a day, or None: what a crew says of how long ago it read something."""
    v = _num(v)
    return float(v) if v is not None and 0 <= v <= 86400 else None


def compact_reading(doc: dict, now: datetime | None = None) -> dict:
    """What a crew sent, as it is kept: {quotas: [{name, entitlement, used, remaining, overage, unlimited,
    usable_when_used_up, resets_at}], taken_at}. `doc` is {quota, taken_at}: `quota` is the `quotaSnapshots`
    of `account.getQuota`. Nothing that names the account is in a snapshot, and nothing else is kept.

    With `now` (the cell's clock) each quota also says when it was read (`at`): now, less the age the crew gives
    for that quota (`ages`: {name: seconds}), or for the whole reading (`age_s`), or nothing. The quotas of one
    reading are not all read at once: a reply's usage carries some of them, so one may be minutes older than
    another, and each is as old as it is."""
    quota = doc.get("quota") if isinstance(doc.get("quota"), dict) else {}
    ages = doc.get("ages") if isinstance(doc.get("ages"), dict) else {}
    whole = _age(doc.get("age_s")) or 0.0
    out = []
    for name in sorted(quota):
        snap = quota[name]
        if not isinstance(name, str) or not isinstance(snap, dict):
            continue
        t = _when(snap.get("resetDate"))
        q = {"name": name[:60], "entitlement": _num(snap.get("entitlementRequests")),
             "used": _num(snap.get("usedRequests")), "remaining": _num(snap.get("remainingPercentage")),
             "overage": _num(snap.get("overage")),
             "unlimited": snap.get("isUnlimitedEntitlement") is True or snap.get("entitlementRequests") == -1,
             "usable_when_used_up": snap.get("usageAllowedWithExhaustedQuota") is True
             or snap.get("overageAllowedWithExhaustedQuota") is True,
             "resets_at": _iso(t) if t else None}
        if now is not None:
            age = _age(ages.get(name))
            q["at"] = _iso(now - timedelta(seconds=whole if age is None else age))
        out.append(q)
    taken = doc.get("taken_at")
    return {"quotas": out[:MAX_QUOTAS], "taken_at": str(taken)[:40] if isinstance(taken, str) and taken else None}


def percent_used(q: dict):
    """How full a kept quota is, in percent, or None when Copilot did not say: never 0 in its place."""
    left = _num(q.get("remaining"))
    if left is None:
        return None
    used = min(max(100.0 - left, 0.0), 100.0)
    # the counts say the same thing in plain numbers. Where they disagree with the percentage they are taken:
    # a count has one meaning, and the percentage's unit was never seen from a real account
    total, spent = _num(q.get("entitlement")), _num(q.get("used"))
    if total is not None and total > 0 and spent is not None and spent >= 0:
        counted = min(spent / total * 100.0, 100.0)
        if abs(counted - used) > 2.0:
            used = counted
    return round(used, 2)


def stops(q: dict) -> bool:
    """Does the account stop when this quota is used up? Not when it is unlimited, and not when Copilot says
    the account may go on using it."""
    return not q.get("unlimited") and not q.get("usable_when_used_up")


def quota_kind(q: dict) -> str:
    return KIND if q.get("name") == PACES else f"copilot_{q.get('name') or 'unknown'}"


def quota_label(q: dict) -> str:
    name = str(q.get("name") or "")
    known = {"premium_interactions": "Premium requests", "chat": "Chat", "completions": "Completions"}
    return known.get(name) or name.replace("_", " ").capitalize() or "A quota"


def _read_at(q: dict, whole: datetime | None) -> datetime | None:
    """When a kept quota was read: its own time, or the reading's (one kept before each quota had its own)."""
    return _when(q.get("at")) or whole


def _dated(quotas: list, whole: datetime | None) -> datetime | None:
    """When a reading was read, for what it is used for: when the quota that paces was read, or, in a reading
    without it, when the quota read last was."""
    times = {q.get("name"): _read_at(q, whole) for q in quotas if isinstance(q, dict)}
    times = {k: t for k, t in times.items() if t is not None}
    return times.get(PACES) or max(times.values(), default=whole)


def plan_now(saved: dict | None, now: datetime, max_age: timedelta = MAX_AGE) -> tuple[dict | None, str]:
    """(the plan `pace_now` takes, what the reading is: one of READINGS). The plan is None for every reading
    but `ok`. `saved` is what `save` stored: {at, reading, person_id}. Each limit carries `kind`, `label`,
    `percent`, `resets_at`, `reset` (its reset time has passed), `at`, `from` and `person`; `paces` says whether
    the pace step knows it. Each quota is as old as its own reading (`at` in it): one read more than `max_age`
    ago is no limit, and the reading is `stale` when the quota that paces is that old."""
    reading = saved.get("reading") if isinstance(saved, dict) else None
    at = _when(saved.get("at")) if isinstance(saved, dict) else None
    if not isinstance(reading, dict) or at is None:
        return None, "none"
    if now - at > max_age:
        return None, "stale"
    limits = []
    for q in reading.get("quotas") or []:
        if not isinstance(q, dict):
            continue
        percent = percent_used(q)
        if percent is None or not stops(q):
            continue   # shown by `pace` below, and no limit: Copilot gave no measure, or nothing stops there
        read = _read_at(q, at)
        if now - read > max_age:
            continue   # read too long ago to say anything of the account now
        t = _when(q.get("resets_at"))
        kind = quota_kind(q)
        limits.append({"kind": kind, "label": quota_label(q), "percent": percent, "resets_at": q.get("resets_at"),
                       "reset": bool(t and t <= now), "at": read, "from": SOURCE, "person": saved.get("person_id"),
                       "paces": kind == KIND})
    if not any(x["paces"] for x in limits):
        return None, "unsupported"
    limits.sort(key=lambda x: (0 if x["paces"] else 1, x["kind"]))
    return {"limits": limits, "extra_usage": None, "at": at}, "ok"


def _key(person_id) -> str:
    """Where one person's reading is kept. A Copilot account is a person's: each person's crews send the quota
    of the account they are signed in to, and are paced by that reading and no other, as a crew on Claude Code
    is by its own person's plan (TR-1857). `local` is the person of a credential that names nobody."""
    return f"{PLAN_SETTING}:{person_id or 'local'}"


def _doc(raw) -> dict | None:
    try:
        doc = json.loads(raw) if raw else None
    except ValueError:
        doc = None
    return doc if isinstance(doc, dict) else None


def _newer(new: dict, kept: dict | None, whole: datetime | None, now: datetime) -> bool:
    """Does the quota `new` (just sent) take the place of `kept` (the same quota, as it is kept)? It does
    unless `kept` was read after it. A kept quota dated after `now` (the cell's clock was set back) is not newer
    than anything read now."""
    have = _read_at(kept, whole) if isinstance(kept, dict) else None
    at = _when(new.get("at"))
    return have is None or at is None or not at < have <= now


def keep(store, doc: dict, person_id, now: datetime) -> tuple[dict, bool]:
    """Take what a crew sent as its person's reading (another person's is not touched): (the reading, did it
    change what is kept). When a quota was read is said by the cell's own clock: now, less the age the crew
    gives for it (`ages`, or `age_s` for all of them; seconds, with their fraction). A crew sends its last
    reading again each round; how long ago it read it is a difference on its own clock, so a clock that is
    wrong does not matter. A crew's own time of day is not trusted, and an age that is not a number of seconds
    from 0 to a day is taken as 0.

    A person may have several crews, each sending the same account's quota as it last read it, so readings
    arrive in any order. A quota the account's is the one that was read last (`_newer`), whenever it arrives:
    an account one crew found used up is not opened again by what another crew read before that.

    What a request says of the quotas it does not name depends on the watch that sent it:

      with `ages`     (a watch that dates each quota) the request names the quotas it has a fresh reading of
                      and says nothing of the others: a station that just read the premium requests may hold
                      no chat quota at all. A kept quota it does not name stays, until it was read more than
                      MAX_AGE ago and says nothing any more.
      without `ages`  (a watch from before that) the request is one whole reading of the account, as old as
                      `age_s` says: the quotas the account had then are the ones in it. A kept quota it does
                      not name, and that was read before it, is not the account's any more and goes: a
                      reading with the chat quota alone, after one that found the premium requests used up,
                      leaves no quota that paces (`unsupported`), as it did before quotas were kept one by
                      one. A kept quota read after that reading stays: a whole reading that arrives late
                      erases nothing newer than itself. When the last whole reading was read is kept with
                      the reading (`whole`): a quota that is not kept, and was read before it, is not taken
                      from any request, so the reading it replaced, sent again a round later by the crew that
                      holds it, does not bring back a quota the account has no more.

    The comparison and the write are one step (`store.change_setting`), so two readings that arrive together
    cannot both find the older one and the earlier of them be written last."""
    reading = compact_reading(doc, now)
    whole = not isinstance(doc.get("ages"), dict)   # a watch from before each quota had its own age
    read_at = now - timedelta(seconds=_age(doc.get("age_s")) or 0.0)
    kept = []

    def newest(raw):
        have = _doc(raw) or {}
        was_at = _when(have.get("at"))
        was = (have.get("reading") or {}).get("quotas") if isinstance(have.get("reading"), dict) else None
        old = {q["name"]: q for q in was or [] if isinstance(q, dict) and isinstance(q.get("name"), str)}
        whole_at = _when(have.get("whole"))   # when the last whole reading was read: no other quota was there then
        if whole_at is not None and whole_at > now:
            whole_at = None   # the cell's clock was set back: it says nothing of what is read now
        took = {q["name"]: q for q in reading["quotas"]
                if (_newer(q, old[q["name"]], was_at, now) if q["name"] in old
                    else whole_at is None or not (_when(q.get("at")) or now) < whole_at)}
        stay, gone = {}, False
        for n, q in old.items():
            if n in took:
                continue
            t = _read_at(q, was_at)
            if whole and n not in {x["name"] for x in reading["quotas"]} and (t is None or not read_at < t <= now):
                gone = True   # the whole reading is the newer of the two, and the account had no such quota then
            elif t is not None and now - t <= MAX_AGE:
                stay[n] = {**q, "at": _iso(t)}
        later = whole and (whole_at is None or read_at > whole_at)   # the newest whole reading so far
        kept[:] = [bool(took) or gone or not old and not reading["quotas"]]
        if not (kept[0] or later):
            return None
        if later:
            whole_at = read_at
        both = {**stay, **took}
        names = sorted(both)
        if len(names) > MAX_QUOTAS:   # the quota that paces is never the one that is left out
            names = sorted(sorted(names, key=lambda n: n != PACES)[:MAX_QUOTAS])
        quotas = [both[n] for n in names]
        at = _dated(quotas, None)
        if at is None:   # no quota at all: as old as the newest reading that said so
            at = max(t for t in (read_at if whole else now, was_at) if t is not None and t <= now)
        return json.dumps({"at": _iso(at), "reading": {"quotas": quotas, "taken_at": reading["taken_at"]},
                           "person_id": person_id or "local", **({"whole": _iso(whole_at)} if whole_at else {})})

    store.change_setting(_key(person_id), newest)
    return reading, bool(kept and kept[0])


def save(store, doc: dict, person_id, now: datetime) -> dict:
    """`keep`, for a caller that asks only what was read: the reading as it would be kept."""
    return keep(store, doc, person_id, now)[0]


def saved(store, person_id) -> dict | None:
    """The last reading `person_id`'s crews sent, or None."""
    return _doc(store.get_setting(_key(person_id)))


def _note(reading: str, saved_doc: dict | None, max_age: timedelta) -> str:
    if reading == "none":
        return "Pacing is on, and no reading of the Copilot account's quota has arrived yet."
    if reading == "stale":
        at = _when((saved_doc or {}).get("at"))
        when = f" (taken {at.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC)" if at else ""
        return (f"Pacing is on, but the last reading of the Copilot account's quota{when} is older than "
                f"{int(max_age.total_seconds() // 60)} minutes and is not used.")
    return ("Pacing is on, but the Copilot account reports no quota that stops it (premium requests are unlimited, "
            "may run over, or were not reported), so there is nothing to pace by.")


def pace(store, settings: dict, now: datetime, pace_now, person_id=None) -> dict:
    """What GET /api/crew/pace answers for a crew of `person_id`'s on GitHub Copilot CLI: `pace_now`'s answer for
    that person's Copilot reading (never another person's: their account may have room when this one has none),
    and with it `source` ("github_copilot"), `reading` (one of READINGS), `read_at` (when the reading
    arrived, or null) and `quotas` (every quota Copilot reported, the ones that never pace too: {name, kind,
    label, percent, used, entitlement, resets_at, unlimited, usable_when_used_up, paces}; `percent` is null
    when Copilot gave no measure). `known` is true only for an `ok` reading."""
    doc = saved(store, person_id)
    plan, reading = plan_now(doc, now)
    out = pace_now(settings, plan, now)
    kept = (doc or {}).get("reading") if isinstance((doc or {}).get("reading"), dict) else {}
    shown = reading in ("ok", "unsupported")
    out.update(source="github_copilot", reading=reading, read_at=(doc or {}).get("at") if doc else None,
               limits=[{k: x[k] for k in ("kind", "label", "percent", "resets_at", "reset", "paces")}
                       for x in (plan or {}).get("limits") or []],
               quotas=[{"name": q.get("name"), "kind": quota_kind(q), "label": quota_label(q),
                        "percent": percent_used(q), "used": q.get("used"), "entitlement": q.get("entitlement"),
                        "resets_at": q.get("resets_at"), "unlimited": bool(q.get("unlimited")),
                        "usable_when_used_up": bool(q.get("usable_when_used_up")),
                        "paces": quota_kind(q) == KIND and stops(q) and percent_used(q) is not None}
                       for q in (kept.get("quotas") or []) if isinstance(q, dict)] if shown else [])
    if out.get("on") and reading != "ok":
        out["note"] = _note(reading, doc, MAX_AGE)
    return out
