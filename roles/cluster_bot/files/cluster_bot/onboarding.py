"""What a person needs before their first login, from the cluster's settings only (the
bot's config `connect`: login_host, ssh_port, dashboard_url, docs_url;
roles/cluster_bot cluster_bot_connect derives each from the setting that holds it).
Private: Slack only, never the public docs.

    connect_text(connect, login="<아이디>")  -> how to log in (ssh, Grafana, the guide)
    join_text(connect, command)              -> the join reply: how an account comes
                                                about, then how to log in once it has
    welcome(connect, command, login)         -> the account notice, once the account exists
    welcome_round(members, seen_path, exists, post, connect, command)
                                             -> DM each member whose account now exists,
                                                once; the first look only records

An empty fact is left out. Nothing here names a host, port or address: a test holds it.
"""

import sys

from cluster_tools import state

from . import commands


def connect_text(connect, login="<아이디>"):
    lines = []
    host, port = connect.get("login_host"), connect.get("ssh_port")
    if host:
        flag = f"-p {port} " if port else ""
        lines.append(f"**접속**: `ssh {flag}{login}@{host}` (계정 신청 시 제출한 SSH 키 사용)")
    if connect.get("dashboard_url"):
        lines.append(f"**Grafana**: {connect['dashboard_url']}")
    if connect.get("docs_url"):
        lines.append(f"**사용 안내**: {connect['docs_url']}")
    return "\n".join(lines)


def _join_help():
    return next(s.ko for s in commands.SUBCOMMANDS if s.name == "join")


def join_text(connect, command):
    """How an account comes about (the join subcommand of COMMAND), then how to log in."""
    how = (f"**계정 받기** ({_join_help()}): `{command} join` 양식에 아이디, 이름, SSH 공개키를 입력하세요. "
           "관리자가 승인하고 계정이 생성되면 접속 방법을 DM으로 보내 드립니다.")  # fmt: skip
    text = connect_text(connect)
    return how + ("\n" + text if text else "")


def welcome(connect, command, login):
    text = connect_text(connect, login)
    return (f"계정 생성 완료: {login}\n" + (text + "\n" if text else "")
            + f"도움말: `{command} help`")  # fmt: skip


def welcome_round(members, seen_path, exists, dms, connect, command):
    """MEMBERS ({Slack member ID: login}): DM each login whose account EXISTS(login) and
    that SEEN_PATH does not list (through DMS, a cluster_tools.slack.Slack: logged for
    the administrators), then list it. The first look (no file) only records
    the accounts there are, so a new bot does not greet everyone. A DM that fails is said
    and left unlisted, tried again next round; it never stops the others."""
    with state.locked(seen_path, {}) as seen:
        first = "logins" not in seen
        known = set(seen.get("logins", []))
        for slack_id, login in sorted(members.items(), key=lambda m: m[1]):
            if login in known or not exists(login):
                continue
            if not first:
                try:
                    dms.dm(slack_id, welcome(connect, command, login), kind="welcome", login=login)
                except Exception as e:  # noqa: BLE001 - tried again next round, never stops the others
                    print(f"cluster-bot: account notice {login}: {e}", file=sys.stderr)
                    continue
            known.add(login)
        seen["logins"] = sorted(known)
