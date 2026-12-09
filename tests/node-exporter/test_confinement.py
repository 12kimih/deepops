"""roles/prometheus-node-exporter: the host's mandatory access control is lifted for
the exporter's container alone, in each family's form, and nothing else of the host's
is changed for it.

Ubuntu confines containers with AppArmor: Docker's docker-default profile keeps D-Bus
from the systemd collector, so the container runs apparmor=unconfined while that
collector is on. Rocky Linux runs SELinux enforcing: a container_t process (the daemon
with selinux-enabled) is kept from the host's /, /proc, /sys and D-Bus socket, none of
them labelled for containers, so the container runs with label=disable. Relabelling the
host's root (:z/:Z) would make the host inoperable, and --mount cannot relabel: the
root bind stays a plain read-only --mount (conformance/node_exporter.yml)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, render, role_variables  # noqa: E402

TASKS = ROOT / "roles/prometheus-node-exporter/tasks"


def run_task():
    return next(
        t
        for t in load("roles/prometheus-node-exporter/tasks/present.yml")
        if t.get("name") == "Run node-exporter"
    )


def options(family, collectors=None):
    variables = {**role_variables("prometheus-node-exporter"), "ansible_facts": {"os_family": family}}
    if collectors is not None:
        variables["node_exporter_extra_collectors"] = collectors
    task = run_task()
    return render(
        task["vars"]["container_service"]["options"],
        {**variables, **{k: v for k, v in task["vars"].items() if k != "container_service"}},
    )


class Confinement(unittest.TestCase):
    def test_ubuntu_lifts_apparmor_for_the_systemd_collector(self):
        self.assertEqual(
            options("Debian"), ["--network host", "--pid=host", "--security-opt apparmor=unconfined"]
        )
        self.assertEqual(options("Debian", ["processes"]), ["--network host", "--pid=host"])

    def test_rocky_lifts_the_selinux_label(self):
        self.assertEqual(options("RedHat"), ["--network host", "--pid=host", "--security-opt label=disable"])
        self.assertEqual(
            options("RedHat", ["processes"]), ["--network host", "--pid=host", "--security-opt label=disable"]
        )

    def test_no_platform_falls_through(self):
        with self.assertRaises(Exception):
            options("Suse")

    def test_never_privileged_and_nothing_relabelled(self):
        text = "".join(p.read_text() for p in sorted(TASKS.glob("*.yml")))
        text += (
            (ROOT / "roles/prometheus-node-exporter/vars/main.yml")
            .read_text()
            .split("node_exporter_security_options:", 1)[1]
        )
        for flag in (
            "--privileged",
            "setenforce",
            "selinux:",
            "sefcontext",
            "seboolean",
            "chcon",
            "restorecon",
            ":z",
            ":Z",
        ):
            self.assertNotIn(flag, text, flag)
        mounts = run_task()["vars"]["container_service"]["mounts"]
        self.assertIn("'src': '/'", mounts)
        self.assertIn("'readonly': true", mounts)


if __name__ == "__main__":
    unittest.main()
