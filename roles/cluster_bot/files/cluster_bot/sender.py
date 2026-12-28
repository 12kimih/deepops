"""The bot's one sender of every DM and channel post, for the Socket Mode bot
(cluster_bot.app) and the rounds that run beside it or without it (cluster_bot.rounds)
alike, whether it tells a person anything of its own accord (tells), and whether it answers
the administrators where it does not (answers_admins)."""

from cluster_tools.notices import SLACK
from cluster_tools.notices import channel as notice_channel
from cluster_tools.notices import tells as notices_tell
from cluster_tools.slack import DmCounts, DmLog, Slack  # the cluster's library (PYTHONPATH)


def tells(cfg):
    """Whether the bot tells a person anything of its own accord (notify_medium, the
    cluster's cluster_person_notices; slack by default): none sends no welcome, reminder,
    project or shared data DM; a removal waiting for its notice then never comes
    (data.watch requires_notice). Nor does the bot answer anyone by DM then: it starts for
    the administrators alone (answers_admins), and the sender refuses every DM
    (cluster_tools.slack)."""
    return notices_tell(notice_channel(cfg.get("notify_medium", SLACK)))


def answers_admins(cfg):
    """Whether the bot is the administrators' alone (cluster_bot_serves admins): what one of
    them asks is answered where they asked, in the form or the answer to the command, and
    nobody gets a DM."""
    return cfg.get("serves") == "admins"


def messenger(cfg):
    """The bot's sender of every DM and channel post: cluster_tools.slack.Slack with the
    administrators' DM log, the counts (cfg dm_log {channel, metrics}) and each channel's
    role (channels, guides), so every post is declared, counted and folded alike."""
    log = cfg["dm_log"]
    guides = cfg.get("guides") or {}
    places = {(guides.get("ids") or {}).get(role) or name: role
              for role, name in (guides.get("channels") or {}).items() if name}  # fmt: skip
    places.update({name: role for role, name in cfg["channels"].items() if name})
    if (cfg.get("notices") or {}).get("channel"):  # the announcements' channel, kept by docs notices
        places[cfg["notices"]["channel"]] = "announce"
    return Slack(cfg["bot_token"], dm_log=DmLog(log["channel"]) if log["channel"] else None,
                 counts=DmCounts(log["metrics"], "cluster-bot") if log.get("metrics") else None,
                 places=places, tells=tells(cfg), answers=answers_admins(cfg), admins=cfg.get("admin_mention", ""))  # fmt: skip
