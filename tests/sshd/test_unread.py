"""roles/sshd: a configuration an earlier run wrote and never applied is checked and applied by
the next, which writes nothing itself; and nothing is ever reloaded before sshd -t."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import condition, load, render, role_variables  # noqa: E402
from repo_scan import module, tasks  # noqa: E402

MAIN = {t.get("name"): t for t in tasks(ROOT / "roles/sshd/tasks/main.yml")}
ORDER = [t.get("name") for t in tasks(ROOT / "roles/sshd/tasks/main.yml")]
APPLY = load("roles/sshd/tasks/apply.yml")[0]
WRITTEN = ("sshd_dropin", "sshd_main")


def values(wrote=False, asked=None, socket=False, before=("0.0.0.0:22",), after=("0.0.0.0:22",)):
    """What the role knows after its files: this run WROTE one, the host ASKED said so."""
    v = {
        **role_variables("sshd"),
        "ansible_facts": {"os_family": "Debian" if socket else "RedHat"},
        **{name: {"changed": False} for name in WRITTEN},
        "sshd_dropin": {"changed": wrote},
        "sshd_unread": asked or {"changed": False},
        "sshd_socket": {"stdout": "enabled" if socket else ""},
        "sshd_socket_listens": {},
        "sshd_before": {"stdout_lines": [f"listenaddress {a}" for a in before]},
        "sshd_after": {"stdout_lines": [f"listenaddress {a}" for a in after]},
        "ansible_check_mode": False,
    }
    return {**v, **APPLY["vars"]}


BEHIND = {
    "changed": True,
    "reloaded_for": ["/etc/ssh/sshd_config.d/10-deepops.conf changed after it was last read"],
}


class Unread(unittest.TestCase):
    def test_the_host_is_asked_and_sshd_checks_before_anything_is_applied(self):
        ask = MAIN["Ask whether the running sshd has read its configuration"]
        self.assertTrue(ask["check_mode"], "it only asks")
        self.assertTrue(ask["systemd_unit"]["reloads"])
        packaged = {"sshd_package_files": {"stdout_lines": ["/etc/ssh/sshd_config.d/50-redhat.conf"]}}
        reads = render(
            ask["systemd_unit"]["reads"], {**values(), **packaged, "deepops_set_aside_dir": "/aside"}
        )
        self.assertEqual(
            sorted(reads),
            [
                "/aside/sshd",
                "/etc/ssh/sshd_config",
                "/etc/ssh/sshd_config.d/10-deepops.conf",
                "/etc/ssh/sshd_config.d/50-redhat.conf",
            ],
            "never the directory: the rollback's copies go from it after the reload",
        )
        order = [ORDER.index(n) for n in (
            "Set aside the drop-ins this role did not write", "Ask whether the running sshd has read its configuration",
            "Let sshd check the whole configuration", "Apply the configuration")]  # fmt: skip
        self.assertEqual(order, sorted(order))
        check = MAIN["Let sshd check the whole configuration"]["when"]
        for wrote, asked, checked in ((False, None, False), (True, None, True), (False, BEHIND, True)):
            self.assertEqual(condition(check, values(wrote, asked)), checked, (wrote, asked))

    def test_what_nobody_applied_is_applied(self):
        reload = next(t for t in APPLY["block"] if t["name"] == "Reload sshd, or restart it for new ports")
        moved = ("0.0.0.0:22", "0.0.0.0:2222")
        for given, state in (
            (values(), None),
            (values(wrote=True), "reloaded"),
            (values(wrote=True, after=moved), "restarted"),
            (values(asked=BEHIND), "restarted"),  # its ports compared with nobody's
            (values(asked=BEHIND, socket=True), "reloaded"),
        ):
            given["sshd_service"] = {"stdout": "active"}
            due = condition(reload["when"], given)
            got = render(reload["systemd_unit"]["state"], given) if due else None
            self.assertEqual(got, state)

    def test_what_was_not_this_runs_is_not_said_to_be_put_back(self):
        told = module(MAIN["Report the refused configuration"])[1]["msg"]
        given = {"sshd_check": {"rc": 255, "stderr": "bad"}}
        self.assertIn("The previous files are back", render(told, {**values(wrote=True), **given}))
        left = render(told, {**values(asked=BEHIND), **given})
        self.assertIn("nothing was put back", left)
        self.assertNotIn("are back", left)


if __name__ == "__main__":
    unittest.main()
