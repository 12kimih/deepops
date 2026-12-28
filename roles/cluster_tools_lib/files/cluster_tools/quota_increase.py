"""quota_increase: a person's temporary larger disk limit, asked for and given by rule.

    from cluster_tools import quota_increase
    quota_increase.ask(doc, user, reason, now, disk) a request; refused with Refused
    quota_increase.give_back(doc, user, now)         the person ends theirs, or withdraws it
    quota_increase.advance(doc, now, rule, disk)     one round: what starts, is told to end, ends
    quota_increase.held(doc, now)                    what the quota tool adds to each limit
    quota_increase.serve(settings, request, now, disk)   the bot's request, and a round

cluster_tools.disk_quota does the rounds, sets the limits and serves the bot's requests
(ARITY); this module holds the rule alone and touches no filesystem.

RULE is the site's (roles/deploy_defaults cluster_quota_increase): factor (times a person's own
limit, as an administrator's exception is written: cluster_tools.disk_quota), places (how
many people hold one at once), guaranteed_days (nobody is asked to give it back before),
max_days, notice_days (an increase ends so many days after its person is told) and fill
(the share of the filesystem increases may take it to). DISK is what the filesystem has
now: {"size", "used", "people": {user: bytes used}, "limits": {user: their own limit}}.

Each round, in this order:

1. an increase whose end has come ends;
2. one that will have run max_days when the notice has passed is told its end;
3. where the filesystem is at fill or more, once a day, those past guaranteed_days who use
   more than their own limit are told their end, the lowest in priority first, only as
   many as bring it under fill once they are back within their limit;
4. the waiting are looked at in order of priority, never past the first who cannot start:
   one starts while a place is free and the filesystem, with all that the running
   increases may still write and all that this one may, stays at fill or under. What a
   person already uses is counted once. Where every place is taken, the lowest in priority
   past guaranteed_days is told their end, and the waiting one starts when it has passed.

Priority: the fewest days of increase in the last year first, then who asked first. A
request is never refused for want of room: it waits. One a person, running or waiting.

What a person must be told is kept in the document (events) until the bot says it told
them, so a message Slack did not take is sent by a later round.
Python 3.9 or newer, standard library only.
"""

from . import bot_serve, state
from .config import ConfigError
from .exits import CannotRun

DAY = 86400
YEAR = 365 * DAY
RULE_KEYS = {
    "factor": (int, float), "places": int, "guaranteed_days": int, "max_days": int, "notice_days": int,
    "fill": (int, float),
}  # fmt: skip
# Why an increase ends, as its record says it.
MAX, HANDOVER, FULL, RETURNED, LEFT = "max", "handover", "full", "returned", "left"
STARTED, ENDING, ENDED, WAITING = "started", "ending", "ended", "waiting"


# Refused's word for someone with no limit of their own there: a share of none is none.
NO_LIMIT = "no limit"


class Refused(CannotRun):
    """A request that may not be made; str() says why, as a fixed word the bot words."""


def check(settings, keys, filesystems, where):
    """The quota tool's "increase" SETTINGS, refused with ConfigError where a round could
    not run by them."""
    for name, table in ((None, keys), ("rule", RULE_KEYS)):
        part = settings if name is None else settings["rule"]
        for key, kind in table.items():
            if isinstance(part.get(key), bool) or not isinstance(part.get(key), kind):
                raise ConfigError(f"{where}: increase: {key} is missing or of the wrong type")
        if set(part) - set(table):
            raise ConfigError(
                f"{where}: increase: {', '.join(sorted(set(part) - set(table)))}: not a setting"
            )
    rule = settings["rule"]
    if settings["filesystem"] not in filesystems:
        raise ConfigError(f"{where}: increase: {settings['filesystem']} has no limits to raise")
    if not (0 < rule["fill"] <= 1 and rule["factor"] > 1 and rule["places"] > 0
            and 0 < rule["notice_days"] < rule["guaranteed_days"] < rule["max_days"]):  # fmt: skip
        raise ConfigError(
            f"{where}: increase: needs factor > 1, 0 < fill <= 1 and notice_days < guaranteed_days < max_days"
        )


def empty():
    return {"increases": [], "events": [], "seq": 0, "reclaimed": 0}


def running(doc):
    return [r for r in doc["increases"] if r["started"] and not r["ended"]]


def waiting(doc, now):
    """The waiting requests, the first to start first."""
    rows = [r for r in doc["increases"] if not r["started"] and not r["ended"]]
    return sorted(rows, key=lambda r: (days_held(doc, r["user"], now), r["asked"], r["user"]))


def days_held(doc, user, now):
    """How many days of the last year USER held an increase."""
    total = 0
    for r in doc["increases"]:
        if r["user"] == user and r["started"]:
            total += max(0, min(r["ended"] or now, now) - max(r["started"], now - YEAR))
    return total / DAY


def held(doc, now):
    """{user: {"bytes": added to their limit, "ends": when, 0 not told yet}} of the
    increases running at NOW."""
    return {r["user"]: {"bytes": r["amount"], "ends": r["ends"]}
            for r in running(doc) if not r["ends"] or now < r["ends"]}  # fmt: skip


def _event(doc, kind, record, now):
    doc["seq"] += 1
    doc["events"].append({"id": doc["seq"], "kind": kind, "at": int(now), **{
        k: record[k] for k in ("user", "amount", "reason", "asked", "started", "ends", "why")}})  # fmt: skip


def ask(doc, user, reason, now, disk):
    """USER's request, waiting from NOW; the round that follows starts it where it may."""
    if not disk["limits"].get(user):
        raise Refused(NO_LIMIT)
    if any(r["user"] == user and not r["ended"] for r in doc["increases"]):
        raise Refused("one already")
    if not reason.strip():
        raise Refused("no reason")
    # What it adds is known once it starts: a share of the person's own limit then.
    record = {"user": user, "amount": 0, "reason": " ".join(reason.split()), "asked": int(now),
              "started": 0, "ends": 0, "why": "", "ended": 0}  # fmt: skip
    doc["increases"].append(record)
    return record


def give_back(doc, user, now):
    """USER ends their own increase now, or withdraws their request."""
    for r in doc["increases"]:
        if r["user"] == user and not r["ended"]:
            if not r["started"]:
                doc["increases"].remove(r)
                return {**r, "why": RETURNED}
            r.update(ends=int(now), ended=int(now), why=RETURNED)
            return dict(r)
    raise Refused("none")


def _tell_end(doc, record, why, now, rule):
    record.update(ends=int(now + rule["notice_days"] * DAY), why=why)
    _event(doc, ENDING, record, now)


def _adds(record, disk, rule):
    """What RECORD adds to its person's own limit: what it was given, or would be now."""
    own = disk["limits"].get(record["user"], 0)
    return record["amount"] if record["started"] else int(own * (rule["factor"] - 1))


def _may_grow(record, disk, rule):
    """What RECORD's person may still write with the increase."""
    user = record["user"]
    return max(0, disk["limits"].get(user, 0) + _adds(record, disk, rule) - disk["people"].get(user, 0))


def _over(record, disk):
    """What RECORD's person must delete once the increase has ended."""
    return max(0, disk["people"].get(record["user"], 0) - disk["limits"].get(record["user"], 0))


def _givers(doc, now, rule):
    """The running increases past their guaranteed days that nobody told an end, the lowest
    in priority first."""
    rows = [r for r in running(doc) if not r["ends"] and now - r["started"] >= rule["guaranteed_days"] * DAY]
    return sorted(rows, key=lambda r: (-days_held(doc, r["user"], now), r["started"], r["user"]))


def advance(doc, now, rule, disk):
    """DOC after one round at NOW; its new events are in doc["events"]."""
    for r in list(doc["increases"]):
        if not r["ended"] and not disk["limits"].get(r["user"]):  # left, or no limit any more
            if r["started"]:
                r.update(ends=int(now), ended=int(now), why=LEFT)
            else:
                doc["increases"].remove(r)
    for r in running(doc):
        if r["ends"] and r["ends"] <= now:
            r["ended"] = r["ends"]
            _event(doc, ENDED, r, now)
    for r in running(doc):
        if not r["ends"] and now >= r["started"] + (rule["max_days"] - rule["notice_days"]) * DAY:
            _tell_end(doc, r, MAX, now, rule)
    room = rule["fill"] * disk["size"]
    if disk["used"] >= room and now - doc["reclaimed"] >= DAY:
        doc["reclaimed"] = int(now)
        excess = disk["used"] - room - sum(_over(r, disk) for r in running(doc) if r["ends"])
        for r in _givers(doc, now, rule):
            if excess < 0:
                break
            if _over(r, disk):
                _tell_end(doc, r, FULL, now, rule)
                excess -= _over(r, disk)
    _start_waiting(doc, now, rule, disk, room)
    _forget(doc, now)
    return doc


def _start_waiting(doc, now, rule, disk, room):
    leaving = sum(1 for r in running(doc) if r["ends"])  # each frees one place for one who waits
    for r in waiting(doc, now):
        now_running = running(doc)
        staying = [x for x in now_running if not x["ends"]]

        def fits(others, r=r):
            return disk["used"] + sum(_may_grow(x, disk, rule) for x in [*others, r]) <= room

        if len(now_running) < rule["places"] and fits(now_running) and disk["used"] < room:
            r.update(amount=_adds(r, disk, rule), started=int(now))
            _event(doc, STARTED, r, now)
            continue
        if not r.get("told"):
            r["told"] = int(now)
            _event(doc, WAITING, r, now)
        if len(now_running) >= rule["places"] and not leaving:
            givers = _givers(doc, now, rule)
            if givers and fits([x for x in staying if x is not givers[0]]):
                _tell_end(doc, givers[0], HANDOVER, now, rule)
        return


def _forget(doc, now):
    """Without the increases that ended more than a year ago: no priority counts them."""
    doc["increases"] = [r for r in doc["increases"] if not r["ended"] or r["ended"] > now - YEAR]


def told(doc, ids):
    """DOC without the events IDS, which the bot told."""
    doc["events"] = [e for e in doc["events"] if e["id"] not in set(ids)]


def listing(doc, now, rule, disk):
    """What the bot shows: the rule, who holds one, who waits (first to start first), and
    the events nobody was told yet, each with the person's own limit."""
    keys = ("user", "amount", "reason", "asked", "started", "ends", "why")

    def row(r, *more):
        return {**{k: r[k] for k in (*keys, *more)}, "limit": disk["limits"].get(r["user"], 0)}

    return {
        "rule": rule,
        "running": [row(r) for r in sorted(running(doc), key=lambda r: r["started"])],
        "waiting": [row(r) for r in waiting(doc, now)],
        "events": [row(e, "id", "kind", "at") for e in doc["events"]],
    }


# The bot's requests: list; ask LOGIN REASON; back LOGIN; told ID...
MOST = 100  # the most events one request marks told
ARITY = {"list": (0,), "ask": (2,), "back": (1,), "told": range(1, MOST + 1)}


def serve(cfg, original, now, disk):
    """The JSON answer to the request ORIGINAL. DISK() reads what the filesystem has; a round
    follows every request, so an asker learns at once whether theirs started."""
    words = bot_serve.request(original, ARITY)
    rule, path = cfg["rule"], cfg["state"]
    with state.locked(path, empty(), who="disk-quota") as doc:
        has = disk()
        if words[0] == "ask":
            ask(doc, words[1], words[2], now, has)
        elif words[0] == "back":
            give_back(doc, words[1], now)
        elif words[0] == "told":
            told(doc, [int(w) for w in words[1:]])
        advance(doc, now, rule, has)
        return listing(doc, now, rule, has)
