"""Notices: one Markdown file per notice in a docs site's docs/news/posts. Standard
library only.

  problems(root, base)  every notice's error; with BASE (a git revision), also a missing
                        new or changed notice when docs/policy/ changed (a page removed
                        too), on a site that keeps notices (keeps_notices: it has
                        docs/news/), unless each commit that changed it carries No-Notice:
  export(out, root)     every notice as its Slack message, to OUT (the site's
                        notices.json): {"pins_max", "notices": [{id, date, text, blocks,
                        pin_until}]}

The notice format lives here and in docs/deepops/docs-site.md only; the site generator
reads the same files, so the site, its feed and Slack always show the same notice. A docs
site holds no Slack credential: the cluster's bot reads notices.json from the published
site and posts each notice in the announcement channel once, on its date
(roles/cluster_bot, cluster_bot.notices); id is the notice's page. A cluster without a
chat (site.json chat.channels empty) exports none.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blocks  # noqa: E402
import urls  # noqa: E402

POSTS = "docs/news/posts"
# Paths whose changes change the rules: the policy pages and the rule blocks they include.
POLICY = ("docs/policy/", "snippets/")
CATEGORIES = {
    "policy": (":scroll:", "규정"),
    "update": (":arrows_counterclockwise:", "업데이트"),
    "maintenance": (":wrench:", "점검"),
    "notice": (":mega:", "공지"),
}
# How long each kind of notice stays pinned in the Slack channel, from its date: days, or
# UNTIL (the notice states its end, pin_until: in its front matter), or None (not pinned).
# pin_until: (a date, date:NAME of the site's schedule, or none) overrides the kind's;
# a notice of several kinds is pinned as long as the longest. The bot pins every notice
# whose day has come and whose pin_until has not passed, the newest PINS_MAX of them, and
# unpins the rest (deepops cluster_bot.notices): the pins are what people must know now.
UNTIL = "until"
PINS = {"policy": 60, "maintenance": UNTIL, "update": None, "notice": None}
PINS_MAX = 3
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
# The lead is what Slack shows: a short title, then only what people must newly know, one
# bullet each, starting with the day it takes effect. A bullet's further lines are indented.
TITLE_MAX = 40
LEAD_ITEM = re.compile(r"- \*\*\d{4}-\d{2}-\d{2}\D")
# The lead is noun phrases, as every message the cluster says in Slack (owner 2026-12-05):
# no line of it ends a sentence. One sentence may stand, a correction or an apology said to
# the readers, as a dated bullet of its own.
SENTENCE = re.compile(r"(?:니다|세요|시오|어요|아요|해요|지요|까요)[.!?]?(?=\s|$)")


@dataclass
class Notice:
    path: str
    date: date
    slug: str
    categories: list
    title: str
    summary: str
    pin_until: date | None = None

    def url(self, site):
        return f"{site}news/{self.date:%Y/%m/%d}/{self.slug}/"


def pin_until(day, categories, value, dates):
    """The last day the notice stays pinned, or None: VALUE (its front matter's
    pin_until: YYYY-MM-DD, date:NAME of DATES, the site's schedule, or none), else the
    longest of its CATEGORIES' (PINS) from DAY; raises ValueError naming what is wrong."""
    if value == "none":
        return None
    if value:
        name = value.removeprefix("date:")
        if name != value and name not in dates:
            raise ValueError(f"pin_until: {value}: no such date in data/site.json dates")
        try:
            until = date.fromisoformat(dates[name] if name != value else value)
        except ValueError:
            raise ValueError("pin_until must be YYYY-MM-DD, date:NAME or none") from None
        if until < day:
            raise ValueError(f"pin_until {until} is before the notice's date {day}")
        return until
    rules = [PINS[c] for c in categories]
    if UNTIL in rules:
        raise ValueError(
            f"a notice of kind {', '.join(c for c in categories if PINS[c] == UNTIL)} "
            "states its end: pin_until: YYYY-MM-DD or date:NAME"
        )
    days = [r for r in rules if r is not None]
    return day + timedelta(days=max(days)) if days else None


def parse(path, text, dates=None):
    """A notice from its file; raises ValueError naming what is wrong. DATES: the site's
    schedule (data/site.json dates), for pin_until: date:NAME."""
    match = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S)
    if not match:
        raise ValueError("front matter (--- ... ---) missing")
    meta = {}
    for line in match.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep:
            meta[key.strip()] = value.split(" #")[0].strip()
    body = match.group(2)
    try:
        day = date.fromisoformat(meta.get("date", ""))
    except ValueError:
        raise ValueError("date must be YYYY-MM-DD") from None
    slug = meta.get("slug", "")
    if not SLUG.fullmatch(slug):
        raise ValueError("slug must be lowercase ASCII words joined by '-'")
    categories = [c.strip() for c in meta.get("categories", "").strip("[]").split(",") if c.strip()]
    unknown = set(categories) - set(CATEGORIES)
    if not categories or unknown:
        raise ValueError(f"categories must be some of {sorted(CATEGORIES)}")
    title = re.search(r"^# (.+)$", body, re.M)
    if not title:
        raise ValueError("a '# title' line is required")
    if "<!-- more -->" not in body:
        raise ValueError("'<!-- more -->' must end the summary")
    # A generated value (blocks.py) reads as its value alone in Slack.
    summary = blocks.plain(body[title.end() : body.index("<!-- more -->")]).strip()
    if not summary:
        raise ValueError("a summary is required before '<!-- more -->'")
    shown = blocks.plain(title.group(1)).strip()  # a title may hold a generated value too
    if len(shown) > TITLE_MAX:
        raise ValueError(f"the title is longer than {TITLE_MAX} characters")
    for line in summary.splitlines():
        if line.strip() and not line.startswith("  ") and not LEAD_ITEM.match(line):
            raise ValueError(
                f"the summary is dated bullets only ('- **YYYY-MM-DD부터** ...'), not {line[:40]!r}"
            )
    said = [line for line in summary.splitlines() for _ in SENTENCE.finditer(line)]
    if len(said) > 1 or any(line.startswith("  ") for line in said):
        raise ValueError(
            "the summary is noun phrases ('대상: 내 잡'); one sentence at most, a dated bullet of its own, "
            f"not {said[-1].strip()[:40]!r}"
        )
    expected = f"{day:%Y-%m-%d}-{slug}.md"
    if Path(path).name != expected:
        raise ValueError(f"file name must be {expected}")
    until = pin_until(day, categories, meta.get("pin_until", ""), dates or {})
    return Notice(path, day, slug, categories, shown, summary, until)


def git(root, *args):
    # surrogateescape: a path that is not UTF-8 comes back as its bytes
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True, errors="surrogateescape"
    ).stdout


def changed(root, base, head="HEAD", status="AMR"):
    out = git(root, "diff", "--name-only", f"--diff-filter={status}", base, head)
    return [p for p in out.splitlines() if p]


def all_notices(root=None):
    root = urls.site_root(root)
    notices, errors = [], []
    dates = json.loads(urls.data_file(root).read_text()).get("dates", {})
    for path in sorted((root / POSTS).glob("*.md")):
        rel = str(path.relative_to(root))
        try:
            notices.append(parse(rel, path.read_text(), dates))
        except ValueError as err:
            errors.append(f"{rel}: {err}")
    return notices, errors


WAIVER = re.compile(r"^No-Notice: \S", re.M)


def unwaived(root, base):
    """The commits since BASE that change a policy file (a deletion too) without a
    "No-Notice: <why>" trailer of their own: one commit's trailer waives its own change,
    never another commit's in the same range."""
    out = []
    for sha in git(root, "rev-list", "--no-merges", "--reverse", f"{base}..HEAD").split():
        files = git(
            root, "diff-tree", "--no-commit-id", "--name-only", "-r", "--diff-filter=AMRD", sha
        ).splitlines()
        if any(p.startswith(POLICY) for p in files) and not WAIVER.search(
            git(root, "log", "-1", "--format=%B", sha)
        ):
            out.append(sha)
    return out


def keeps_notices(root=None):
    """Whether the site keeps notices at all: it has docs/news/. A site without one (a
    cluster whose policy page is its only notice) states each rule there alone."""
    return (urls.site_root(root) / POSTS).parent.is_dir()


def problems(root=None, base=None):
    """Every notice's error; with BASE (a git revision), also a change of the rules since
    BASE that came without a notice, on a site that keeps notices (keeps_notices)."""
    root = urls.site_root(root)
    _, errors = all_notices(root)
    if base and keeps_notices(root):
        # A policy page removed changes the rules as much as one edited (D counts).
        rules = [p for p in changed(root, base, status="AMRD") if p.startswith(POLICY)]
        noticed = any(p.startswith(POSTS + "/") for p in changed(root, base))
        # A rule-neutral edit (rewording, restructuring) says so with a "No-Notice: <why>"
        # trailer, in the commit that makes it.
        commits = unwaived(root, base) if rules and not noticed else []
        if commits:
            errors.append(f"{' or '.join(POLICY)} changed without a notice in {POSTS}/ "
                          f"({', '.join(rules[:5])}; by {', '.join(c[:12] for c in commits)}): add one, or a "
                          "No-Notice: trailer in each such commit (deepops docs/deepops/docs-site.md)")  # fmt: skip
    return errors


BLOCK_START = re.compile(r"^(?:[-*+] |\d+[.)] |> |#{1,6} |\|)")


def unwrap(markdown):
    """Join the lines of each paragraph, as a Markdown renderer does.

    Sources are wrapped for editing, but Slack shows every newline, so a sentence
    would break mid-line. New lines start only at a list item, quote, heading, table
    row, a hard break (trailing backslash or two spaces) and around fenced code.
    """
    out, fenced = [], False
    for line in markdown.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            out.append(line)
            continue
        joinable = (
            out
            and out[-1].strip()
            and line.strip()
            and not fenced
            and not BLOCK_START.match(line.lstrip())
            and not out[-1].lstrip().startswith("```")
            and not out[-1].endswith(("\\", "  "))
        )
        if joinable:
            out[-1] = out[-1] + " " + line.strip()
        else:
            out.append(line)
    # Drop the hard-break markers (trailing backslash or spaces) outside code fences.
    result, fenced = [], False
    for line in out:
        if line.lstrip().startswith("```"):
            fenced = not fenced
        result.append(line if fenced or line.lstrip().startswith("```") else re.sub(r"(\\| +)$", "", line))
    return "\n".join(result)


# A link to another notice's file; the site serves it at the notice's own address.
POST_LINK = re.compile(r"\]\((?:\./)?(\d{4})-(\d{2})-(\d{2})-([a-z0-9-]+)\.md(#[^)]*)?\)")


def absolute(markdown, base, page):
    """Notice Markdown with its paragraphs unwrapped and every link absolute."""
    text = POST_LINK.sub(
        lambda m: f"]({base}news/{m[1]}/{m[2]}/{m[3]}/{m[4]}/{m[5] or ''})", unwrap(markdown)
    )
    return urls.absolute_links(text, base, page)


# Every notice in Slack ends with this offer; the channel is the cluster's (data/site.json).
INVITE = "궁금한 점은 {help} 채널에 편하게 남겨 주세요."


def message(notice, base, help_channel):
    """NOTICE as notices.json carries it, Markdown the bot renders with cluster_tools.rich
    (cluster_bot.notices.render, the one renderer of Slack text): its header, its lead
    (the dated bullets and where to ask), a button to its page and its kinds and date."""
    icon = CATEGORIES[notice.categories[0]][0]
    labels = ", ".join(CATEGORIES[c][1] for c in notice.categories)
    page = notice.path.removeprefix("docs/")
    return {
        "id": notice.url(base),
        "date": f"{notice.date:%Y-%m-%d}",
        "text": notice.title,
        "title": f"{icon} {notice.title}",
        "markdown": absolute(notice.summary, base, page)
        + ("\n" + INVITE.format(help=help_channel) if help_channel else ""),
        "link": {"text": "자세히 보기", "url": notice.url(base)},
        "context": f"{labels}  |  {notice.date:%Y-%m-%d}",
        **({"pin_until": f"{notice.pin_until:%Y-%m-%d}"} if notice.pin_until else {}),
    }


def document(root=None):
    """(notices.json as the bot reads it, or None for a cluster whose chat has no channel
    the notices go to (slack_channels.announce), [error]). Where to ask is said only where
    the chat has a help channel."""
    root = urls.site_root(root)
    notices, errors = all_notices(root)
    channels = (json.loads(urls.data_file(root).read_text()).get("chat") or {}).get("channels") or {}
    if errors or not channels.get("announce"):
        return None, errors
    site = urls.site_url(root)
    ordered = sorted(notices, key=lambda n: (n.date, n.slug))
    return {"pins_max": PINS_MAX, "notices": [message(n, site, channels.get("help")) for n in ordered]}, []


def export(out, root=None):
    """Write notices.json to OUT; 1 (and the errors printed) when a notice is wrong. A
    cluster without a chat has no channel to post in: nothing is written."""
    doc, errors = document(root)
    for err in errors:
        print(err, file=sys.stderr)
    if errors:
        return 1
    if doc is not None:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
    return 0
