"""rounds: the bot's rounds that act on the cluster or keep its channels, each run by a
timer of its own (roles/cluster_bot: cluster-bot-<round>), never inside the Socket Mode
bot (cluster_bot.app): a token Slack refuses, Slack unreachable at its start or its
libraries missing stop the bot, never a ban passed on or an unused entry removed; and a
cluster that tells nobody runs them with no Socket Mode bot at all.

    python -m cluster_bot.rounds CONFIG ROUND
    python -m cluster_bot.rounds CONFIG --keep ROUND...

ROUND is one of

  bans          every banning host's bans passed on to the others, then the
                administrators' ban list (cluster_bot.bans.round_)
  shared-data   the shared data's round: whose download ended, the cleanup's notices
                and removals (cluster_bot.data.watch)
  quota-increases
                who the temporary larger disk limits' rule started, told an end or
                ended is told, and the list kept (cluster_bot.quota.round_)
  docs-notices  the announcement channel made what the docs site's notices.json says
                (cluster_bot.notices.round_)
  channel-guides
                each channel's purpose, topic, canvas and bookmarks made what the docs
                site's channels.json says (cluster_bot.channels.round_)

CONFIG is the bot's (roles/cluster_bot); a round with no host to act on (no bans hosts,
no data host, no docs site) does nothing and succeeds. None needs Socket Mode, nor asks
Slack anything first: the bot token, read when it can be, sends the notices (a requester's
DM, the administrators' channel), each best effort; where the cluster tells nobody
(notify_medium none, cluster_bot.sender.tells) no requester's DM is sent at all. One not delivered is logged and
counted (cluster_tools.slack.DmCounts: slack_dm_messages_total{result="failed"}), and
the action goes ahead: a removal follows a notice tried (cluster_bot.data).

The config's rounds {metrics} (a textfile in node_exporter_unprivileged_dir) gets

  cluster_bot_round_last_success_timestamp_seconds{round}

written only when the round did all it had to: the bans passed between the hosts read, each
removal due done. A banning host that is not read fails nothing while another is: one that
is off is HostDown's to tell, one that keeps the bot out has

  cluster_bot_host_refused{round, target, reason}   1 for each, until a round reads it

and an alert of its own by it (ClusterBotHostRefused); either gets the bans once it is back.
The ban list has a last success beside its round's, as "ban-list". The bot's own rounds (cluster_bot.app every: reminders, notices)
write theirs there too, each that raised nothing. Its staleness alert (roles/prometheus
rules cluster-bot.yml) is what says a round stopped. Exit 0 then, 1 when the round
failed (each failure a line), 2 for a config it cannot use. The two that read the docs
site (KEPT_BY_AGE) exit 0 all the same, their failure a line and no success: the way to a
site on the internet fails for a moment now and then, and a failed unit is told within
minutes; such a round is watched from its first run (begun). --forget drops the last
success (and refusals) of each ROUND that runs here no more (the deploy names them), which its
staleness alert would go by for good.

A SIGTERM (systemctl stop, or the unit's TimeoutStartSec) ends the round as Stopped: the
records already record what was done (state.locked partial), no success is written, and
the program then ends by the SIGTERM itself, which the unit counts as a clean end
(SuccessExitStatus=SIGTERM). Python's own end on a SIGTERM wrote no record at all: a ban
passed to a host was forgotten, and made there again after it was lifted by hand.
"""

import os
import signal
import sys
import time
from datetime import date

from cluster_tools import (
    config,
    dates,
    files,
    rich,
    state,
)  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.files import count_in_textfile, read_textfile
from cluster_tools.notices import SLACK
from cluster_tools.notices import channel as notice_channel
from cluster_tools.prom import key, parse
from cluster_tools.site import host_key
from cluster_tools.slack import DailyLog, mentioning, pages

from . import bans, channels, data_blocks, quota, remove
from . import notices as docs_notices
from .bans import SERVICE as BANS
from .bans import UnbanFeature
from .data import SERVICE as SHARED_DATA
from .data import DataFeature
from .data import watch as data_watch
from .remote import Remote, Unreachable
from .requests import Failed
from .sender import messenger, tells

METRIC = "cluster_bot_round_last_success_timestamp_seconds"
# A host that answered the round and kept the bot out, or could not do what it was asked: 1 for
# each, by why (ClusterBotHostRefused). One that is off is HostDown's to tell.
REFUSED = "cluster_bot_host_refused"
# The ban list's own success beside its round's: the bans are shared whether or not it is kept.
LIST = "ban-list"
# The keys the rounds read, with their types (cluster_tools.config's way); the bot's own
# (cluster_bot.app CONFIG_KEYS) are more, none of them needed here.
CONFIG_KEYS = {
    "bot_token_file": str, "channels": dict, "command": str, "members": dict, "admin_mention": str,
    "dm_log": dict, "ssh": dict, "bans": dict, "rounds": dict,
}  # fmt: skip


class Stopped(BaseException):
    """A SIGTERM during a round. Not an Exception: the rounds' handlers of one message's
    or one host's failure never take a stop for one and carry on."""


def _stop(signum, frame):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)  # a second one cannot cut the record short
    raise Stopped


def load(path):
    """The bot's config for a round, with its bot token, or "" when the token cannot be
    read (said): the round still acts, and tells nobody. ConfigError when it cannot be
    used."""
    cfg = config.read(path)
    for name, kind in CONFIG_KEYS.items():
        if not isinstance(cfg.get(name), kind):
            raise config.ConfigError(f"{path}: {name} is missing or not a {kind.__name__}")
    notice_channel(cfg.get("notify_medium", SLACK), "notify_medium", path)  # read by tells()
    # Where the state documents live: the database the failover hosts share, once the role
    # names one (cluster_tools.state).
    try:
        state.configure(cfg.get("state"))
    except config.ConfigError as e:
        raise config.ConfigError(f"{path}: state: {e}") from None
    try:
        with open(cfg["bot_token_file"]) as f:
            cfg["bot_token"] = f.read().strip()
    except OSError as e:
        print(
            f"cluster-bot rounds: the bot token cannot be read ({e.strerror}): no notice goes",
            file=sys.stderr,
        )
        cfg["bot_token"] = ""
    return cfg


def remote(cfg, host, service):
    ssh = cfg["ssh"]
    return Remote(host, ssh["key"], ssh["user"], ssh["known_hosts"], service)


def ban_feature(cfg):
    """Every banning host's bans, through its service, shared as the config says."""
    hosts = {name: remote(cfg, address, BANS) for name, address in cfg["bans"]["hosts"].items()}
    return UnbanFeature(hosts, cfg["command"], shared=cfg["bans"].get("share", True))


def bans_round(cfg, dms):
    """The ban watch's round; its failures, one line each. While any host answers, one that
    does not is no failure of the round: it is said here, and one that keeps the bot out has
    an alert of its own (REFUSED), which names it, why and what to do, where a failed unit
    named neither. With none answering the bot's own way out is the fault: the round fails."""
    hosts, metrics = cfg["bans"]["hosts"], cfg["rounds"]["metrics"]
    if not hosts:
        return []
    begun(metrics, LIST)
    feature = ban_feature(cfg)
    errors, kept = bans.round_(feature, dms, cfg["channels"]["admin"], cfg["bans"]["seen"])
    if kept:
        succeeded(metrics, LIST)
    refused(metrics, "bans", {h: e for h, e in errors.items() if not isinstance(e, Unreachable)})
    said = [f"{host}: {e}" for host, e in sorted(errors.items(), key=lambda r: host_key(r[0]))]
    if len(errors) == len(hosts):
        return said
    for line in said:
        print(f"cluster-bot bans: {line}, its bans wait", file=sys.stderr)
    return []


def data_rounds(dms, data, cfg, slack_of):
    """The shared data's round (cluster_bot.data.watch) as a function: its channel
    messages and its DMs, logged, through DMS (cluster_tools.slack.Slack); it returns the
    round's failures. Its record (cfg data seen) keeps what was done even when the round
    fails after it (state.locked partial)."""
    settings, channels = cfg["data"], cfg["channels"]
    stale, grace = settings["stale_days"], settings["grace_days"]
    told = tells(cfg)

    def say(event, key, entry, removal=0, error="", untold=False):
        login = entry.get("requester")
        # Nobody is told (tells): the requester's DMs go unsent, the administrators' lines not.
        path, who = f"{data.root}/{key}", slack_of(login) if told else None
        if event in ("done", "failed") and who:
            dms.dm(who, data_blocks.ended(event, path, entry), kind=f"data-{event}", login=login)
        elif event == "notice":
            # A requester not linked to Slack raises NotDelivered (Slack.dm): the notice
            # is recorded as tried and as missed (data.watch).
            text, blocks = data_blocks.notice_dm(path, stale, removal)
            dms.dm(who or "", text, blocks, kind="data-unused", login=login)
        elif event == "would_remove":
            line = data_blocks.would_remove_admin(path, stale, grace)
            DailyLog(channels["admin"], data_blocks.WOULD_LOG, data_blocks.WOULD_LOGGED).record(
                dms, pages(line, rich.blocks(line))
            )
        elif event == "kept_untold":
            line = data_blocks.kept_untold_admin(path, stale, grace)
            DailyLog(channels["admin"], data_blocks.LOG, data_blocks.LOGGED).record(
                dms, pages(line, rich.blocks(line))
            )
        elif event == "removed":  # done: the requester's DM and the log, neither stops the other
            failed = None
            if who:
                try:
                    dms.dm(who, data_blocks.removed(path, stale, grace), kind="data-removed", login=login)
                except Exception as e:  # noqa: BLE001 - raised after the log line is written
                    failed = e
            line = data_blocks.removed_admin(path, stale, grace, untold)
            DailyLog(channels["admin"], data_blocks.LOG, data_blocks.LOGGED).record(
                dms, pages(line, rich.blocks(line))
            )
            if failed is not None:
                raise failed
        elif event == "failed_removal":
            text, blocks = mentioning(cfg["admin_mention"], data_blocks.failed_removal_admin(path, error), [])
            dms.post(channels["admin"], text, blocks, cls="action", key=f"data not removed {key} {error}")

    def round_():
        with state.locked(settings["seen"], {}, partial=True) as seen:
            return data_watch(data, seen, time.time(), stale, grace, say, tells=told,
                              requires_notice=settings.get("requires_notice", True))  # fmt: skip

    return round_


def data_round(cfg, dms):
    """The shared data's round; its failures, one line each."""
    settings = cfg.get("data") or {}
    if not settings.get("host"):
        return []
    data = DataFeature(remote(cfg, settings["host"], SHARED_DATA), settings["kinds"], settings["root"])
    try:
        return data_rounds(dms, data, cfg, {u: s for s, u in cfg["members"].items()}.get)()
    except Failed as e:  # the service could not be read: nothing judged
        return [f"the shared data could not be listed: {e}"]


def quota_round(cfg, dms):
    """The temporary disk limits' round; its failures, one line each."""
    settings = cfg.get("quota") or {}
    if not settings.get("host"):
        return []
    feature = quota.QuotaFeature(remote(cfg, settings["host"], quota.SERVICE), settings["filesystem"])
    slack_of, told = {u: s for s, u in cfg["members"].items()}.get, tells(cfg)

    def say(login, text):
        # Nobody is told (tells), or not linked to Slack: the list still names them.
        if told:
            dms.dm(slack_of(login) or "", text, kind="quota-increase", login=login)

    try:
        with state.locked(settings["seen"], {}, partial=True) as seen:
            return quota.round_(feature, dms, settings["channel"], seen, say)
    except Failed as e:
        return [f"the increases could not be read: {e}"]


def docs_notices_round(cfg, dms):
    """The announcement channel's round; it raises what failed."""
    docs = cfg.get("notices") or {}
    if docs.get("url") and docs.get("channel"):
        docs_notices.round_(
            lambda: docs_notices.fetch_json(docs["url"]),
            dms,
            docs["channel"],
            docs["seen"],
            docs["pinned"],
            dates.day(date.today()),
            lambda line: print(f"cluster-bot docs-notices: {line}", file=sys.stderr),
            remove.log(cfg["channels"]["admin"]),
            mention=docs.get("mention", ""),
        )
    return []


def guides_round(cfg, dms):
    """The channels' guides' round; it raises what failed."""
    kept = cfg.get("guides") or {}
    if kept.get("url"):
        channels.round_(
            lambda: docs_notices.fetch_json(kept["url"]),
            dms,
            kept["channels"],
            kept["state"],
            dates.day(date.today()),
            lambda line: print(f"cluster-bot channel-guides: {line}", file=sys.stderr),
            channels.service_urls(cfg.get("connect") or {}),
            kept.get("ids"),
        )
    return []


ROUNDS = {
    "bans": bans_round,
    "shared-data": data_round,
    "quota-increases": quota_round,
    "docs-notices": docs_notices_round,
    "channel-guides": guides_round,
}
# The rounds whose failure is told by their last success's age alone (the module).
KEPT_BY_AGE = ("docs-notices", "channel-guides")
USAGE = f"usage: python -m cluster_bot.rounds CONFIG {'|'.join(ROUNDS)} | CONFIG --keep ROUND..."


def succeeded(textfile, name, now=None):
    """Round NAME's last success, now, in TEXTFILE (the other rounds' kept)."""
    count_in_textfile(textfile, put={key(METRIC, round=name): int(time.time() if now is None else now)})


def begun(textfile, name, now=None):
    """Round NAME starts being watched now, where TEXTFILE knows no success of it yet: one
    that never succeeded had no figure, so no alert said it had stopped. For the bot's own
    rounds and those KEPT_BY_AGE: any other round of a timer fails its unit, which is told."""
    count_in_textfile(textfile, first={key(METRIC, round=name): int(time.time() if now is None else now)})


def _said(textfile):
    """{each key TEXTFILE has of a round: the round's name}."""
    return {k: dict(k[1])["round"] for k in parse(read_textfile(textfile)) if k[0] in (METRIC, REFUSED)}


def refused(textfile, name, errors):
    """The hosts that refused the round NAME this time (ERRORS {host: Failed}) in TEXTFILE,
    in the place of the last time's. Why is one of few words: a failure nobody foresaw (no
    fix) carries text that may differ each time, and its alert would start anew with it."""
    now = {
        key(REFUSED, round=name, target=host, reason=str(e) if e.fix else "a request to it failed"): 1
        for host, e in errors.items()
    }
    count_in_textfile(
        textfile,
        put=now,
        drop=[k for k, of in _said(textfile).items() if k[0] == REFUSED and of == name and k not in now],
    )


def keep(textfile, names):
    """What TEXTFILE says of any round but NAMES, those that run here, taken out: its last
    success and the hosts that refused it; the ban list's go with the bans'. By the rounds
    that run, not by a list of those that stopped: one given a new name was on no such list,
    and its old name alerted for good (2026-12-28). The rounds that were there."""
    names = {*names, *([LIST] if "bans" in names else [])}
    gone = {k: of for k, of in _said(textfile).items() if of not in names}
    count_in_textfile(textfile, drop=list(gone))
    return sorted(set(gone.values()) - {LIST})


def run(name, cfg, dms, now=None):
    """Round NAME once; its last success (cfg rounds metrics) when it did all it had to.
    The exit status."""
    aged = name in KEPT_BY_AGE
    if aged:
        begun(cfg["rounds"]["metrics"], name, now)
    try:
        problems = ROUNDS[name](cfg, dms)
    except Exception as e:
        if not aged:
            raise
        problems = [str(e)]
    for line in problems:
        print(f"cluster-bot {name}: {line}", file=sys.stderr)
    if problems:
        return 0 if aged else 1
    succeeded(cfg["rounds"]["metrics"], name, now)
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    keeps = argv[1:2] == ["--keep"]
    if not keeps and (len(argv) != 2 or argv[1] not in ROUNDS):
        print(USAGE, file=sys.stderr)
        return 2
    try:
        if keeps:
            for name in keep(config.read(argv[0])["rounds"]["metrics"], argv[2:]):
                print(f"{name}: runs here no more, its last success forgotten")
            return 0
        cfg = load(argv[0])
    except config.ConfigError as e:
        print(f"cluster-bot {argv[1]}: {e}", file=sys.stderr)
        return 2
    except state.StateError as e:  # its timer runs it again
        print(f"cluster-bot {argv[1]}: {e}", file=sys.stderr)
        return e.status
    previous = signal.signal(signal.SIGTERM, _stop)
    try:
        return run(argv[1], cfg, messenger(cfg))
    except files.StillHeld as e:  # another run of it, or the bot, has what it changes: the next one
        print(f"cluster-bot {argv[1]}: {e}", file=sys.stderr)
        return e.status
    except Stopped:
        print(f"cluster-bot {argv[1]}: stopped; what it did is recorded", file=sys.stderr)
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGTERM)  # ends here, by the signal systemd sent
        return 128 + signal.SIGTERM
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    sys.exit(main())
