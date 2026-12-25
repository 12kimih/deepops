"""The bot's one slash command and its subcommands: the single table everything reads.

    SUBCOMMANDS                    (name, feature, Korean help, English help) in order
    parse(text)                    -> (subcommand, rest): "join", "", or "help" for none
    help_lines(command, features)  -> the help a person sees (the /<cluster> help reply)
    groups(command, features)      -> [(title, list)] of the commands, the help's and the
                                   Home tab's parts
    cluster_lines(names)           -> the cluster commands a login has (cluster_commands:
                                   the bot host's cluster_tools_commands), each with what
                                   its own definition says (COMMAND.summary_ko)
    manifest(command, name)        -> the Slack app manifest (python -m cluster_bot.commands)
    posts_manifest(name)          -> the manifest of an app that only posts alerts
    SCOPES, API_SCOPES             the bot token's scopes, each with why, from the Web API
                                   methods the repository calls (a test scans for them)
    POST_SCOPES                    the scopes of a post-only app (posts_manifest)
    doc_lines(command)             -> one Markdown line per subcommand, for the docs

Slack slash commands are not namespaced: the most recently installed app's wins, and
/leave is Slack's own (leave the channel). So the bot has ONE command, named by the site
(cluster_bot_command, /<cluster_info.name> by default, so clusters can share a workspace), and
every request is a subcommand of it. The dispatcher (cluster_bot.app), the help text,
the Home tab, the manifest and the docs all come from SUBCOMMANDS: a subcommand added
here is everywhere at once, and the tests require a handler for each.
"""

import json
import sys
from collections import namedtuple

Sub = namedtuple("Sub", "name feature ko en")

# feature: the request kind the cluster must run for the subcommand to be offered
# (cluster_bot.requests features), or None for always.
SUBCOMMANDS = (
    Sub("join", "join", "클러스터 계정 신청", "ask for a cluster account"),
    Sub("leave", "join", "계정 정리 신청 (졸업 등)", "give back your cluster account"),
    Sub(
        "unban",
        "unban",
        "로그인 실패로 차단된 IP 주소 해제 신청",
        "ask to lift a ban after failed logins",
    ),
    Sub("project", "project", "공동작업 폴더 신청 (관리: 홈 탭)", "start a collaboration folder"),
    Sub(
        "data",
        "data",
        "공유 데이터(데이터셋, 모델, 컨테이너 이미지) 신청",
        "ask for public data stored once for everyone",
    ),
    Sub(
        "increase",
        "increase",
        "스토리지 한도 임시 증량 신청, 반납",
        "ask for a temporary larger disk limit, or give it back",
    ),
    Sub(
        "usage",
        None,
        "규칙별 내 현황 (로그인 노드의 `usage`와 같은 내용)",
        "where you stand against every rule, as the usage command shows it",
    ),
    Sub("help", None, "명령 목록", "this list"),
)
NAMES = tuple(s.name for s in SUBCOMMANDS)

# One Slack app for the cluster, whose bot token (slack_bot_token) every feature uses:
# this bot, the usage reports, the job notices. Its scopes are the union of what they
# call: each Web API method the repository calls (cluster_bot, cluster_tools.slack and
# the tools on it) maps to its scope here, and a test fails on a method missing here, so
# importing the manifest into the existing app never drops one a feature needs. The
# deploys call one too (roles/slack_defaults: usergroups.list), counted the same way. A
# method that needs one scope for public channels and another for private ones maps to
# both (the administrators' channel may be private).
API_SCOPES = {
    "chat.postMessage": "chat:write",
    "chat.update": "chat:write",
    "chat.delete": "chat:write",  # a notice post whose notice the docs dropped (.notices)
    "auth.test": None,  # the bot's own IDs: which posts are its own (.notices)
    "bots.info": "users:read",
    "chat.getPermalink": None,  # the link of a logged DM (cluster_tools.slack): no scope
    "conversations.open": "im:write",
    "pins.add": "pins:write",
    "pins.remove": "pins:write",
    # The channel guides (cluster_bot.channels) and the latest notice's pin (.notices).
    "conversations.list": ("channels:read", "groups:read"),
    "conversations.info": ("channels:read", "groups:read"),
    # The notice posts in the announcement channel, found again and kept like notices.json.
    "conversations.history": ("channels:history", "groups:history"),
    "conversations.replies": ("channels:history", "groups:history"),
    "conversations.setPurpose": ("channels:write.topic", "groups:write.topic"),
    "conversations.setTopic": ("channels:write.topic", "groups:write.topic"),
    "conversations.canvases.create": "canvases:write",
    "canvases.edit": "canvases:write",
    "canvases.delete": "canvases:write",
    "canvases.access.set": "canvases:write",
    "bookmarks.list": "bookmarks:read",
    "bookmarks.add": "bookmarks:write",
    "bookmarks.edit": "bookmarks:write",
    "bookmarks.remove": "bookmarks:write",
    "users.lookupByEmail": "users:read.email",
    "usergroups.list": "usergroups:read",
    "views.open": None,  # forms: the interactivity of a slash command, no scope
    "views.publish": None,  # the Home tab: no scope
}
SCOPES = {
    "chat:write": "post: reports, notices, the bot's replies and requests",
    "chat:write.public": "post in a channel the app was not invited to (the report channels)",
    "commands": f"the one slash command ({'/'.join(NAMES)})",
    "im:write": "open a DM to a person (notices, the bot's answers)",
    "pins:write": "pin the live ban list in the administrators' channel, and the latest notice",
    "channels:read": "find each guided channel's ID by its name, and its topic and canvas",
    "groups:read": "the same for a private channel (the administrators')",
    "channels:history": "find the bot's notice posts in the announcement channel, to edit or remove them",
    "groups:history": "the same for a private channel",
    "channels:write.topic": "set each guided channel's purpose and topic (narrower than channels:manage)",
    "groups:write.topic": "the same for a private channel",
    "canvases:write": "each guided channel's canvas: create, replace, make again under a new title, keep read-only",
    "bookmarks:read": "see which of the bot's own bookmarks are still there",
    "bookmarks:write": "keep each guided channel's bookmarks, the bot's own only",
    "users:read": "users.lookupByEmail needs it beside users:read.email; the bot's own app (bots.info)",
    "users:read.email": "find a person's Slack member by <login>@<domain> when the roster has no ID",
    "usergroups:read": "find the administrators' user group's ID by its handle (roles/slack_defaults)",
}


# An app that only posts (a cluster that runs no cluster bot and tells no person by DM):
# the administrators' alerts, by Alertmanager through the bot token
# (alertmanager_slack_bot) and the first notices' keeper beside it
# (cluster_tools.alert_notices, roles/alertmanager), and the status reports
# (cluster_tools.usage_report: a day's one message, kept and pinned). Each scope is one of
# SCOPES, for the methods those call (a test runs them and maps the methods through
# API_SCOPES). The read scopes cover a public or a private channel, given by ID or by
# #name; with an ID, channels:read and groups:read go unused.
POST_SCOPES = {
    "chat:write": "post the alerts and reports, and edit each group's and each day's message",
    "pins:write": "pin the day's report in the status channel",
    "channels:history": "read the channels' own messages and threads: each first notice, each day's report",
    "groups:history": "the same for a private channel",
    "users:read": "the bot's own app (bots.info): which messages are the token's",
    "channels:read": "find a channel's ID by its #name (unused with an ID)",
    "groups:read": "the same for a private channel",
}


def parse(text):
    """(subcommand, the rest of TEXT): the first word if it names one, "help" for none
    or an unknown word (the person then sees what exists)."""
    words = (text or "").strip().split(None, 1)
    if not words:
        return "help", ""
    name = words[0].lower()
    return (name if name in NAMES else "help"), (words[1] if len(words) > 1 else "")


def offered(features):
    """The subcommands this cluster runs, by FEATURES (request kinds)."""
    return [s for s in SUBCOMMANDS if s.feature is None or s.feature in features]


def cluster_lines(names):
    """One line per cluster command a login has (NAMES: cluster_tools_commands), with
    what its definition says (cluster_tools.<name, - as _>.COMMAND.summary_ko), a command
    of subcommands (usage) followed by each of them, every one an item of the same list
    as the bot's own commands; none, no lines. The bot's help listed
    only its own subcommands, never the cluster commands (2026-11-27)."""
    if not names:
        return []
    import importlib

    lines = []
    for name in names:
        module = importlib.import_module(f"cluster_tools.{name.replace('-', '_')}")
        lines.append(f"- `{name}`: {module.COMMAND.summary_ko or module.COMMAND.summary}")
        group = getattr(module, "GROUP", None)
        for sub, sub_command in group.commands()[1:] if group else ():
            lines.append(f"- `{name} {sub}`: {sub_command.summary_ko or sub_command.summary}")
    return lines


# The two groups of commands, each a list under its title (a noun): the bot's own, in
# Slack, and the cluster's, in a login node's shell.
BOT_GROUP = "Slack 명령"
LOGIN_GROUP = "로그인 노드 명령"
LOGIN_NOTE = "자세한 사용법: 각 명령의 `--help`"


def bot_lines(command, features):
    """One list item per subcommand of COMMAND the cluster runs (FEATURES)."""
    return [f"- `{command} {s.name}`: {s.ko}" for s in offered(features)]


def groups(command, features, cluster=()):
    """[(title, Markdown list)] of the commands a person has: the bot's, then the cluster's
    (CLUSTER: cluster_lines, with where to read more); a group with none is left out."""
    out = [(BOT_GROUP, "\n".join(bot_lines(command, features)))]
    if cluster:
        out.append((LOGIN_GROUP, "\n".join(cluster_lines(cluster) + ["", LOGIN_NOTE])))
    return [(t, text) for t, text in out if text.strip()]


def help_lines(command, features, footer="", cluster=()):
    """The help a person sees (the /<cluster> help reply): each group of commands under its
    bold title (groups), then FOOTER (home_blocks.help_text: how to ask for help, with the
    help channel's example). The Home tab shows the same groups under headers."""
    parts = [f"**{title}**\n{text}" for title, text in groups(command, features, cluster)]
    return "\n\n".join(parts + ([footer] if footer else []))


# The app's name where no deploy gives it (cluster_bot_app_name in roles/cluster_bot:
# <cluster_info.name>-bot): one app per cluster, the same name whatever it does.
APP_NAME = "cluster-bot"
# The message shortcut that deletes one of the bot's messages (cluster_bot.remove): its
# callback_id, the name in a message's menu and the description under it.
SHORTCUT = "message.delete"
SHORTCUT_NAME = "봇 메시지 삭제"
SHORTCUT_DESCRIPTION = "봇이 올린 메시지 삭제 (관리자 전용)"
# The events the app subscribes to, each one the app has a listener for: Slack sends no
# other, and a listener for one not here never runs.
EVENTS = ("app_home_opened",)


def manifest(command, name=APP_NAME, extra_scopes=()):
    """The Slack app manifest: NAME (the existing app's, so an import renames nothing),
    one slash command whose usage hint lists the subcommands, the message shortcut that
    deletes one of the bot's messages (SHORTCUT), every scope a feature
    needs (SCOPES) and EXTRA_SCOPES the app keeps for what is not this code's (an
    incoming webhook another tool posts through), the events and Socket Mode; every
    other setting as Slack creates an app, stated, so an import changes none."""
    return {
        "display_information": {"name": name},
        "features": {
            "app_home": {
                "home_tab_enabled": True,
                "messages_tab_enabled": True,
                "messages_tab_read_only_enabled": True,
            },
            "bot_user": {"display_name": name, "always_online": True},
            "slash_commands": [
                {
                    "command": command,
                    "description": "Cluster requests; help lists them",  # Slack keeps it short
                    "usage_hint": "|".join(NAMES),
                    "should_escape": False,
                }
            ],
            "shortcuts": [
                {
                    "name": SHORTCUT_NAME,
                    "type": "message",
                    "callback_id": SHORTCUT,
                    "description": SHORTCUT_DESCRIPTION,
                }
            ],
        },
        "oauth_config": {"scopes": {"bot": sorted(set(SCOPES) | set(extra_scopes))}, "pkce_enabled": False},
        "settings": {
            "event_subscriptions": {"bot_events": list(EVENTS)},
            "interactivity": {"is_enabled": True},
            "socket_mode_enabled": True,
            "org_deploy_enabled": False,
            "is_mcp_enabled": False,
            "token_rotation_enabled": False,
            "app_level_token_rotation_enabled": False,
        },
    }


def posts_manifest(name=APP_NAME):
    """The manifest of an app that only posts (POST_SCOPES): a bot user and its
    scopes, no slash command, shortcut, events, interactivity or Socket Mode (nothing
    listens); every other setting as Slack creates an app, stated, so an import changes
    none. One app per cluster: the notices' records and the tidy's keys name no cluster."""
    return {
        "display_information": {"name": name},
        "features": {"bot_user": {"display_name": name, "always_online": False}},
        "oauth_config": {"scopes": {"bot": sorted(POST_SCOPES)}, "pkce_enabled": False},
        "settings": {
            "org_deploy_enabled": False,
            "socket_mode_enabled": False,
            "is_mcp_enabled": False,
            "token_rotation_enabled": False,
        },
    }


def doc_lines(command):
    """One Markdown line per subcommand, for the user docs."""
    return [f"- `{command} {s.name}`: {s.en}" for s in SUBCOMMANDS]


USAGE = (
    "usage: python -m cluster_bot.commands manifest /COMMAND [APP NAME [EXTRA SCOPE ...]]"
    " | manifest --posts-only [APP NAME] | docs /COMMAND"
)


def main(argv=None):
    """python -m cluster_bot.commands manifest /COMMAND [APP NAME [EXTRA SCOPE ...]] |
    manifest --posts-only [APP NAME] | docs /COMMAND: the manifest (JSON, which Slack's
    manifest editor takes), the post-only app's (posts_manifest), or the doc lines."""
    argv = sys.argv[1:] if argv is None else argv
    if argv[:2] == ["manifest", "--posts-only"] and len(argv) <= 3:
        print(json.dumps(posts_manifest(*argv[2:]), indent=2))
        return 0
    if len(argv) < 2 or argv[0] not in ("manifest", "docs") or not argv[1].startswith("/"):
        print(USAGE, file=sys.stderr)
        return 2
    if argv[0] == "manifest":
        name = argv[2] if len(argv) > 2 else APP_NAME
        print(json.dumps(manifest(argv[1], name, argv[3:]), indent=2))
    else:
        print("\n".join(doc_lines(argv[1])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
