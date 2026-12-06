#!/usr/bin/env python3
"""The coverage gate of the user-path suite (validate_user_paths.py): a service users
are offered, or a command their documentation shows, that no step proves fails here.

    user_paths_coverage.py check
        the repository's own gate (scripts/check.sh): every component and managed role
        in roles/deploy_defaults/vars/main.yml says whether users use it (`user:` a list
        of the suite's steps, or false), every step named exists and proves some
        component, and every command in this repository's user pages
        (user_paths_docs.yml) is covered by a step or listed as not testable, with why
    user_paths_coverage.py docs DIR... [--allow FILE] [--json]
        the same for a site's own user documentation, outside this repository: every
        command in the fenced shell blocks of DIR's Markdown files is covered by a step,
        is shell plumbing, or matches the site's FILE (not_testable: [{command: REGEX,
        why: TEXT}])
    user_paths_coverage.py commands DIR...
        the commands extracted, one per line (to write an allow list from)

A command is a line of a ```bash, ```sh, ```shell, ```console or ```zsh block, with
continuation lines joined and comments dropped, split at `&&`, `||`, `;` and `|`, its
leading VAR=value assignments dropped (a `$(...)` assignment counts as the command
inside). `#SBATCH` lines stay, as directives of the batch job. A step covers a command
when one of its `covers` patterns matches the whole command.

Exit codes: 0 covered, 1 something is not, 2 usage error.
"""

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
REGISTRY = ROOT / "roles/deploy_defaults/vars/main.yml"
REPO_DOCS = HERE / "user_paths_docs.yml"
SHELL_BLOCKS = {"bash", "sh", "shell", "console", "zsh"}
# Shell built-ins and file utilities: steps of a recipe, never a service of the cluster.
PLUMBING = {
    "cd", "echo", "printf", "set", "export", "unset", "exit", "source", ".", "trap", "kill", "wait",
    "sleep", "true", "false", "mkdir", "touch", "chmod", "cp", "mv", "rm", "ln", "ls", "cat", "tail",
    "head", "grep", "sort", "uniq", "wc", "cut", "tr", "sed", "awk", "tee", "find", "xargs", "test",
    "[", "if", "then", "else", "fi", "for", "do", "done", "while", "time", "date", "env", "which",
    "type", "whoami", "hostname", "id", "pwd", "less", "more", "sh", "bash", "#!/bin/bash",
    "#!/usr/bin/env",
}  # fmt: skip


def _yaml(path):
    import yaml

    return yaml.safe_load(Path(path).read_text()) or {}


# --- The registry ----------------------------------------------------------------------


def entries(root=ROOT):
    """{name: entry} of every component and managed role (roles/deploy_defaults vars)."""
    data = _yaml(root / "roles/deploy_defaults/vars/main.yml")
    return {**(data.get("deepops_component_registry") or {}), **(data.get("deepops_managed_roles") or {})}


def user_steps(root=ROOT):
    """{component: [step]} for each component users use (user: a list)."""
    return {n: list(e["user"]) for n, e in entries(root).items() if isinstance((e or {}).get("user"), list)}


def registry_problems(steps, root=ROOT):
    """Why the registry does not say what users use, or names steps the suite lacks."""
    problems, claimed = [], set()
    for name, e in sorted(entries(root).items()):
        e = e or {}
        if "retired" in e:
            continue
        if "user" not in e:
            problems.append(f"{name}: say whether users use it (user: [steps] or user: false)")
            continue
        value = e["user"]
        if value is False:
            continue
        if not isinstance(value, list) or not value:
            problems.append(f"{name}: user is a non-empty list of steps, or false")
            continue
        unknown = [s for s in value if s not in steps]
        if unknown:
            problems.append(f"{name}: no step {', '.join(unknown)} in validate_user_paths.py")
        claimed |= set(value)
    orphans = sorted(set(steps) - claimed)
    if orphans:
        problems.append(
            "steps no component claims (user: in roles/deploy_defaults/vars/main.yml): " + ", ".join(orphans)
        )
    return problems


# --- Commands in documentation ---------------------------------------------------------

FENCE = re.compile(r"^(\s*)(```|~~~)\s*([\w+-]*)")


def blocks(text):
    """(language, first line number, [lines]) of each fenced block, at any indent."""
    out, lines, current = [], text.splitlines(), None
    for number, line in enumerate(lines, 1):
        m = FENCE.match(line)
        if current is None and m:
            current = (m.group(3).lower(), number + 1, [], m.group(1))
        elif current is not None and line.strip().startswith(("```", "~~~")):
            out.append(current[:3])
            current = None
        elif current is not None:
            indent = current[3]
            current[2].append(line[len(indent) :] if line.startswith(indent) else line.lstrip())
    return out


def _strip_comment(line):
    """LINE without a trailing # comment (a # inside quotes or a word stays)."""
    quote = None
    for i, c in enumerate(line):
        if c in "'\"" and quote in (None, c):
            quote = None if quote else c
        elif c == "#" and quote is None and (i == 0 or line[i - 1].isspace()):
            return line[:i].rstrip()
    return line.rstrip()


def _split(line):
    """LINE split at && || ; | outside quotes and $( )."""
    parts, buf, quote, depth, i = [], "", None, 0, 0
    while i < len(line):
        c = line[i]
        if c in "'\"" and quote in (None, c):
            quote = None if quote else c
        elif quote is None and line.startswith("$(", i):
            depth += 1
        elif quote is None and c == ")" and depth:
            depth -= 1
        elif quote is None and depth == 0 and (line.startswith("&&", i) or line.startswith("||", i)):
            parts.append(buf)
            buf, i = "", i + 2
            continue
        elif quote is None and depth == 0 and c in ";|":
            parts.append(buf)
            buf, i = "", i + 1
            continue
        buf += c
        i += 1
    return [p.strip() for p in [*parts, buf] if p.strip()]


def normalize(command):
    """COMMAND without leading assignments (an assignment of $(...) gives the command in
    it), each <placeholder> written <x>."""
    command = re.sub(r"<[^<>]*>", "<x>", " ".join(command.split()))
    while True:
        m = re.match(r"^(\w+)=(\$\((.*)\)|\"[^\"]*\"|'[^']*'|\S*)(\s+|$)", command)
        if not m:
            return command
        rest = command[m.end() :]
        if not rest:
            return normalize(m.group(3)) if m.group(3) else ""
        if m.group(1).isupper() and m.group(3) is None:
            return rest  # an environment prefix: VAR=1 cmd
        command = rest


def commands(text):
    """[(line number, command)] in TEXT's fenced shell blocks."""
    found = []
    for lang, first, lines in blocks(text):
        if lang not in SHELL_BLOCKS:
            continue
        joined, start = "", None
        for offset, line in enumerate(lines):
            start = first + offset if start is None else start
            if line.rstrip().endswith("\\"):
                joined += line.rstrip()[:-1] + " "
                continue
            joined += line
            raw, joined, number, start = joined.strip(), "", start, None
            if not raw:
                continue
            if raw.startswith("#SBATCH"):
                found.append((number, normalize(raw)))
                continue
            for part in _split(_strip_comment(raw)):
                command = normalize(part)
                if command:
                    found.append((number, command))
    return found


def doc_commands(paths):
    """[(file:line, command)] over the Markdown files under PATHS."""
    out = []
    for base in paths:
        base = Path(base)
        files = [base] if base.is_file() else sorted(base.rglob("*.md"))
        for path in files:
            for number, command in commands(path.read_text(errors="replace")):
                out.append((f"{path}:{number}", command))
    return out


def plumbing(command):
    """A shell built-in or file utility, or a piece of shell syntax (a function, a
    brace, an arithmetic or array line), not a program a user runs."""
    words = command.split()
    return (
        not words
        or words[0] in PLUMBING
        or not re.match(r"[A-Za-z#./~$]", command)
        or bool(re.match(r"\w+\(\)", command))
    )


def uncovered(found, steps, allow):
    """[(where, command)] neither plumbing, covered by a step, nor allowed."""
    patterns = [(name, re.compile(p)) for name, s in steps.items() for p in s.covers]
    allowed = [re.compile(a["command"]) for a in allow]
    out = []
    for where, command in found:
        if plumbing(command) or any(p.fullmatch(command) for _, p in patterns):
            continue
        if any(a.fullmatch(command) for a in allowed):
            continue
        out.append((where, command))
    return out


def allow_problems(allow):
    return [
        f"not_testable entry {a!r}: needs command (a regex) and why"
        for a in allow
        if not (a.get("command") and a.get("why"))
    ]


def load_steps():
    sys.path.insert(0, str(HERE))
    import validate_user_paths

    return validate_user_paths.STEPS


def report(problems, missing, as_json):
    if as_json:
        print(
            json.dumps(
                {
                    "ok": not problems and not missing,
                    "problems": problems,
                    "uncovered": [{"where": w, "command": c} for w, c in missing],
                },
                indent=2,
            )
        )
    else:
        for p in problems:
            print("registry: " + p)
        for where, command in missing:
            print(f"{where}: no step covers `{command}` (add one, or a not_testable entry with why)")
    return 1 if problems or missing else 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="mode", required=True)
    sub.add_parser("check")
    d = sub.add_parser("docs")
    d.add_argument("paths", nargs="+")
    d.add_argument("--allow", help="the site's not_testable list (YAML)")
    d.add_argument("--json", action="store_true")
    c = sub.add_parser("commands")
    c.add_argument("paths", nargs="+")
    args = p.parse_args(argv)
    steps = load_steps()
    if args.mode == "commands":
        for where, command in doc_commands(args.paths):
            print(f"{command}\t{where}")
        return 0
    if args.mode == "docs":
        allow = (_yaml(args.allow).get("not_testable") or []) if args.allow else []
        return report(allow_problems(allow), uncovered(doc_commands(args.paths), steps, allow), args.json)
    spec = _yaml(REPO_DOCS)
    allow = spec.get("not_testable") or []
    pages = [ROOT / page for page in spec.get("pages") or []]
    problems = registry_problems(steps) + allow_problems(allow)
    problems += [
        f"user_paths_docs.yml: no page {page.relative_to(ROOT)}" for page in pages if not page.is_file()
    ]
    found = [
        (str(Path(w).relative_to(ROOT)), c) for w, c in doc_commands([pg for pg in pages if pg.is_file()])
    ]
    return report(problems, uncovered(found, steps, allow), False)


if __name__ == "__main__":
    sys.exit(main())
