"""playbooks/utilities/bmc.yml --tags bmc-leg: a host's leg on the BMC network alone.
The other plays write the BMC's own settings (users, LAN, cipher suites, SNMP); a leg
added to a host must not carry a never-run write to its BMC with it (2026-12-06)."""

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402


def listed(*args):
    env = unrecorded.env(ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false")
    done = subprocess.run(
        [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "--list-tasks",
         "-e", "hostlist=localhost", str(ROOT / "playbooks/utilities/bmc.yml"), *args],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
    )  # fmt: skip
    if done.returncode != 0:
        raise AssertionError(done.stdout + done.stderr)
    plays, current = {}, None
    for line in done.stdout.splitlines():
        line = line.strip()
        if line.startswith("play #"):
            current = line.split(": ", 1)[1].split("\t")[0]
            plays[current] = []
        elif current and "\tTAGS:" in line:
            plays[current].append(line.split("\t")[0])
    return plays


class LegOnly(unittest.TestCase):
    def test_the_leg_tag_runs_the_leg_and_writes_nothing_to_a_bmc(self):
        plays = listed("--tags", "bmc-leg")
        # The platform check each managed role runs first is tagged always (roles/platforms).
        plays = {
            play: [t for t in tasks if not t.startswith("platforms : ")] for play, tasks in plays.items()
        }
        ran = {play: tasks for play, tasks in plays.items() if tasks}
        self.assertEqual(
            ran,
            {
                "Create the BMC's missing secrets": ["Create the BMC's missing secret files"],
                "Configure the hosts' legs on the BMC network": [
                    "Configure this host's leg on the BMC network",
                    "Record what this play deployed",  # records nothing under --tags
                ],
            },
        )

    def test_the_bmc_tag_still_runs_everything(self):
        plays = listed("--tags", "bmc")
        self.assertTrue(all(tasks for tasks in plays.values()), plays)


if __name__ == "__main__":
    unittest.main()
