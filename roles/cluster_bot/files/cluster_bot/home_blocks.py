"""The bot's Home tab: a person's own view of the cluster, opened from the bot's profile."""

from cluster_tools import cards, rich  # the cluster's library (PYTHONPATH, roles/cluster_bot)

from . import commands
from .blocks import button

# The services a person opens in a browser, as the Home tab's buttons: (connect key, label).
LINKS = (("portal_url", "웹 포털"), ("dashboard_url", "Grafana"), ("docs_url", "사용 안내"))


def links(connect):
    """[(label, address)] of the services the bot's config gives an address (connect)."""
    return [(label, connect[key]) for key, label in LINKS if connect.get(key)]


HELP_TITLE = "도움 받기"
NOTICES_TITLE = "잡 알림"
COMMANDS_TITLE = "명령"
# Where a person stands against the rules: the Home tab's part and the /cluster usage
# reply (cluster_bot.app usage_lines), one wording for both.
USAGE_TITLE = "내 현황"
USAGE_NOTE = "자세히: 로그인 노드에서 `usage`"


def help_text(channel, group):
    """How to ask for help: in CHANNEL, one message and its thread, tagging GROUP (the
    administrators' Slack user group), with a ready-made example; under HELP_TITLE (the
    Home tab's header, help_footer's bold line)."""
    # Without an administrators' group there is no one to tag: the line and the tag go.
    tag = f"- 관리자 호출: {group} 태그\n" if group else ""
    lead = f"{group} " if group else ""
    return (
        f"- 질문: {channel}에 메시지로\n- 추가 설명과 답변: **그 메시지의 스레드**\n" + tag + "\n예시\n```\n"
        f"{lead}잡이 시작하자마자 끝납니다.\n"
        "- 잡 ID: 123456\n"
        "- 시각: 오늘 14:05\n"
        "- 오류: (메시지를 그대로 붙여넣기)\n"
        "- 시도한 방법: --mem을 늘려 다시 제출\n"
        "```"
    )


def help_footer(channel, group):
    """help_text under its title, for a message (the /cluster help reply)."""
    return f"**{HELP_TITLE}**\n{help_text(channel, group)}"


def home(
    login, muted, features, command="/cluster", help_channel="", admin_group="", web=(), cluster=(), usage=()
):
    """LOGIN's Home tab, one part a header (a noun): the services to open in a browser
    (WEB: links()); where they stand against the rules (USAGE: cluster_bot.app
    usage_lines, the CLI's rows); whether job notices reach them; the commands they have
    (FEATURES: the request kinds this cluster runs, and CLUSTER: the cluster commands, as
    cluster_bot.commands groups); how to ask for help (help_text). Everything goes through
    cluster_tools.rich; the collaboration folders follow (projects_blocks.home)."""
    blocks = [cards.title(f"{login}님의 클러스터")]
    if web:
        blocks.append({"type": "actions", "elements": [
            {"type": "button", "text": {"type": "plain_text", "text": label}, "url": url, "action_id": f"home.link.{i}"}
            for i, (label, url) in enumerate(web)]})  # fmt: skip
    if usage:
        blocks += [{"type": "divider"}, cards.title(USAGE_TITLE), *rich.blocks("\n".join(usage)),
                   rich.context(USAGE_NOTE)]  # fmt: skip
    state = "받지 않음" if muted else "받음"
    commands_text = "\n\n".join(
        f"**{title}**\n{text}" for title, text in commands.groups(command, features, cluster)
    )
    blocks += [
        {"type": "divider"},
        cards.title(NOTICES_TITLE),
        # Beside a button Slack takes only mrkdwn, which cannot show a command before a
        # particle: the state goes there, the explanation in rich text of its own.
        rich.section(f"상태: **{state}**", accessory=button("알림 켜기" if muted else "알림 끄기", "home.notices",
                                                             "on" if muted else "off")),
        *rich.blocks("- 대상: `--mail-type=END,FAIL` 지정 잡의 종료\n- 짧은 시간 안의 여러 알림: 한 메시지로 묶음"),
    ]  # fmt: skip
    if commands_text:
        blocks += [{"type": "divider"}, cards.title(COMMANDS_TITLE), *rich.blocks(commands_text)]
    if help_channel:
        blocks += [
            {"type": "divider"},
            cards.title(HELP_TITLE),
            *rich.blocks(help_text(help_channel, admin_group)),
        ]
    return {"type": "home", "blocks": blocks}
