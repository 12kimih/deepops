"""A person's files are removed only after a notice of it reached them (owner 2026-12-14):
one switch, cluster_removal_requires_notice (roles/deploy_defaults), true on every
cluster, for both cleanups that remove a person's files (/scratch, roles/scratch_space;
the shared data, roles/cluster_bot). Where the cluster tells nobody the deploy refuses
it with a cleanup on enforce, never deriving false; false, or the cleanup on report or
off, passes. Each role's own check runs here in a localhost play, passing and refusing."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

CHECK = "Check a removal can get the notice it waits for"
DEFAULTS = yaml.safe_load((ROOT / "roles/deploy_defaults/defaults/main.yml").read_text())
RETIRED = yaml.safe_load((ROOT / "roles/retired_settings/vars/main.yml").read_text())["retired_settings"]


def task(role):
    for t in yaml.safe_load((ROOT / "roles" / role / "tasks/main.yml").read_text()):
        if t.get("name") == CHECK:
            return t
    raise AssertionError(f"roles/{role}: no task {CHECK!r}")


def play(tasks, extra):
    """Run TASKS on localhost with EXTRA: (rc, output)."""
    with tempfile.TemporaryDirectory() as d:
        book = [{"hosts": "localhost", "gather_facts": False, "tasks": tasks}]
        (Path(d) / "play.yml").write_text(yaml.safe_dump(book))
        done = subprocess.run(
            [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "-c", "local",
             "-e", json.dumps(extra), str(Path(d) / "play.yml")],
            cwd=ROOT, env=unrecorded.env(ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false"),
            capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
    return done.returncode, done.stdout + done.stderr


# Each cleanup: its role, and the settings its check reads beside the switch.
CLEANUPS = {
    "scratch_space": ({"scratch_space_state": "present"}, "_scratch_space_mode", "scratch_space_purge"),
    "cluster_bot": ({"cluster_bot_state": "present", "_cluster_bot_data_hosts": ["home"]},
                    "shared_space_data_cleanup", "shared_space_data_cleanup"),
}  # fmt: skip
NOBODY = {"cluster_person_notices": False, "cluster_notify_medium": "none", "slack_bot_token": "x"}


class Switch(unittest.TestCase):
    def test_one_switch_true_by_default_and_the_old_name_retired(self):
        self.assertIs(DEFAULTS["cluster_removal_requires_notice"], True)
        self.assertIn("cluster_removal_requires_notice", RETIRED["scratch_space_purge_requires_notice"])
        for role in ("scratch_space", "cluster_bot"):
            text = (ROOT / "roles" / role / "vars/main.yml").read_text()
            self.assertIn("cluster_removal_requires_notice | bool", text, role)

    def test_each_cleanup_refuses_a_wait_no_notice_can_end(self):
        for role, (state, mode_var, setting) in CLEANUPS.items():
            check = [task(role)]
            cases = {
                "tells nobody, waits, enforce": ({**NOBODY, "cluster_removal_requires_notice": True,
                                                  mode_var: "enforce"}, False),
                "tells nobody, switch false": ({**NOBODY, "cluster_removal_requires_notice": False,
                                                mode_var: "enforce"}, True),
                "tells nobody, report": ({**NOBODY, "cluster_removal_requires_notice": True,
                                          mode_var: "report"}, True),
                "tells people, waits": ({"cluster_person_notices": True, "cluster_notify_medium": "slack",
                                         "cluster_removal_requires_notice": True, mode_var: "enforce"}, True),
            }  # fmt: skip
            for case, (extra, passes) in cases.items():
                with self.subTest(role=role, case=case):
                    rc, text = play(check, {**state, **extra})
                    if passes:
                        self.assertEqual(rc, 0, text)
                    else:
                        self.assertNotEqual(rc, 0, text)
                        for word in ("cluster_removal_requires_notice false", f"{setting} report or off"):
                            self.assertIn(word, " ".join(text.split()))


if __name__ == "__main__":
    unittest.main()
