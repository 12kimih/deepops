"""Temporary larger disk limits as a feature of the request engine (cluster_bot.requests),
and their round: who is told what, and the list everyone reads.

    feature = QuotaFeature(Remote(quota host, ..., SERVICE), filesystem)
    round_(feature, slack, channel, seen, say)   one round: its failures

Someone asks (/<cluster> quota: why), and the rule decides alone, no administrator: the
quota host's service (cluster_tools.quota_increase, offered by roles/disk_quota) starts the
increase or lets it wait, tells an end to who must give theirs back, and ends it. The bot
only passes requests on and tells what the service says happened (its events), each until
one round told it. req: user, reason, op (ask, back).

The list in the status channel holds everyone's reason: one message kept up to date
(cluster_tools.slack.keep), every change a line in its thread.
"""

import time

from cluster_tools.quota_increase import MOST, NO_LIMIT  # the cluster's library (PYTHONPATH)
from cluster_tools.slack import Error, NotDelivered, append, keep  # the cluster's library (PYTHONPATH)

from . import quota_blocks
from .requests import Failed, Feature, Refused

# The quota host's service for the bot (roles/disk_quota offers it by this name).
SERVICE = "quota-increase"
# The list's key among the messages the bot keeps, and its changes' under it.
LIST, CHANGES = "quota-increases", "quota-increase-changes"
# The longest reason the form takes (a line of the list).
REASON = 200


class QuotaFeature(Feature):
    def __init__(self, run, filesystem):
        self.run, self.filesystem = run, filesystem

    def of(self, user):
        """(USER's increase or request, or None; what the service listed)."""
        now = self.run("list")
        return next((r for r in now["running"] + now["waiting"] if r["user"] == user), None), now

    def decide(self, req):
        mine, _ = self.of(req["user"])
        if req["op"] == "back" and not mine:
            raise Refused("사용 중이거나 대기 중인 임시 증량이 없습니다")
        if req["op"] == "ask" and mine:
            raise Refused("임시 증량을 이미 사용 중이거나 대기 중입니다")
        return "auto", ""

    def apply(self, req):
        user = req["user"]
        if req["op"] == "back":
            self.run("back", user)
            return f"{self.filesystem} 임시 증량 반납 완료.", {}
        try:
            now = self.run("ask", user, req["reason"])
        except Failed as e:
            if str(e) == NO_LIMIT:
                raise Refused(f"{self.filesystem}에 늘릴 개인 한도가 없습니다") from None
            raise
        # The answer to the request tells its own events: no second DM of the round.
        mine = [e for e in now["events"] if e["user"] == user]
        if mine:
            self.run("told", *(e["id"] for e in mine))
        for r in now["running"]:
            if r["user"] == user:
                return quota_blocks.started(self.filesystem, r, now["rule"]), {}
        place = next((i for i, r in enumerate(now["waiting"], 1) if r["user"] == user), 0)
        if not place:
            raise Failed(f"the increase of {user} was not recorded")
        return quota_blocks.waiting(self.filesystem, place), {}

    def describe(self, req):
        if req["op"] == "back":
            return f"{self.filesystem} 임시 증량 반납"
        return f"{self.filesystem} 임시 증량 ({req['reason']})"

    def describe_en(self, req):
        if req["op"] == "back":
            return f"give back the temporary {self.filesystem} quota"
        return f"temporary {self.filesystem} quota ({req['reason']})"


def _state(row):
    return ("ending" if row["ends"] else "running") if row["started"] else "waiting"


def round_(feature, slack, channel, seen, say, now=None):
    """One round: SAY(login, text) each event the service has, forgotten there once said or
    when the person cannot be reached at all (NotDelivered), MOST at a time, so a round cut
    short tells few of them again; then the list in CHANNEL and
    its changes since the last round (SEEN, the caller keeps it). The failures, one line
    each; a failure to read the service is raised."""
    now = time.time() if now is None else now
    listed, failures, told = feature.run("list"), [], []
    for event in listed["events"]:
        if len(told) == MOST:
            feature.run("told", *told)
            told = []
        text = quota_blocks.event(feature.filesystem, event, listed)
        try:
            say(event["user"], text)
        except NotDelivered:
            pass
        except Error as e:
            failures.append(f"{event['user']} was not told ({event['kind']}): {e}")
            continue
        told.append(event["id"])
    if told:
        listed = feature.run("told", *told)
    rows = {
        f"{r['user']} {r['asked']}": {**r, "state": _state(r)} for r in listed["running"] + listed["waiting"]
    }
    before = seen.get("rows", {})
    changes = quota_blocks.changes(before, rows)
    if not rows and not seen.get("list"):
        return failures  # nobody ever asked: no list of nothing
    try:
        seen["list"] = keep(
            slack, channel, LIST, quota_blocks.card(feature.filesystem, listed), None, seen.get("list")
        )
        if changes:
            append(slack, seen["list"]["channel"], seen["list"]["ts"], changes, f"{CHANGES} {int(now)}")
    except Error as e:  # nothing recorded: the next round tells the same changes again
        return [*failures, f"the list or its changes were not posted: {e}"]
    seen["rows"] = rows
    return failures
