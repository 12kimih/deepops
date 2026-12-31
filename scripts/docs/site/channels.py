"""The Slack channels' guides: one text for each kind of channel, the same in every cluster
(guides/<ROLE>.md beside this file), written to a docs site as channels.json, which the
cluster's bot keeps each channel in step with (roles/cluster_bot, cluster_bot.channels:
purpose, topic, canvas, bookmarks). Each site had its own copy of them until 2026-12-26, and
no two channels of one kind read alike. A site gives what differs, all of it in its
data/site.json: the channels it has and their names, whether people ask the bot for
anything, whether they are told anything, the schedules. A channel it has not has no guide in
its channels.json, and a cluster without a chat (chat empty) has no channels.json. Where
people do not use the cluster's Slack (services.slack false) and its bot keeps the
administrators' channels all the same (chat.kept, their purposes), those alone have one, and
no page tells people of them: no name of one is in the data, and no guide's table line shows.

    guides/<ROLE>.md  ROLE is the channel's purpose (announce, help, status, admin); the
                      channel's name is the cluster's (data/site.json chat.channels)
      ---
      purpose: one line (at most 250 characters, Slack's limit)
      topic: one line (the same)
      title: the canvas's title
      table: the channel's line in the help page's table (left out: not listed)
      bookmark: :emoji: | title | link     (one line each, in order)
      ---
      the canvas, in Markdown

A link is a docs page (guide/storage.md) or a site file; the export makes it absolute, and
a page the site lacks is refused.
[[if:FACT]]...[[end]], within a line, is kept where FACT is true of the cluster (facts();
[[if:!FACT]] where it is not), and a line that held nothing else goes with it.
Placeholders, filled from data/site.json so no fact is typed twice:
  [[admins]]          the administrators' group handle
  [[/cluster]]        the bot's slash command
  [[bot.subcommands]] its subcommands as a table, with their Korean help
  [[commands]]        the cluster commands as a table, with their Korean summaries
  [[rule:gpu-idle]]   the rule on jobs leaving their GPUs idle (blocks.py rule:ID)
  [[reports]]         the status channel's reports as a table: when, what
  [[reports:inline]]  the same on one line
  [[reports:names]]   the reports' names, in a sentence
  [[report:NAME]]     one report's name (site.json report_titles)
  [[events]]          what the cluster says at a moment people were told of (site.json
                      events), as this channel's guide puts it: in the channel a
                      maintenance's start and end are said in, that they are; in the
                      announcement channel, where they are; elsewhere nothing
  [[term:idle_job]]   the one name for a job with an allocated GPU that sat idle (the glossary's)
  [[#ROLE]]           that channel: left for the bot, which writes a mention in the
                      canvas and the channel's name in a purpose or topic; one the
                      cluster has

Standard library only.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blocks  # noqa: E402
import urls  # noqa: E402

GUIDES = Path(__file__).resolve().parent / "guides"
ROLES = ("help", "announce", "status", "admin")  # the help page's table order
LIMIT = 250
# A channel's name where the data does not give it (chat.kept), as long as Slack lets one be.
UNNAMED = "#" + "x" * 80
# The innermost [[if:FACT]]...[[end]] of a line.
CONDITION = re.compile(r"\[\[if:(!?)([a-z]+)\]\]((?:(?!\[\[if:|\[\[end\]\]).)*)\[\[end\]\]")
PLACEHOLDER = re.compile(r"\[\[([^\]]+)\]\]")
FIELDS = ("purpose", "topic", "title")
DAYS = {"Mon": "월요일", "Tue": "화요일", "Wed": "수요일", "Thu": "목요일", "Fri": "금요일", "Sat": "토요일",
        "Sun": "일요일"}  # fmt: skip
CALENDAR = re.compile(r"(?:(Mon|Tue|Wed|Thu|Fri|Sat|Sun) +)?\*-\*-\* +(\d{2}):(\d{2})(?::00)?")
# A day of every month: "*-*-01 09:00:00" -> 매월 1일 09:00.
MONTHLY = re.compile(r"\*-\*-(\d{2}) +(\d{2}):(\d{2})(?::00)?")
# What each of the status channel's reports holds (site.json reports); its message's title
# is the code's (site.json report_titles), never typed here; {idle_job}: the glossary's.
REPORTS = {
    "usage": "할당된 GPU, 오늘의 사용자별 GPU 시간, GPU 종류와 QoS별 사용 시간, 실행 중인 잡과 대기 중인 잡, {idle_job}",
    "disk": "사용자별, 공간별 스토리지 사용량, 경고 수준 초과 사용자",
    "weekly": "지난 한 주의 사용자별 GPU 시간과 GPU 유휴 시간, GPU 종류와 QoS별 사용 시간",
    "monthly": "지난달의 사용자별 GPU 시간과 GPU 유휴 시간, GPU 종류와 QoS별 사용 시간",
}


def when(schedule):
    """A systemd OnCalendar value as Korean reads it: hourly -> 매시간, "Mon *-*-* 09:00:00"
    -> 월요일 09:00. Another form is refused, so the generator learns it before a page
    says it wrong."""
    named = {"hourly": "매시간", "daily": "매일 00:00", "weekly": "월요일 00:00"}
    if schedule in named:
        return named[schedule]
    m = MONTHLY.fullmatch(schedule.strip())
    if m:
        return f"매월 {int(m.group(1))}일 {m.group(2)}:{m.group(3)}"
    m = CALENDAR.fullmatch(schedule.strip())
    if not m:
        raise ValueError(f"schedule {schedule!r}: teach scripts/docs/site/channels.py when() this form")
    return f"{DAYS[m.group(1)] if m.group(1) else '매일'} {m.group(2)}:{m.group(3)}"


def facts(data, root=None):
    """What a guide's [[if:FACT]] may ask of the cluster: {FACT: whether it is so}."""
    svc, has = data["services"], roles(data)
    return {
        "requests": bool(svc.get("bot")),  # people ask the bot, and its administrators approve
        "told": svc.get("notify") not in (None, "none"),  # people are told what concerns them
        "projects": bool(svc.get("shared_space")),
        "help": "help" in has,
        "ask": used(data) and "help" not in has,  # people read the channels and have none to ask in
        "news": (urls.docs_dir(root) / "news/index.md").is_file(),
    }


def chosen(text, so):
    """TEXT with each [[if:FACT]]...[[end]] kept or taken out by SO (facts()); a line that
    held nothing else goes with it, and of the blank lines it leaves one stays."""

    def one(m):
        if m[2] not in so:
            raise ValueError(f"[[if:{m[2]}]]: no such fact ({', '.join(so)})")
        return m[3] if so[m[2]] != bool(m[1]) else ""

    out = []
    for line in text.split("\n"):
        had = line
        while CONDITION.search(line):
            line = CONDITION.sub(one, line)
        if "[[if:" in line or "[[end]]" in line:
            raise ValueError(f"{had!r}: [[if:FACT]] and its [[end]] stand on one line")
        if line.strip() or not had.strip():
            out.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out))


def parse(role, text):
    """{role, purpose, topic, title, table, bookmarks [{emoji, title, link}], markdown} of
    the guide TEXT of the channel ROLE."""
    match = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S)
    if not match:
        raise ValueError(f"{role}: front matter (--- ... ---) missing")
    out = {"role": role, "table": "", "bookmarks": [], "markdown": match.group(2).strip() + "\n"}
    for line in match.group(1).splitlines():
        key, sep, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if not sep:
            raise ValueError(f"{role}: {line!r} is not key: value")
        if key == "bookmark":
            parts = [p.strip() for p in value.split("|")]
            if len(parts) != 3 or not re.fullmatch(r":[a-z0-9_+-]+:", parts[0]):
                raise ValueError(f"{role}: bookmark is ':emoji: | title | link', not {value!r}")
            out["bookmarks"].append(dict(zip(("emoji", "title", "link"), parts)))
        elif key in (*FIELDS, "table"):
            out[key] = value
        else:
            raise ValueError(f"{role}: unknown key {key!r}")
    if missing := [f for f in FIELDS if not out.get(f)]:
        raise ValueError(f"{role}: needs {', '.join(missing)}")
    return out


def sources(data, root=None):
    """The guide of each kind of channel the cluster has, as it reads there."""
    so = facts(data, root)
    return {r: parse(r, chosen((GUIDES / f"{r}.md").read_text(), so)) for r in ROLES if r in roles(data)}


def _table(header, rows):
    return blocks.table(header, rows).rstrip("\n")


def events(data, role):
    """The line of the guide of the channel ROLE on a maintenance's start and end
    (site.json events.maintenance, the role of the channel they are said in)."""
    said = (data.get("events") or {}).get("maintenance")
    if said and said == role:
        return "점검의 시작, 종료, 연장은 이 채널에서 알려 드립니다."
    if said and role == "announce":
        return f"점검의 시작과 종료는 [[#{said}]]에서 알려 드립니다."
    return ""


def used(data):
    """Whether people use the cluster's Slack channels (site.json services.slack)."""
    return bool(data["services"].get("slack"))


def roles(data):
    """The purposes of the channels a guide may be of or name: people's (chat.channels),
    or, where people use none, those the bot keeps for the administrators (chat.kept)."""
    return set(data["chat"].get("channels") or {}) if used(data) else set(data["chat"].get("kept") or ())


def fill(text, data, role=""):
    """TEXT with every placeholder but [[#ROLE]] filled from DATA, as the guide of the
    channel ROLE; an unknown one raises."""
    chat, bot = data["chat"], data.get("bot") or {}

    def one(m):
        name = m.group(1)
        if name.startswith("#"):
            if name[1:] not in ROLES:
                raise ValueError(f"[[{name}]]: no such channel role")
            if name[1:] not in roles(data):
                raise ValueError(f"[[{name}]]: the cluster has no such channel (site.json chat)")
            return m.group(0)
        if name == "events":
            return events(data, role)
        if name == "admins":
            return chat.get("admin_group") or "관리자"
        if name in ("/cluster", "bot.subcommands") and not data["services"].get("bot"):
            raise ValueError(f"[[{name}]]: the cluster runs no bot (site.json services.bot)")
        if name == "/cluster":
            return bot["command"]
        if name == "bot.subcommands":
            return blocks.bot_subcommands(data).rstrip("\n")
        if name == "commands":
            return blocks.commands_table(data).rstrip("\n")
        if name.startswith("rule:"):
            return blocks.rule_block(data, name.removeprefix("rule:")).strip()
        if name == "reports":
            idle = blocks.term(data, "idle_job")
            return _table(("시각", "내용"), [(when(data["reports"][k]), f"{data['report_titles'][k]}: {what.format(idle_job=idle)}")
                                             for k, what in REPORTS.items()])  # fmt: skip
        if name == "reports:inline":
            return " | ".join(f"{when(data['reports'][k])} {data['report_titles'][k]}" for k in REPORTS)
        if name == "reports:names":
            return ", ".join(data["report_titles"][k] for k in REPORTS)
        if name.startswith("report:"):
            return data["report_titles"][name.removeprefix("report:")]
        if name.startswith("term:"):
            return blocks.term(data, name.removeprefix("term:"))
        raise ValueError(f"[[{name}]]: unknown placeholder")

    return PLACEHOLDER.sub(one, text)


def _link(target, root, base):
    """TARGET absolute; a docs page that does not exist raises."""
    if re.match(r"[a-z][a-z0-9+.-]*:", target):
        return target
    path = target.partition("#")[0]
    if path.endswith(".md") and not (urls.docs_dir(root) / path).is_file():
        raise ValueError(f"link {target}: no page docs/{path}")
    return urls.page_url(base, "index.md", target)


def channel(guide, data, root=None):
    base = urls.site_url(root)
    names = data["chat"].get("channels") or {}
    shown = {f: fill(guide[f], data, guide["role"]) for f in ("purpose", "topic")}
    for field, value in shown.items():  # as Slack will hold it: each [[#ROLE]] a name
        as_set = re.sub(r"\[\[#([a-z]+)\]\]", lambda m: names.get(m.group(1), UNNAMED), value)
        if len(as_set) > LIMIT:
            raise ValueError(f"{guide['role']}: the {field} is {len(as_set)} characters; Slack keeps {LIMIT}")
    markdown = urls.LINK.sub(
        lambda m: f"[{m.group(1)}]({_link(m.group(2), root, base)})",
        fill(guide["markdown"], data, guide["role"]),
    )
    return {
        **shown,
        "canvas": {"title": guide["title"], "markdown": markdown},
        "bookmarks": [
            {"title": b["title"], "url": _link(b["link"], root, base), "emoji": b["emoji"]}
            for b in guide["bookmarks"]
        ],  # fmt: skip
    }


def document(data, root=None):
    """The guide of every channel the cluster has (channels.json)."""
    return {"channels": {role: channel(g, data, root) for role, g in sources(data, root).items()}}


def help_table(data, root=None):
    """The help page's table: each listed channel's name and line, in ROLES order."""
    guides = sources(data, root)
    rows = [
        (f"`{blocks.channel_name(data, r)}`", fill(guides[r]["table"], data))
        for r in ROLES
        if r in guides and guides[r]["table"]
    ]
    return _table(("Slack 채널", "용도"), rows) + "\n"
