"""The bot's one sender of every DM and channel post, for the Socket Mode bot
(cluster_bot.app) and the rounds that run beside it (cluster_bot.rounds) alike."""

from cluster_tools.slack import DmCounts, DmLog, Slack  # the cluster's library (PYTHONPATH)


def messenger(cfg):
    """The bot's sender of every DM and channel post: cluster_tools.slack.Slack with the
    administrators' DM log, the counts (cfg dm_log {channel, metrics}) and each channel's
    role (channels, guides), so every post is declared, counted and folded alike."""
    log = cfg["dm_log"]
    places = {name: role for role, name in ((cfg.get("guides") or {}).get("channels") or {}).items() if name}
    places.update({name: role for role, name in cfg["channels"].items() if name})
    if (cfg.get("notices") or {}).get("channel"):  # the announcements' channel, kept by docs notices
        places[cfg["notices"]["channel"]] = "announce"
    return Slack(cfg["bot_token"], dm_log=DmLog(log["channel"]) if log["channel"] else None,
                 counts=DmCounts(log["metrics"], "cluster-bot") if log.get("metrics") else None,
                 places=places)  # fmt: skip
