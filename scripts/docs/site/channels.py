"""The Slack channels' guides: one source per channel in a docs site's slack/<ROLE>.md,
written to the site as channels.json, which the cluster's bot keeps each channel in step
with (roles/cluster_bot, cluster_bot.channels: purpose, topic, canvas, bookmarks). A
cluster without a chat (site.json chat empty) has no slack/ directory. Where people do not
use the cluster's Slack (services.slack false) and its bot keeps the administrators'
channels all the same (chat.kept, their purposes), the site holds a guide for each of
those, and no page tells people of them: no name of one is in the data, and a guide gives
no table line.

    slack/<ROLE>.md   ROLE is the channel's purpose (announce, help, status, admin); the
                      channel's name is the cluster's (data/site.json chat.channels)
      ---
      purpose: one line (at most 250 characters, Slack's limit)
      topic: one line (the same)
      title: the canvas's title
      table: the channel's line in the help page's table (left out: not listed)
      bookmark: :emoji: | title | link     (one line each, in order)
      ---
      the canvas, in Markdown

A link is a docs page (guide/storage.md) or a site file; the export makes it absolute.
Placeholders, filled from data/site.json so no fact is typed twice:
  [[admins]]          the administrators' group handle
  [[/cluster]]        the bot's slash command
  [[bot.subcommands]] its subcommands as a table, with their Korean help
  [[commands]]        the cluster commands as a table, with their Korean summaries
  [[rule:gpu-idle]]   the rule on jobs leaving their GPUs idle (blocks.py rule:ID)
  [[reports]]         the status channel's reports as a table: when, what
  [[reports:inline]]  the same on one line
  [[reports:names]]   the reports' names, in a sentence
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

SOURCES = "slack"
ROLES = ("help", "announce", "status", "admin")  # the help page's table order
LIMIT = 250
# A channel's name where the data does not give it (chat.kept), as long as Slack lets one be.
UNNAMED = "#" + "x" * 80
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
    "usage": "GPU별 사용자, 남은 GPU, {idle_job}",
    "weekly": "지난 한 주의 사용자별 GPU 시간과 GPU 유휴 시간, GPU 종류와 QoS별 사용 시간",
    "monthly": "지난달의 사용자별 GPU 시간과 GPU 유휴 시간, GPU 종류와 QoS별 사용 시간",
    "disk": "사용자별, 공간별 스토리지 사용량, 경고 수준 초과 사용자",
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


def parse(path):
    """{role, purpose, topic, title, table, bookmarks [{emoji, title, link}], markdown}."""
    text = path.read_text()
    match = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S)
    if not match:
        raise ValueError(f"{path.name}: front matter (--- ... ---) missing")
    out = {"role": path.stem, "table": "", "bookmarks": [], "markdown": match.group(2).strip() + "\n"}
    for line in match.group(1).splitlines():
        key, sep, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if not sep:
            raise ValueError(f"{path.name}: {line!r} is not key: value")
        if key == "bookmark":
            parts = [p.strip() for p in value.split("|")]
            if len(parts) != 3 or not re.fullmatch(r":[a-z0-9_+-]+:", parts[0]):
                raise ValueError(f"{path.name}: bookmark is ':emoji: | title | link', not {value!r}")
            out["bookmarks"].append(dict(zip(("emoji", "title", "link"), parts)))
        elif key in (*FIELDS, "table"):
            out[key] = value
        else:
            raise ValueError(f"{path.name}: unknown key {key!r}")
    missing = [f for f in FIELDS if not out.get(f)]
    if missing or out["role"] not in ROLES:
        raise ValueError(f"{path.name}: needs {', '.join(FIELDS)}; the file is named after one of {ROLES}")
    return out


def sources(root=None):
    return {g["role"]: g for g in map(parse, sorted((urls.site_root(root) / SOURCES).glob("*.md")))}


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
    """Every channel's guide. Where people do not use the cluster's Slack (site.json
    services.slack), one for each channel its bot keeps for the administrators
    (chat.kept) and no other, none with a line for the help page's table."""
    guides = sources(root)
    if not used(data):
        kept = roles(data)
        if extra := sorted(set(guides) - kept):
            raise ValueError(
                f"{SOURCES}/: guides of channels people do not use and no bot keeps "
                f"({', '.join(extra)}; site.json services.slack, chat.kept); remove them"
            )
        if bare := sorted(kept - set(guides)):
            raise ValueError(
                f"{SOURCES}/: the bot keeps channels with no guide here ({', '.join(bare)}; site.json chat.kept)"
            )
        if listed := sorted(role for role, g in guides.items() if g["table"]):
            raise ValueError(f"{SOURCES}/: table: in {', '.join(listed)}: people are told of no channel here")
    return {"channels": {role: channel(g, data, root) for role, g in guides.items()}}


def help_table(data, root=None):
    """The help page's table: each listed channel's name and line, in ROLES order."""
    guides = sources(root)
    rows = [
        (f"`{blocks.channel_name(data, r)}`", fill(guides[r]["table"], data))
        for r in ROLES
        if r in guides and guides[r]["table"]
    ]
    return _table(("Slack 채널", "용도"), rows) + "\n"
