"""roles/host_baseline tasks/absent.yml run by Ansible on localhost, against stand-ins for
dpkg-query, apt-mark and apt-get on PATH (the real removal needs root): the cases that
end before anything is removed.

Checked: a host where nothing declared absent is left (the ordinary, converged case,
which every role's removal include meets on each rerun) passes, in a run and in --check;
a removal that would take a protected package with it is refused before anything goes.
A fact that only a removal sets was once read on the converged host ("'host_baseline_removal'
is undefined"): conditions are evaluated only when Ansible runs the file, never by lint.

maintenance's apt_health (included first) installs a package, so it is replaced by an
empty task file here; the play's own roles/ directory is searched before roles_path.
"""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import local_scratch  # noqa: E402
import unrecorded  # noqa: E402

# dpkg-query -W: the lines of $STUB_DPKG for the names asked (none: exit 1, as dpkg-query
# does for a name it does not know). apt-mark: nothing automatic; a mark is logged.
# apt-get -s: $STUB_APT for a removal, nothing for autoremove.
DPKG_QUERY = r"""#!/bin/sh
echo "dpkg-query $*" >> "$STUB_LOG"
[ -s "$STUB_DPKG" ] || exit 1
cat "$STUB_DPKG"
"""
APT_MARK = r"""#!/bin/sh
echo "apt-mark $*" >> "$STUB_LOG"
"""
APT_GET = r"""#!/bin/sh
echo "apt-get $*" >> "$STUB_LOG"
case " $* " in *" remove "*) cat "$STUB_APT" ;; esac
"""

PLAY = """
- hosts: localhost
  connection: local
  gather_facts: true
  gather_subset: ['!all', '!min', distribution, platform]
  environment:
    PATH: "{{ lookup('env', 'STUB_BIN') }}:{{ lookup('env', 'PATH') }}"
  tasks:
    - ansible.builtin.include_role:
        name: host_baseline
        tasks_from: absent
"""
APT_HEALTH = """---
- name: Stand in for apt_health (it installs a package)
  ansible.builtin.meta: noop
"""


class AbsentPlay(unittest.TestCase):
    def run_absent(self, absent, dpkg="", apt="", protected=(), check=False):
        base = local_scratch.directory("absent-play")
        self.addCleanup(local_scratch.remove, base)
        stub_bin = base / "bin"
        stub_bin.mkdir()
        for name, text in (("dpkg-query", DPKG_QUERY), ("apt-mark", APT_MARK), ("apt-get", APT_GET)):
            (stub_bin / name).write_text(text)
            (stub_bin / name).chmod(0o755)
        stand_in = base / "roles" / "maintenance" / "tasks"
        stand_in.mkdir(parents=True)
        (stand_in / "apt_health.yml").write_text(APT_HEALTH)
        (base / "play.yml").write_text(PLAY)
        (base / "dpkg").write_text(dpkg)
        (base / "apt").write_text(apt)
        (base / "log").touch()
        extra = {
            "host_baseline_absent_packages": list(absent),
            "host_baseline_protected_packages": list(protected),
            "_host_baseline_purge_held_record": str(base / "held.json"),  # never this host's own
        }
        env = unrecorded.env(
            ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false",
            STUB_BIN=str(stub_bin), STUB_LOG=str(base / "log"), STUB_DPKG=str(base / "dpkg"), STUB_APT=str(base / "apt"),
        )  # fmt: skip
        done = subprocess.run(
            [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", str(base / "play.yml"), "-e", json.dumps(extra)]
            + (["--check"] if check else []),
            cwd=ROOT, capture_output=True, text=True, env=env, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        return done, (base / "log").read_text()

    def setUp(self):
        out = subprocess.run(["sh", "-c", "command -v dpkg && test -r /var/lib/apt/extended_states"],
                             capture_output=True)  # fmt: skip
        if out.returncode != 0:
            self.skipTest("the removal's plan reads apt's own state: a Debian-family host only")

    def test_nothing_declared_runs_nothing(self):
        done, calls = self.run_absent([])
        self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])
        self.assertEqual(calls, "")

    def test_nothing_left_to_remove_passes(self):
        for check in (False, True):
            with self.subTest(check=check):
                done, calls = self.run_absent(["deepops-gone", "deepops-gone-*"], check=check)
                self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])
                self.assertIn("deepops-gone deepops-gone-*", calls)  # the one read: dpkg-query
                self.assertNotIn("apt-", calls)
                self.assertNotIn("will lose", done.stdout)

    def test_what_an_earlier_run_removed_is_no_change_of_this_one(self):
        # Removed but not purged, on every converged run: a service that restarted by itself
        # was told of as "After removing ..." (2026-12-27).
        done, calls = self.run_absent(["deepops-gone"], dpkg="rc  deepops-gone\n")
        self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])
        self.assertIn("Read the units the host keeps up before the change", done.stdout)
        self.assertNotIn("Refuse a change that left a unit of the host down", done.stdout)
        self.assertNotIn("apt-get", calls)

    def test_a_removal_taking_a_protected_package_is_refused_before_anything_goes(self):
        done, calls = self.run_absent(
            ["deepops-gone"], dpkg="ii  deepops-gone\n",
            apt="Remv deepops-gone [1]\nRemv deepops-needed [1]\n", protected=["deepops-needed"],
        )  # fmt: skip
        self.assertNotEqual(done.returncode, 0, done.stdout[-3000:])
        self.assertIn("would also remove deepops-needed", done.stdout)
        self.assertIn("apt-get -s -q", calls)
        self.assertNotIn("apt-mark manual", calls)
        self.assertNotIn("apt-get -o", calls)  # no real removal


if __name__ == "__main__":
    unittest.main()
