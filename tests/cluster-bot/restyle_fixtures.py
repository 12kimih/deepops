"""Write the fixtures of test_restyle: what each renderer of restyle_cases posted at
every commit that changed it, from that commit's own code.

    python3 tests/cluster-bot/restyle_fixtures.py [SINCE] [CASE...]

For each commit since SINCE (default 2026-11-22, the first deploy) that touched the
cluster's package, the package is taken from git (git archive, into a temporary
directory) and restyle_cases runs under it (python3 -I, TZ=Asia/Seoul). Each case's
output that differs from every earlier one is written to
fixtures/restyle/<case>-<date>-<sha>.json, the commit's date and short hash; one
already there is left, and so is a case's output before its FROM commit (restyle_cases:
an earlier look no rule can bring to today's). Run it after a change of a renderer's output, then add the
restyle rule that brings the new fixtures' earlier looks to today's.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
OUT = HERE / "fixtures/restyle"
PATHS = ("roles/cluster_tools_lib/files", "roles/cluster_bot/files")
# The package's modules a host gets from Ansible's own code (roles/cluster_tools_lib/vars).
SHARED, PACKAGE = "plugins/module_utils", "roles/cluster_tools_lib/files/cluster_tools"


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], check=True, capture_output=True, text=True).stdout


def commits(since):
    """[(sha, date)] of the commits since SINCE that touched PATHS, oldest first."""
    lines = git("log", "--reverse", f"--since={since}", "--format=%h %ad", "--date=short", "--", *PATHS)
    return [tuple(line.split()) for line in lines.splitlines()]


def outputs(sha):
    """{case: [message] or {"error"}} of restyle_cases under SHA's code."""
    with tempfile.TemporaryDirectory() as tmp:
        archive = subprocess.run(["git", "-C", str(ROOT), "archive", sha, *PATHS, SHARED], check=True,
                                 capture_output=True).stdout  # fmt: skip
        subprocess.run(["tar", "-x", "-C", tmp], input=archive, check=True)
        package = Path(tmp) / PACKAGE
        for path in package.is_dir() and (Path(tmp) / SHARED).glob("*.py") or ():
            if not (package / path.name).exists():
                shutil.copy(path, package)
        env = {**os.environ, "TZ": "Asia/Seoul"}
        done = subprocess.run([sys.executable, "-I", str(HERE / "restyle_cases.py"), *(f"{tmp}/{p}" for p in PATHS)],
                              capture_output=True, text=True, env=env, check=True)  # fmt: skip
        return json.loads(done.stdout)


def main(argv):
    since = argv[0] if argv else "2026-11-22"
    only = set(argv[1:])
    sys.path.insert(0, str(HERE))
    from restyle_cases import FROM, case_of

    OUT.mkdir(parents=True, exist_ok=True)
    seen = {}
    for path in sorted(OUT.glob("*.json")):
        seen.setdefault(case_of(path), []).append(json.loads(path.read_text()))
    started = {case: False for case in FROM}
    for sha, date in commits(since):
        for case, (first, _) in FROM.items():
            started[case] = started[case] or first.startswith(sha) or sha.startswith(first)
        try:
            out = outputs(sha)
        except subprocess.CalledProcessError as e:
            print(f"{sha} {date}: {e.stderr.strip().splitlines()[-1:]}")
            continue
        for case, messages in out.items():
            if (only and case not in only) or not started.get(case, True):
                continue
            if isinstance(messages, dict):
                if os.environ.get("VERBOSE"):
                    print(f"{sha} {date}: {case}: {messages['error'][:200]}")
                continue  # no such renderer then, or other data
            fixture = messages[0] if len(messages) == 1 else {"messages": messages}
            if fixture in seen.setdefault(case, []):
                continue
            seen[case].append(fixture)
            path = OUT / f"{case}-{date}-{sha[:8]}.json"
            path.write_text(json.dumps(fixture, ensure_ascii=False, indent=1) + "\n")
            print(f"{sha} {date}: {path.name}")


if __name__ == "__main__":
    main(sys.argv[1:])
