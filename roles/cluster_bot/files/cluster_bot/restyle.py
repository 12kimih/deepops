"""The owner's restyle of the bot's earlier messages to today's look, after a dry run:

    python -m cluster_bot.restyle CONFIG --dry-run   what it would change, by kind, and each
    python -m cluster_bot.restyle CONFIG             the same, and the edits made

A message keeps the look and the words of the code that posted it. RULES bring the bot's
earlier messages to today's, each a dated change of the code's own output: the marks
(EARLIER_MARKS: the small diamond, triangle and heavy check of 2026-11-28 to 2026-11-30,
alerts' attachments too), the sections (a divider before each part, a blank line before
each group within one: cluster_tools.cards), and the words (WORDING: each earlier phrase
the code wrote and what it writes now) and the parts (DROPPED: each part the code no
longer writes, gone from the earlier messages too). The words are rewritten in the Markdown the
message was written in (cluster_tools.rich.markdown, the inverse of rich.blocks), so a
phrase is found whole whatever styles split it. A later change of the code's words or
look adds its rule here, so no message is left behind.

Each run reads the channels the bot posts in (slack_channels): every message there and
every reply in every thread, the threads of a deleted message too, and edits each of the
bot's that a rule changes, in place (KINDS: a message, a page of what it keeps up to date,
a record). A look is no record: a rule changes how a message reads, and a part the owner
had the code stop writing goes from every message (owner 2026-12-01: an earlier message
reads as today's, whole), so
a record (an hour of the GPU day message, an alert's first notice, an earlier version, a
log's entry) takes today's look too, with its facts and its mark, and no copy of the
earlier look is kept (owner 2026-11-30: the thread shows the facts once, in today's
look). The copies of an earlier look that the first restyle put in threads (COPY: each
copied a message that stands, every fact in it) are deleted, the delete logged. A
message another app or an incoming webhook posted is not the bot's to edit: it is counted
by poster, never tried; an admin deletes it in the Slack client (cluster_bot.tidy).
"""

import argparse
import json
import re
import sys
import time
from collections import Counter, namedtuple
from pathlib import Path

from cluster_tools import emoji, rich  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.slack import (  # the cluster's library (PYTHONPATH, roles/cluster_bot)
    Error,
    Slack,
    channel_id,
    delete,
    history,
    is_own,
    is_page,
    own,
    pages,
    recorded,
    replies,
    table,
)
from cluster_tools.disk_report import CLEANUP_HEADER  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.usage_report import DAY_TITLE  # the cluster's library (PYTHONPATH, roles/cluster_bot)

from . import remove

Rule = namedtuple("Rule", "name since apply")

# The marks a message may carry, by the name Slack gives an emoji: the earlier ones and
# today's for each (cluster_tools.emoji).
EARLIER_MARKS = {
    "small_orange_diamond": emoji.STATE["warn"].strip(":"),
    "small_red_triangle": emoji.STATE["act"].strip(":"),
    "heavy_check_mark": emoji.ALERT["resolved"].strip(":"),
}
MARKS = frozenset(m.strip(":") for m in emoji.STATE.values() if m) | frozenset(EARLIER_MARKS)
_NAMES = "|".join(sorted(map(re.escape, MARKS)))
_MARK_LINE = re.compile(rf"(?m)^:(?:{_NAMES}): (?=\S)")
_EARLIER = re.compile(r":(" + "|".join(sorted(map(re.escape, EARLIER_MARKS))) + r"):")
# A section's or a group's name, alone on its line (cluster_tools.cards part and sub).
_HEAD = re.compile(r"^\*\*[^*\n]+\*\*(?: \([^\n]*\))?$")
# Each earlier phrase the code wrote and what it writes now (owner 2026-11-30: noun
# phrases), as patterns on the Markdown of a message, in order.
WORDING = (
    (r"\*\*여유 공간 부족\*\* \((\d+)% 사용, 가장 많이 쓰는 분\)", r"**여유 공간 부족 (\1% 사용, 사용량 상위)**"),
    (r"가장 많이 쓰는 분", "사용량 상위"),
    (r"한도\(([^()]*)\)에 닿았습니다", r"한도(\1) 도달"),
    (r"한도\(([^()]*)\)를 넘었습니다", r"한도(\1) 초과"),
    (r"경고 수준\(([^()]*)\)을 넘었습니다", r"경고 수준(\1) 초과"),
    (r"([^\n]*?)의 한도는 (\d{4}-\d{2}-\d{2})부터 적용됩니다\.", r"한도 적용 시작: \2 (\1)."),
    (r"최근 보고가 없어 예전 수치입니다: ", "예전 수치 (최근 보고 없음): "),
    (r"내 사용량은 (`[^`]+`)로 보실 수 있습니다\.", r"내 현황: \1"),
    (r"(`[^`]+`)로 내 현황을 보실 수 있습니다\.", r"내 현황: \1"),
    (r"(`[^`]+`)로 정리될 파일을 보실 수 있습니다\.", r"정리 예정 파일: \1"),
    (r" ?사용자별 사용량과 정리 후보 폴더는 스레드에 있습니다\.", "\n사용자별 사용량, 정리 후보 폴더: 스레드."),
    (r"(\d\d:\d\d) 기준, 매시간 갱신됩니다\. 시간별 기록은 스레드에 있습니다\.", r"\1 기준, 매시간 갱신. 시간별 기록: 스레드."),
    (r"스레드의 시간별 기록 (\d+)건에서 셌습니다 \(1건 = 1시간\)\.", r"집계: 스레드의 시간별 기록 \1건 (1건 = 1시간)."),
    (r"이날의 기록이 없습니다\.", "기록 없음"),
    (r"GPU 유휴 시간: 잡이 할당받은 GPU의 사용률이 (.+?)였던 시간입니다 \(1분 단위로 셉니다\)\. 상위 (\d+)명까지, 1 GPU시간 이상인 분만 보입니다\.",
     r"GPU 유휴 시간: 할당 GPU 사용률 \1인 시간 (1분 단위 집계). 상위 \2명, 1 GPU시간 이상만 표시."),
    (r"GPU 잡이 없었습니다\.", "GPU 잡 없음"),
    (r"GPU 유휴 시간이 없었습니다\.", "GPU 유휴 시간 없음"),
    (r"사용자별 실행 중인 GPU 잡", "사용자별 GPU 잡 (실행 중)"),
    (r"설정한 사람", "설정자"),
    (r"모든 GPU의 사용률이 (.+?)로 (\S+)시간 넘게 이어진 잡", r"기준: 모든 GPU 사용률 \1, \2시간 넘게 지속"),
    (r"떠난 분의 계정입니다\.", "떠난 분의 계정"),
    (r"(\d+)일 넘게 쓰지 않은 폴더", r"\1일 넘게 미사용 폴더"),
    (r"일간 GPU 사용", DAY_TITLE),
    # 2026-11-30, later: clauses as nouns, 글 as 메시지 (owner).
    (r"최근 한 시간 동안 메시지가 (\d+)개를 넘어, (\S+)까지 올라오는 메시지는 이 스레드에 모읍니다\.",
     r"최근 1시간 메시지 \1개 초과: \2까지의 메시지는 이 스레드에."),
    (r"나머지 (\d+)건은 스레드에 있습니다\.", r"나머지 \1건: 스레드"),
    (r"GPU 유휴 (\S+)시간 넘은 잡", r"GPU 유휴 \1시간 초과 잡"),
    (r"(\d+)일 동안 읽거나 쓰지 않은 파일", r"\1일 미사용 파일"),
    (r"잡별 읽기, 쓰기 호출 양으로 나눈 추정치\)", "잡별 읽기, 쓰기 호출량 기준 추정)"),
    (r"내려받기 시작: (.+?)\. 끝나면 DM 알림\.", r"내려받기 시작: \1. 완료 시 DM 알림."),
    # The weekly GPU summary of 2026-11-28 and 29 (cluster_tools.usage_report.render_week).
    (r"\*\*GPU시간 상위\*\*", "**GPU 할당 시간 상위**"),
    (r": ([\d,]+) GPU시간 중 GPU 유휴 시간 ([\d,]+) \((\d+%)\)", r": GPU 할당 \1 GPU시간, GPU 유휴 시간 \2 GPU시간 (\3)"),
    (r"쓰지 않는 GPU는 `scancel <JOBID>`로 반납해 주세요\. ", ""),
)  # fmt: skip
# Each part's name the code no longer writes, and since when (owner 2026-12-01: the weekly
# summary ranks no one by idle hours): the part goes from every earlier message.
DROPPED = {"GPU 유휴 시간 상위": "2026-12-01"}
# Each earlier header of a table the code writes and today's (cluster_tools.slack.table):
# the table is drawn again, so its columns line up.
TABLE_HEADERS = {("폴더", "주인", "크기", "안 쓴 기간"): CLEANUP_HEADER}
_CODE = re.compile(r"```\n(.*?)\n```", re.S)
_CELLS = re.compile(r" {2,}")


def _bold(element):
    return element.get("type") == "text" and (element.get("style") or {}).get("bold")


def _unmark_section(section):
    els = section.get("elements") or []
    head = (section.get("type") == "rich_text_section" and len(els) >= 3 and els[0].get("type") == "emoji"
            and els[0].get("name") in MARKS and els[1] == {"type": "text", "text": " "} and _bold(els[2]))  # fmt: skip
    return {**section, "elements": els[2:]} if head else section


def _unmarked_heads(m):
    """No state mark before a section's name: a rich text section that starts with a mark,
    a space and bold text (cluster_tools.cards.part before 2026-11-30), and the fallback
    line that starts with one; a row (a list item: a mark then plain text) keeps its mark."""
    out = []
    for block in m["blocks"]:
        if block.get("type") == "rich_text":
            block = {**block, "elements": [_unmark_section(e) for e in block.get("elements") or []]}
        out.append(block)
    return {**m, "text": _MARK_LINE.sub("", m["text"]), "blocks": out}


def _today(node):
    """NODE (blocks or attachments, any depth) with each earlier mark as today's."""
    if isinstance(node, list):
        return [_today(n) for n in node]
    if isinstance(node, dict):
        if node.get("type") == "emoji" and node.get("name") in EARLIER_MARKS:
            return {**node, "name": EARLIER_MARKS[node["name"]]}
        return {k: _today(v) for k, v in node.items()}
    if isinstance(node, str):
        return _EARLIER.sub(lambda x: f":{EARLIER_MARKS[x[1]]}:", node)
    return node


def _todays_marks(m):
    """Each earlier mark as today's (cluster_tools.emoji: the circles and the white check
    came back 2026-11-30), in the blocks, the fallback and an alert's attachments."""
    return {
        **m,
        "text": _today(m["text"]),
        "blocks": _today(m["blocks"]),
        "attachments": _today(m["attachments"]),
    }


def _retable(match):
    """A code block (MATCH) that is a table under an earlier header, drawn with today's."""
    header, *rows = (_CELLS.split(line.rstrip()) for line in match[1].split("\n"))
    new = TABLE_HEADERS.get(tuple(header))
    if new is None or any(len(r) != len(header) for r in rows):
        return match[0]
    return table(new, rows)


def _reword(text):
    for old, new in WORDING:
        text = re.sub(old, new, text)
    return _CODE.sub(_retable, text)


def _todays_words(m):
    """Each earlier phrase as the code writes it now (WORDING): in each rich text block's
    Markdown, a header's and a note's text, and the fallback."""
    out = []
    for block in m["blocks"]:
        kind = block.get("type")
        if kind == "rich_text":
            md = rich.markdown(block)
            new = _reword(md)
            out += rich.blocks(new) if new != md else [block]
        elif kind == "header":
            out.append({**block, "text": {**block["text"], "text": _reword(block["text"]["text"])}})
        elif kind == "context":
            out.append({**block, "elements": [{**e, "text": _reword(e["text"])} if isinstance(e.get("text"), str) else e
                                              for e in block.get("elements") or []]})  # fmt: skip
        else:
            out.append(block)
    return {**m, "text": _reword(m["text"]), "blocks": out}


def _is_part(block):
    """BLOCK is a part of a card (cluster_tools.cards.part): rich text whose first line is
    a name alone, in bold."""
    return block.get("type") == "rich_text" and bool(_HEAD.match(rich.markdown(block).split("\n", 1)[0]))


def _sections(m):
    """A divider before each part and a blank line before each group within one
    (cluster_tools.cards, 2026-11-30: one section ran into the next)."""
    out = []
    for block in m["blocks"]:
        if _is_part(block):
            if not out or out[-1].get("type") != "divider":
                out.append({"type": "divider"})
            first, *rest = rich.markdown(block).split("\n")
            lines = [first]
            for line in rest:
                if _HEAD.match(line) and lines[-1] != "":
                    lines.append("")
                lines.append(line)
            new = "\n".join(lines)
            out += rich.blocks(new) if new != rich.markdown(block) else [block]
        else:
            out.append(block)
    return {**m, "blocks": out}


def _part_name(block):
    """The name of a card's part (cluster_tools.cards.part), or None for another block."""
    if not _is_part(block):
        return None
    return re.match(r"\*\*([^*\n]+)\*\*", rich.markdown(block))[1]


def _dropped(m):
    """Each part named in DROPPED gone, with the divider above it."""
    out = []
    for block in m["blocks"]:
        if _part_name(block) in DROPPED:
            if out and out[-1].get("type") == "divider":
                out.pop()
            continue
        out.append(block)
    return {**m, "blocks": out}


# What a later look changed, oldest first: (name, since, apply(message) -> message), a
# message {"text", "blocks", "attachments"}.
RULES = (
    Rule("no mark before a section's name", "2026-11-30", _unmarked_heads),
    Rule("today's marks", "2026-11-30", _todays_marks),
    Rule("today's words", "2026-11-30", _todays_words),
    Rule("sections divided", "2026-11-30", _sections),
    Rule("parts dropped", min(DROPPED.values()), _dropped),
)


def restyled(message):
    """(message {"text", "blocks", "attachments"}, [rule names]) of MESSAGE under RULES;
    no names when none applies."""
    m = {"text": message.get("text") or "", "blocks": message.get("blocks") or [],
         "attachments": message.get("attachments") or []}  # fmt: skip
    applied = []
    for rule in RULES:
        new = rule.apply(m)
        if new != m:
            applied.append(rule.name)
            m = new
    return m, applied


# What each message found is (kind()): the bot's message in the channel, a page of what it
# keeps up to date, a record in a thread, or a copy of an earlier look the first restyle
# posted; OTHERS, a message the bot did not post.
MESSAGE, PAGE, RECORD, COPY, OTHERS = "message", "page", "record", "earlier-look copy", "others'"
KINDS = (MESSAGE, PAGE, RECORD, COPY)
# The key the first restyle (2026-11-30) recorded its copies under (slack.revise): its
# own, then the ts of the message it edited.
COPY_KEY = "restyle "
# Slack's chat.update and chat.delete are Tier 3 methods (about 50 a minute): one call this often.
PAUSE = 1.2
# Who the delete log names for the copies a restyle deleted (cluster_bot.remove).
RESTYLE = "the owner's restyle (cluster-bot restyle)"


def kind(m, parent, ids):
    """What M is (KINDS, or OTHERS): PARENT the ts of the message it replies to, or None."""
    if not is_own(m, ids):
        return OTHERS
    if parent is None:
        return MESSAGE
    if (recorded(m) or "").startswith(COPY_KEY):
        return COPY
    return PAGE if is_page(m) else RECORD


def found(slack, cid):
    """[(message, parent ts or None)]: every message in channel CID, and every reply under
    each with a thread, a deleted message's (Slack's tombstone) too: the bot's replies
    stand under whoever began the thread."""
    out = []
    for m in history(slack, cid):
        out.append((m, None))
        if m.get("reply_count"):
            out += [(r, m["ts"]) for r in replies(slack, cid, m["ts"])]
    return out


def _delete_log(cid, copies):
    """The delete log's entry for the earlier-look COPIES deleted in channel CID: one line
    each, which message it copied (that message stands, restyled, every fact in it)."""
    head = (f"**{RESTYLE}** deleted {len(copies)} copies of an earlier look in <#{cid}>: "
            "each copied a message that stands, restyled, with every fact in it")  # fmt: skip
    lines = "\n".join(f"- `{m['ts']}`, of `{(recorded(m) or '').split()[1]}`" for m in copies)
    return pages(rich.plain(head), rich.blocks(f"{head}\n{lines}"))


def restyle(slack, channels, log, deletes=None, dry_run=True, pause=time.sleep, known=None):
    """Restyle the bot's messages in CHANNELS ({role: name or ID}) and delete the copies
    of an earlier look, each line to LOG, the deletes logged in DELETES first
    (remove.log(); with none, no copy is deleted); DRY_RUN changes nothing. KNOWN
    names the integrations ({bot_id: what it is}, tidy.known). The number of
    messages changed or deleted (to change, to delete)."""
    ids, done, n = own(slack), set(), 0
    verb = (lambda now, later: later) if dry_run else (lambda now, later: now)
    for role, name in sorted(channels.items()):
        if not name:
            continue
        cid = channel_id(slack, name)
        if cid in done:  # two roles may name one channel
            continue
        done.add(cid)
        try:
            messages = found(slack, cid)
        except Error as e:
            if "missing_scope" not in str(e):
                raise
            log(f"{name}: the history is not readable ({e}): import the app manifest")
            continue
        seen, changed, others, copies = Counter(), Counter(), Counter(), []
        for m, parent in messages:
            what = kind(m, parent, ids)
            seen[what] += 1
            where = f"{name} {m['ts']}" + (f" (a {what} under {parent})" if parent else "")
            if what == COPY:
                copies.append(m)
                continue
            new, applied = restyled(m)
            if not applied:
                continue
            if what == OTHERS:
                others[remove.whose(m, ids, known or {})] += 1
                continue
            changed[what] += 1
            log(f"{verb('restyled', 'would restyle')} {where}: {', '.join(applied)}")
            if not dry_run:
                # Its own mark kept: what finds it again (keep(), a log's count) reads it.
                slack.update(cid, m["ts"], new["text"], new["blocks"], m.get("metadata"),
                             attachments=new["attachments"] if m.get("attachments") else None)  # fmt: skip
                pause(PAUSE)
        if copies and not dry_run:
            if deletes is None:
                log(f"{name}: no delete log (slack_channels admin): {len(copies)} {COPY}s left")
                copies = []
            else:  # logged first, then deleted (cluster_bot.remove: no delete unlogged)
                deletes.record(slack, _delete_log(cid, copies))
                for m in copies:
                    delete(slack, cid, m["ts"])
                    pause(PAUSE)
        for m in copies:
            log(f"{verb('deleted', 'would delete')} {name} {m['ts']} (an {COPY} under {m.get('thread_ts')})")
        n += sum(changed.values()) + len(copies)
        log(f"{name}: read " + ", ".join(f"{k} {seen[k]}" for k in (*KINDS, OTHERS))
            + "; " + verb("restyled ", "to restyle ") + ", ".join(f"{k} {changed[k]}" for k in (MESSAGE, PAGE, RECORD))
            + "; " + verb("deleted ", "to delete ") + f"{COPY} {len(copies)}")  # fmt: skip
        for poster, count in sorted(others.items()):
            log(f"{name}: {count} in an earlier look posted by {poster}: not the bot's to edit "
                "(cluster-bot tidy --by-hand lists them, for an admin to delete)")  # fmt: skip
    return n


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m cluster_bot.restyle", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    parser.add_argument("config", help="the bot's config.json")
    parser.add_argument("--dry-run", action="store_true", help="each message it would change; change nothing")
    args = parser.parse_args(argv)
    cfg = json.loads(Path(args.config).read_text())
    channels = (cfg.get("tidy") or {}).get("channels") or {}
    if not channels:
        parser.error(f"{args.config}: no channels (tidy.channels)")
    slack = Slack(Path(cfg["bot_token_file"]).read_text().strip(),
                  places={name: role for role, name in channels.items() if name})  # fmt: skip
    admin = (cfg.get("channels") or {}).get("admin")
    n = restyle(
        slack,
        channels,
        lambda line: print(f"restyle: {line}"),
        remove.log(admin),
        dry_run=args.dry_run,
        known=(cfg.get("tidy") or {}).get("known"),
    )
    print(f"restyle: {'would change' if args.dry_run else 'changed'} {n} messages"
          + ("; nothing changed" if args.dry_run else ""))  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
