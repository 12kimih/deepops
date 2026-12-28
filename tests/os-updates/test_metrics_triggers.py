"""When roles/os_updates measures pending updates: daily, after every dpkg run, and at
every boot, publishing the kept state first. A host upgraded at 10:46 and rebooted at
10:57 still reported its 00:21 measurement (2026-11-23): the boot unit only republished
the kept pre-upgrade data, and the timer's OnBootSec trigger never fired after a
daemon-reload."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, same_name  # noqa: E402

TASKS = load("roles/os_updates/tasks/metrics.yml")


def flat(tasks):
    for task in tasks:
        yield task
        yield from flat(task.get("block", []))


def task(name):
    found = [t for t in flat(TASKS) if same_name(t.get("name"), name)]
    assert len(found) == 1, name
    return found[0]


UNITS = task("Install the pending-updates metrics units")["vars"]["units"]
HOOK = "Measure again after every package change and every refresh of the package lists"


class Triggers(unittest.TestCase):
    def test_every_dpkg_run_starts_a_measurement_without_waiting(self):
        hook = task(HOOK)["copy"]
        self.assertEqual(hook["dest"], "/etc/apt/apt.conf.d/54deepops-os-updates-metrics")
        line = re.search(r'DPkg::Post-Invoke \{ "(.+)"; \};', hook["content"])[1]
        self.assertIn("systemctl start --no-block os-updates-metrics.service", line)
        self.assertTrue(line.endswith("|| true"), "a host without systemd still installs packages")

    def test_every_refresh_of_the_lists_that_fetched_is_noted_and_measured(self):
        # apt runs Post-Invoke-Success unless every source failed; its hook must never
        # fail, or `apt-get update` itself would.
        hook = task(HOOK)["copy"]
        line = re.search(r'APT::Update::Post-Invoke-Success \{ "(.+)"; \};', hook["content"])[1]
        self.assertIn("touch /var/lib/os-updates/lists-refreshed", line)
        self.assertIn("systemctl start --no-block os-updates-metrics.service", line)
        self.assertTrue(line.endswith("|| true"))
        self.assertNotIn("update-stamp", hook["content"], "apt's own is written when no source answered too")

    def test_the_units_that_measure_carry_the_declared_age_of_the_lists(self):
        age = "Environment=OS_UPDATES_LISTS_MAX_AGE={{ os_updates_lists_max_age_days | int * 86400 }}"
        self.assertIn(age, UNITS["service"])
        self.assertIn(age, UNITS["publish.service"])
        self.assertNotIn("LISTS_MAX_AGE", UNITS["components.service"], "it measures nothing")

    def test_every_dnf_transaction_starts_a_measurement_without_waiting(self):
        hook = task("Measure again after every dnf transaction")["copy"]
        self.assertTrue(hook["dest"].startswith("/etc/dnf/plugins/post-transaction-actions.d/"))
        self.assertTrue(hook["dest"].endswith(".action"), "the plugin reads *.action alone")
        line = [x for x in hook["content"].splitlines() if not x.startswith("#")]
        self.assertEqual(line, ["*:any:systemctl start --no-block os-updates-metrics.service"])

    def test_only_dnfs_measurement_says_it_asks_the_network(self):
        # what the unit says decides whether a deploy waits for it (textfile_producers)
        asks = re.search(
            r"\{% if ansible_facts\.os_family == 'RedHat' %\}(.+?)\{% endif %\}", UNITS["service"], re.S
        )[1]
        self.assertIn("Wants=network-online.target", asks)
        self.assertNotIn("network-online.target", UNITS["service"].replace(asks, ""))
        self.assertNotIn("network-online.target", UNITS["components.service"], "the record is the host's own")

    def test_a_node_image_publishes_the_record_alone(self):
        # its nodes keep no package metadata: a measurement there could only fail
        boot = UNITS["publish.service"]
        image, host = re.search(
            r"{% if deepops_warewulf_booted \| bool %}(.+?){% else %}(.+?){% endif %}", boot, re.S
        ).groups()
        self.assertEqual(re.findall(r"^ExecStart=(.+)$", image, re.M),
                         ["{{ os_updates_metrics_command }} --components {{ node_exporter_prom_dir }}"])  # fmt: skip
        self.assertNotIn("--components", host)

    def test_a_node_that_runs_its_image_measures_nothing_and_loses_what_measured(self):
        """2026-12-28: a deploy put the measurement on running nodes, and each asked the
        repositories for all their metadata at every boot."""
        booted = "not deepops_warewulf_booted | bool"
        for name in ("Start the pending-updates metrics timer", "Measure the pending updates now"):
            self.assertIn(booted, str(task(name)["when"]), name)
        for name in (HOOK, "Measure again after every dnf transaction"):
            self.assertIn(booted, task(name)["when"], name)
        gone = load("roles/os_updates/vars/main.yml")["_os_updates_measuring_files"]
        # what publishes at each boot: the units, their hooks and the kept series
        for path in ("/etc/systemd/system/os-updates-metrics.service", "/etc/systemd/system/os-updates-metrics.timer",
                     "/etc/dnf/plugins/post-transaction-actions.d/deepops-os-updates-metrics.action",
                     "/var/lib/os-updates/os-updates.prom", "{{ node_exporter_prom_dir }}/os-updates.prom"):  # fmt: skip
            self.assertIn(path, gone)
        self.assertFalse([p for p in gone if "components" in p or "publish" in p or "units-before" in p])

    def test_boot_publishes_then_measures_after_the_network(self):
        boot = UNITS["publish.service"]
        starts = re.findall(r"^ExecStart=(.+)$", boot.split("{% else %}")[1], re.M)
        self.assertEqual(len(starts), 2)
        self.assertIn("--publish", starts[0])
        self.assertNotIn("--publish", starts[1])
        self.assertIn("After=network-online.target", boot)
        self.assertIn("WantedBy=multi-user.target", boot)

    def test_the_timer_needs_no_boot_trigger(self):
        self.assertNotIn("OnBootSec", UNITS["timer"])
        self.assertIn("OnCalendar=daily", UNITS["timer"])

    def test_turning_the_metrics_off_removes_the_hook(self):
        gone = task("Remove the metrics command, units and kept metrics")["loop"]
        self.assertIn("/etc/apt/apt.conf.d/54deepops-os-updates-metrics", gone)
        self.assertIn("/etc/dnf/plugins/post-transaction-actions.d/deepops-os-updates-metrics.action", gone)


if __name__ == "__main__":
    unittest.main()
