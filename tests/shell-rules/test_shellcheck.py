"""Every shell script passes shellcheck (pinned in pyproject.toml) at warning severity:
the errors and warnings are bugs or traps (a `cd` that fails and the script goes on, an
array squashed into one string, an unquoted command substitution split on spaces).

Role templates parse as shell only once rendered: tests/slurm-epilog checks the rendered
Slurm scripts.
"""

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import shell_scripts  # noqa: E402

SHELLCHECK = shutil.which("shellcheck", path=str(Path(sys.executable).parent)) or shutil.which("shellcheck")


def findings(paths):
    out = subprocess.run(
        [SHELLCHECK, "--severity=warning", "--format=json1", *map(str, paths)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    report = {}
    for c in json.loads(out.stdout or "{}").get("comments", []):
        rel = Path(c["file"]).resolve().relative_to(ROOT).as_posix()
        report.setdefault(rel, []).append(f"{rel}:{c['line']}: SC{c['code']} {c['message']}")
    return report


class Shellcheck(unittest.TestCase):
    def test_scripts_pass_shellcheck(self):
        self.assertIsNotNone(SHELLCHECK, "shellcheck comes with the dev dependencies (uv sync)")
        paths = [p for p, _ in shell_scripts(templates=False)]
        self.assertGreater(len(paths), 30, "the scan found the repository's scripts")
        report = findings(paths)
        offenders = [line for _, lines in sorted(report.items()) for line in lines]
        self.assertEqual(offenders, [], "fix these (shellcheck --severity=warning)")


if __name__ == "__main__":
    unittest.main()
