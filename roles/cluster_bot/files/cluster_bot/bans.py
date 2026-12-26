"""Unban requests as a feature of the request engine (cluster_bot.requests): someone
whose address fail2ban banned asks, an administrator approves (bans are for good, so a
person always looks), and the ban is lifted on every host that holds it.

    feature = UnbanFeature({host: Remote(..., SERVICE)}, command)
    feature.where(ip) -> {host: [ban, ...]} where IP is banned now
    round_(feature, slack, channel, path)   one round of the ban watch, its record at PATH
    watch(feature, slack, channel, seen)    the same with the record in memory

Where the cluster shares its bans (the config's bans share, cluster_bot_share_bans), each
round passes every host's on to the others (share): an address that failed on one host is
out everywhere, however many hosts there are, and each keeps the bans it has while this one
is down. Elsewhere each host keeps its own. Then it keeps the administrators' ban list (show: a
pinned message with the numbers and a canvas with every ban), a notice: it is no part of the
bans, which are shared whether or not Slack answers. The rounds run in a timer of their
own (cluster_bot.rounds, cluster-bot-bans.service), not in the Socket Mode bot.

    python -m cluster_bot.bans CONFIG ADDRESS     lift ADDRESS's ban on every host now, as an
                                                  approved request does (sudo cluster-bot unban)

Each host runs cluster_tools.bans for SERVICE: list, unban IP, ban IP...
req: user, ip (as address() writes it), reason.
"""

import ipaddress
import sys
import time

from cluster_tools.bans import BLOCKLIST  # the cluster's library (PYTHONPATH)
from cluster_tools.site import host_key  # the cluster's library (PYTHONPATH)
from cluster_tools.slack import (  # the cluster's library (PYTHONPATH)
    Error,
    append,
    canvas_link,
    channel_id,
    keep,
)

from cluster_tools import dates, state

from . import bans_blocks, canvases
from .requests import Failed, Feature, Refused

# Each banning host's service for the bot (roles/fail2ban offers it by this name).
SERVICE = "bans"
# The ban list's key among the messages the bot keeps (cluster_tools.slack.keep).
LIST = "bans"
# What a round's changes are recorded as under the list (cluster_tools.slack.append),
# with the round's time.
CHANGES = "ban-changes"


def address(text):
    """TEXT as an IP address (v4 or v6), or None."""
    try:
        return str(ipaddress.ip_address((text or "").strip()))
    except ValueError:
        return None


class UnbanFeature(Feature):
    def __init__(self, hosts, command, shared=True):
        """HOSTS {name: Remote}; COMMAND the bot's slash command, which the ban list names
        to ask for an unban with, "" where the bot answers nobody; SHARED whether a ban on
        one host is made on every one."""
        self.hosts, self.command, self.shared = hosts, command, shared

    def survey(self):
        """Every host's bans now: ({host: [ban, ...]}, {host: the Failed it could not be
        read for})."""
        found, errors = {}, {}
        for name, run in sorted(self.hosts.items(), key=lambda r: host_key(r[0])):
            try:
                found[name] = run("list")
            except Failed as e:
                errors[name] = e
        return found, errors

    def where(self, ip):
        """The hosts that ban IP now, with their bans; Failed when none could be asked."""
        found, errors = self.survey()
        if errors and not found:
            raise Failed(f"could not read the bans ({bans_blocks.by_reason(errors)})")
        return {h: hits for h, bans in found.items() if (hits := [b for b in bans if b["ip"] == ip])}

    def decide(self, req):
        ip = address(req["ip"])
        if ip is None:
            raise Refused(f"IP 주소 형식이 아닙니다: {req['ip']}")
        found = self.where(ip)
        if not found:
            raise Refused(f"차단되지 않은 IP 주소입니다: {ip}")
        since = min(b["since"] for bans in found.values() for b in bans)
        return (
            "admin",
            f"{bans_blocks.hosts_text(found)}, {since}부터 차단"
            + (
                ", 관리자 지정 차단 목록"
                if any(b["jail"] == BLOCKLIST for bans in found.values() for b in bans)
                else ""
            ),
        )

    def apply(self, req):
        lifted, errors = [], {}
        for name, run in sorted(self.hosts.items(), key=lambda r: host_key(r[0])):
            try:
                if run("unban", req["ip"])["unbanned"]:
                    lifted.append(name)
            except Failed as e:
                errors[name] = e
        if errors:
            raise Failed(f"could not lift every ban of {req['ip']} ({bans_blocks.by_reason(errors)})")
        where = f" ({bans_blocks.hosts_text(lifted)})" if lifted else ""
        return f"차단 해제 완료: {req['ip']}{where}.", {"hosts": lifted}

    def describe(self, req):
        return f"IP {req['ip']} 차단 해제 ({req.get('reason') or '사유 없음'})"

    def describe_en(self, req):
        return (
            f"unban IP {req['ip']} ("
            + (f"reason: {req['reason']}" if req.get("reason") else "no reason given")
            + ")"
        )


def made(found):
    """FOUND ({host: [ban, ...]}) without the bans the site declares (BLOCKLIST): what the
    hosts banned themselves, to pass on and to tell. A declared one is on every host by
    its configuration and is no news."""
    return {h: [b for b in bans if b["jail"] != BLOCKLIST] for h, bans in found.items()}


def _old_list(message):
    """A ban list from before the lists were marked (cluster_tools.slack.keep)."""
    text = message.get("text") or ""
    return text.startswith("현재 차단된 주소") or text == "차단 목록을 읽지 못했습니다"


# The most addresses one request to a host bans (cluster_tools.bans MOST).
MOST = 100


def share(feature, found, seen, log):
    """Ban on every host read what any of them bans (FOUND, {host: [ban, ...]}), each
    address once a host: SEEN["known"] ({host: [address, ...]}) holds what a host banned
    itself or was passed, so one lifted there by hand, or over by its ban time, stays
    lifted there; SEEN["shared"] what it was passed. An address no host bans any more is
    forgotten: banned anew, it is passed on anew. A host that does not take them is asked
    again in the next round. SEEN is updated after each request a host took, so a failure
    raised after it never loses what that host was given. The hosts that did not take
    their bans: {host: Failed}. Nothing where the hosts keep their own bans
    (feature.shared): what was passed before stays, and is no copy any more."""
    if not feature.shared:
        seen.pop("known", None)
        seen.pop("shared", None)
        return {}
    union = {b["ip"] for bans in made(found).values() for b in bans}
    # Of a host not read this time the bans are not known: nothing is forgotten then.
    whole = len(found) == len(feature.hosts)
    known, shared = seen.setdefault("known", {}), seen.setdefault("shared", {})
    refused = {}
    for host, bans in sorted(found.items(), key=lambda r: host_key(r[0])):
        had = set(known.get(host, ())) | {b["ip"] for b in bans}
        copies = set(shared.get(host, ()))
        if whole:
            had, copies = had & union, copies & union
        known[host], shared[host] = sorted(had), sorted(copies)
        missing = sorted(union - had)
        for i in range(0, len(missing), MOST):
            part = missing[i : i + MOST]
            try:
                feature.hosts[host]("ban", *part)
            except Failed as e:
                log(f"{host} did not take {len(part)} bans: {e}")
                refused[host] = e
                break
            had, copies = had | set(part), copies | set(part)
            known[host], shared[host] = sorted(had), sorted(copies)
    return refused


def origins(bans, shared):
    """BANS ({key: ban}) without the copies share() made, while the ban each copies is
    there: an address is listed once, where it failed."""
    own = {b["ip"] for b in bans.values() if b["ip"] not in shared.get(b["host"], ())}
    return {k: b for k, b in bans.items() if b["ip"] not in own or b["ip"] not in shared.get(b["host"], ())}


def declared(found):
    """{address: [day, note]} of the bans the site declares (BLOCKLIST) on the hosts of FOUND
    ({host: [ban, ...]}): the same list on each, by its configuration."""
    return {
        b["ip"]: [b["since"], b.get("note", "")]
        for _, bans in sorted(found.items(), key=lambda r: host_key(r[0]))
        for b in bans
        if b["jail"] == BLOCKLIST
    }


def _log(line):
    print(f"cluster-bot: ban watch: {line}", file=sys.stderr)


def round_(feature, slack, channel, path, log=None):
    """One round of the ban watch with its record at PATH (cluster_bot.state): the bans
    shared (share), written by themselves, then the list (show), best effort. What each
    host was given is written even when the round fails after it (state.locked partial,
    raised then), never lost to the list: lost, a ban lifted by hand on one host was made
    there again. The list failing in any way is logged and its changes told again next
    round. The round's failures, {host: Failed} of the hosts not read or that did not take
    their bans, and whether the list was kept."""
    log = log or _log
    with state.locked(path, {}, partial=True) as seen:
        found, errors = feature.survey()
        refused = share(feature, found, seen, log)
    try:
        with state.locked(path, {}) as seen:
            kept = show(feature, found, errors, slack, channel, seen, log)
    except Exception as e:  # noqa: BLE001 - the list is a notice: it never fails the round's bans
        log(f"the list was not kept: {type(e).__name__}: {e}")
        kept = False
    return {**errors, **refused}, kept


def watch(feature, slack, channel, seen, log=None):
    """round_ with SEEN in memory: share, then show; what round_ returns."""
    log = log or _log
    found, errors = feature.survey()
    refused = share(feature, found, seen, log)
    kept = show(feature, found, errors, slack, channel, seen, log)
    return {**errors, **refused}, kept


def show(feature, found, errors, slack, channel, seen, log):
    """The ban list in CHANNEL through SLACK (cluster_tools.slack.Slack), from the bans
    FOUND ({host: [ban, ...]}) and the hosts not read (ERRORS, {host: Failed}); whether all of
    it was kept. The bans now are one message kept up to date (cluster_tools.slack.keep: found
    in the channel, never posted twice, pinned): how many and the newest
    (bans_blocks.ban_list); every one is in a canvas, a tab of the channel (_canvas); and the
    bans new since the last round, and those gone since, are appended to the message's thread
    as records (cluster_tools.slack.append), mentioning no one (a ban needs nobody to act, an
    unban comes as a request to approve): the body the latest, the thread every change. A
    round whose message or changes could not be posted records nothing, so the next tells the
    same changes again. SEEN ({"bans": {key: ban}, "declared": the site's (declared()),
    "list" and "canvas": the kept records, "read_at": {host: when it was last read}}, the
    caller keeps it) is updated. A host's first read only learns what it bans already: nothing
    of it is new then, whether that is the watch's first round or the first since the host
    could be reached (a round that read no host learned nothing, so the next one told every
    ban as new). A host that cannot be read keeps the bans it had, on the list as last seen,
    with when that was; why is the alert's to say (cluster_bot.rounds)."""
    before = seen.get("bans", {})
    # A record from before "read_at": the hosts it names in "read" were read, when is not known.
    read_at = dict.fromkeys(seen.pop("read", {b["host"] for b in before.values()}), "an earlier look")
    read_at.update(seen.get("read_at", {}))
    now = {f"{h} {b['jail']} {b['ip']}": {**b, "host": h} for h, bans in made(found).items() for b in bans}
    now.update({k: b for k, b in before.items() if b["host"] in errors})
    now = origins(now, seen.get("shared", {}))
    new = sorted(
        (k for k in set(now) - set(before) if now[k]["host"] in read_at), key=lambda k: now[k]["since"]
    )
    # A host that cannot be read keeps its bans in NOW: what is gone was read gone.
    lifted = sorted(set(before) - set(now), key=lambda k: before[k]["since"])
    read_at.update(dict.fromkeys(found, dates.minute(time.time())))
    seen["read_at"] = {h: at for h, at in read_at.items() if h in feature.hosts}
    if found:  # every host has the site's bans: any one read tells them all
        seen["declared"] = declared(found)
    changes = [*(bans_blocks.new_bans([now[k] for k in new]) if new else []),
               *(bans_blocks.lifted_bans([before[k] for k in lifted]) if lifted else [])]  # fmt: skip
    bans, of_site = list(now.values()), seen.get("declared", {})
    unread = {h: read_at.get(h, "") for h in errors}
    link, listed_all = "", True
    try:
        seen["canvas"] = _canvas(feature, slack, channel, bans, of_site, unread, seen.get("canvas"), log)
        link = canvas_link(slack, seen["canvas"]["id"])
    except Error as e:  # the message stands without it; the next round tries again
        log(f"the list's canvas was not kept: {e}")
        listed_all = False
    card = bans_blocks.ban_list(bans, of_site, unread, link)
    try:
        listed = seen["list"] = keep(
            slack, channel, LIST, card, record=seen.get("list"), legacy=_old_list, pin=True, log=log
        )
        if changes:
            append(slack, listed["channel"], listed["ts"], changes, f"{CHANGES} {int(time.time())}")
    except Error as e:  # nothing recorded: the next round tells the same changes again
        log(f"the list or its changes were not posted: {e}")
        return False
    seen["bans"] = now
    return listed_all


def _canvas(feature, slack, channel, bans, of_site, unread, held, log):
    """Every ban as the canvas bans_blocks.LIST_TITLE of CHANNEL (canvases.keep), edited
    only when it says something else; its record."""
    cid = channel_id(slack, channel)
    return canvases.keep(
        slack,
        cid,
        lambda: slack.call("conversations.info", channel=cid)["channel"],
        held,
        bans_blocks.LIST_TITLE,
        bans_blocks.canvas(bans, of_site, unread, feature.shared),
        dates.day(time.time()),
        lambda line: log(f"{bans_blocks.LIST_TITLE}: {line}"),
        main=False,
    )


def main(argv=None):
    """USAGE: ADDRESS's ban lifted on every banning host, for an administrator at the host,
    where nobody asks in Slack or it does not answer. The exit status."""
    argv = sys.argv[1:] if argv is None else argv
    ip = address(argv[1]) if len(argv) == 2 else None
    if ip is None:
        print("usage: cluster-bot unban ADDRESS (an IP address)", file=sys.stderr)
        return 2
    from .rounds import ban_feature, load  # which imports this module

    feature = ban_feature(load(argv[0]))
    try:
        found = feature.where(ip)
        if not found:
            print(f"{ip} is banned on no host")
            return 0
        lifted = feature.apply({"ip": ip})[1]["hosts"]
    except Failed as e:
        print(f"cluster-bot unban: {e}", file=sys.stderr)
        return 1
    print(f"{ip}: ban lifted on {bans_blocks.hosts_text(lifted)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
