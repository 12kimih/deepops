"""roles/way_back, the transaction roles/netplan and roles/nft_table make a change in, run
for real on scratch directories with stand-ins for systemd-run and systemctl (a test runs
no unit): confirmed (the change stays, the timer is stopped, nothing kept), not confirmed
(the timer's command puts the kept state back and records it, and the next run refuses
until an operator clears it), and nft_table's decision that a converged table arms
nothing. With DEEPOPS_CONTAINER_TESTS=1 and Docker, nft_table's own scripts put an
earlier table back into a kernel's ruleset in a throwaway network namespace."""

import base64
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
sys.path.insert(0, str(ROOT / "tests/lib"))
import containers  # noqa: E402
import platform_images  # noqa: E402
import repo_scan  # noqa: E402
import unrecorded  # noqa: E402
from ansible_yaml import load, render  # noqa: E402

# Records every call; `show` answers nothing (no unit of the name), as systemctl does
# for a unit it does not know.
SYSTEMCTL = """#!/bin/sh
echo "systemctl $*" >> "$CALLS"
[ "$1" = stop ] && echo "state at stop: $(cat "$STATE")" >> "$CALLS"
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
    STATE: "{{ state }}"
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

    def run_job(self, job):
        """check, arm, a change made in the background as netplan's apply is (async,
        poll: 0), then confirm given its job."""
        play = (
            (self.base / "play.yml")
            .read_text()
            .replace(
                "  tasks:\n",
                "  tasks:\n"
                "    - ansible.builtin.include_role: {name: way_back, tasks_from: check}\n"
                "    - ansible.builtin.include_role: {name: way_back, tasks_from: arm}\n"
                "    - ansible.builtin.command: {argv: [sh, -c, '{{ job }}']}\n"
                "      async: 60\n"
                "      poll: 0\n"
                "      register: change\n"
                "    - ansible.builtin.include_role: {name: way_back, tasks_from: confirm}\n"
                "      vars: {way_back_job: '{{ change.ansible_job_id }}'}\n",
            )
        )
        (self.base / "job.yml").write_text(play)
        extra = {"steps": [], "fake_bin": str(self.bin), "calls": str(self.calls), "armed": str(self.armed),
                 "state": str(self.state), "way_back_dir": str(self.kept), "job": job}  # fmt: skip
        return subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(self.base / "job.yml"), "-e", json.dumps(extra)],
            cwd=ROOT, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
            env=unrecorded.env(ANSIBLE_ROLES_PATH=str(ROOT / "roles")),
        )  # fmt: skip

    def test_a_change_made_in_the_background_is_disarmed_only_once_it_has_finished(self):
        # Longer than confirm's first wait (delay 5): before, the timer was stopped and the
        # kept state dropped while the change still ran.
        done = self.run_job(f"sleep 9; echo after > {self.state}")
        self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])
        self.assertIn("state at stop: after", self.calls_made())
        self.assertFalse(self.kept.exists())

    def test_a_change_made_in_the_background_that_fails_leaves_the_way_back_armed(self):
        done = self.run_job("sleep 1; exit 3")
        self.assertNotEqual(done.returncode, 0, done.stdout[-3000:])
        self.assertIn("The way back stays armed", " ".join(done.stdout.split()))
        self.assertNotIn("systemctl stop deepops-test-way-back.timer", self.calls_made())
        self.assertEqual((self.kept / "state").read_text(), "before\n")

    def test_a_change_that_fails_is_undone_at_once(self):
        self.ok("check", "arm")
        self.state.write_text("half\n")
        self.ok("abort")
        self.assertEqual(self.state.read_text(), "before\n")
        self.assertIn("systemctl stop deepops-test-way-back.timer", self.calls_made())
        self.assertFalse(self.kept.exists())


def conditional_resets(tasks, conditional=False):
    """The tasks that reset the connection (themselves, or through way_back's confirm)
    inside a block with a condition."""
    for task in tasks:
        include = task.get("include_role") or {}
        resets = include.get("name") == "way_back" and include.get("tasks_from") == "confirm"
        if conditional and (resets or task.get("meta") == "reset_connection"):
            yield task.get("name")
        for section in ("block", "rescue", "always"):
            yield from conditional_resets(task.get(section) or [], conditional or "when" in task)


class Conditions(unittest.TestCase):
    """reset_connection takes no condition, and a block's reaches the tasks of a role
    included inside it: Ansible warned on every such run (cluster_sudoers' prune,
    2026-12). A condition goes on the include of the file instead."""

    def test_no_conditional_block_holds_a_reset(self):
        files = [str(path.relative_to(ROOT)) for path in repo_scan.ansible_files()]
        self.assertGreater(len(files), 100)
        found = {rel: names for rel in files if (names := list(conditional_resets(load(rel) or [])))}
        self.assertEqual(found, {})

    def test_one_is_found(self):
        confirm = {"name": "x", "include_role": {"name": "way_back", "tasks_from": "confirm"}}
        self.assertEqual(list(conditional_resets([{"when": "y", "block": [confirm]}])), ["x"])
        self.assertEqual(list(conditional_resets([{"block": [confirm]}])), [])


class NftTableDecision(unittest.TestCase):
    """nft_table arms a way back only when the kernel's copy differs from the new ruleset:
    the decision as roles/nft_table/tasks/main.yml writes it."""

    def decide(self, loaded, ruleset, seconds=300, image=False):
        tasks = yaml.safe_load((ROOT / "roles/nft_table/tasks/main.yml").read_text())
        expr = next(t for t in tasks if str(t.get("name", "")).startswith("Decide whether a way back"))
        play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": [
            {"ansible.builtin.set_fact": expr["ansible.builtin.set_fact"]},
            {"ansible.builtin.debug": {"msg": "DECIDED={{ nft_table_way_back | bool }}"}}]}]  # fmt: skip
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "play.yml").write_text(yaml.safe_dump(play))
            extra = {"nft_table_way_back_seconds": seconds, "nft_table_ruleset": ruleset,
                     "nft_table_loaded_before": {"stdout": loaded}, "deepops_image_build": image}  # fmt: skip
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
        # A node image: no connection to cut, and the chroot's kernel is the server's.
        self.assertFalse(self.decide("", ruleset, image=True))


class NftTableHeld(unittest.TestCase):
    """What the role takes for loaded: the note of the last load, and only while the
    kernel holds each of the ruleset's tables."""

    def held(self, kernel, arp=True):
        role = yaml.safe_load((ROOT / "roles/nft_table/vars/main.yml").read_text())
        ruleset = (
            "table inet t {}\ndelete table inet t\ntable arp t {}\ndelete table arp t\ntable inet t {\n}\n"
            + ("table arp t {\n}\n" if arp else "")
        )
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "note").write_text("digest  /etc/t.nft\n")
            nft = Path(tmp, "nft")
            nft.write_text(f"#!/bin/sh\ncase ' {kernel} ' in *\" $3 \"*) ;; *) exit 1 ;; esac\n")
            nft.chmod(0o755)
            argv = render(role["_nft_table_held"].replace("(nft_table_name | nft_table_paths).loaded", "note"),
                          {"nft_table_name": "t", "nft_table_ruleset": ruleset, "note": f"{tmp}/note"})  # fmt: skip
            env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"}
            return subprocess.run(argv, env=env, capture_output=True, text=True, check=True).stdout

    def test_a_table_deleted_behind_the_unit_is_not_held(self):
        self.assertEqual(self.held("inet arp"), "digest  /etc/t.nft\n")
        self.assertEqual(self.held("inet"), "")
        self.assertEqual(self.held(""), "")

    def test_a_table_the_ruleset_only_clears_is_not_waited_for(self):
        """An arp table made only to be deleted (ARP binding off) is none of the ruleset's:
        waiting for it reloaded the table at every run (2026-12-13)."""
        self.assertEqual(self.held("inet", arp=False), "digest  /etc/t.nft\n")


@unittest.skipUnless(os.environ.get("DEEPOPS_CONTAINER_TESTS") == "1" and containers.available(),
                     "DEEPOPS_CONTAINER_TESTS=1 and Docker")  # fmt: skip
class NftTableKernel:
    """On each platform (PLATFORM, a key of deepops_platforms), nft_table's keep and
    restore scripts, as its tasks give them to way_back, with the unit's reload standing in
    as `nft -f` of the ruleset (its ExecReload)."""

    PLATFORM = ""
    IMAGE = "deepops-way-back-test"

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="way-back-")
        Path(cls.dir, "Dockerfile").write_text(
            platform_images.dockerfile(
                cls.PLATFORM, {"Debian": ["nftables", "netbase"], "RedHat": ["nftables", "setup"]}
            )
        )
        containers.docker("build", "-q", "-t", cls.IMAGE, cls.dir, check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        containers.docker("rmi", "-f", cls.IMAGE, capture_output=True)
        shutil.rmtree(cls.dir, ignore_errors=True)

    def script(self, key):
        tasks = yaml.safe_load((ROOT / "roles/nft_table/tasks/main.yml").read_text())
        given = next(t for t in tasks if str(t.get("name", "")).startswith("Refuse while an earlier change"))
        text = given["vars"][key]
        for placeholder, value in (
            ("{{ (nft_table_name | nft_table_paths).ruleset | quote }}", "/etc/t.nft"),
            ("{{ (nft_table_name | nft_table_paths).unit | quote }}", "t.service"),
            ("{{ (nft_table_name | nft_table_paths).loaded | quote }}", "/run/t.loaded"),
            ("{{ nft_table_families | join(' ') }}", "inet arp"),
            ("{{ nft_table_name | quote }}", "t"),
            ("{{ nft_table_name }}", "t"),
        ):
            text = text.replace(placeholder, value)
        self.assertNotIn("{{", text)
        return text

    def run_case(self, setup):
        """SETUP (shell) makes the state before the change; then keep, the change (a table
        that drops everything, in both families), restore. systemctl stands in for the
        unit: it records each call, and stop deletes the tables as the unit's ExecStop
        does (roles/nft_table templates/nft-table.service.j2). Prints the input policy before
        and after the restore, the ruleset file after it, and the stand-in's calls."""
        scripts = {"keep.sh": self.script("way_back_keep"), "restore.sh": self.script("way_back_restore")}
        put = "".join(
            f"printf %s {base64.b64encode(text.encode()).decode()} | base64 -d > /{name}\n"
            for name, text in scripts.items()
        )
        body = f"""set -e
mkdir -p /usr/local/bin /kept
printf '#!/bin/sh\\necho "systemctl $*" >> /calls\\ncase "$*" in *stop*|*--now*) for f in inet arp; do nft delete table $f t 2>/dev/null; done;; esac\\nexit 0\\n' > /usr/local/bin/systemctl; chmod +x /usr/local/bin/systemctl
{put}
{setup}
sh /keep.sh /kept
printf 'table inet t {{}}\\ndelete table inet t\\ntable inet t {{ chain input {{ type filter hook input priority 0; policy drop; }}; }}\\ntable arp t {{}}\\ndelete table arp t\\ntable arp t {{ chain input {{ type filter hook input priority 0; policy drop; }}; }}\\n' > /etc/t.nft
nft -f /etc/t.nft
echo "during: $(nft list tables | tr '\\n' ' ')"
sh /restore.sh /kept
echo "after: $(nft list tables | tr '\\n' ' ')"
echo "policy: $(nft list chain inet t input 2>/dev/null | grep -o 'policy [a-z]*' || echo none)"
echo "file: $(cat /etc/t.nft 2>/dev/null | head -c 60 | tr '\\n' ' ' || true)"
echo "calls: $(cat /calls 2>/dev/null | tr '\\n' ' ')"
"""
        done = containers.docker("run", "--rm", "--network", "none", "--cap-add", "NET_ADMIN", self.IMAGE,
                               "sh", "-c", body, capture_output=True, text=True)  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout

    OLD = "table inet t {}\\ndelete table inet t\\ntable inet t { chain input { type filter hook input priority 0; policy accept; }; }\\n"

    def test_the_table_the_kernel_held_is_back_when_the_file_matched_it(self):
        out = self.run_case(f"printf '{self.OLD}' > /etc/t.nft; nft -f /etc/t.nft")
        self.assertIn("during: table inet t table arp t", out)
        self.assertIn("after: table inet t \n", out)  # the arp table the change added is gone
        self.assertIn("policy: policy accept", out)
        self.assertIn("file: table inet t {}", out)

    def test_the_kernel_wins_over_a_file_it_never_loaded(self):
        # The file was rewritten and never loaded (a hand edit, a run stopped half way).
        out = self.run_case(
            f"printf '{self.OLD}' > /etc/t.nft; nft -f /etc/t.nft; echo '# never loaded' > /etc/t.nft"
        )
        self.assertIn("policy: policy accept", out)  # what the kernel held, not the file
        self.assertIn("file: # never loaded", out)  # the file as it was, for the next boot

    def test_a_first_install_leaves_no_table_and_no_unit(self):
        out = self.run_case(": nothing before")
        self.assertIn("after: \n", out)
        self.assertIn("calls: systemctl disable --now t.service", out)
        self.assertIn("file: \n", out)


platform_images.each(globals(), NftTableKernel)


if __name__ == "__main__":
    unittest.main()
