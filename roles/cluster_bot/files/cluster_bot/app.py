"""The cluster bot's Slack app: Socket Mode (an outbound connection, no port to open),
one handler per action. Each handler reads Slack's input, asks a feature module
(cluster_bot.accounts, .bans, .projects, .data) and posts the outcome; nothing is decided
here.

    python3 -m cluster_bot.app CONFIG.json

CONFIG (written by roles/cluster_bot): bot_token_file, app_token_file, channels {help,
admin}, members {Slack member ID: cluster user}, admins [member IDs], pending (the held
requests of every feature, cluster_bot.requests), reminders (what went out,
cluster_bot.reminders), ssh {key, user, known_hosts} (cluster_bot.remote, to the hosts
it acts on), bans
{hosts {name: address}, seen} (no hosts leaves unban requests and the ban watch off),
leave {remind_days, leaving (people_leaving), grace_days, keep_days}, command (the one slash command, its
subcommands cluster_bot.commands'), data {host, kinds, root, stale_days, grace_days,
seen} (shared data requests, cluster_bot.data; no host leaves them off), connect
{login_host, ssh_port, portal_url, dashboard_url, docs_url} and welcomed (cluster_bot.onboarding: how to
log in, the account notice), dm_log {channel, metrics} (where the notices the bot sends a
person by DM are logged for the administrators, cluster_tools.slack.DmLog; no channel
logs none), notices {url, channel, mention, seen, pinned} (the announcement channel kept like
the user docs' notices: each posted on its date, edited when reworded, deleted when
dropped, the newest pinned, cluster_bot.notices; no url posts none), guides {url, channels {role: name}, state} (each channel's purpose, topic,
canvas and bookmarks, cluster_bot.channels; no url keeps none).

Every DM goes through cluster_tools.slack.Slack.dm (the bot's own client posts only to
channels): a notice (a decision on a request, a reminder, the account notice, a
project's change, the shared data's cleanup, a request held for its approver) is
logged; the answer to what a person just did is not.
"""

import re
import sys
import threading
import time
from datetime import date
from pathlib import Path

from cluster_tools import config, dates, rich  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.slack import Error as SlackError
from cluster_tools.slack import DailyLog, DmCounts, DmLog, Slack, escape, mentioning, pages  # the library

from . import (
    accounts_blocks,
    alerts,
    bans_blocks,
    commands,
    data_blocks,
    home_blocks,
    onboarding,
    projects_blocks,
    reminders,
    state,
)
from . import blocks as shared
from . import (
    channels as guides,
)
from . import (
    notices as docs_notices,
)
from .accounts import JoinFeature, LeaveFeature, leaving_deadlines
from .bans import SERVICE as BANS
from .bans import UnbanFeature, address, watch
from .data import SERVICE as SHARED_DATA
from .data import DataFeature, size_of
from .data import check as data_check
from .data import watch as data_watch
from .prefs import Prefs
from .projects import ProjectFeature, notify_deployed
from .remote import Remote
from . import remove
from .requests import Engine

REMIND_EVERY = 3600
# How often the teams the join form offers are read from GitHub (JoinFeature.read_teams).
TEAMS_EVERY = 600
BAN_WATCH_EVERY = 300
DATA_WATCH_EVERY = 600
NOTICES_EVERY = 900
GUIDES_EVERY = 900
# Alertmanager's notices kept whole (cluster_bot.alerts): well within its group_interval,
# the soonest it edits one (tests/slack-text/test_records.py).
ALERTS_EVERY = 60
# How long an administrators' action stands before the same one may be posted again
# (cluster_tools.slack.Slack.post, cls "action"): a held request until it is decided (its
# key is the request's own), a removal that failed for one reason once a week.
HELD_REPEAT = 30 * 86400
DATA_FAILED_REPEAT = 7 * 86400
# The answer to a command from a Slack member the roster lacks: an administrator adds them.
NOT_IN_ROSTER = "명부에 이 Slack 계정이 없습니다."


# What the bot exits with when it cannot start as configured (sysexits EX_CONFIG): a config
# it cannot use, a token Slack refuses. Its unit restarts on no other failure
# (RestartPreventExitStatus): it is left failed, which HostSystemdUnitFailed reports.
EX_CONFIG = 78
# The keys the bot reads unconditionally, with their types (cluster_tools.config's way).
CONFIG_KEYS = {
    "bot_token_file": str, "app_token_file": str, "channels": dict, "command": str, "members": dict,
    "admins": list, "admin_mention": str, "pending": str, "reminders": str, "welcomed": str,
    "dm_log": dict, "prefs_file": str, "ssh": dict, "bans": dict, "leave": dict,
}  # fmt: skip


def load(path):
    """The bot's config (roles/cluster_bot) with its two tokens; ConfigError (one line
    naming the file and the key) when it cannot be used."""
    cfg = config.read(path)
    for key, kind in CONFIG_KEYS.items():
        if not isinstance(cfg.get(key), kind):
            raise config.ConfigError(f"{path}: {key} is missing or not a {kind.__name__}")
    for name in ("bot", "app"):
        try:
            cfg[f"{name}_token"] = Path(cfg[f"{name}_token_file"]).read_text().strip()
        except OSError as e:
            raise config.ConfigError(f"{path}: {name}_token_file cannot be read: {e.strerror}") from None
    return cfg


def preflight(path):
    """What a start needs of this host: the Slack libraries, every module and a config
    load() takes. Run before a release with this program goes live (release.py)."""
    import slack_bolt.adapter.socket_mode  # noqa: F401

    from . import github, people_roster  # noqa: F401

    load(path)


def refused_token(dms):
    """Slack's refusal of the bot's token (auth.test answered ok false: revoked, invalid),
    or "" when it took it. No answer at all raises (cluster_tools.slack.Error): a start
    that may pass on the next try."""
    try:
        dms.call("auth.test")
    except SlackError as e:
        if e.code is None:
            raise
        return str(e)
    return ""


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


def build(cfg, engine, join=None, unban=None, project=None, data=None, *, dms):
    """The app; DMS (messenger(cfg)) sends every DM."""
    from slack_bolt import App  # the venv's; imported here so the logic tests need no Slack

    app = App(token=cfg["bot_token"])
    members, admins, channels = cfg["members"], set(cfg["admins"]), cfg["channels"]

    def user_of(slack_id):
        return members.get(slack_id)

    slack_of = {login: slack_id for slack_id, login in members.items()}.get
    projects = (cfg.get("projects") or {}).get("deployed") or {}
    projects_root = (cfg.get("projects") or {}).get("root", "")

    def dm(slack_id, text, blocks=None, *, kind, log):
        dms.dm(slack_id, text, blocks, kind=kind, login=user_of(slack_id) or slack_id, log=log)

    def name_of(slack_id, req=None):
        """Who asked, as text: a channel names a person, never mentions one (decision 12);
        a newcomer has no login yet, so the one asked for."""
        return escape(user_of(slack_id) or (req or {}).get("user") or slack_id)

    def tell(client, slack_id, outcome, log=False):
        """The outcome: a line in the help channel (the request's thread when it has one),
        naming the person as text, and a DM to them, logged (LOG) when it comes later than
        the ask. What a feature says (describe, the outcome) holds what people typed and
        hosts answered: plain text, escaped into each message."""
        req = outcome.request
        thread = req.get("thread_ts")
        text = (
            f"{name_of(slack_id, req)}: {escape(engine.describe(req))}: {escape(outcome.text)}"
            if req
            else escape(outcome.text)
        )
        dms.post(channels["help"], text, thread_ts=thread, cls=None if thread else "answer")
        dm(slack_id, escape(outcome.text), kind="request", log=log)

    def submit(client, slack_id, req):
        """Submit REQ for SLACK_ID; the outcome."""
        outcome = engine.submit(req)
        if outcome.status == "held":
            approvers = engine.approvers(outcome.key)
            # Held for some people (a project's owners): each gets the buttons in a DM;
            # otherwise the administrators, in their channel. Held only once one of them
            # has it: else it is withdrawn and the failure raised (the journal), so the
            # same request may be asked again.
            places = [s for s in map(slack_of, approvers) if s] or [channels["admin"]]
            told, failure = 0, None
            try:
                first = dms.post(
                    channels["help"], f"{name_of(slack_id, req)}: {escape(engine.describe(req))}: 승인 대기",
                    cls="answer",
                )  # fmt: skip
                for place in places:
                    try:
                        if place == channels["admin"]:
                            text, blocks = mentioning(cfg["admin_mention"], *shared.held_admin(
                                name_of(slack_id, req), escape(engine.describe_en(req)), outcome.key))  # fmt: skip
                            dms.post(place, text, blocks, cls="action", key=f"held {outcome.key}",
                                     repeat=HELD_REPEAT)  # fmt: skip
                        else:
                            blocks = shared.held(name_of(slack_id, req), escape(outcome.text), outcome.key)
                            dm(place, escape(outcome.text), blocks, kind="approval", log=True)
                        told += 1
                    except Exception as e:  # noqa: BLE001 - the other approvers still get it
                        print(
                            f"cluster-bot: held request {outcome.key} not sent to {place}: {e}",
                            file=sys.stderr,
                        )
                        failure = e
            except Exception:
                engine.withdraw(outcome.key)
                raise
            if not told:
                engine.withdraw(outcome.key)
                raise failure
            engine.note(outcome.key, slack_id=slack_id, thread_ts=first)
            dm(slack_id, escape(outcome.text), kind="request", log=False)
        else:
            tell(client, slack_id, outcome)
        return outcome

    prefs = Prefs(cfg["prefs_file"])

    def publish_home(client, slack_id):
        login = user_of(slack_id)
        if not login:
            return
        view = home_blocks.home(
            login,
            prefs.muted(login),
            engine.features,
            cfg["command"],
            cfg["channels"]["help"],
            cfg.get("admin_group", ""),
            home_blocks.links(cfg.get("connect") or {}),
            cfg.get("cluster_commands") or [],
            usage_lines(login, cfg),
        )
        if project is not None:
            view["blocks"] += projects_blocks.home(login, projects, projects_root)
        client.views_publish(user_id=slack_id, view=view)

    @app.event("app_home_opened")
    def home_opened(event, client):
        if event.get("tab") == "home":
            publish_home(client, event["user"])

    @app.action(re.compile(r"home\.link\.\d+"))
    def home_link(ack):
        ack()  # a link button opens its address itself; Slack still tells the app

    @app.action("home.notices")
    def notices(ack, body, client, action):
        ack()
        login = user_of(body["user"]["id"])
        if login:
            prefs.set_muted(login, action["value"] == "off")
            publish_home(client, body["user"]["id"])

    connect = cfg.get("connect") or {}

    def join_command(body, client):
        if join is None or user_of(body["user_id"]):
            text = "이 클러스터는 Slack으로 계정 신청을 받지 않습니다."
            if join:
                text = "이미 계정이 있습니다.\n" + onboarding.connect_text(connect, user_of(body["user_id"]))
            client.chat_postEphemeral(channel=body["channel_id"], user=body["user_id"], **rich.message(text))
            return
        try:
            teams = join.teams()
        except Exception as e:  # noqa: BLE001 - a GitHub read failed: told to the person, the cause to the log
            print(f"cluster-bot: join: the teams could not be read: {e}", file=sys.stderr)
            client.chat_postEphemeral(
                channel=body["channel_id"],
                user=body["user_id"],
                **rich.message("팀 목록을 읽지 못했습니다. 잠시 뒤 다시 시도하세요."),
            )
            return
        client.views_open(trigger_id=body["trigger_id"], view=accounts_blocks.join_form(teams))

    @app.view("join.submit")
    def join_submit(ack, body, client, view):
        v = view["state"]["values"]
        req = {"kind": "join", "user": v["login"]["v"]["value"].strip(), "name": v["name"]["v"]["value"].strip(),
               "account": v["team"]["v"]["selected_option"]["value"], "key": v["key"]["v"]["value"],
               "slack": body["user"]["id"]}  # fmt: skip
        ack()
        if submit(client, body["user"]["id"], req).status != "refused":
            dm(body["user"]["id"], onboarding.join_text(connect, cfg["command"]), kind="join", log=False)

    def leave_command(body, client):
        user = user_of(body["user_id"])
        if join is None or not user:
            client.chat_postEphemeral(
                channel=body["channel_id"], user=body["user_id"], **rich.message("정리할 계정이 없습니다.")
            )
            return
        leave = cfg.get("leave") or {}
        view = accounts_blocks.leave_form(
            user,
            body["user_id"] in admins,
            dates.day(time.time()),
            leave.get("grace_days"),
            leave.get("keep_days"),
        )
        client.views_open(trigger_id=body["trigger_id"], view=view)

    @app.view("leave.submit")
    def leave_submit(ack, body, client, view):
        ack()
        slack_id, values = body["user"]["id"], view["state"]["values"]
        if slack_id in admins and "login" in values:
            login = values["login"]["v"]["value"].strip()
        else:
            login = user_of(slack_id)  # anyone else may give back only their own account
        if login:
            req = {"kind": "leave", "user": login, "ends": values["ends"]["v"]["selected_date"],
                   "asked_by": user_of(slack_id) or slack_id}  # fmt: skip
            submit(client, slack_id, req)

    def unban_command(body, client):
        if unban is None or not user_of(body["user_id"]):
            text = (NOT_IN_ROSTER if unban
                    else "이 클러스터는 Slack으로 차단 해제 신청을 받지 않습니다.")  # fmt: skip
            client.chat_postEphemeral(channel=body["channel_id"], user=body["user_id"], **rich.message(text))
            return
        client.views_open(trigger_id=body["trigger_id"], view=bans_blocks.unban_form())

    @app.view("unban.submit")
    def unban_submit(ack, body, client, view):
        v = view["state"]["values"]
        ip = address(v["ip"]["v"]["value"])
        if ip is None:
            ack(response_action="errors", errors={"ip": "IP 주소 형식이 아닙니다 (예: 203.0.113.7)"})
            return
        ack()
        slack_id = body["user"]["id"]
        user = user_of(slack_id)
        if user:
            submit(
                client,
                slack_id,
                {"kind": "unban", "user": user, "ip": ip, "reason": v["reason"]["v"]["value"] or ""},
            )

    # Collaboration folders (cluster_bot.projects): the Home tab's buttons and menu, and
    # the forms they open.
    def project_req(slack_id, op, name, **more):
        login = user_of(slack_id)
        return {"kind": "project", "op": op, "user": login, "project": name, **more} if login else None

    def logins(slack_ids):
        """The roster logins of Slack members, and the members the roster lacks."""
        found = [user_of(s) for s in slack_ids]
        return [x for x in found if x], [s for s, x in zip(slack_ids, found) if not x]

    def project_command(body, client):
        if project is None or not user_of(body["user_id"]):
            text = NOT_IN_ROSTER if project else "이 클러스터는 Slack으로 공동작업 폴더 신청을 받지 않습니다."
            client.chat_postEphemeral(channel=body["channel_id"], user=body["user_id"], **rich.message(text))
            return
        client.views_open(
            trigger_id=body["trigger_id"], view=projects_blocks.new_form(cfg["projects"]["places"])
        )

    # Shared data (cluster_bot.data): the request form.
    def data_command(body, client):
        if data is None or not user_of(body["user_id"]):
            text = (NOT_IN_ROSTER if data
                    else "이 클러스터는 Slack으로 공유 데이터 신청을 받지 않습니다.")  # fmt: skip
            client.chat_postEphemeral(channel=body["channel_id"], user=body["user_id"], **rich.message(text))
            return
        client.views_open(trigger_id=body["trigger_id"], view=data_blocks.form(data.kinds))

    @app.view("data.submit")
    def data_submit(ack, body, client, view):
        v = view["state"]["values"]

        def value(field):
            return ((v.get(field) or {}).get("v") or {}).get("value") or ""

        slack_id = body["user"]["id"]
        req = {"kind": "data", "user": user_of(slack_id),
               "category": (((v.get("category") or {}).get("v") or {}).get("selected_option") or {}).get("value"),
               "name": value("name").strip(), "url": value("url").strip(), "size": size_of(value("size")),
               "sha256": value("sha256").strip().lower(), "purpose": value("purpose").strip()}  # fmt: skip
        errors = data_check(req, data.kinds)
        if errors:
            ack(response_action="errors", errors=errors)
            return
        ack()
        if req["user"]:
            submit(client, slack_id, req)

    def help_command(body, client):
        client.chat_postEphemeral(
            channel=body["channel_id"], user=body["user_id"],
            **rich.message(commands.help_lines(
                command, engine.features, home_blocks.help_footer(channels["help"], cfg.get("admin_group", "")),
                cfg.get("cluster_commands") or [],
            )),
        )  # fmt: skip

    def usage_command(body, client):
        login = user_of(body["user_id"])
        text = ("\n".join([f"**{login}님의 {home_blocks.USAGE_TITLE}**", *usage_lines(login, cfg), "",
                           home_blocks.USAGE_NOTE])
                if login else NOT_IN_ROSTER)  # fmt: skip
        client.chat_postEphemeral(channel=body["channel_id"], user=body["user_id"], **rich.message(text))

    # The one slash command (cfg command, /cluster): every request is a subcommand, the
    # table cluster_bot.commands.SUBCOMMANDS names them, and each has its handler here.
    handlers = {
        "join": join_command,
        "leave": leave_command,
        "unban": unban_command,
        "project": project_command,
        "data": data_command,
        "usage": usage_command,
        "help": help_command,
    }
    command = cfg["command"]

    @app.command(command)
    def cluster_command(ack, body, client):
        ack()
        name, _ = commands.parse(body.get("text", ""))
        handlers[name](body, client)

    @app.action("project.new")
    def project_new(ack, body, client):
        ack()
        client.views_open(
            trigger_id=body["trigger_id"], view=projects_blocks.new_form(cfg["projects"]["places"])
        )

    @app.action("project.join")
    def project_join(ack, body, client):
        ack()
        view = projects_blocks.join_form(projects, user_of(body["user"]["id"]))
        if view is None:
            dm(body["user"]["id"], "참여를 요청할 공동작업 폴더가 없습니다.", kind="project", log=False)
            return
        client.views_open(trigger_id=body["trigger_id"], view=view)

    @app.action("project.menu")
    def project_menu(ack, body, client, action):
        ack()
        op, name = action["selected_option"]["value"].split(":", 1)
        slack_id = body["user"]["id"]
        if op == "manage":
            client.views_open(trigger_id=body["trigger_id"], view=projects_blocks.manage_form(name))
        elif op == "purpose":
            purpose = (projects.get(name) or {}).get("purpose", "")
            client.views_open(trigger_id=body["trigger_id"], view=projects_blocks.purpose_form(name, purpose))
        else:  # leave, close: the request itself (each says what it will do in its DM)
            req = project_req(slack_id, op, name)
            if req:
                submit(client, slack_id, req)

    @app.view("project.new.submit")
    def project_new_submit(ack, body, client, view):
        v = view["state"]["values"]
        name = v["name"]["v"]["value"].strip()
        picked = {
            role: logins((v[role]["v"] or {}).get("selected_users") or [])
            for role in ("owners", "members", "viewers")
        }
        missing = sorted({s for _, gone in picked.values() for s in gone})
        if missing:
            ack(
                response_action="errors",
                errors={
                    "members": "명부에 없는 Slack 계정이 있습니다: " + " ".join(f"<@{s}>" for s in missing)
                },
            )
            return
        ack()
        slack_id = body["user"]["id"]
        place = ((v.get("place") or {}).get("v", {}).get("selected_option") or {}).get("value", "home")
        req = project_req(slack_id, "new", name, purpose=(v["purpose"]["v"]["value"] or "").strip(), place=place,
                          **{role: found for role, (found, _) in picked.items()})  # fmt: skip
        if req:
            submit(client, slack_id, req)

    @app.view("project.join.submit")
    def project_join_submit(ack, body, client, view):
        ack()
        v, slack_id = view["state"]["values"], body["user"]["id"]
        req = project_req(slack_id, "join", v["project"]["v"]["selected_option"]["value"],
                          role=v["role"]["v"]["selected_option"]["value"])  # fmt: skip
        if req:
            submit(client, slack_id, req)

    @app.view("project.manage.submit")
    def project_manage_submit(ack, body, client, view):
        v = view["state"]["values"]
        login = user_of(v["person"]["v"]["selected_user"])
        if not login:
            ack(response_action="errors", errors={"person": "명부에 없는 Slack 계정입니다"})
            return
        ack()
        role = v["role"]["v"]["selected_option"]["value"]
        slack_id = body["user"]["id"]
        req = project_req(
            slack_id, "set", view["private_metadata"], login=login, role=None if role == "remove" else role
        )
        if req:
            submit(client, slack_id, req)

    @app.view("project.purpose.submit")
    def project_purpose_submit(ack, body, client, view):
        ack()
        slack_id = body["user"]["id"]
        purpose = (view["state"]["values"]["purpose"]["v"]["value"] or "").strip()
        req = project_req(slack_id, "purpose", view["private_metadata"], purpose=purpose)
        if req:
            submit(client, slack_id, req)

    # One of the bot's messages deleted by an administrator (cluster_bot.remove): only they
    # see the answer.
    deletes = remove.log(channels.get("admin", ""))

    @app.shortcut(remove.SHORTCUT)
    def delete_message(ack, shortcut, client):
        ack()
        user, channel, message = shortcut["user"]["id"], shortcut["channel"]["id"], shortcut["message"]
        text = remove.run(dms, user=user, name=user_of(user) or user, channel=channel, ts=message["ts"],
                          thread_ts=message.get("thread_ts"), admins=admins,
                          known=(cfg.get("tidy") or {}).get("known") or {}, deletes=deletes)  # fmt: skip
        client.chat_postEphemeral(channel=channel, user=user, **rich.message(text))

    @app.action("request.approve")
    @app.action("request.deny")
    def decide(ack, body, client, action):
        ack()
        admin = body["user"]["id"]
        # An administrator, or one of the people the request is held for (a project's owners).
        if admin not in admins and user_of(admin) not in engine.approvers(action["value"]):
            dm(admin, "이 요청을 승인할 수 있는 사람이 아닙니다.", kind="request", log=False)
            return
        approved = action["action_id"] == "request.approve"
        if approved:
            outcome = engine.approve(action["value"], user_of(admin) or admin)
        else:
            outcome = engine.deny(action["value"], user_of(admin) or admin)
        channel, req = body["channel"]["id"], outcome.request
        # Held for the administrators in their channel (English, no mention); for an owner, in a DM (D...).
        admin_channel = not channel.startswith("D")
        line = (
            shared.decided_admin(outcome, approved, user_of(admin) or admin)
            if admin_channel
            else escape(outcome.text)
        )
        if not req:
            # Decided already: the message says how, and stays; only this clicker is told.
            client.chat_postEphemeral(channel=channel, user=admin, **rich.message(line))
            return
        # The held message keeps all it said, its buttons gone, the decision below it.
        text, blocks = shared.decided(body["message"], line)
        client.chat_update(channel=channel, ts=body["message"]["ts"], **rich.message(text, blocks))
        if req.get("slack_id"):
            tell(client, outcome.request["slack_id"], outcome, log=True)

    # Registered last, so every handler above is asked first. A link button made
    # elsewhere (a notice's, from the docs, under an action id Slack gave it) opens its
    # address itself and still tells the app: unanswered, Slack shows the person a
    # warning beside the button (2026-12-06, "Unhandled request" at each click of a
    # notice's button). An action that is no link and has no handler is said.
    @app.action(re.compile(r".*"))
    def any_other(ack, action):
        ack()
        if not action.get("url"):
            print(f"cluster-bot: no handler for the action {action.get('action_id')!r}", file=sys.stderr)

    return app


def usage_lines(login, cfg, path=None):
    """LOGIN's place against every rule, one row a line, as the CLI's usage shows them
    (cluster_tools.rules overview and lines, one function for both), with the membership
    end from the bot's own roster copy; the login node limits stay the CLI's (usage
    login-node on that node). The Home tab puts them under home_blocks.USAGE_TITLE, the
    /cluster usage reply under the person's name; both end with USAGE_NOTE."""
    from cluster_tools import prometheus, rules

    try:
        rcfg = rules.load_config(path or rules.PATH)
    except Exception as e:  # noqa: BLE001 - no rules file on this host: say so, never fail the bot
        return [f"규칙 기준 읽기 실패: {rules.reason(e)}"]
    url = rcfg.get("prometheus_url")
    rows = rules.overview(login, rcfg, prom=prometheus.Prometheus(url) if url else None, here=False,
                          ends=(cfg.get("leave") or {}).get("leaving") or {})  # fmt: skip
    return rules.lines(rows)


def reminder_sources(cfg):
    """What the bot reminds people of before a deadline (cluster_bot.reminders)."""
    leave = cfg["leave"]
    sources = {
        "leave": reminders.Source(
            leave["remind_days"], lambda: leaving_deadlines(leave["leaving"]), accounts_blocks.leave_reminder
        )
    }
    return sources


def every(seconds, name, round_):
    """ROUND_() now and then every SECONDS, on a thread of its own; a failed round is
    printed and the next one runs."""

    def loop():
        while True:
            try:
                round_()
            except Exception as e:  # noqa: BLE001 - one failed round must not stop the next
                print(f"cluster-bot: {name}: {e}", file=sys.stderr)
            time.sleep(seconds)

    threading.Thread(target=loop, name=name, daemon=True).start()


def data_rounds(dms, data, cfg, slack_of):
    """The shared data's round (cluster_bot.data.watch), its channel messages and its DMs,
    logged, through DMS (cluster_tools.slack.Slack)."""
    settings, channels = cfg["data"], cfg["channels"]
    stale, grace = settings["stale_days"], settings["grace_days"]

    def say(event, key, entry, removal=0, error="", enforced=True, untold=False):
        login = entry.get("requester")
        path, who = f"{data.root}/{key}", slack_of(login)
        if event in ("done", "failed") and who:
            dms.dm(who, data_blocks.ended(event, path, entry), kind=f"data-{event}", login=login)
        elif event == "notice":
            # A requester not linked to Slack raises NotDelivered (Slack.dm): the notice
            # is recorded as tried and as missed (data.watch).
            text, blocks = data_blocks.notice_dm(path, stale, removal, enforced)
            dms.dm(who or "", text, blocks, kind="data-unused", login=login)
        elif event == "would_remove":
            line = data_blocks.would_remove_admin(path, stale, grace)
            DailyLog(channels["admin"], data_blocks.WOULD_LOG, data_blocks.WOULD_LOGGED).record(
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
            dms.post(channels["admin"], text, blocks, cls="action", key=f"data not removed {key} {error}",
                     repeat=DATA_FAILED_REPEAT)  # fmt: skip

    def round_():
        with state.locked(settings["seen"], {}) as seen:
            data_watch(data, seen, time.time(), stale, grace, say)

    return round_


def _account_exists(login):
    import pwd

    try:
        pwd.getpwnam(login)
    except KeyError:
        return False
    return True


def main(argv=None):
    from slack_bolt.adapter.socket_mode import SocketModeHandler

    argv = sys.argv if argv is None else argv
    try:
        cfg = load(argv[1])
    except config.ConfigError as e:
        print(f"cluster-bot: cannot start: {e}", file=sys.stderr)
        return EX_CONFIG
    dms = messenger(cfg)
    refused = refused_token(dms)
    if refused:
        print(f"cluster-bot: cannot start: Slack refuses the bot token: {refused}", file=sys.stderr)
        return EX_CONFIG
    ssh, channels = cfg["ssh"], cfg["channels"]

    def remote(host, service):
        return Remote(host, ssh["key"], ssh["user"], ssh["known_hosts"], service)

    features, join, unban, project, data = {}, None, None, None, None
    if cfg["bans"]["hosts"]:
        hosts = {name: remote(addr, BANS) for name, addr in cfg["bans"]["hosts"].items()}
        unban = features["unban"] = UnbanFeature(hosts)
        unban.command = cfg["command"]  # the ban list names how to ask for an unban
    settings = cfg.get("data") or {}
    if settings.get("host"):
        data = features["data"] = DataFeature(
            remote(settings["host"], SHARED_DATA), settings["kinds"], settings["root"]
        )
    gh = cfg.get("github") or {}
    if gh.get("repo"):
        from . import github, people_roster  # the roster module the role installs

        repo = github.Repo(github.App(gh["app_id"], gh["installation_id"], gh["key_file"]), gh["repo"])
        settings = {**cfg["roster"], "base": gh["base"]}
        join = JoinFeature(repo, people_roster, settings)
        features.update(join=join, leave=LeaveFeature(repo, people_roster, settings))
        if cfg.get("projects"):
            p = cfg["projects"]
            project = features["project"] = ProjectFeature(
                repo,
                people_roster,
                {**settings, "gid_min": p["gid_min"], "reserved_gids": p["reserved_gids"]},
            )
    engine = Engine(features, cfg["pending"])
    app = build(cfg, engine, join, unban, project, data, dms=dms)

    sources, slack_of = reminder_sources(cfg), {u: s for s, u in cfg["members"].items()}.get

    def remind_round():
        with state.locked(cfg["reminders"], {}) as sent:
            reminders.remind(sources, dms, slack_of, sent, time.time())

    every(REMIND_EVERY, "reminders", remind_round)

    alert_channel = (cfg.get("alerts") or {}).get("channel")
    if alert_channel:
        settled = set()  # the notices kept or found kept: each read once in this process

        def alerts_round():
            alerts.round_(dms, alert_channel, time.time(), settled,
                          lambda line: print(f"cluster-bot: alert notices: {line}", file=sys.stderr))  # fmt: skip

        every(ALERTS_EVERY, "alert notices", alerts_round)

    if join is not None:  # the account notice: once the roster's account exists here

        def welcome_round():
            onboarding.welcome_round(cfg["members"], cfg["welcomed"], _account_exists, dms,
                                     cfg.get("connect") or {}, cfg["command"])  # fmt: skip

        every(REMIND_EVERY, "account notices", welcome_round)
        # The teams the join form offers, read ahead of any /cluster join.
        every(TEAMS_EVERY, "join teams", join.read_teams)
    if project is not None:  # a deploy restarts the bot: whose role changed, told once

        def project_round():
            p = cfg["projects"]
            notify_deployed(p["deployed"], p["seen"], p["root"], slack_of, dms, projects_blocks.notice)

        every(REMIND_EVERY, "project notices", project_round)
    if unban is not None:

        def watch_round():
            with state.locked(cfg["bans"]["seen"], {}) as seen:
                watch(unban, dms, channels["admin"], seen)

        every(BAN_WATCH_EVERY, "ban watch", watch_round)
    if data is not None:
        data_round = data_rounds(dms, data, cfg, slack_of)
        every(DATA_WATCH_EVERY, "shared data", data_round)
    docs = cfg.get("notices") or {}
    if docs.get("url") and docs.get("channel"):

        def notices_round():
            docs_notices.round_(
                lambda: docs_notices.fetch_json(docs["url"]),
                dms,
                docs["channel"],
                docs["seen"],
                docs["pinned"],
                dates.day(date.today()),
                lambda line: print(f"cluster-bot: docs notices: {line}", file=sys.stderr),
                remove.log(channels["admin"]),
                mention=docs.get("mention", ""),
            )

        every(NOTICES_EVERY, "docs notices", notices_round)
    kept = cfg.get("guides") or {}
    if kept.get("url"):

        def guides_round():
            guides.round_(
                lambda: docs_notices.fetch_json(kept["url"]),
                dms,
                kept["channels"],
                kept["state"],
                dates.day(date.today()),
                lambda line: print(f"cluster-bot: channel guides: {line}", file=sys.stderr),
                guides.service_urls(cfg.get("connect") or {}),
            )

        every(GUIDES_EVERY, "channel guides", guides_round)
    SocketModeHandler(app, cfg["app_token"]).start()


if __name__ == "__main__":
    sys.exit(main())
