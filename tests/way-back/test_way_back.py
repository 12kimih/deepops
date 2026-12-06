"""roles/way_back, the transaction roles/netplan and roles/nft_table make a change in, run
for real on scratch directories with stand-ins for systemd-run and systemctl (a test runs
no unit): confirmed (the change stays, the timer is stopped, nothing kept), not confirmed
(the timer's command puts the kept state back and records it, and the next run refuses
until an operator clears it), and nft_table's decision that a converged table arms
nothing. With DEEPOPS_CONTAINER_TESTS=1 and Docker, nft_table's own scripts put an
earlier table back into a kernel's ruleset in a throwaway network namespace."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

# Records every call; `show` answers nothing (no unit of the name), as systemctl does
# for a unit it does not know.
SYSTEMCTL = """#!/bin/sh
echo "systemctl $*" >> "$CALLS"
[ "$1" = show ] && echo ""
exit 0
"""
# Keeps the command it would run after --on-active, for the test to run as the timer.
SYSTEMD_RUN = """#!/bin/sh
echo "systemd-run $*" >> "$CALLS"
while [ $# -gt 0 ]; do case "$1" in --*) shift ;; *) break ;; esac; done
for a in "$@"; do printf '%s\\0' "$a"; done > "$ARMED"
"""
PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  environment:
    PATH: "{{ fake_bin }}:{{ lookup('env', 'PATH') }}"
    CALLS: "{{ calls }}"
    ARMED: "{{ armed }}"
  vars:
    way_back_name: deepops-test-way-back
    way_back_seconds: 120
    way_back_keep: 'cp -a "{{ state }}" "$1/state"'
    way_back_restore: 'cp -a "$1/state" "{{ state }}" && echo restored'
  tasks:
    - ansible.builtin.include_role:
        name: way_back
        tasks_from: "{{ item }}"
      loop: "{{ steps }}"
"""


class WayBack(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.bin = self.base / "bin"
        self.bin.mkdir()
        for name, text in (("systemctl", SYSTEMCTL), ("systemd-run", SYSTEMD_RUN)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.calls, self.armed = self.base / "calls", self.base / "armed"
        self.state, self.kept = self.base / "state", self.base / "kept"
        self.state.write_text("before\n")
        (self.base / "play.yml").write_text(PLAY)

    def run_steps(self, *steps):
        extra = {"steps": list(steps), "fake_bin": str(self.bin), "calls": str(self.calls),
                 "armed": str(self.armed), "state": str(self.state), "way_back_dir": str(self.kept)}  # fmt: skip
        return subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(self.base / "play.yml"), "-e", json.dumps(extra)],
            cwd=ROOT, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
            env=unrecorded.env(ANSIBLE_ROLES_PATH=str(ROOT / "roles")),
        )  # fmt: skip

    def ok(self, *steps):
        done = self.run_steps(*steps)
        self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])
        return done.stdout

    def calls_made(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def fire(self):
        """Run what was armed, as the timer would."""
        argv = self.armed.read_bytes().split(b"\0")[:-1]
        return subprocess.run([a.decode() for a in argv], capture_output=True, text=True)

    def test_confirmed_the_change_stays_and_the_timer_stops(self):
        self.ok("check", "arm")
        self.assertEqual((self.kept / "state").read_text(), "before\n")
        self.assertTrue(any(c.startswith("systemd-run --collect --unit=deepops-test-way-back --on-active=120")
                            for c in self.calls_made()))  # fmt: skip
        self.state.write_text("after\n")
        self.ok("confirm")
        self.assertIn("systemctl stop deepops-test-way-back.timer", self.calls_made())
        self.assertFalse(self.kept.exists())
        self.assertEqual(self.state.read_text(), "after\n")

    def test_not_confirmed_the_host_goes_back_and_the_next_run_refuses(self):
        self.ok("check", "arm")
        self.state.write_text("after\n")
        fired = self.fire()
        self.assertEqual(fired.returncode, 0, fired.stderr)
        self.assertEqual(self.state.read_text(), "before\n")
        record = (self.kept / "rolled-back").read_text()
        self.assertRegex(record, r"^rolled back at .*: exited 0\nrestored\n")
        refused = self.run_steps("check")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("An earlier change of the host is unfinished", refused.stdout)
        self.assertIn("exited 0", refused.stdout)

    def test_a_rollback_that_fails_says_so(self):
        self.ok("check", "arm")
        (self.kept / "state").unlink()
        fired = self.fire()
        self.assertNotEqual(fired.returncode, 0)
        self.assertRegex((self.kept / "rolled-back").read_text(), r"exited [1-9]")

    def test_a_change_that_fails_is_undone_at_once(self):
        self.ok("check", "arm")
        self.state.write_text("half\n")
        self.ok("abort")
        self.assertEqual(self.state.read_text(), "before\n")
        self.assertIn("systemctl stop deepops-test-way-back.timer", self.calls_made())
        self.assertFalse(self.kept.exists())


class NftTableDecision(unittest.TestCase):
    """nft_table arms a way back only when the kernel's copy differs from the new ruleset:
    the decision as roles/nft_table/tasks/main.yml writes it."""

    def decide(self, loaded, ruleset, seconds=300):
        tasks = yaml.safe_load((ROOT / "roles/nft_table/tasks/main.yml").read_text())
        expr = next(t for t in tasks if str(t.get("name", "")).startswith("Decide whether a way back"))
        play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": [
            {"ansible.builtin.set_fact": expr["ansible.builtin.set_fact"]},
            {"ansible.builtin.debug": {"msg": "DECIDED={{ nft_table_way_back | bool }}"}}]}]  # fmt: skip
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "play.yml").write_text(yaml.safe_dump(play))
            extra = {"nft_table_way_back_seconds": seconds, "nft_table_ruleset": ruleset,
                     "nft_table_loaded_before": {"stdout": loaded}}  # fmt: skip
            done = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", str(Path(tmp, "play.yml")), "-e", json.dumps(extra)],
                cwd=ROOT, capture_output=True, text=True, timeout=unrecorded.TIMEOUT, env=unrecorded.env(),
            )  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stdout[-2000:])
        return "DECIDED=True" in done.stdout

    def test_a_converged_table_arms_nothing(self):
        ruleset = "table inet t {}\ndelete table inet t\n"
        digest = hashlib.sha256(ruleset.encode()).hexdigest()
        self.assertFalse(self.decide(f"{digest}  /etc/t.nft\n", ruleset))
        self.assertTrue(self.decide(f"{'0' * 64}  /etc/t.nft\n", ruleset))
        self.assertTrue(self.decide("", ruleset))  # nothing loaded yet: a first install
        self.assertFalse(self.decide("", ruleset, seconds=0))


@unittest.skipUnless(os.environ.get("DEEPOPS_CONTAINER_TESTS") == "1" and shutil.which("docker"),
                     "DEEPOPS_CONTAINER_TESTS=1 and Docker")  # fmt: skip
class NftTableKernel(unittest.TestCase):
    """nft_table's keep and restore scripts, as its tasks give them to way_back, with the
    unit's reload standing in as `nft -f` of the ruleset (its ExecReload)."""

    IMAGE = "deepops-way-back-test"

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="way-back-")
        Path(cls.dir, "Dockerfile").write_text(
            "FROM ubuntu:24.04\nRUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq"
            " --no-install-recommends nftables netbase >/dev/null && rm -rf /var/lib/apt/lists/*\n"
        )
        subprocess.run(["docker", "build", "-q", "-t", cls.IMAGE, cls.dir], check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["docker", "rmi", "-f", cls.IMAGE], capture_output=True)
        shutil.rmtree(cls.dir, ignore_errors=True)

    def script(self, key):
        tasks = yaml.safe_load((ROOT / "roles/nft_table/tasks/main.yml").read_text())
        given = next(t for t in tasks if str(t.get("name", "")).startswith("Refuse while an earlier change"))[
            "vars"
        ]
        text = given[key]
        text = text.replace("{{ (nft_table_name | nft_table_paths).ruleset | quote }}", "/etc/t.nft")
        return text.replace("{{ (nft_table_name | nft_table_paths).unit | quote }}", "t.service")

    def test_the_previous_table_is_back_in_the_kernel(self):
        old = "table inet t {}\ndelete table inet t\ntable inet t {\n\tchain input { type filter hook input priority 0; }\n}\n"
        new = old.replace("priority 0;", "priority 0; policy drop;")
        body = f"""set -e
mkdir -p /usr/local/bin /kept
printf '#!/bin/sh\\nnft -f /etc/t.nft\\n' > /usr/local/bin/systemctl; chmod +x /usr/local/bin/systemctl
cat > /etc/t.nft <<'X'
{old}X
nft -f /etc/t.nft
sh -c '{self.script("way_back_keep")}' keep /kept
cat > /etc/t.nft <<'X'
{new}X
nft -f /etc/t.nft
nft list chain inet t input | grep -c 'policy drop'
sh -c '{self.script("way_back_restore")}' restore /kept
nft list chain inet t input | grep -c 'policy drop' || true
"""
        done = subprocess.run(["docker", "run", "--rm", "--network", "none", "--cap-add", "NET_ADMIN", self.IMAGE,
                               "sh", "-c", body], capture_output=True, text=True)  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.split(), ["1", "the", "previous", "table", "is", "back", "0"])


if __name__ == "__main__":
    unittest.main()
