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
{hosts {name: address}, seen} (no hosts leaves unban requests off),
accounts {queue, members, teams, logins, admins, hold_days, command} (account requests,
cluster_bot.accounts; no queue takes none),
leave {remind_days, leaving (people_leaving), grace_days, keep_days}, command (the one slash command, its
subcommands cluster_bot.commands'), data {host, kinds, root, stale_days, grace_days,
requires_notice, seen} (shared data requests, cluster_bot.data; no host leaves them off), connect
{login_host, ssh_port, portal_url, dashboard_url, docs_url} and welcomed (cluster_bot.onboarding: how to
log in, the account notice), dm_log {channel, metrics} (where the notices the bot sends a
person by DM are logged for the administrators, cluster_tools.slack.DmLog; no channel
logs none), requests {metrics} (what Slack sent that the bot did not answer as asked,
counted, cluster_bot.unanswered; none counts nothing), notify_medium (whether the cluster
tells a person anything, its cluster_person_notices; slack by default). This is people's
side of the bot: where the cluster tells nobody (none) it starts only for the administrators
(serves admins: any other request is answered that it is theirs, and no DM is sent), and
nothing of the rest needs it.

Everything goes to Slack through the one client (cluster_tools.slack.Slack), never Bolt's
own, so each call is asked whether the cluster tells people: a DM (dm()), a form or the Home
tab (views.*), and the answer to a command, which goes to the address Slack gave with it
(permit()). A notice (a decision on a request, a reminder, the account notice, a project's
change, the shared data's cleanup, a request held for its approver) is logged; the answer to
what a person just did is not.

The rounds that act on other hosts (the ban watch's sharing, the shared data's cleanup)
and those that keep the channels (the docs notices, the channels' guides) are not here:
each runs in a timer of its own (cluster_bot.rounds), so a token Slack refuses or Slack
unreachable stops the bot alone, never them.
"""

import json
import re
import sys
import threading
import time
import traceback
from pathlib import Path

from cluster_tools import config, dates, rich, state  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.notices import SLACK
from cluster_tools.notices import channel as notice_channel
from cluster_tools.slack import Error as SlackError
from cluster_tools.slack import NoAnswer as SlackNoAnswer
from cluster_tools.slack import escape, mentioning  # the library

from . import (
    account_queue,
    accounts,
    accounts_blocks,
    bans_blocks,
    commands,
    data_blocks,
    home_blocks,
    quota_blocks,
    onboarding,
    projects_blocks,
    reminders,
    unanswered,
)
from . import blocks as shared
from .accounts import leaving_deadlines, leaving_events
from .bans import SERVICE as BANS
from .bans import UnbanFeature, address
from .data import SERVICE as SHARED_DATA
from .data import DataFeature, size_of
from .data import check as data_check
from .quota import REASON, QuotaFeature
from .quota import SERVICE as QUOTA_INCREASE
from .prefs import Prefs
from .projects import ProjectFeature, notify_deployed
from .remote import Remote
from . import remove
from .requests import Engine, Failed
from .rounds import begun, succeeded
from .sender import answers_admins, messenger, tells

REMIND_EVERY = 3600
# How often the administrators are told what became of the approved account requests.
ACCOUNTS_EVERY = 60
# The answer to a command from a Slack member the roster lacks: an administrator adds them.
NOT_IN_ROSTER = "명부에 등록되지 않은 Slack 계정입니다."


# What the bot exits with when it cannot start as configured (sysexits EX_CONFIG): a config
# it cannot use, a token Slack refuses. Its unit restarts on no other failure
# (RestartPreventExitStatus): it is left failed, which HostSystemdUnitFailed reports.
EX_CONFIG = 78
# The keys the bot reads unconditionally, with their types (cluster_tools.config's way).
CONFIG_KEYS = {
    "bot_token_file": str, "app_token_file": str, "channels": dict, "command": str, "members": dict,
    "admins": list, "admin_mention": str, "pending": str, "reminders": str, "welcomed": str,
    "dm_log": dict, "prefs_file": str, "ssh": dict, "bans": dict, "leave": dict,
    # The help channel as people read it, its #name, and where each round's last success goes.
    "help_channel": str, "rounds": dict,
}  # fmt: skip


def load(path):
    """The bot's config (roles/cluster_bot) with its two tokens; ConfigError (one line
    naming the file and the key) when it cannot be used."""
    cfg = config.read(path)
    for key, kind in CONFIG_KEYS.items():
        if not isinstance(cfg.get(key), kind):
            raise config.ConfigError(f"{path}: {key} is missing or not a {kind.__name__}")
    notice_channel(cfg.get("notify_medium", SLACK), "notify_medium", path)
    # Where the state documents live: the database the failover hosts share, once the role
    # names one (cluster_tools.state).
    try:
        state.configure(cfg.get("state"))
    except config.ConfigError as e:
        raise config.ConfigError(f"{path}: state: {e}") from None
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
    or "" when it took it. No answer at all raises (cluster_tools.slack.NoAnswer): a
    start that may pass on the next try."""
    try:
        dms.call("auth.test")
    except SlackNoAnswer:
        raise
    except SlackError as e:
        return str(e)
    return ""


def build(cfg, engine, queue=None, unban=None, project=None, data=None, quota=None, *, dms):
    """The app; DMS (messenger(cfg)) sends everything: no handler takes Bolt's own client."""
    from slack_bolt import App  # the venv's; imported here so the logic tests need no Slack
    from slack_bolt.error import BoltUnhandledRequestError

    # A request no handler takes goes to the error handler below, never only to the
    # journal (cluster_bot.unanswered).
    app = App(token=cfg["bot_token"], raise_error_for_unhandled_request=True)
    unanswered_metrics = (cfg.get("requests") or {}).get("metrics", "")
    members, admins, channels = cfg["members"], set(cfg["admins"]), cfg["channels"]

    # Where the bot is the administrators' alone, it sends no DM: the form and the message
    # in their channel say what became of a request, and no line goes to the help channel.
    admins_only = answers_admins(cfg)
    if admins_only:
        channels = {**channels, "help": ""}

    def user_of(slack_id):
        return members.get(slack_id)

    slack_of = {login: slack_id for slack_id, login in members.items()}.get
    asked = cfg.get("accounts") or {}  # what an account request may ask for (cluster_bot.accounts)
    projects = (cfg.get("projects") or {}).get("deployed") or {}
    projects_root = (cfg.get("projects") or {}).get("root", "")

    def dm(slack_id, text, blocks=None, *, kind, log):
        if admins_only:
            return
        dms.dm(slack_id, text, blocks, kind=kind, login=user_of(slack_id) or slack_id, log=log)

    def name_of(slack_id, req=None):
        """Who asked, as text: a channel names a person, never mentions one (decision 12);
        a newcomer has no login yet, so the one asked for."""
        return escape(user_of(slack_id) or (req or {}).get("user") or slack_id)

    def tell(slack_id, outcome, log=False):
        """The outcome: a line in the help channel, where the cluster has one (the request's
        thread when it has one), naming the person as text, and a DM to them, logged (LOG) when
        it comes later than the ask. What a feature says (describe, the outcome) holds what
        people typed and hosts answered: plain text, escaped into each message."""
        req = outcome.request
        thread = req.get("thread_ts")
        text = (
            f"{name_of(slack_id, req)}: {escape(engine.describe(req))}: {escape(outcome.text)}"
            if req
            else escape(outcome.text)
        )
        if channels["help"]:
            dms.post(channels["help"], text, thread_ts=thread, cls=None if thread else "answer")
        dm(slack_id, escape(outcome.text), kind="request", log=log)

    def submit(slack_id, req):
        """Submit REQ for SLACK_ID; the outcome."""
        outcome = engine.submit(req)
        if outcome.status == "held":
            approvers = engine.approvers(outcome.key)
            # Held for some people (a project's owners): each gets the buttons in a DM;
            # otherwise the administrators, in their channel. Held only once one of them
            # has it: else it is withdrawn and the failure raised (the journal), so the
            # same request may be asked again.
            places = [s for s in map(slack_of, approvers) if s] or [channels["admin"]]
            told, failure, first = 0, None, None
            try:
                if channels["help"]:  # without one the asker hears by DM alone
                    first = dms.post(
                        channels["help"], f"{name_of(slack_id, req)}: {escape(engine.describe(req))}: 승인 대기",
                        cls="answer",
                    )  # fmt: skip
                for place in places:
                    try:
                        if place == channels["admin"]:
                            text, blocks = mentioning(cfg["admin_mention"], *shared.held_admin(
                                name_of(slack_id, req), escape(engine.describe_en(req)), outcome.key))  # fmt: skip
                            dms.post(place, text, blocks, cls="action", key=f"held {outcome.key}")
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
            tell(slack_id, outcome)
        return outcome

    def submit_form(ack, view, slack_id, req):
        """Submit REQ, sent with the form VIEW: the form closes and a DM says what became of
        it, or, without DMs, the form says so itself. The form is acknowledged first either
        way: Slack gives 3 seconds, and a host asked may take longer."""
        if not admins_only:
            ack()
            return submit(slack_id, req)
        ack(response_action="update", view=shared.said("처리 중"))
        outcome = submit(slack_id, req)
        dms.call("views.update", view_id=view["id"], view=json.dumps(shared.said(escape(outcome.text))))
        return outcome

    def open_form(body, view):
        """VIEW shown to whoever sent BODY, over what they are looking at."""
        dms.call("views.open", trigger_id=body["trigger_id"], view=json.dumps(view))

    prefs = Prefs(cfg["prefs_file"])

    def publish_home(slack_id):
        login = user_of(slack_id)
        if not login:
            return
        view = home_blocks.home(
            login,
            prefs.muted(login),
            engine.features,
            cfg["command"],
            cfg["help_channel"],
            cfg.get("admin_group", ""),
            home_blocks.links(cfg.get("connect") or {}),
            cfg.get("cluster_commands") or [],
            usage_lines(login, cfg),
        )
        if project is not None:
            view["blocks"] += projects_blocks.home(login, projects, projects_root)
        dms.call("views.publish", user_id=slack_id, view=json.dumps(view))

    @app.event("app_home_opened")
    def home_opened(event):
        if event.get("tab") == "home":
            publish_home(event["user"])

    @app.action(re.compile(r"home\.link\.\d+"))
    def home_link(ack):
        ack()  # a link button opens its address itself; Slack still tells the app

    @app.action("home.notices")
    def notices(ack, body, action):
        ack()
        login = user_of(body["user"]["id"])
        if login:
            prefs.set_muted(login, action["value"] == "off")
            publish_home(body["user"]["id"])

    connect = cfg.get("connect") or {}

    def answer(respond, text):
        """TEXT to whoever used a command, a shortcut or a button, where they did, seen by
        them alone: through the request's own response_url, which Slack gives for every
        place. chat.postEphemeral reaches only a channel the bot is in, so /<cluster> help in
        a DM or another channel ended in channel_not_found and no answer (2026-12-13)."""
        said = {**rich.message(text), "response_type": "ephemeral", "replace_original": False}
        dms.permit("response_url", said)
        sent = respond(**said)
        if sent.status_code != 200:
            print(f"cluster-bot: an answer Slack refused: {sent.status_code} {sent.body}", file=sys.stderr)

    if admins_only:

        @app.middleware
        def administrators_alone(ack, body, respond, next):  # noqa: A002 - Bolt passes it by this name
            """Before every listener: anybody else is told whose this app is, and nothing runs.
            Bolt takes what this returns for the request's answer when next() was not called."""
            if (body.get("user_id") or (body.get("user") or {}).get("id")) in admins:
                return next()
            if body.get("command"):
                answer(respond, "클러스터 관리자만 사용할 수 있습니다.")
            return ack()

    # The subcommands' handlers: each is asked only where the cluster takes its request
    # (cluster_command).
    def join_command(body, respond):
        user, for_others = user_of(body["user_id"]), body["user_id"] in admins
        if user and not for_others:  # an administrator asks for somebody else
            answer(respond, "이미 계정이 있습니다.\n" + onboarding.connect_text(connect, user))
            return
        open_form(body, accounts_blocks.join_form(asked["members"], asked["teams"], for_others))

    @app.view("join.submit")
    def join_submit(ack, body, view):
        v, slack_id = view["state"]["values"], body["user"]["id"]
        chosen = {k: v[k]["v"]["selected_option"]["value"] for k in ("member", "team") if k in v}
        whose = (v["slack"]["v"].get("selected_user") or "") if "slack" in v else slack_id
        req = {"kind": "join", "user": v["login"]["v"]["value"].strip(), "name": v["name"]["v"]["value"].strip(),
               "member": chosen.get("member", ""), "account": chosen.get("team", ""), "key": v["key"]["v"]["value"],
               "slack": whose, "asked_by": user_of(slack_id) or slack_id}  # fmt: skip
        if submit_form(ack, view, slack_id, req).status != "refused" and whose == slack_id:
            dm(body["user"]["id"], onboarding.join_text(connect, cfg["command"]), kind="join", log=False)

    def leave_command(body, respond):
        user = user_of(body["user_id"])
        if not user and body["user_id"] not in admins:
            answer(respond, "정리할 계정이 없습니다.")
            return
        leave = cfg.get("leave") or {}
        view = accounts_blocks.leave_form(
            user,
            body["user_id"] in admins,
            dates.day(time.time()),
            leave.get("grace_days"),
            leave.get("keep_days"),
            asked["hold_days"],
        )
        open_form(body, view)

    @app.view("leave.submit")
    def leave_submit(ack, body, view):
        slack_id, values = body["user"]["id"], view["state"]["values"]
        if slack_id in admins and "login" in values:
            login = values["login"]["v"]["value"].strip()
        else:
            login = user_of(slack_id)  # anyone else may give back only their own account
        if login:
            kind = values["how"]["v"]["selected_option"]["value"]
            req = {"kind": kind, "user": login, "slack": slack_of(login) or "",
                   "asked_by": user_of(slack_id) or slack_id}  # fmt: skip
            if kind == accounts_blocks.LEAVE:
                req["ends"] = values["ends"]["v"]["selected_date"]
            submit_form(ack, view, slack_id, req)
        else:
            ack()

    @app.action(accounts_blocks.STOP)
    def stop_request(ack, body, respond, action):
        """An approved account request ended before it is applied, or before the files go."""
        ack()
        admin, key = body["user"]["id"], action["value"]
        if admin not in admins:
            answer(respond, "Only an administrator may stop it.")
            return
        name = user_of(admin) or admin
        try:
            queue.stop(key, name)
        except account_queue.Refused as e:
            answer(respond, f"Not stopped: {escape(str(e))}")
            return
        text, blocks = shared.decided(body["message"], f"Stopped by {escape(name)}.")
        dms.update(body["channel"]["id"], body["message"]["ts"], text, blocks)
        queue.told(key, "stopped")

    def unban_command(body, respond):
        if not user_of(body["user_id"]):
            answer(respond, NOT_IN_ROSTER)
            return
        open_form(body, bans_blocks.unban_form())

    @app.view("unban.submit")
    def unban_submit(ack, body, view):
        v = view["state"]["values"]
        ip = address(v["ip"]["v"]["value"])
        if ip is None:
            ack(response_action="errors", errors={"ip": "IP 주소 형식이 아닙니다 (예: 203.0.113.7)"})
            return
        slack_id = body["user"]["id"]
        user = user_of(slack_id)
        if user:
            submit_form(
                ack,
                view,
                slack_id,
                {"kind": "unban", "user": user, "ip": ip, "reason": v["reason"]["v"]["value"] or ""},
            )
        else:
            ack()

    # Collaboration folders (cluster_bot.projects): the Home tab's buttons and menu, and
    # the forms they open.
    def project_req(slack_id, op, name, **more):
        login = user_of(slack_id)
        return {"kind": "project", "op": op, "user": login, "project": name, **more} if login else None

    def logins(slack_ids):
        """The roster logins of Slack members, and the members the roster lacks."""
        found = [user_of(s) for s in slack_ids]
        return [x for x in found if x], [s for s, x in zip(slack_ids, found) if not x]

    def project_command(body, respond):
        if not user_of(body["user_id"]):
            answer(respond, NOT_IN_ROSTER)
            return
        open_form(body, projects_blocks.new_form(cfg["projects"]["places"]))

    # Shared data (cluster_bot.data): the request form.
    def data_command(body, respond):
        if not user_of(body["user_id"]):
            answer(respond, NOT_IN_ROSTER)
            return
        open_form(body, data_blocks.form(data.kinds))

    @app.view("data.submit")
    def data_submit(ack, body, view):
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
            submit(slack_id, req)

    # Temporary larger disk limits (cluster_bot.quota): the request, or giving it back.
    def quota_command(body, respond):
        user = user_of(body["user_id"])
        if not user:
            answer(respond, NOT_IN_ROSTER)
            return
        try:
            mine, now = quota.of(user)
        except Failed as e:
            print(f"cluster-bot: quota: the increases could not be read: {e}", file=sys.stderr)
            answer(respond, "임시 증량 현황을 읽지 못했습니다. 잠시 뒤 다시 시도하세요.")
            return
        fs = quota.filesystem
        view = quota_blocks.back_form(fs, mine) if mine else quota_blocks.ask_form(fs, now, REASON)
        open_form(body, view)

    @app.view("quota.ask")
    def quota_ask(ack, body, view):
        reason = " ".join((view["state"]["values"]["reason"]["v"]["value"] or "").split())
        if not reason:
            ack(response_action="errors", errors={"reason": "사유를 입력하세요"})
            return
        ack()
        user = user_of(body["user"]["id"])
        if user:
            submit(body["user"]["id"], {"kind": "quota", "op": "ask", "user": user, "reason": reason})

    @app.view("quota.back")
    def quota_back(ack, body, view):
        ack()
        user = user_of(body["user"]["id"])
        if user:
            submit(body["user"]["id"], {"kind": "quota", "op": "back", "user": user})

    def help_command(body, respond, before=""):
        footer = home_blocks.help_footer(cfg["help_channel"], cfg.get("admin_group", ""))
        text = commands.help_lines(command, engine.features, footer, cfg.get("cluster_commands") or [])
        answer(respond, before + text)

    def usage_command(body, respond):
        login = user_of(body["user_id"])
        text = ("\n".join([f"**{login}님의 {home_blocks.USAGE_TITLE}**", *usage_lines(login, cfg), "",
                           home_blocks.USAGE_NOTE])
                if login else NOT_IN_ROSTER)  # fmt: skip
        answer(respond, text)

    # The one slash command (cfg command, /<cluster>): every request is a subcommand, the
    # table cluster_bot.commands.SUBCOMMANDS names them, and each has its handler here.
    handlers = {
        "join": join_command,
        "leave": leave_command,
        "unban": unban_command,
        "project": project_command,
        "data": data_command,
        "quota": quota_command,
        "usage": usage_command,
        "help": help_command,
    }
    command = cfg["command"]

    # Every slash command Slack sends is this app's own (Socket Mode gets no other app's),
    # so each is answered whatever its name: Slack's copy of the app keeps the name it
    # had until the owner imports the manifest again (the deploy writes it), and a name
    # other than the bot's is counted so the administrators are told to.
    @app.command(re.compile(r"^/"))
    def cluster_command(ack, body, respond):
        ack()
        if body.get("command") != command:
            unanswered.record(unanswered_metrics, body, "renamed")
        name, _ = commands.parse(body.get("text", ""))
        if name not in {s.name for s in commands.offered(engine.features)}:
            help_command(body, respond, f"이 클러스터에는 없는 기능입니다: `{command} {name}`\n\n")
            return
        handlers[name](body, respond)

    @app.action("project.new")
    def project_new(ack, body):
        ack()
        open_form(body, projects_blocks.new_form(cfg["projects"]["places"]))

    @app.action("project.join")
    def project_join(ack, body):
        ack()
        view = projects_blocks.join_form(projects, user_of(body["user"]["id"]))
        if view is None:
            dm(body["user"]["id"], "참여를 요청할 공동작업 폴더가 없습니다.", kind="project", log=False)
            return
        open_form(body, view)

    @app.action("project.menu")
    def project_menu(ack, body, action):
        ack()
        op, name = action["selected_option"]["value"].split(":", 1)
        slack_id = body["user"]["id"]
        if op == "manage":
            open_form(body, projects_blocks.manage_form(name))
        elif op == "purpose":
            purpose = (projects.get(name) or {}).get("purpose", "")
            open_form(body, projects_blocks.purpose_form(name, purpose))
        else:  # leave, close: the request itself (each says what it will do in its DM)
            req = project_req(slack_id, op, name)
            if req:
                submit(slack_id, req)

    @app.view("project.new.submit")
    def project_new_submit(ack, body, view):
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
            submit(slack_id, req)

    @app.view("project.join.submit")
    def project_join_submit(ack, body, view):
        ack()
        v, slack_id = view["state"]["values"], body["user"]["id"]
        req = project_req(slack_id, "join", v["project"]["v"]["selected_option"]["value"],
                          role=v["role"]["v"]["selected_option"]["value"])  # fmt: skip
        if req:
            submit(slack_id, req)

    @app.view("project.manage.submit")
    def project_manage_submit(ack, body, view):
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
            submit(slack_id, req)

    @app.view("project.purpose.submit")
    def project_purpose_submit(ack, body, view):
        ack()
        slack_id = body["user"]["id"]
        purpose = (view["state"]["values"]["purpose"]["v"]["value"] or "").strip()
        req = project_req(slack_id, "purpose", view["private_metadata"], purpose=purpose)
        if req:
            submit(slack_id, req)

    # One of the bot's messages deleted by an administrator (cluster_bot.remove): only they
    # see the answer.
    deletes = remove.log(channels.get("admin", ""))

    @app.shortcut(remove.SHORTCUT)
    def delete_message(ack, shortcut, respond):
        ack()
        user, channel, message = shortcut["user"]["id"], shortcut["channel"]["id"], shortcut["message"]
        text = remove.run(dms, user=user, name=user_of(user) or user, channel=channel, ts=message["ts"],
                          thread_ts=message.get("thread_ts"), admins=admins,
                          known=(cfg.get("tidy") or {}).get("known") or {}, deletes=deletes)  # fmt: skip
        answer(respond, text)

    @app.action("request.approve")
    @app.action("request.deny")
    def decide(ack, body, respond, action):
        ack()
        admin = body["user"]["id"]
        # An administrator, or one of the people the request is held for (a project's owners).
        if admin not in admins and user_of(admin) not in engine.approvers(action["value"]):
            dm(admin, "이 요청을 승인할 권한이 없습니다.", kind="request", log=False)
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
            answer(respond, line)
            return
        # The held message keeps all it said, its buttons gone, the decision below it.
        queued = outcome.data.get("queued")  # an account request: applied later, stopped until then
        if queued:
            queue.place(queued, channel, body["message"]["ts"])
        text, blocks = shared.decided(
            body["message"], line, *([accounts_blocks.stop(queued)] if queued else [])
        )
        dms.update(channel, body["message"]["ts"], text, blocks)
        if req.get("slack_id"):
            tell(outcome.request["slack_id"], outcome, log=True)

    # Registered last, so every handler above is asked first. A link button made
    # elsewhere (a notice's, from the docs, under an action id Slack gave it) opens its
    # address itself and still tells the app: unanswered, Slack shows the person a
    # warning beside the button (2026-12-06, "Unhandled request" at each click of a
    # notice's button). An action that is no link and has no handler is counted.
    @app.action(re.compile(r".*"))
    def any_other(ack, action, body):
        ack()
        if not action.get("url"):
            unanswered.record(unanswered_metrics, body, "unhandled")

    # What no handler took (a form, event or shortcut the bot has not, of Slack's copy of
    # the app or an older message), and a handler that raised: counted, never only a
    # journal line. Bolt answers Slack itself (404 unhandled, 500 failed).
    @app.error
    def unanswered_request(error, body):
        if isinstance(error, BoltUnhandledRequestError):
            unanswered.record(unanswered_metrics, body, "unhandled")
            return
        # All three: the exception alone is taken from Python 3.10 on, and Rocky Linux 9 has 3.9.
        traceback.print_exception(type(error), error, error.__traceback__)
        unanswered.record(unanswered_metrics, body, "failed")

    return app


def usage_lines(login, cfg, path=None):
    """LOGIN's place against every rule, one row a line, as the CLI's usage shows them
    (cluster_tools.rules overview and lines, one function for both), with the membership
    end from the bot's own roster copy; the login node limits stay the CLI's (usage
    login-node on that node). The Home tab puts them under home_blocks.USAGE_TITLE, the
    /<cluster> usage reply under the person's name; both end with USAGE_NOTE."""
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


def event_sources(cfg):
    """What the bot tells people once it was done (cluster_bot.reminders tell_done): a
    leaving person's new jobs held, and their login stopped."""
    leaving = cfg["leave"]["leaving"]
    return {
        "leave-hold": reminders.Events(lambda: leaving_events(leaving, "hold"), accounts_blocks.leave_held),
        "leave-login": reminders.Events(
            lambda: leaving_events(leaving, "login"), accounts_blocks.leave_login_stopped
        ),
    }


def every(seconds, name, round_, done=None, start=None):
    """ROUND_() now and then every SECONDS, on a thread of its own; a failed round is
    printed and the next one runs. DONE(NAME) after each round that raised nothing: its
    last success (cluster_bot.rounds succeeded), START(NAME) before the first (begun), whose staleness alert says a round that
    keeps failing, which the journal alone kept to itself."""
    label = name.replace(" ", "-")

    def record(how):
        if how is not None:
            try:
                how(label)
            except OSError as e:
                print(f"cluster-bot: {name}: its record not written: {e}", file=sys.stderr)

    def loop():
        record(start)
        while True:
            try:
                round_()
            except Exception as e:  # noqa: BLE001 - one failed round must not stop the next
                print(f"cluster-bot: {name}: {e}", file=sys.stderr)
            else:
                record(done)
            time.sleep(seconds)

    threading.Thread(target=loop, name=name, daemon=True).start()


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
    except state.StateError as e:  # the database is still starting: the unit starts it again
        print(f"cluster-bot: cannot start yet: {e}", file=sys.stderr)
        return e.status
    if not tells(cfg) and not answers_admins(cfg):  # nobody it could answer
        print("cluster-bot: cannot start: the cluster tells no one (notify_medium none)", file=sys.stderr)
        return EX_CONFIG
    dms = messenger(cfg)
    refused = refused_token(dms)
    if refused:
        print(f"cluster-bot: cannot start: Slack refuses the bot token: {refused}", file=sys.stderr)
        return EX_CONFIG
    ssh = cfg["ssh"]

    def remote(host, service):
        return Remote(host, ssh["key"], ssh["user"], ssh["known_hosts"], service)

    kinds = commands.features(cfg)
    features, queue, unban, project, data, quota = {}, None, None, None, None, None
    if "unban" in kinds:
        hosts = {name: remote(addr, BANS) for name, addr in cfg["bans"]["hosts"].items()}
        unban = features["unban"] = UnbanFeature(hosts, cfg["command"])
    if "data" in kinds:
        settings = cfg["data"]
        data = features["data"] = DataFeature(
            remote(settings["host"], SHARED_DATA), settings["kinds"], settings["root"]
        )
    if "quota" in kinds:
        settings = cfg["quota"]
        quota = features["quota"] = QuotaFeature(
            remote(settings["host"], QUOTA_INCREASE), settings["filesystem"]
        )
    if "join" in kinds:
        from . import people_roster  # the roster module the role installs

        queue = account_queue.Queue(cfg["accounts"]["queue"])
        settings = {**cfg["accounts"], "linked": cfg["members"]}
        features.update(accounts.features(settings, queue, people_roster.logins))
    if "project" in kinds:
        from . import github, people_roster  # the roster module the role installs

        gh = cfg["github"]
        repo = github.Repo(github.App(gh["app_id"], gh["installation_id"], gh["key_file"]), gh["repo"])
        settings = {**cfg["roster"], "base": gh["base"]}
        project = features["project"] = ProjectFeature(
            repo, people_roster, {**settings, "gid_min": cfg["projects"]["gid_min"]}
        )
    engine = Engine(features, cfg["pending"])
    app = build(cfg, engine, queue, unban, project, data, quota, dms=dms)

    sources, slack_of = reminder_sources(cfg), {u: s for s, u in cfg["members"].items()}.get
    events = event_sources(cfg)
    # Each round's last success, beside the rounds' units' (cluster_bot.rounds).
    metrics = cfg["rounds"]["metrics"]
    done, start = (lambda name: succeeded(metrics, name)), (lambda name: begun(metrics, name))

    def remind_round():
        with state.locked(cfg["reminders"], {}) as sent:
            unread = reminders.remind(sources, dms, slack_of, sent, time.time())
            unread += reminders.tell_done(events, dms, slack_of, sent.setdefault("done", {}), time.time())
        if unread:  # after what was sent is recorded: no success of this round (every)
            raise RuntimeError("; ".join(unread))

    people = not answers_admins(cfg)  # a bot of the administrators' alone tells nobody else
    if people:
        every(REMIND_EVERY, "reminders", remind_round, done, start)

    if queue is not None and people:  # the account notice: once the roster's account exists here

        def welcome_round():
            onboarding.welcome_round(cfg["members"], cfg["welcomed"], _account_exists, dms,
                                     cfg.get("connect") or {}, cfg["command"])  # fmt: skip

        every(REMIND_EVERY, "account notices", welcome_round, done, start)
    if queue is not None:

        def account_requests_round():
            failures = accounts.tell(queue, dms, cfg["channels"]["admin"])
            if failures:
                raise RuntimeError("; ".join(failures))

        every(ACCOUNTS_EVERY, "account requests", account_requests_round, done, start)
    if project is not None:  # a deploy restarts the bot: whose role changed, told once

        def project_round():
            p = cfg["projects"]
            notify_deployed(p["deployed"], p["seen"], p["root"], slack_of, dms, projects_blocks.notice)

        every(REMIND_EVERY, "project notices", project_round, done, start)
    SocketModeHandler(app, cfg["app_token"]).start()


if __name__ == "__main__":
    sys.exit(main())
