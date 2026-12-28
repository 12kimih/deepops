"""roles/textfile_keep, tasks_from: refresh: a producer that ends without an error and
leaves its textfile empty or missing fails the run (neighbour-metrics wrote an empty one
every minute and its deploy said ok, 2026-12-07). Run on localhost, systemctl faked: a
start runs the test's command, and keeps a start limit of one start (systemd.unit(5):
reset-failed flushes it)."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
import local_scratch  # noqa: E402
import unrecorded  # noqa: E402
from ansible.errors import AnsibleFilterError  # noqa: E402

textfile_keep_producer = in_tree.load("plugins/filter/textfile_keep.py").textfile_keep_producer

SYSTEMCTL = """#!/bin/sh
case "$1 $2" in
    "show -P") [ "$3" = Type ] && echo oneshot ;;
    "show "*) printf '%s\\n' Id=x.service LoadState=loaded Type=oneshot RemainAfterExit=no ActiveState=inactive "Wants=$(cat "$FAKE/wants")" ;;
    "reset-failed "*) rm -f "$FAKE/starts" ;;
    "start --no-block") echo "$3" >> "$FAKE/accepted"; exit "$(cat "$FAKE/refuse" 2>/dev/null || echo 0)" ;;
    "start "*)
        [ -e "$FAKE/starts" ] && { echo "Start request repeated too quickly." >&2; exit 1; }
        : > "$FAKE/starts"
        sh "$FAKE/producer" ;;
esac
exit 0
"""
PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  environment: {PATH: "{{ fake }}:/usr/bin:/bin", FAKE: "{{ fake }}"}
  tasks:
    - ansible.builtin.include_role:
        name: textfile_keep
        tasks_from: refresh
      loop: "{{ range(runs) | list }}"
      vars:
        textfile_keep_producers: [{name: x.service, textfile: x.prom, empty: "{{ empty }}"}]
"""


@unittest.skipUnless(Path("/run/systemd/system").is_dir(), "needs systemd")
class Refresh(unittest.TestCase):
    def refresh(self, producer, *args, empty=False, runs=1, wants="", refuse=0):
        base = local_scratch.directory("textfile-refresh")
        self.addCleanup(local_scratch.remove, base)
        (base / "systemctl").write_text(SYSTEMCTL)
        (base / "systemctl").chmod(0o755)
        (base / "producer").write_text(producer.format(out=base / "x.prom"))
        (base / "play.yml").write_text(PLAY)
        (base / "wants").write_text(wants)
        (base / "refuse").write_text(str(refuse))
        extra = {"fake": str(base), "node_exporter_prom_dir": str(base), "empty": empty, "runs": runs}
        done = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(base / "play.yml"), "-e", json.dumps(extra), *args],
            cwd=ROOT, capture_output=True, text=True, env=unrecorded.env(), timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        accepted = base / "accepted"
        self.accepted = accepted.read_text().split() if accepted.exists() else []
        return done.returncode, " ".join(done.stdout.split())

    def test_metrics_pass_and_are_no_change(self):
        rc, out = self.refresh("echo 'x 1' > {out}")
        self.assertEqual(rc, 0, out)
        self.assertIn("changed=0", out)

    def test_one_that_asks_the_network_is_started_and_not_waited_for(self):
        # its unit says so; a run that would hang or fail for the line's sake stops no deploy
        wants = "system.slice network-online.target"
        rc, out = self.refresh("exit 1", wants=wants)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.accepted, ["x.service"])
        self.assertIn("changed=0", out)
        rc, out = self.refresh("exit 1", wants=wants, refuse=1)
        self.assertNotEqual(rc, 0, "systemd did not take the start")
        self.assertIn("x.service failed", out)
        rc, out = self.refresh("exit 1", wants="system.slice network.target")
        self.assertNotEqual(rc, 0, "one of the host alone is waited for")
        self.assertEqual(self.accepted, [])

    def test_a_start_limit_never_refuses_a_deploys_run(self):
        # one deploy runs a producer once per role that feeds it (tls-expiry, 2026-12-21)
        rc, out = self.refresh("echo 'x 1' > {out}", runs=2)
        self.assertEqual(rc, 0, out)

    def test_an_empty_or_missing_textfile_fails_the_run(self):
        for producer, empty, what in ((": > {out}", False, "is empty"), (":", False, "is missing"),
                                      (":", True, "is missing")):  # fmt: skip
            with self.subTest(producer=producer, empty=empty):
                rc, out = self.refresh(producer, empty=empty)
                self.assertNotEqual(rc, 0, out)
                self.assertIn("x.service ended without an error", out)
                self.assertIn(what, out)

    def test_a_producer_with_nothing_to_report_may_leave_it_empty(self):
        rc, out = self.refresh(": > {out}", empty=True)
        self.assertEqual(rc, 0, out)

    def test_a_preview_runs_nothing_and_asks_for_nothing(self):
        rc, out = self.refresh("echo ran > {out}.ran", "--check")
        self.assertEqual(rc, 0, out)


class Producer(unittest.TestCase):
    def test_a_producer_names_its_textfile(self):
        got = textfile_keep_producer({"name": "a.service", "textfile": "a.prom"})
        self.assertEqual(got, {"name": "a.service", "textfile": "a.prom", "empty": False, "playbook": "", "on": True})  # fmt: skip
        for bad in ("a.service", {"name": "a.service"}, {"name": "a.service", "textfile": "/run/a.prom"},
                    {"textfile": "a.prom"}, {"name": "a", "textfile": "a.prom", "on": True},
                    {"name": "a", "textfile": "a.prom", "optional": True}):  # fmt: skip
            with self.subTest(bad=bad), self.assertRaises(AnsibleFilterError):
                textfile_keep_producer(bad)


if __name__ == "__main__":
    unittest.main()
