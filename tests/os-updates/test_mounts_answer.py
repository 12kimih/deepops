"""deepops-mounts-answer (roles/os_updates): no package run starts while a network mount of the
host hangs, since a package that re-executes systemd would freeze it. findmnt and stat are
stand-ins; the hang is a sleep that only SIGKILL ends, as a hung mount's call is."""

import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
from ansible_yaml import load, render, role_variables, same_name  # noqa: E402

TEMPLATE = ROOT / "roles/os_updates/templates/deepops-mounts-answer.j2"
STAT = """#!/bin/sh
for mount; do :; done
case $mount in
*hangs*) trap '' TERM; while :; do sleep 0.1; done ;;
*fails*) exit 1 ;;
esac
"""


def answer(*mounts):
    """(exit status, what it said, seconds) for a host with these network mounts."""
    with tempfile.TemporaryDirectory() as tmp:
        listed = Path(tmp, "listed")
        listed.write_text("".join(f"{m}\n" for m in mounts))
        tools = {"findmnt": f'#!/bin/sh\necho "$*" >"{tmp}/asked"\ncat "{listed}"\n', "stat": STAT}
        for name, text in tools.items():
            Path(tmp, name).write_text(text)
            Path(tmp, name).chmod(0o755)
        variables = {
            **role_variables("os_updates"),
            "ansible_managed": "Ansible managed",
            "os_updates_mount_answer_seconds": 1,
        }
        Path(tmp, "program").write_text(render(TEMPLATE.read_text(), variables) + "\n")
        start = time.monotonic()
        done = subprocess.run(["sh", f"{tmp}/program"], timeout=bounds.CHILD, capture_output=True, text=True, check=False,
                              env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"})  # fmt: skip
        assert "nfs,nfs4" in Path(tmp, "asked").read_text()
        return done.returncode, done.stderr, time.monotonic() - start


class MountsAnswer(unittest.TestCase):
    def test_a_host_whose_mounts_answer_goes_on_in_silence(self):
        for mounts in ((), ("/home", "/a mount with spaces")):
            self.assertEqual(answer(*mounts)[:2], (0, ""))

    def test_a_mount_that_hangs_or_fails_is_named_and_stops_the_run(self):
        rc, said, _ = answer("/home", "/hangs here", "/fails")
        self.assertEqual(rc, 1)
        self.assertEqual(re.findall(r"^  (.+)$", said, re.MULTILINE), ["/fails", "/hangs here"])

    def test_mounts_are_asked_at_the_same_time(self):
        """Many shares of one server that is away cost one wait."""
        self.assertLess(answer(*(f"/hangs/{n}" for n in range(8)))[2], 6)


class Hook(unittest.TestCase):
    def test_apt_asks_before_each_dpkg_run_and_stops_where_the_answer_is_no(self):
        tasks = load("roles/os_updates/tasks/upgrade_command.yml")
        hook = next(
            t for t in tasks if same_name(t["name"], "Let no dpkg run start while a network mount hangs")
        )
        line = re.search(r'DPkg::Pre-Invoke \{ "(.+)"; \};', hook["copy"]["content"])[1]
        self.assertNotIn("|| true", line)
        for program, rc in (("/bin/false", 1), ("/bin/true", 0), ("/no/such/program", 0)):
            command = line.replace("{{ _os_updates_mounts_command }}", program)
            self.assertEqual(
                subprocess.run(["sh", "-c", command], timeout=bounds.CHILD, check=False).returncode, rc
            )

    def test_the_check_is_there_before_the_upgrade_that_asks_it(self):
        tasks = load("roles/os_updates/tasks/upgrade_command.yml")
        names = [t["name"] for t in tasks]
        check, upgrade = (next(i for i, n in enumerate(names) if same_name(n, want))
                          for want in ("Install the check that every network mount answers", "Install the full upgrade command"))  # fmt: skip
        self.assertLess(check, upgrade)


if __name__ == "__main__":
    unittest.main()
