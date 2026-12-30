"""What every docs site's pages must hold to: each check reads the site at ROOT and its
data (data/site.json, scripts/docs/site_facts.py) and returns its problems, one line each.

The docs-site hook (docs_site.py check) runs them all on the site's checkout, in CI and on each
commit; tests/docs-site holds each to the cases it was written for. Why each exists is
in its docstring: every one stands for a page that once went wrong.

Standard library, deepops' own modules, and PyYAML (docs_site.py declares what it runs
on).
"""

import json
import os
import posixpath
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_rules  # noqa: E402
import blocks  # noqa: E402
import channels  # noqa: E402
import llms  # noqa: E402
import notices  # noqa: E402
import urls  # noqa: E402

DEEPOPS = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(DEEPOPS / "scripts" / "deepops"))
sys.path.insert(0, str(DEEPOPS / "scripts" / "docs"))
import repo_files  # noqa: E402
from typography import BANNED  # noqa: E402
import retired_names  # noqa: E402  (PyYAML: pre-commit's own dependency)

# Where the pages people read are: the site's pages, the snippets they include, and the
# Slack channels' guides.
PAGES = ("docs", "snippets")
NEWS = "/news/posts/"


def pages(root, tops=PAGES, news=True):
    """The Markdown files under TOPS of the site at ROOT, notices included unless NEWS is
    false."""
    out = []
    for top in tops:
        base = urls.docs_dir(root) if top == "docs" else root / top
        out += sorted(base.rglob("*.md"))
    return [p for p in out if news or NEWS not in p.as_posix()]


def rel(root, path):
    return path.relative_to(root).as_posix()


def outside_blocks(text):
    """TEXT without its generated blocks and its link targets: a link names a page (an
    earlier notice's file carries its date), it states no value."""
    text = blocks.BLOCK.sub("", text)
    text = blocks.INLINE.sub("", text)
    return re.sub(r"\]\([^)\s]*\)", "]()", text)


def prose(text):
    """TEXT without its generated blocks and HTML comments."""
    text = blocks.BLOCK.sub("", text)
    text = blocks.INLINE.sub("", text)
    return re.sub(r"<!--.*?-->", "", text, flags=re.S)


# --- Generated blocks and dates -------------------------------------------------------


def dates_outside_news(root, data):
    """A date says when a change takes effect: that belongs to a notice (blocks.dated)."""
    return [f"{page}: a date outside docs/news/: a date belongs in a notice; state the rule as it is"
            for page in blocks.dated_outside_news(root)]  # fmt: skip


def unrenderable_blocks(root, data):
    """Every generated block the data can give: one it cannot names what it lacks."""
    return [f"{problem}; the data does not give it: drop the block, or give the cluster what it names"
            for problem in blocks.unrenderable(data, root)]  # fmt: skip


def stale_blocks(root, data):
    """Every generated block is what the data gives (blocks.fill)."""
    return [f"{page}: a generated block differs from data/site.json; the docs-site hook fills it"
            for page in blocks.stale_pages(data, root)]  # fmt: skip


# --- The rule register ----------------------------------------------------------------

HEADING = re.compile(r"^#{1,6}\s+(.*?)\s*\{\s*#([\w-]+)\s*\}\s*$", re.M)
# Where a retired name is history: the notices of the day it was the command's name.
QUOTING_RETIRED = ("docs/news/",)


def headings(root, page):
    """{anchor: title} of the headings of PAGE (a docs path as the register writes it,
    "policy/rules/") that set their own anchor."""
    path = urls.docs_dir(root) / (page.strip("/") + ".md")
    if not path.is_file():
        return {}
    return {anchor: blocks.MARKERS.sub("", title) for title, anchor in HEADING.findall(path.read_text())}


def rule_anchors(root, data):
    """Each rule the cluster runs has its anchor as a heading of the page it names, under
    the register's own title, so a DM's link lands on its rule (2026-12-04: seven of eleven
    anchors led nowhere); a rule it does not run may have one; and each rule's check is a
    command the cluster has."""
    out = []
    for rule in data.get("rules", []):
        page, _, anchor = rule["anchor"].partition("#")
        found = headings(root, page)
        if anchor not in found:
            if rule["active"]:
                out.append(f"{rule['id']}: docs/{page.strip('/')}.md has no heading {{ #{anchor} }}")
        elif rule["title"] not in found[anchor].replace("`", ""):
            out.append(
                f"{rule['id']}: the heading at #{anchor} does not carry the rule's title {rule['title']!r}"
            )
        try:
            blocks.command(data, rule["check"].replace(" ", ":"))
        except SystemExit as err:
            out.append(f"{rule['id']}: its check: {err}")
    return out


def rules_not_run(root, data):
    """A page states the rules the cluster runs: a rule's block that says nothing (a
    rule it does not run, and has nothing to say of) is refused, as a heading over an
    empty section was (2026-12-10). The notices are left alone: they tell of their day."""
    out = []
    for path in pages(root, news=False):
        text = path.read_text()
        names = [m.group(3) for m in blocks.BLOCK.finditer(text)]
        names += [m.group(2) for m in blocks.INLINE.finditer(text)]
        for name in names:
            if name.startswith("rule:") and not blocks.body(data, name).strip():
                out.append(f"{rel(root, path)}: {name} says nothing, as the cluster does not run it; "
                           "take it and its heading off the page")  # fmt: skip
    return out


def retired_commands(root, data):
    """No page names a command the cluster retired (the docs told people to run three
    commands that were gone), by deepops' one rule of a retired name
    (scripts/deepops/retired_names.py) over the site's commands_retired."""
    retired = data.get("commands_retired") or {}
    if not retired:
        return []
    out = []
    for path in pages(root):
        name = rel(root, path)
        if not name.startswith(QUOTING_RETIRED):
            out += [f"{name}:{n}: {old} -> {new} (site.json commands_retired)"
                    for n, old, new in retired_names.mentions(path.read_text(), retired)]  # fmt: skip
    return out


# A rule told by what does not happen ("누적 1시간째에 취소한다" says it):
# "종료하지는 않습니다", a list headed "취소하지 않는 경우:", "금지가 아니며, 사실만".
INDIRECT = re.compile(r"지는 않습니다|지 않는 경우:|사실만 알려|금지하지는")


def direct_rules(root, data):
    """A rule says when X, Y happens; never the cases where nothing does: no page and no
    rule sentence (with the rule on and off) is told by what does not happen."""
    texts = {rel(root, p): p.read_text() for p in pages(root)}
    off = dict(data, rules=[dict(r, active=False) for r in data.get("rules", [])])
    for rule_id, sentence in blocks.RULE_SENTENCES.items():
        if any(r["id"] == rule_id for r in data.get("rules", [])):
            texts[f"rule:{rule_id}"] = sentence(data) + sentence(off)
    return [
        f"{name}: {m.group()}: say what happens"
        for name, text in texts.items()
        for m in INDIRECT.finditer(text)
    ]


# --- Values the data owns -------------------------------------------------------------


def typed_forms(data):
    """The ways a page would type each owned value: dates as written, periods with their
    unit, the login limits, the channels and the bot's command as Slack shows them, the
    reports' schedules in the words the generators use."""
    p, s = data["policy"], data.get("slurm", {})
    forms = set(data.get("dates", {}).values())
    names = data.get("names") or {}
    forms |= {names[k] for k in ("title", "title_ko") if names.get(k)}
    runs = {r["id"]: r.get("active", True) for r in data.get("rules", [])}
    # A period is the data's where the rule that states it runs: the disk rule's stale and
    # grace days (a site without it states a 60-day period of its own), the account end's.
    if runs.get("disk", True):
        forms |= {f"{p['stale_days']}일", f"{p['grace_days']}일"}
    if runs.get("membership-end", True) and p.get("leave_grace_days"):
        forms |= {f"{p['leave_grace_days']}일"}
    forms |= {f"{round(p['warn_fraction'] * 100)}%"}
    forms |= {f"{p['idle_hours']}시간"}
    if p.get("actions_days"):
        forms |= {f"{p['actions_days']}일"}
    forms |= blocks.qos_spans(data) - {"하루"}  # 하루 is a word of its own too
    forms |= set(blocks.login_parts(data))
    forms |= {v for v in ((data.get("chat") or {}).get("channels") or {}).values() if v}
    if (data.get("bot") or {}).get("command"):
        forms |= {data["bot"]["command"]}
    # Where people use no channel the data has them for its guides alone, and no block gives a
    # page one to write instead.
    if (data.get("services") or {}).get("slack", True):
        forms |= {channels.when(v) for v in (data.get("reports") or {}).values() if v}
    forms |= {f"{v}초" for k, v in s.items() if k.endswith("_seconds")}
    for e in data.get("environment", []):
        forms |= {v for v in (e["login"], e["job"]) if v}
    if p.get("gpus_per_node"):
        forms |= {blocks.gpus_per_node(data)}
    if p.get("max_submit_jobs"):
        forms |= {f"{p['max_submit_jobs']:,}개"}
    for mount in data.get("storage", {}):
        for kind in ("seq", "random"):
            # each figure as the sentence writes it: "1.2 GiB/s", "1,600번"
            forms |= set(re.findall(r"[\d.,]+ GiB/s|[\d,]+번", blocks.storage(data, mount, kind)))
    for q in data.get("quota", {}).values():  # 0: no such limit, no figure a page states
        forms |= {blocks.size(q[k]) for k in ("block_hard_bytes", "block_warn_bytes") if q[k]}
        forms |= {blocks.count(q[k]) for k in ("inode_hard", "inode_warn") if q[k]}
    return forms


def typed_values(root, data):
    """A value the cluster's data owns appears only as a generated value: typed anywhere
    else in a page or snippet, it would go stale when the cluster changes. A notice states
    what was announced on its date, so the notices are left out."""
    forms = typed_forms(data)
    out = []
    for page in pages(root, ("docs", "snippets"), news=False):
        text = re.sub(r"(?s)^---\n.*?\n---\n", "", page.read_text())  # front matter (a post's date)
        if rel(root, page) == "docs/index.md":  # its title is the site_name, held by site_title
            text = text.split("\n", 1)[-1]
        out += [f"{rel(root, page)}: {form}: render it with a generated block"
                for form in sorted(forms) if re.search(rf"(?<![\d.]){re.escape(form)}", outside_blocks(text))]  # fmt: skip
    return out


# An hour of the calendar as a page writes one: 매일 09:00, 월요일 9:00, 매월 1일 09:00.
HOUR = re.compile(
    r"(?:매일|매주|[월화수목금토일]요일(?:마다)?|매월 \d{1,2}일)(?: 오전| 오후)? *\d{1,2}(?::\d{2}|시)"
)


def typed_hours(root, data):
    """When a report comes is its schedule's to say (site.json reports, the reports:NAME
    block), in the pages as in the channels' topics and guides: an hour typed beside a report
    is wrong the day the schedule moves, and typed_values knows today's alone."""
    names = [t for t in (data.get("report_titles") or {}).values() if t]
    said = re.compile("|".join(["현황", "리포트", "보고서", *map(re.escape, names)]))
    return [f"{rel(root, page)}: {m[0]}: when a report comes is a generated block (reports:NAME)"
            for page in pages(root, ("docs", "snippets"), news=False)
            for line in outside_blocks(page.read_text()).splitlines() if said.search(line)
            for m in HOUR.finditer(line)]  # fmt: skip


def environment_by_hand(root, data):
    """The cluster sets the users' variables (user_environment); a page telling people to
    set one teaches a value that goes stale, or overrides the cluster's."""
    names = [e["name"] for e in data.get("environment", [])]
    if not names:
        return []
    alt = "|".join(map(re.escape, names))
    setting = re.compile(rf"(?:\bexport|\bsetenv)\s+[^\n]*\b(?:{alt})\b|\b(?:{alt})=")
    return [f"{rel(root, p)}: {m.group(0)}: the cluster sets it; show it with env:table or env:NAME"
            for p in pages(root, ("docs", "snippets")) for m in setting.finditer(outside_blocks(p.read_text()))]  # fmt: skip


# --- Sentences whose truth depends on the cluster's state ------------------------------

# The stand-ins a page may write: what the reader fills in, and what each person is told
# privately with their account. Anything else the cluster knows is a generated value: a
# stand-in for it (a dashboard's address, a scratch path) goes stale.
READER = {
    "JOBID", "JOBID1", "JOBID2", "GPU 타입", "팀 QoS", "아이디", "개수", "장수", "초", "값", "경로", "이름",
    "프로젝트 이름", "모듈 이름", "버전", "이미지", "태그", "모델", ".sqsh 경로", "명령", "노드 이름", "시작 날짜", "주소",
    "레지스트리", "레지스트리 주소", "사용자명", "토큰", "Docker Hub 사용자명", "Docker Hub 액세스 토큰",
    "NGC API 키", "폴더",
}  # fmt: skip
PRIVATE = {"로그인 주소", "SSH 포트"}
STANDIN = re.compile(r"<([^<>\n]{1,40})>")
# Words that make a sentence true only for a while: a service "being introduced", a change
# "planned", a state "for now". A dated change says its date instead ("**2026-12-09부터**").
TIME_BOUND = re.compile(
    r"도입 중|도입될|예정입니다|예정이|준비 중|지금은|현재는|아직 (?:없|지원|안 )|곧 (?:도입|적용|시작|바뀝|열립)"
)
# Wording that shows what administrators may and others may not: a page
# says what people use. Who approves a request, or whom to ask, stays.
PRIVILEGE = re.compile(r"관리자 전용|관리자만|일반 사용자는|권한이 없|admin-only", re.I)
# Wording that tells how to stay clear of a rule without keeping it: what restarts the time
# a rule counts, and from which level on something counts as used. A page says what the
# rule asks for and what happens; `usage` shows each person the figures it judges them by.
EVASION = re.compile(
    r"처음부터 다시 (?:셉|세|잽|재)니다|(?:시간|기간)을? (?:다시 (?:셉|잽)|초기화)|쓰지 않는 것으로 (?:봅|셉)니다"
    r"|그사이 (?:읽거나 쓴|한 장이라도|쓰면|쓴 )"
)
# A shared path as the pages write it, in commands too, and where the cluster's value is.
PATHS = {"/scratch": "scratch", "/sw": "software", "/home/shared": "shared"}


def standins(text):
    found = set()
    for m in STANDIN.findall(prose(text)):
        if re.search(r"[가-힣]|^[A-Z][A-Z0-9 ]*$|^\.", m) and not re.match(r"(https?:|/)", m):
            found.add(m)
    return found


def stand_ins(root, data):
    """No stand-in for a value the cluster knows: generate it from data/site.json."""
    return [f"{rel(root, p)}: <{s}>: generate it from data/site.json; a reader's own value is one of checks.READER"
            for p in pages(root) for s in sorted(standins(p.read_text())) if s not in READER | PRIVATE]  # fmt: skip


def time_bound(root, data):
    """No claim true only for a while outside the notices: state the date, or generate the
    sentence from data/site.json."""
    return [f"{rel(root, p)}: {m.group(0)}: state the date, or generate the sentence from data/site.json"
            for p in pages(root, news=False) for m in TIME_BOUND.finditer(prose(p.read_text()))]  # fmt: skip


def privilege(root, data):
    """Say what people use (Enroot, Pyxis, Podman), not what administrators have."""
    return [f"{rel(root, p)}: {m.group(0)}: say what people use, not what administrators have"
            for p in pages(root, news=False) for m in PRIVILEGE.finditer(prose(p.read_text()))]  # fmt: skip


def evasion(root, data):
    """Say what a rule asks for, never how its count restarts or what it takes for use."""
    return [f"{rel(root, p)}: {m.group(0)}: say what the rule asks for, not how its count restarts or what passes as use"
            for p in pages(root) for m in EVASION.finditer(p.read_text())]  # fmt: skip


def dates_used(root, data):
    """The site config's schedule.yml holds the dates the pages announce: on a site that
    keeps notices (notices.keeps_notices), a date no page uses is left over. A site that
    keeps none announces none: its schedule serves the deploy alone (a maintenance
    window's times, maintenance_window_start)."""
    if not notices.keeps_notices(root):
        return []
    used = {
        m
        for p in pages(root)
        for m in re.findall(r"GENERATED: (?:date|day|time|window):([^: ]+)\S* -->", p.read_text())
    }
    return [f"data/site.json dates: {name}: no page announces it; drop it from the config's schedule.yml"
            for name in sorted(set(data.get("dates", {})) - used)]  # fmt: skip


def shared_paths(root, data):
    """The shared paths a page writes out (in commands too) are the cluster's."""
    out = []
    for written, key in PATHS.items():
        used = [
            p
            for p in pages(root)
            if re.search(rf"(?<![\w/.]){re.escape(written)}(?![\w-])", prose(p.read_text()))
        ]
        if used and data.get("paths", {}).get(key) != written:
            out.append(
                f"{rel(root, used[0])}: {written}: the cluster's {key} path is {data.get('paths', {}).get(key)}"
            )
    return out


# The words that name what a cluster may not run (site.json services: each key's), so a
# page that names one where it is off is refused: people looked for a shared data folder,
# a bot or a DM their cluster does not have.
OFF_WORDS = {
    "slack": (r"Slack", r"슬랙", r"(?<![A-Za-z])DM(?![A-Za-z])"),
    "bot": (r"(?<![가-힣])봇",),
    "shared_space": (r"공유 데이터", r"공동 ?작업 폴더", r"(?i:shared data)", r"(?i:collaboration folder)"),
    "job_notices": (r"잡 알림",),
}


def features_off(root, data):
    """No page names what the cluster does not run (site.json services: the people's Slack,
    the bot and its command, the shared space's data and collaboration folders, job
    notices): the generated blocks say it as it is (blocks.off), and the prose may not
    either (2026-12-15: a cluster without them had pages of shared data and DMs). The
    notices are left alone: they tell of their day."""
    svc = data.get("services") or {}
    words = {feature: list(found) for feature, found in OFF_WORDS.items() if not svc.get(feature)}
    name = (data.get("names") or {}).get("name")
    if "bot" in words and name:  # the bot's command as it would be (cluster_bot_command)
        words["bot"].append(rf"(?<![\w/.-])/{re.escape(name)}(?![\w-])")
    out = []
    for path in pages(root, news=False):
        text = prose(path.read_text())
        for feature, patterns in words.items():
            for m in (m for p in patterns for m in re.finditer(p, text)):
                out.append(f"{rel(root, path)}: {m.group(0)}: the cluster does not run {feature} "
                           "(site.json services); take it off the page")  # fmt: skip
    return out


# --- The glossary ---------------------------------------------------------------------

# The files that quote the glossary's refused variants: the exported glossary.
QUOTING_TERMS = {"data/site.json"}
# Where the name of a job leaving its GPUs idle is the block's, or the register's title of the rule.
TERM_BLOCK = re.compile(
    r"<!-- BEGIN GENERATED: (term:idle_job) -->[^\n]*?<!-- END GENERATED: \1 -->|^#+ .*\{ #gpu-idle \}$"
)
TERM_PAGES = ("docs/", "snippets/")


def texts(root):
    """(name, text) of every file of the site git tracks (staged ones included: what the
    commit the hook runs for holds), the glossary's export left out."""
    for path in repo_files.tracked(root=root):
        name = rel(root, path)
        if name in QUOTING_TERMS:
            continue
        try:
            yield name, path.read_text()
        except UnicodeDecodeError:
            continue


def glossary(data):
    """(entries, entries with a title form of their own, the title endings, the exempt files)
    of the glossary the data carries; a scoped entry names deepops paths and is left out."""
    entries = [dict(e, patterns=[re.compile(p) for p in e["not"]],
                    title_patterns=[re.compile(p) for p in e.get("title_not", [])])
               for e in data.get("terms", []) if not e.get("scope")]  # fmt: skip
    formed = [e for e in entries if e.get("title") and e.get("use") and e["title"] != e["use"]]
    titles = data.get("titles") or {}
    return (
        entries,
        formed,
        re.compile(titles.get("endings") or r"(?!)"),
        tuple(x["path"] for x in titles.get("exempt", [])),
    )


def titles(lines):
    """[(line number, title)] of the title positions of a Markdown file: a heading, a
    bold-only line or a list item's bold lead, a table header row, or a Slack guide's
    title, table or bookmark (front matter), as deepops' scripts/deepops/terms.py reads
    them; code blocks hold none."""
    out, code = [], blocks.in_code(lines)
    front = lines[:1] == ["---"]
    end = lines.index("---", 1) if front and "---" in lines[1:] else -1
    for i, line in enumerate(lines):
        if 0 < i < end:
            m = re.match(r"(title|table|bookmark):\s*(.*)", line)
            if m:
                out.append(
                    (i + 1, m.group(2).split("|")[1].strip() if m.group(1) == "bookmark" else m.group(2))
                )
            continue
        if code[i]:
            continue
        m = (re.match(r"\s*#{1,6}\s+(.*)", line) or re.match(r"\s*(?:[-*]\s+)?\*\*([^*]+)\*\*\s*:?\s*$", line)
             or re.match(r"\s*[-*]\s+\*\*([^*]+)\*\*\s*:", line))  # fmt: skip
        if m:
            out.append((i + 1, m.group(1)))
        elif (
            line.lstrip().startswith("|")
            and i + 1 < len(lines)
            and re.match(r"\s*\|[\s:|-]+\|\s*$", lines[i + 1])
        ):
            out += [(i + 1, c.strip()) for c in line.strip().strip("|").split("|")]
    return out


def bare(title):
    """TITLE as read: no markers, code, links, heading attributes, closing parenthetical
    or punctuation."""
    text = blocks.MARKERS.sub("", title)
    text = re.sub(r"`[^`]*`|\[([^\]]*)\]\([^)]*\)", lambda m: m.group(1) or "", text)
    text = re.sub(r"\s*\{[^}]*\}\s*$", "", text.strip())
    text = re.sub(r"\s*\([^()]*\)\s*$", "", text)
    return text.rstrip(".:!? ").strip()


def title_problems(name, text, data):
    """Titles are nouns and sentences stay descriptive: an entry with a
    title form of its own has it in every title and its sentence form everywhere else, the
    title idioms refused in titles, and no title ending a sentence outside the exempt files."""
    entries, formed, endings, exempt = glossary(data)
    lines, out = text.split("\n"), []
    by_line = {}
    for n, t in titles(lines):
        by_line.setdefault(n, []).append(t)
        shown = bare(t)
        out += [f"{name}:{n}: title {t!r} -> {e['title']}" for e in formed if e["use"] in shown]
        out += [f"{name}:{n}: title {t!r} -> {e.get('title', e['use'])}"
                for e in entries for p in e["title_patterns"] if p.search(shown)]  # fmt: skip
        if re.search("[가-힣]", shown) and endings.search(shown) and not name.startswith(exempt):
            out.append(f"{name}:{n}: title {t!r} ends a sentence -> a noun")
    for n, line in enumerate(lines, 1):
        rest = blocks.MARKERS.sub("", line)
        for t in by_line.get(n, []):
            rest = rest.replace(bare(t), "")
        out += [
            f"{name}:{n}: {e['title']!r} outside a title -> {e['use']}" for e in formed if e["title"] in rest
        ]
    return out


def refused(line, data):
    entries = glossary(data)[0]
    return [(m.group(0), e["use"]) for e in entries for p in e["patterns"] for m in [p.search(line)] if m]


def terms(root, data):
    """One Korean word for each thing people read, as deepops' glossary gives it
    (scripts/deepops/terms_ko.yml, exported to data/site.json terms): no tracked file uses
    a refused variant, the pages write the name of a job leaving its GPUs idle through its
    block, and titles
    are nouns (the pages' own word for a job leaving its GPUs idle once read as a CPU-only
    job)."""
    if not glossary(data)[0]:
        return ["data/site.json carries no glossary (terms): regenerate it with scripts/docs/site_facts.py"]
    idle = blocks.term(data, "idle_job")
    out = []
    for name, text in texts(root):
        lines = text.splitlines()
        out += [f"{name}:{n}: {old!r} -> {use} (deepops scripts/deepops/terms_ko.yml)"
                for n, line in enumerate(lines, 1) for old, use in refused(line, data)]  # fmt: skip
        if name.startswith(TERM_PAGES):
            out += [f"{name}:{n}: write <!-- BEGIN GENERATED: term:idle_job --> instead of {idle!r}"
                    for n, line in enumerate(lines, 1) if idle in TERM_BLOCK.sub("", line)]  # fmt: skip
        if name.endswith(".md"):
            out += title_problems(name, text, data)
    return out


# --- Layout ---------------------------------------------------------------------------

# A thematic break (CommonMark): three or more -, * or _ alone on a line, spaces between.
RULE_LINE = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")


def rule_lines(text):
    """The line numbers of TEXT's thematic breaks, outside its front matter and fences."""
    lines = text.split("\n")
    start = 0
    if lines and lines[0] == "---":
        start = lines.index("---", 1) + 1
    body = lines[start:]
    return [n for n, (line, code) in enumerate(zip(body, blocks.in_code(body), strict=True), start + 1)
            if not code and RULE_LINE.match(line)]  # fmt: skip


def layout(root, data):
    """One layout for every page: sections are parted by their headings, never by a hand
    horizontal rule (three guides put `---` before each heading, the
    other pages none)."""
    return [f"{rel(root, p)}:{n}: a heading parts a section, not a horizontal rule"
            for p in pages(root, ("docs",)) for n in rule_lines(p.read_text())]  # fmt: skip


def navigation(root, data):
    """Every section of the navigation is a page people can open: it starts with its
    directory's index.md (navigation.indexes makes it clickable) and holds one directory."""
    out = []
    for entry in urls.project(root)["nav"]:
        for title, target in entry.items():
            if isinstance(target, str):
                continue
            dirs = {posixpath.dirname(p) for p in target}
            if len(dirs) != 1:
                out.append(f"nav {title}: its pages live in one directory, not {sorted(dirs)}")
            elif target[0] != f"{next(iter(dirs))}/index.md":
                out.append(f"nav {title}: its first page is {next(iter(dirs))}/index.md")
    return out


# A heading as the reader sees it: its generated values (their markers gone), without its
# code, its link targets and its attribute list ({ #anchor }), which are no part of its words.
HEADING_LINE = re.compile(r"^\s{0,3}#{1,6}\s+(.*)$")
PARENS = re.compile(r"[()（）]")


def heading_words(line):
    """The words of the heading LINE as a reader sees them, or None for a line that is
    no heading."""
    m = HEADING_LINE.match(line)
    if not m:
        return None
    text = blocks.MARKERS.sub("", m.group(1))
    text = re.sub(r"`[^`]*`", "", text)
    text = re.sub(r"\]\([^)]*\)", "]", text)
    return re.sub(r"\s*\{[^}]*\}\s*$", "", text)


def heading_parentheses(root, data):
    """A page's title and its section headings hold no parenthesis, typed or generated: a
    heading is a short noun, and what a parenthesis added (an English gloss, "강력 추천",
    the command it is about) belongs in the text under it. An error message quoted in code keeps its own."""
    out = []
    for page in pages(root):
        lines = page.read_text().split("\n")
        for n, (line, code) in enumerate(zip(lines, blocks.in_code(lines), strict=True), 1):
            words = None if code else heading_words(line)
            if words is not None and PARENS.search(words):
                out.append(f"{rel(root, page)}:{n}: a heading holds a parenthesis: reword it, "
                           "and say the rest under it")  # fmt: skip
    return out


# A partition or QoS a command names: --partition=X, --qos X (Slurm's alone), and -p X or
# -q X in a Slurm command of the line (elsewhere they are mkdir's, ssh's, grep's).
SLURM_LONG = re.compile(r"--(partition|qos)[= ]([A-Za-z0-9_][\w.,-]*)")
SLURM_SHORT = re.compile(r"(?<![\w-])-([pq]) ([A-Za-z0-9_][\w.,-]*)")
STAND_IN_NAME = re.compile(r"[A-Z_]+")  # NAME, QOS: a stand-in, not a name
SLURM_COMMAND = re.compile(r"#SBATCH|\b(sbatch|srun|salloc|squeue|sinfo|sacct|scontrol|sq)\b")


def slurm_names(root, data):
    """Each partition and QoS a page names in a command is one the cluster has
    (data/site.json partitions and qos): a page written by hand keeps the partitions a
    redesign removed, and tells people to submit to partitions the cluster no longer has.
    A site whose data keeps either list private is not checked for it."""
    known = {
        "partition": {p["name"] for p in data.get("partitions") or []},
        "qos": {q["name"] for q in data.get("qos") or []},
    }
    out = []
    for page in pages(root):
        for n, line in enumerate(page.read_text().split("\n"), 1):
            found = [(m[1], m[2]) for m in SLURM_LONG.finditer(line)]
            for part in re.split(r"&&|\|\||[;|]", line):
                if SLURM_COMMAND.search(part):
                    found += [
                        ({"p": "partition", "q": "qos"}[m[1]], m[2]) for m in SLURM_SHORT.finditer(part)
                    ]
            for kind, value in found:
                for name in value.rstrip(".,").split(","):
                    if known[kind] and name and not STAND_IN_NAME.fullmatch(name) and name not in known[kind]:
                        out.append(f"{rel(root, page)}:{n}: {kind} {name} is none the cluster has "
                                   f"(data/site.json: {', '.join(sorted(known[kind]))})")  # fmt: skip
    return out


def agent_conduct(root, data):
    """The agent rules carry what no agent does on a shared cluster (agents:conduct): holding
    GPUs, gaming the scheduler or its checks, hindering others, and that the user answers
    for what the agent does."""
    try:
        text = agent_rules.source(root).read_text()
    except OSError:
        return []
    if "<!-- BEGIN GENERATED: agents:conduct -->" in text:
        return []
    return [f"{rel(urls.site_root(root), agent_rules.source(root))}: the agent rules carry no "
            "agents:conduct block: add it under a heading of its own"]  # fmt: skip


# --- Exports --------------------------------------------------------------------------

MARK = "GENERATED:"


def exports(root, data):
    """Every export of the pages reads them as a reader would: no generated-block marker
    reaches the agent rules, llms.txt, llms-full.txt, a notice or a channel's guide; and
    the cluster's bot can post every notice as written."""
    makers = {
        "agents/AGENTS.md": lambda: agent_rules.export(root),
        "llms.txt": lambda: llms.llms(root),
        "llms-full.txt": lambda: llms.llms_full(root),
    }
    if channels.roles(data):
        makers["channels.json"] = lambda: json.dumps(channels.document(data, root), ensure_ascii=False)
    made, out = {}, []
    # An export that cannot be made is a problem of its own, with every other check's.
    for name, make in makers.items():
        try:
            made[name] = make()
        except (OSError, ValueError, SystemExit) as err:
            out.append(f"{name}: cannot be made: {err}")
    document, _ = notices.document(root)  # notice_format names a notice's error
    if document is not None:
        made["notices.json"] = json.dumps(document, ensure_ascii=False)
        # As the cluster's bot will post them, through its own check (the notice-render hook's)
        out += [f"notices.json: {problem}" for problem in bot_notices().check(document)]
    return out + [
        f"{name}: carries a generated block's marker" for name, text in made.items() if MARK in text
    ]


def bot_notices():
    """The cluster bot's notices module (roles/cluster_bot), which renders and checks
    notices.json exactly as the bot posts it."""
    for path in ("roles/cluster_bot/files", "roles/cluster_tools_lib/files"):
        if str(DEEPOPS / path) not in sys.path:
            sys.path.insert(0, str(DEEPOPS / path))
    from cluster_bot import notices as bot  # noqa: PLC0415

    return bot


def notice_format(root, data):
    """Each notice is well formed (notices.parse); with DOCS_BASE (a git revision, CI's
    base), a change of the rules since then comes with a notice."""
    return notices.problems(root, os.environ.get("DOCS_BASE") or None)


def channel_guides(root, data):
    """Each Slack channel's guide fills from the data, links pages the site has and fits
    Slack's limits (channels.document); the site holds none of its own."""
    if (urls.site_root(root) / "slack").exists():
        return ["slack/: the channels' guides are deepops' (scripts/docs/site/guides), the same "
                "in every cluster; remove it"]  # fmt: skip
    try:
        channels.document(data, root)
    except (ValueError, KeyError) as err:
        return [f"channel guides: {err}"]
    return []


def typography(root, data):
    """No page, snippet or Slack text holds a mark the writing rules refuse
    (typography.BANNED), outside code."""
    out = []
    for page in pages(root):
        text = re.sub(r"(?ms)^[ \t]*(`{3,}).*?^[ \t]*\1[ \t]*$|`[^`\n]*`", "", prose(page.read_text()))
        for number, line in enumerate(text.splitlines(), 1):
            out += [f"{rel(root, page)}:{number}: {what} ({mark!r}): write a comma, a colon or a full stop"
                    for mark, what in BANNED.items() if mark in line]  # fmt: skip
    return out


def private_repository(root, data):
    """No file of the site names the cluster's private configuration repository
    (<name>-config, data names.name): a public page would show where its facts are kept.
    The sensitive guard refuses it where the site's pattern file is; this holds in CI too."""
    name = (data.get("names") or {}).get("name")
    if not name:
        return []
    pattern = re.compile(rf"(?i)(?<![\w.-]){re.escape(name)}-config(?![\w-])")
    return [f"{path}: names the private repository {name}-config: write 'the cluster's configuration'"
            for path, text in tracked_texts(root) if pattern.search(text)]  # fmt: skip


def tracked_texts(root):
    """(path, text) of every file git tracks in the site, but what is not text."""
    root = urls.site_root(root)
    out = []
    for path in repo_files.tracked(root=root):
        try:
            out.append((path.relative_to(root), path.read_text()))
        except (UnicodeDecodeError, OSError):
            continue
    return out


GUARD_HOOKS = ("sensitive-guard", "sensitive-guard-message", "sensitive-guard-push", "sensitive-guard-tree")


def site_settings(root, data):
    """What every site states alike, from the cluster's names: pyproject.toml's
    description ("User guide of <name>"), zensical.toml's site_description ("<Org>
    클러스터 사용법과 규정", and 공지 where the site keeps notices), and the sensitive
    guard's hooks run with --site-public, so the site's own name and partitions pass in
    it and nothing else of the site does (sensitive_guard.py)."""
    import tomllib

    import yaml  # docs_site.py declares it (PEP 723)

    names = data.get("names") or {}
    root = urls.site_root(root)
    out = []
    if names.get("name") and (root / "pyproject.toml").is_file():
        want = f"User guide of {names['name']}"
        got = tomllib.loads((root / "pyproject.toml").read_text()).get("project", {}).get("description")
        out += [f"pyproject.toml: description {got!r} is not {want!r}"] if got != want else []
    if names.get("title_ko"):
        ko = names["title_ko"]
        want = f"{ko} 사용법, 규정, 공지" if notices.keeps_notices(root) else f"{ko} 사용법과 규정"
        got = urls.project(root).get("site_description")
        out += [f"zensical.toml: site_description {got!r} is not {want!r}"] if got != want else []
    hooks_file = root / ".pre-commit-config.yaml"
    if hooks_file.is_file():
        hooks = [
            h
            for r in (yaml.safe_load(hooks_file.read_text()) or {}).get("repos", [])
            for h in r.get("hooks", [])
        ]
        out += [f".pre-commit-config.yaml: hook {h['id']} runs without --site-public"
                for h in hooks if h.get("id") in GUARD_HOOKS and "--site-public" not in (h.get("args") or [])]  # fmt: skip
    return out


def site_title(root, data):
    """The site is called by the cluster's names (data names.guide, cluster_tools.site.names):
    its site_name, which the tab, the header, llms.txt and the agent rules show, and its
    front page's title. Each site had a name of its own (2026-12-14)."""
    guide = (data.get("names") or {}).get("guide")
    name = urls.project(root).get("site_name")
    out = [f"zensical.toml: site_name {name!r} is not {guide!r}, the cluster's guide (cluster_info.title)"
           for _ in [0] if guide and name != guide]  # fmt: skip
    index = urls.site_root(root) / "docs/index.md"
    first = index.read_text().split("\n", 1)[0] if index.is_file() else ""
    if name and first != f"# {name}":
        out.append(f"docs/index.md: its title {first!r} is not '# {name}', the site_name")
    return out


# --- Korean particles after a generated value -----------------------------------------

# A particle written after a generated value must agree with how the value ends, as
# Korean spelling has it: the value is the data's and changes (a default time from 하루
# to 12시간), and the particle written beside it by hand then reads wrong ("12시간로").
# Each pair: after a final consonant (받침), after none; 로 also follows a final ㄹ.
PARTICLE_PAIRS = (("은", "는"), ("이", "가"), ("을", "를"), ("과", "와"), ("으로", "로"))
AFTER_BLOCK = re.compile(
    r"<!-- BEGIN GENERATED: (\S+) -->(.*?)<!-- END GENERATED: \1 -->(으로|로|은|는|이|가|을|를|과|와)(?![가-힣])",
    re.S,
)
# How a digit is read at the end of a Korean number: its final consonant (0 none, 8 ㄹ).
DIGIT_CODA = {"0": 21, "1": 8, "2": 0, "3": 16, "4": 0, "5": 0, "6": 1, "7": 8, "8": 8, "9": 0}
MARKUP_END = "*_~ \t\n"


def final_coda(text):
    """The final consonant (0 none, 8 ㄹ, Unicode's index) of how TEXT ends when read in
    Korean: a Hangul syllable or a digit, markup aside; None for any other ending (a
    command, a symbol), which the writer judges."""
    last = text.rstrip(MARKUP_END)[-1:]
    if "가" <= last <= "힣":
        return (ord(last) - ord("가")) % 28
    return DIGIT_CODA.get(last)


def particle_for(written, coda):
    """The particle of WRITTEN's pair that follows a final consonant CODA."""
    after, plain = next(pair for pair in PARTICLE_PAIRS if written in pair)
    if after == "으로":
        return plain if coda in (0, 8) else after
    return plain if coda == 0 else after


def particles(root, data):
    """A particle after a generated value agrees with how the value ends (PARTICLE_PAIRS):
    the default time changed from 하루 to 12시간 and a page read "12시간로"."""
    out = []
    for name, text in texts(root):
        if not name.endswith(".md"):
            continue
        for m in AFTER_BLOCK.finditer(text):
            coda = final_coda(m.group(2))
            if coda is None:
                continue
            want = particle_for(m.group(3), coda)
            if want != m.group(3):
                line = text.count("\n", 0, m.end()) + 1
                out.append(
                    f"{name}:{line}: {m.group(3)!r} after {m.group(1)} ({m.group(2).strip()!r}): write {want!r}"
                )
    return out


# Every check, in the order the hook runs them.
CHECKS = (
    dates_outside_news, unrenderable_blocks, stale_blocks, notice_format, channel_guides, rule_anchors, rules_not_run, retired_commands, direct_rules,
    typed_values, typed_hours, environment_by_hand, stand_ins, time_bound, privilege, evasion, dates_used, shared_paths, features_off, terms, layout,
    navigation, exports, particles, site_title, site_settings, typography, private_repository,
    heading_parentheses, agent_conduct, slurm_names,
)  # fmt: skip


def run(root=None):
    """Every check's problems on the site at ROOT, in order."""
    root = urls.site_root(root)
    data = json.loads(urls.data_file(root).read_text())
    return [problem for check in CHECKS for problem in check(root, data)]
