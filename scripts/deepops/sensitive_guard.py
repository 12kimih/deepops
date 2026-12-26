#!/usr/bin/env python3
"""Keep secrets and site data out of git history.

Two rule sets:
  built-in  generic secret formats (private keys, tokens, webhooks). Public by nature.
  site      the private facts of every site this machine deploys (hostnames, addresses,
            ports, hardware and account names), one file per site outside this public
            repository (config/sensitive-patterns of each site's config, listed in git
            config deepops.sensitivePatterns, one value each), so no list leaks.

Site file, one rule per line, '#' starts a comment line:
  literal:TEXT==>REPLACEMENT
  regex:PATTERN==>REPLACEMENT        Python re; use (?i) for case-insensitive
  keys:VARS_FILE:VARIABLE==>REPL     every key of a YAML mapping VARIABLE in
                                     VARS_FILE (relative to the site file), as words
  addresses:VARS_FILE:VARIABLE==>REPL  every IPv4 address written under the top-level
                                     VARIABLE in VARS_FILE (a list of servers): the
                                     file the hosts are kept in is the rule, so an
                                     address added there is refused here at once
  allow:WORD                         drop WORD from keys rules (a key that is also
                                     an ordinary word, e.g. a shared account)
  public:RULE                        RULE names what the site publishes itself (its
                                     name): refused here, passed in the site's own
                                     public repositories (its docs), --site-public
A site rule's word boundaries (\\b, \\w) are ASCII: Python counts Hangul as word letters,
so a name with a Korean particle written onto it (NAME의) would never match otherwise.
Every site file adds one rule of its own: the name of the private repository that holds
it (its origin remote's last part, as lab-cluster-config), refused everywhere, the
site's public repositories too, where public: names the site and its name would pass:
a public page that names a private repository shows where to look for the site's facts.
The same file feeds `replace-text`, the git-filter-repo input that scrubs history, so
detection and cleanup share one source.

Modes:
  staged            lines added in the index (pre-commit)
  message FILE      a commit message (commit-msg), every line above git's scissors
  push              commits a push would publish (pre-push): under pre-commit, which
                    passes on one ref only, everything not yet on that remote
  history REV...    lines added and messages of commits, e.g. main ^upstream/master
  tree              every tracked file in the work tree
  replace-text      print git-filter-repo --replace-text rules of every site file

Every mode checks file names too, renamed ones included, and a binary file's printable
runs. Findings name the place and the rule, never the matched text. A line containing
"sensitive-guard: allow" is skipped. Exit status: 0 clean, 1 findings, 2 usage error.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
from push_range import ZERO_SHA, push_revs  # noqa: E402  (one push range for every push hook)

ALLOW = "sensitive-guard: allow"
DEFAULT_SITE_FILE = "config/sensitive-patterns"
PUBLIC = "public:"
SCISSORS = re.compile(r"^\S -{24} >8 -{24}$")  # git commit -v: the diff below is not the message
# git's editor template; when it says comment lines "will be ignored" git strips them
# (the template lists file names, untracked ones too), so they are not message. With
# commit.cleanup whitespace or verbatim it says they will be kept, and they are scanned.
TEMPLATE = re.compile(r"^(\S) Please enter the commit message for your changes")
PRINTABLE_RUN = re.compile(rb"[\x20-\x7e]{6,}")  # what `strings` would show of a binary
# The same in UTF-16 (`strings -el`/`-eb`): text saved as UTF-16 has a NUL between its
# letters, so it reads as binary and holds no ASCII run.
UTF16_RUNS = (re.compile(rb"(?:[\x20-\x7e]\x00){6,}"), re.compile(rb"(?:\x00[\x20-\x7e]){6,}"))
# Compressed content is read uncompressed, up to this much.
INFLATE_LIMIT = 64 << 20
# Names as they are, not quoted; renames as a deletion and an addition, so the new
# name and the whole content are seen; and the raw records, which name every file,
# a binary one too.
DIFF = ("-c", "core.quotePath=false")
DIFF_OPTS = ("--raw", "-p", "-U0", "--no-renames", "--no-color", "--no-ext-diff", "--no-textconv")


@dataclass(frozen=True)
class Rule:
    name: str
    regex: re.Pattern[str]
    replacement: str | None = None
    literal: str | None = None


BUILTIN = [
    Rule("private key", re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----")),
    Rule("Slack token", re.compile(r"\bxox[abposr]-[0-9A-Za-z-]{10,}")),
    Rule("Slack webhook", re.compile(r"hooks\.slack\.com/services/T[0-9A-Z]+/B[0-9A-Z]+/[0-9A-Za-z]{20,}")),
    Rule("GitHub token", re.compile(r"\b(?:gh[pousr]_[0-9A-Za-z]{36,}|github_pat_[0-9A-Za-z_]{40,})")),
    Rule("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    Rule(
        "Healthchecks ping URL",
        re.compile(r"hc-ping\.com/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"),
    ),
]


def git(*args: str, input_text: str | None = None) -> str:
    return subprocess.run(
        ["git", *args], input=input_text, capture_output=True, text=True, errors="replace", check=True
    ).stdout


def blob(sha: str) -> bytes:
    return subprocess.run(["git", "cat-file", "blob", sha], capture_output=True, check=True).stdout


def mapping_keys(path: Path, variable: str) -> list[str]:
    """Direct keys of a top-level block mapping `variable:`; nested mappings are skipped.
    `variable: {}` is an empty mapping (a roster before its first person): no keys. A
    variable the file lacks, or a block with no keys, is an error: a misspelt name would
    otherwise guard nothing in silence."""
    keys, inside, indent = [], False, None
    for line in path.read_text().splitlines():
        if not inside:
            if re.fullmatch(rf"{re.escape(variable)}:\s*\{{\s*\}}\s*(#.*)?", line):
                return []
            inside = re.fullmatch(rf"{re.escape(variable)}:\s*", line) is not None
            continue
        if line.strip() == "" or line.lstrip().startswith("#"):
            continue
        if not line[:1].isspace():
            break
        depth = len(line) - len(line.lstrip())
        indent = depth if indent is None else indent
        if depth != indent:
            continue
        match = re.match(r"\s+([^\s:#'\"][^:]*?|'[^']+'|\"[^\"]+\"):(?:\s|$)", line)
        if match:
            keys.append(match.group(1).strip("'\""))
    if not keys:
        raise ValueError(f"{path}: no keys under {variable}")
    return keys


IPV4 = re.compile(r"(?<![0-9.])(?:\d{1,3}\.){3}\d{1,3}(?![0-9])")


def block_text(path: Path, variable: str) -> str:
    """The lines of the top-level block `variable:` (its value, nested lines and all); an
    error where the file has none, so a misspelt name never guards nothing in silence."""
    out, inside = [], False
    for line in path.read_text().splitlines():
        if not inside:
            inside = re.match(rf"{re.escape(variable)}:(?:\s|$)", line) is not None
            if inside:
                out.append(line.partition(":")[2])
            continue
        if line[:1].strip() and not line.startswith("#"):
            break
        out.append(line)
    if not inside:
        raise ValueError(f"{path}: no {variable}")
    return "\n".join(out)


def own_repository(path: Path) -> str:
    """The name of the repository holding PATH, from its origin remote (owner/NAME.git,
    or a path); "" where it has none. Git's own environment is left out: a hook runs with
    GIT_DIR set to the repository being committed, which would name that one instead."""
    url = subprocess.run(
        ["git", "-C", str(path.parent), "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
        errors="surrogateescape",
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    ).stdout.strip()
    return re.sub(r"\.git$", "", url.rstrip("/").rpartition("/")[2].rpartition(":")[2])


def load_site_rules(path: Path, site_public: bool = False) -> list[Rule]:
    """The site file's rules; with SITE_PUBLIC, those marked public: left out. First the
    private repository's own name (own_repository), never public."""
    lines = [(number, raw.strip()) for number, raw in enumerate(path.read_text().splitlines(), 1)]
    lines = [(number, line) for number, line in lines if line and not line.startswith("#")]
    lines = [
        (number, line.removeprefix(PUBLIC))
        for number, line in lines
        if not (site_public and line.startswith(PUBLIC))
    ]
    allowed = {line[len("allow:") :] for _, line in lines if line.startswith("allow:")}
    rules = []
    if name := own_repository(path):
        pattern = re.compile(rf"(?i)(?<![\w.-]){re.escape(name)}(?![\w-])", re.ASCII)
        rules.append(Rule(f"site rule: its private repository's name ({path})", pattern, "<cluster>-config"))
    for number, line in lines:
        if line.startswith("allow:"):
            continue
        pattern, sep, replacement = line.partition("==>")
        if not sep:
            raise ValueError(f"{path}:{number}: missing '==>'")
        kind, _, body = pattern.partition(":")
        name = f"site rule {number} ({path})"
        if kind == "literal":
            rules.append(Rule(name, re.compile(re.escape(body)), replacement, literal=body))
        elif kind == "regex":
            rules.append(Rule(name, re.compile(body, re.ASCII), replacement))
        elif kind == "addresses":
            vars_file, _, variable = body.rpartition(":")
            found = sorted(
                set(IPV4.findall(block_text(path.parent / vars_file, variable))), key=len, reverse=True
            )
            if not found:
                raise ValueError(f"{path}:{number}: no address under {variable}")
            alternation = "|".join(re.escape(address) for address in found)
            rules.append(Rule(name, re.compile(rf"(?<![0-9.])(?:{alternation})(?![0-9])"), replacement))
        elif kind == "keys":
            vars_file, _, variable = body.rpartition(":")
            words = sorted(
                set(mapping_keys(path.parent / vars_file, variable)) - allowed, key=len, reverse=True
            )
            if not words:  # every key allowed: an empty alternation would match everywhere
                continue
            alternation = "|".join(re.escape(word) for word in words)
            rules.append(
                Rule(name, re.compile(rf"(?<![\w.-])(?:{alternation})(?![\w-])", re.ASCII), replacement)
            )
        else:
            raise ValueError(f"{path}:{number}: unknown rule type {kind!r}")
    return rules


def main_worktree(root: Path) -> Path:
    """The clone's main worktree, where the git-ignored config/ lives; a linked worktree
    has none of its own (and read only the built-in rules before)."""
    # Not from git worktree list, which reads every other worktree's branch: the check of the
    # tree was then another step whenever anybody committed anywhere.
    common = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=root,
        capture_output=True,
        text=True,
        errors="surrogateescape",
    ).stdout.strip()
    return Path(common).parent if common and Path(common).name == ".git" else root


def site_files(root: Path) -> list[Path]:
    """Every site's pattern file this machine knows: a deepops checkout serves several
    sites, and a commit made beside one site's config must not leak another's facts.
    $DEEPOPS_SENSITIVE_PATTERNS (paths separated by os.pathsep), else each value of
    `git config --get-all deepops.sensitivePatterns`; then this checkout's own config's,
    once each."""
    env = os.environ.get("DEEPOPS_SENSITIVE_PATTERNS")
    if env is not None:
        named = [p for p in env.split(os.pathsep) if p]
    else:
        named = subprocess.run(
            ["git", "config", "--get-all", "deepops.sensitivePatterns"],
            capture_output=True,
            text=True,
            errors="surrogateescape",
        ).stdout.split("\n")
    paths = [Path(p) for p in named if p.strip()] + [main_worktree(root) / DEFAULT_SITE_FILE]
    seen, out = set(), []
    for path in paths:
        key = path.resolve()
        if key not in seen:
            seen.add(key)
            out.append(path)
    return out


class Scanner:
    def __init__(self, rules: list[Rule]):
        self.rules = rules
        self.findings = 0

    def line(self, where: str, text: str) -> None:
        if ALLOW in text:
            return
        for rule in self.rules:
            if rule.regex.search(text):
                hint = f" (use {rule.replacement!r})" if rule.replacement else ""
                print(f"{where}: {rule.name}{hint}")
                self.findings += 1

    def text(self, where: str, text: str) -> None:
        for number, line in enumerate(text.splitlines(), 1):
            self.line(f"{where}:{number}", line)

    def binary(self, where: str, data: bytes) -> None:
        for run in PRINTABLE_RUN.findall(data):
            self.line(f"{where} (binary)", run.decode("ascii"))
        for regex in UTF16_RUNS:
            for run in regex.findall(data):
                self.line(f"{where} (binary, UTF-16)", run.replace(b"\x00", b"").decode("ascii"))
        for name, inner in inflated(data):
            self.binary(f"{where}:{name}", inner)

    def diff(self, diff: str, prefix: str = "") -> None:
        """Output of `git diff`/`git log` with DIFF_OPTS: every file's name (raw records),
        the added lines, and a binary file's content."""
        blobs, path, number, header = {}, "?", 0, False
        for line in diff.splitlines():
            if line.startswith(":") and "\t" in line and not header:
                meta, _, name = line.partition("\t")  # ":mode mode sha sha STATUS\tname"
                name = unquote(name)
                fields = meta.split()
                if len(fields) == 5 and fields[4] != "D":
                    blobs[name] = fields[3]
                    self.line(f"{prefix}{name} (file name)", name)
            elif line.startswith("diff --git "):
                path, number, header = diff_name(line), 0, True
            elif header and line.startswith("Binary files "):
                if blobs.get(path) and not ZERO_SHA.match(blobs[path]):
                    self.binary(f"{prefix}{path}", blob(blobs[path]))
            elif line.startswith("@@"):
                match = re.search(r"\+(\d+)", line)
                number, header = (int(match.group(1)) if match else 0), False
            elif header:
                continue  # index, mode, ---/+++ lines: names are in the raw records
            elif line.startswith("+"):
                self.line(f"{prefix}{path}:{number}", line[1:])
                number += 1

    def commits(self, revs: list[str]) -> None:
        log = git(
            *DIFF, "log", "--format=%x01%H%n%B%x02", *DIFF_OPTS, "--diff-merges=first-parent", *revs, "--"
        )
        for chunk in log.split("\x01")[1:]:
            sha, _, rest = chunk.partition("\n")
            message, _, diff = rest.partition("\x02")
            self.text(f"commit {sha[:12]} message", message)
            self.diff(diff, prefix=f"commit {sha[:12]} ")


def unquote(name: str) -> str:
    """A path as git prints it, quoted ("a\\tb", octal bytes) when it holds a quote, a
    backslash or a control character even with core.quotePath=false, as it is."""
    if not (len(name) > 1 and name.startswith('"') and name.endswith('"')):
        return name
    raw = name[1:-1].encode("utf-8", "surrogateescape")
    escapes = {b"a": 7, b"b": 8, b"t": 9, b"n": 10, b"v": 11, b"f": 12, b"r": 13, b'"': 34, b"\\": 92}
    out, i = bytearray(), 0
    while i < len(raw):
        if raw[i : i + 1] == b"\\" and re.match(rb"[0-7]{3}", raw[i + 1 : i + 4]):
            out.append(int(raw[i + 1 : i + 4], 8))
            i += 4
        elif raw[i : i + 1] == b"\\" and raw[i + 1 : i + 2] in escapes:
            out.append(escapes[raw[i + 1 : i + 2]])
            i += 2
        else:
            out.append(raw[i])
            i += 1
    return out.decode("utf-8", "replace")


def diff_name(line: str) -> str:
    """The file a `diff --git a/NAME b/NAME` header names (no renames: one name), quoted
    or not."""
    rest = line[len("diff --git ") :]
    if rest.startswith('"'):
        end = re.match(r'"(?:[^"\\]|\\.)*"', rest)
        return unquote(end.group(0))[len("a/") :] if end else "?"
    rest = rest[len("a/") :]
    return rest[: (len(rest) - 3) // 2]


def inflated(data: bytes) -> list[tuple[str, bytes]]:
    """The uncompressed content of gzip or zip DATA (a .gz, a zip-based document), each
    with a name; nothing for anything else or what does not open."""
    import gzip
    import io
    import zipfile
    import zlib

    try:
        if data[:2] == b"\x1f\x8b":
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
                return [("gunzip", f.read(INFLATE_LIMIT))]
        if data[:4] == b"PK\x03\x04":
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                out = [
                    (info.filename, z.open(info).read(INFLATE_LIMIT))
                    for info in z.infolist()
                    if not info.is_dir()
                ]
                return [("(zip member) " + n, b) for n, b in out] + [
                    ("(zip member name)", n.encode()) for n, _ in out
                ]
    except (OSError, EOFError, zipfile.BadZipFile, zlib.error, RuntimeError):
        return []
    return []


def replace_text(rules: list[Rule]) -> str:
    out = []
    for rule in rules:
        if rule.replacement is None:
            continue
        body = rule.literal if rule.literal is not None else f"regex:{rule.regex.pattern}"
        out.append(f"{body}==>{rule.replacement}")
    return "\n".join(out) + "\n"


def main() -> int:
    parser = cli.parser(__doc__)
    parser.add_argument(
        "--patterns",
        action="append",
        help=f"a site file, these alone (repeatable; default: every file of $DEEPOPS_SENSITIVE_PATTERNS "
        f"or git config --get-all deepops.sensitivePatterns, and {DEFAULT_SITE_FILE})",
    )
    parser.add_argument("--no-site", action="store_true", help="built-in rules only (for site repositories)")
    parser.add_argument(
        "--site-public",
        action="store_true",
        help="a public repository of the site's own (its docs): the rules marked public: pass",
    )
    parser.add_argument("mode", choices=["staged", "message", "push", "history", "tree", "replace-text"])
    parser.add_argument("args", nargs="*")
    # Intermixed: pre-commit puts a hook's args after its entry ("message --site-public
    # FILE"), and plain parsing leaves the positionals after an option unread.
    opts = parser.parse_intermixed_args()

    root = Path(git("rev-parse", "--show-toplevel").strip())
    os.chdir(root)
    rules = list(BUILTIN)
    if not opts.no_site:
        paths = [Path(p) for p in opts.patterns] if opts.patterns else site_files(root)
        found = [path for path in paths if path.is_file()]
        missing = [path for path in paths if not path.is_file()]
        if opts.patterns and missing:
            print(f"site patterns not found: {', '.join(map(str, missing))}", file=sys.stderr)
            return 2
        if not found:
            if opts.mode == "replace-text":
                print(f"site patterns not found: {', '.join(map(str, paths))}", file=sys.stderr)
                return 2
            print("sensitive-guard: no site patterns; built-in rules only", file=sys.stderr)
        for path in found:
            try:
                rules += load_site_rules(path, opts.site_public)
            except (ValueError, OSError, re.error) as err:
                print(f"sensitive-guard: {err}", file=sys.stderr)
                return 2
    if opts.mode == "replace-text":
        sys.stdout.write(replace_text(rules))
        return 0

    scan = Scanner(rules)
    if opts.mode == "staged":
        scan.diff(git(*DIFF, "diff", "--cached", *DIFF_OPTS, "--diff-filter=d"))
    elif opts.mode == "message":
        if len(opts.args) != 1:
            parser.error("message takes the message file")
        # Every line above the scissors: a "#" line stays in the commit when the message
        # came from -m or -F, and which lines git strips depends on settings, so none is
        # assumed comment. Below the scissors is the diff `commit -v` shows, not message.
        lines = Path(opts.args[0]).read_text(errors="replace").splitlines()
        template = next(
            (m.group(1) for i, m in enumerate(map(TEMPLATE.match, lines))
             if m and "will be ignored" in " ".join(lines[i : i + 2])),
            None,
        )  # fmt: skip
        kept = []
        for line in lines:
            if SCISSORS.match(line):
                break
            if template is None or not line.startswith(template):
                kept.append(line)
        scan.text("commit message", "\n".join(kept))
    elif opts.mode == "push":
        for revs in push_revs():
            scan.commits(revs)
    elif opts.mode == "history":
        if not opts.args:
            parser.error("history takes revisions, e.g. main ^upstream/master")
        scan.commits(opts.args)
    elif opts.mode == "tree":
        for name in git("ls-files", "-z").split("\0"):
            path = Path(name)
            if not name or not path.is_file() or path.is_symlink():
                continue
            data = path.read_bytes()
            scan.line(f"{name} (file name)", name)
            if b"\0" in data[:8192] or inflated(data[:INFLATE_LIMIT]):
                scan.binary(name, data)
            else:
                scan.text(name, data.decode(errors="replace"))

    if scan.findings:
        print(
            f"sensitive-guard: {scan.findings} finding(s). Replace them with generic values, "
            f"or mark a deliberate line with '{ALLOW}'.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
