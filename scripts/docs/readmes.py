#!/usr/bin/env python3
"""Hold each repository's two READMEs to each other: README.md (English) and README.ko.md.

A translation goes stale unseen: a step is added to one file and not to the other. This
compares what a translation keeps as it is and fails on a difference:
  - the headings, by level and order;
  - the code blocks, but for their comments (a placeholder in code, <like-this>, is
    written once, in English, so the two READMEs' commands are the same to copy);
  - the links' targets, in any order (a sentence's words change places), and each table's
    number of rows;
and holds each file alone to this:
  - its third line is the language switch, the file's own language in bold;
  - the layout every README of the family shares (LAYOUT), DeepOps', each cluster's
    configuration's and its user guide's: its sections (##) hold, in this order,
    `What is here` (what each path holds), `Repositories` (the family's repositories)
    and `Documentation` (where to read on), each led by its table, with what is the
    repository's own between them and only `Contributing` and `License` after;
  - README.md has no Hangul but in that line;
  - no em dash, en dash, middle dot or ellipsis (typography.BANNED);
  - a link to a file of the repository names one that is there.

Usage: scripts/docs/readmes.py [--site] [DIR...]   (default: the current directory;
--site: and the site config, DEEPOPS_CONFIG_DIR or config/, once it has a README.ko.md),
exit 1 on a finding, 2 when a README is missing. A pre-commit hook for other repositories
(readmes in .pre-commit-hooks.yaml).
"""

import os
import re
import sys
from itertools import zip_longest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deepops"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
from typography import BANNED  # noqa: E402

ENGLISH, KOREAN = "README.md", "README.ko.md"
SWITCH = {
    ENGLISH: "**English** | [한국어](README.ko.md)",
    KOREAN: "[English](README.md) | **한국어**",
}
# The sections every README has, in this order, with the header of the table each opens
# with, in English and in Korean; between them a README has its own (what it deploys, the
# cluster, setup), after the last only TRAILING. docs/deepops/multi-cluster.md, Repositories.
LAYOUT = (
    (("What is here", ("Path", "Contents")), ("저장소 내용", ("경로", "내용"))),
    (
        ("Repositories", ("Repository", "Contents", "Visibility")),
        ("관련 저장소", ("저장소", "내용", "공개 범위")),
    ),
    (("Documentation", ("Guide", "For")), ("문서", ("가이드", "대상"))),
)
TRAILING = {ENGLISH: ("Contributing", "License"), KOREAN: ("기여", "라이선스")}
FENCE = re.compile(r"^([ \t]*)(`{3,})[^\n]*\n(.*?)^[ \t]*\2[ \t]*$", re.S | re.M)
COMMENT = re.compile(r"(^|\s+)#.*$", re.M)
LINK = re.compile(r"\]\(<?([^)\s>]+)>?\)")
HANGUL = re.compile("[가-힣ㄱ-ㆎ]")


def parts(text):
    """{part: list} of what both languages of a README hold alike."""
    blocks = [COMMENT.sub("", m.group(3)).split() for m in FENCE.finditer(text)]
    prose = FENCE.sub("", text)
    tables, rows = [], 0
    for line in [*prose.splitlines(), ""]:
        if line.lstrip().startswith("|"):
            rows += 1
        elif rows:
            tables.append(rows)
            rows = 0
    return {
        "headings": [len(h) for h in re.findall(r"^(#{1,6}) ", prose, re.M)],
        "code blocks": [" ".join(b) for b in blocks],
        "links": sorted(t for t in LINK.findall(prose) if t not in (ENGLISH, KOREAN)),
        "table rows": tables,
    }


def sections(text):
    """[(title, header)] of the ## sections of TEXT: each one's title and the cells of the
    first table it holds (() for none)."""
    found = []
    for line in FENCE.sub("", text).splitlines():
        if line.startswith("## "):
            found.append([line[3:].strip(), ()])
        elif found and not found[-1][1] and line.lstrip().startswith("|"):
            found[-1][1] = tuple(cell.strip() for cell in line.strip().strip("|").split("|"))
    return [tuple(s) for s in found]


def layout(name, text):
    """Where the README NAME departs from the LAYOUT all READMEs share."""
    language = 0 if name == ENGLISH else 1
    want = [spec[language] for spec in LAYOUT]
    have = sections(text)
    titles = [title for title, _ in have]
    at = -1
    for title, header in want:
        if title not in titles[at + 1 :]:
            yield f"{name}: no `## {title}` after the sections before it ({', '.join(t for t, _ in want)})"
            return
        at = titles.index(title, at + 1)
        if have[at][1] != header:
            yield f"{name}: `## {title}` opens with no table headed {' | '.join(header)}"
    extra = [t for t in titles[at + 1 :] if t not in TRAILING[name]]
    if extra:
        yield f"{name}: after `## {want[-1][0]}` only {' and '.join(TRAILING[name])}, not {', '.join(extra)}"


def alone(root, name, text):
    """What is wrong with the README NAME by itself."""
    lines = text.splitlines()
    if lines[2:3] != [SWITCH[name]]:
        yield f"{name}:3: not the language switch: {SWITCH[name]}"
    yield from layout(name, text)
    for number, line in enumerate(lines, 1):
        for character, what in BANNED.items():
            if character in line:
                yield f"{name}:{number}: {what}: write it with a comma, a colon or a new sentence"
        if name == ENGLISH and number != 3 and HANGUL.search(line):
            yield f"{name}:{number}: Hangul in the English README"
    for target in parts(text)["links"]:
        path = target.partition("#")[0]
        if path and "://" not in path and not path.startswith("mailto:") and not (root / path).exists():
            yield f"{name}: links to {path}, which is not there"


def check(root):
    """Every finding of the two READMEs of the repository ROOT."""
    texts = {name: (root / name).read_text(encoding="utf-8") for name in SWITCH}
    found = [problem for name, text in texts.items() for problem in alone(root, name, text)]
    english, korean = parts(texts[ENGLISH]), parts(texts[KOREAN])
    for part, ours in english.items():
        for number, (one, other) in enumerate(zip_longest(ours, korean[part]), 1):
            if one != other:
                found.append(f"{part}, number {number}: {ENGLISH} has {one!r}, {KOREAN} {other!r}")
                break
    return found


def main(argv=None):
    parser = cli.parser(__doc__)
    parser.add_argument("dirs", nargs="*", type=Path, default=[Path(".")], help="the repositories")
    parser.add_argument("--site", action="store_true", help="and the site config's")
    args = parser.parse_args(argv)
    site = Path(os.environ.get("DEEPOPS_CONFIG_DIR") or "config")
    status = 0
    for root in args.dirs + ([site] if args.site and (site / KOREAN).is_file() else []):
        missing = [name for name in SWITCH if not (root / name).is_file()]
        if missing:
            print(f"{root}: no {' and no '.join(missing)}", file=sys.stderr)
            status = 2
            continue
        for problem in check(root):
            print(f"{root / problem}" if root != Path(".") else problem)
            status = max(status, 1)
    return status


if __name__ == "__main__":
    sys.exit(main())
