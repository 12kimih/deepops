"""The bot's one slash command and its subcommands: the single table everything reads.

    SUBCOMMANDS                    (name, feature, Korean help, English help) in order
    features(cfg)                  -> the request kinds the cluster takes, by the bot's config
    offered(features)              -> its subcommands
    parse(text)                    -> (subcommand, rest): "join", "", or "help" for none
    help_lines(command, features)  -> the help a person sees (the /<cluster> help reply)
    groups(command, features)      -> [(title, list)] of the commands, the help's and the
                                   Home tab's parts
    cluster_lines(names)           -> the cluster commands a login has (cluster_commands:
                                   the bot host's cluster_tools_commands), each with what
                                   its own definition says (COMMAND.summary_ko)
    manifest(command, name, features=...)   the Slack app manifest (python -m cluster_bot.commands)
    quiet_manifest(shape, name)    -> the manifest of an app nobody talks to: every one of
                                   QUIET
    SHAPES                         what an app is for, each shape the ones before it and more
    SCOPES, API_SCOPES             the bot token's scopes, each with the first shape that
                                   needs it and why, from the Web API methods the
                                   repository calls (a test scans for them)
    needed(shape)                  -> the scopes the app of a shape needs
    doc_lines(command)             -> one Markdown line per subcommand, for the docs

Slack slash commands are not namespaced: the most recently installed app's wins, and
/leave is Slack's own (leave the channel). So the bot has ONE command, named by the site
(cluster_bot_command, /<cluster_info.name> by default, so clusters can share a workspace), and
every request is a subcommand of it. The dispatcher (cluster_bot.app), the help text,
the Home tab, the manifest and the docs all come from SUBCOMMANDS: a subcommand added
here is everywhere at once, and the tests require a handler for each. What a cluster has of
them is features() alone, which the bot's start, the manifest and the user docs' data
(scripts/docs/site_facts.py) ask: the manifest listed them all, and one cluster's app
offered the folders and shared data only another has (2026-12-28).
"""

import json
import sys
from collections import namedtuple

Sub = namedtuple("Sub", "name feature ko en")

# feature: the request kind the cluster must run for the subcommand to be offered
# (cluster_bot.requests features), or None for always.
SUBCOMMANDS = (
    Sub("join", "join", "클러스터 계정 신청", "ask for a cluster account"),
    Sub(
        "leave",
        "join",
        "계정 정리 신청 (졸업 등), 계정과 파일 삭제 신청",
        "give back your cluster account, or have it removed with its files",
    ),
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
        "quota",
        "quota",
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
    "canvases.create": "canvases:write",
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
    "views.update": None,  # the answer in a form just sent: no scope
    "views.publish": None,  # the Home tab: no scope
}
# What an app is for, each shape all that the ones before it do and more:
#   posts     it posts, edits and pins, and reads its own messages: the alerts, by
#             Alertmanager through the bot token (alertmanager_slack_bot), their first
#             notices and the pinned open alerts (cluster_tools.alert_notices), and the
#             status reports (cluster_tools.usage_report). A cluster without this bot
#   channels  this bot on a cluster that tells nobody (cluster_bot_serves nobody): it also
#             keeps each channel's purpose, topic, canvas and bookmarks (.channels); the
#             ban list needs no more than posting. It cannot open a DM: no im:write
#   admins    the same, and the administrators' commands, forms and buttons over Socket
#             Mode (cluster_bot_serves admins); no DM
#   dms       channels where people are told by DM (cluster_notify_medium slack) and ask
#             nothing in Slack
#   people    all of it: people's commands, forms, Home tab and DMs, over Socket Mode
SHAPES = ("posts", "channels", "admins", "dms", "people")
QUIET = ("posts", "channels", "dms")  # those nobody talks to
Scope = namedtuple("Scope", "shape why")
# Each scope with the first shape that needs it. The read scopes cover a public or a
# private channel, given by ID or by #name.
SCOPES = {
    "chat:write": Scope("posts", "post, edit and delete the bot's own: alerts, reports, notices, requests"),
    "pins:write": Scope("posts", "pin the open alerts, the day's reports, the ban list, the latest notice"),
    "channels:read": Scope("posts", "find a channel's ID by its name, and read its topic and canvas"),
    "groups:read": Scope("posts", "the same for a private channel (the administrators')"),
    "channels:history": Scope(
        "posts", "find the bot's own messages and threads again, to edit or remove them"
    ),
    "groups:history": Scope("posts", "the same for a private channel"),
    "users:read": Scope("posts", "the bot's own app (bots.info): which messages are its own"),
    "channels:write.topic": Scope(
        "channels", "set each guided channel's purpose and topic (narrower than channels:manage)"
    ),
    "groups:write.topic": Scope("channels", "the same for a private channel"),
    "canvases:write": Scope(
        "channels",
        "each guided channel's canvas: create, replace, make again under a new title, keep read-only",
    ),
    "bookmarks:read": Scope("channels", "see which of the bot's own bookmarks are still there"),
    "bookmarks:write": Scope("channels", "keep each guided channel's bookmarks, the bot's own only"),
    "im:write": Scope("dms", "open a DM to a person (notices, the bot's answers)"),
    "users:read.email": Scope(
        "dms", "find a person's Slack member by <login>@<domain> when the roster has no ID (with users:read)"
    ),
    "commands": Scope("admins", f"the one slash command ({'/'.join(NAMES)})"),
    "chat:write.public": Scope(
        "people", "post in a channel the app was not invited to (the report channels)"
    ),
    "usergroups:read": Scope(
        "people",
        "find the administrators' user group's ID by its handle (roles/slack_defaults); "
        "elsewhere the site gives the ID (slack_admin_group_id)",
    ),
}


def needed(shape):
    """The scopes an app of SHAPE needs (SCOPES): its own and every earlier shape's, but
    the administrators' of one that sends DMs and answers nobody."""
    upto = SHAPES[: SHAPES.index(shape) + 1]
    return {scope for scope, s in SCOPES.items() if s.shape in upto and (shape, s.shape) != ("dms", "admins")}


def parse(text):
    """(subcommand, the rest of TEXT): the first word if it names one, "help" for none
    or an unknown word (the person then sees what exists)."""
    words = (text or "").strip().split(None, 1)
    if not words:
        return "help", ""
    name = words[0].lower()
    return (name if name in NAMES else "help"), (words[1] if len(words) > 1 else "")


# The requests an administrator makes for somebody else.
FOR_OTHERS = ("join", "unban")


def features(cfg):
    """The request kinds the cluster takes, by CFG, the bot's config (roles/cluster_bot): each
    where the config names what does it. A project is a pull request on the roster. A bot
    that serves the administrators alone takes what they ask for others (FOR_OTHERS)."""

    def names(part, key):
        return bool((cfg.get(part) or {}).get(key))

    kinds = {
        "join": names("accounts", "queue"),
        "project": names("github", "repo") and bool(cfg.get("projects")),
        "unban": names("bans", "hosts"),
        "data": names("data", "host"),
        "quota": names("quota", "host"),
    }
    served = FOR_OTHERS if cfg.get("serves") == "admins" else kinds
    return {kind for kind, on in kinds.items() if on and kind in served}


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


def manifest(command, name=APP_NAME, extra_scopes=(), features=(), shape="people"):
    """The Slack app manifest: NAME (the existing app's, so an import renames nothing),
    one slash command whose usage hint lists the subcommands of FEATURES (features(); none
    given, those every cluster has), the message shortcut that
    deletes one of the bot's messages (SHORTCUT), every scope a feature
    needs (SCOPES) and EXTRA_SCOPES the app keeps for what is not this code's (an
    incoming webhook another tool posts through), the events and Socket Mode; every
    other setting as Slack creates an app, stated, so an import changes none. Of SHAPE
    admins, which sends no DM: no Home or Messages tab, their events nor their scopes."""
    people = shape == "people"
    return {
        "display_information": {"name": name},
        "features": {
            "app_home": {
                "home_tab_enabled": people,
                "messages_tab_enabled": people,
                "messages_tab_read_only_enabled": True,
            },
            "bot_user": {"display_name": name, "always_online": True},
            "slash_commands": [
                {
                    "command": command,
                    "description": "Cluster requests; help lists them",  # Slack keeps it short
                    "usage_hint": "|".join(s.name for s in offered(features)),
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
        "oauth_config": {"scopes": {"bot": sorted(needed(shape) | set(extra_scopes))}, "pkce_enabled": False},
        "settings": {
            **({"event_subscriptions": {"bot_events": list(EVENTS)}} if people else {}),
            "interactivity": {"is_enabled": True},
            "socket_mode_enabled": True,
            "org_deploy_enabled": False,
            "is_mcp_enabled": False,
            "token_rotation_enabled": False,
            "app_level_token_rotation_enabled": False,
        },
    }


def quiet_manifest(shape, name=APP_NAME, extra_scopes=()):
    """The manifest of an app of SHAPE that nobody talks to (any but people): a bot user and
    its scopes (needed(), and EXTRA_SCOPES as manifest() has them), no slash command,
    shortcut, events, interactivity or Socket Mode (nothing listens), and no Home or
    Messages tab, where a person could write to it and never be answered; every other
    setting as Slack creates an app, stated, so an import changes none. One app per
    cluster: the notices' records and the tidy's keys name no cluster."""
    if shape not in QUIET:
        raise ValueError(f"{shape!r} is not one of {', '.join(QUIET)}")
    return {
        "display_information": {"name": name},
        "features": {
            "app_home": {
                "home_tab_enabled": False,
                "messages_tab_enabled": False,
                "messages_tab_read_only_enabled": True,
            },
            "bot_user": {"display_name": name, "always_online": False},
        },
        "oauth_config": {
            "scopes": {"bot": sorted(needed(shape) | set(extra_scopes))},
            "pkce_enabled": False,
        },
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
    "usage: python -m cluster_bot.commands manifest /COMMAND [APP NAME [EXTRA SCOPE ...]] [< CONFIG.json]"
    f" | manifest {'|'.join(QUIET)} [APP NAME [EXTRA SCOPE ...]] | docs /COMMAND"
)


def main(argv=None):
    """USAGE: the manifest of an app people talk to, its hint for the bot's config on standard
    input (features()), or of another SHAPE (quiet_manifest), as JSON, which Slack's manifest
    editor takes; or the doc lines."""
    argv = sys.argv[1:] if argv is None else argv
    what, of, rest = (argv + ["", ""])[0], (argv + ["", ""])[1], argv[2:]
    if what == "manifest" and (of.startswith("/") or of in QUIET):
        name = rest[0] if rest else APP_NAME
        if of.startswith("/"):
            text = "" if sys.stdin.isatty() else sys.stdin.read()
            cfg = json.loads(text) if text.strip() else {}
            made = manifest(of, name, rest[1:], features(cfg), cfg.get("serves", "people"))
        else:
            made = quiet_manifest(of, name, rest[1:])
        print(json.dumps(made, indent=2))
        return 0
    if what == "docs" and of.startswith("/"):
        print("\n".join(doc_lines(of)))
        return 0
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
