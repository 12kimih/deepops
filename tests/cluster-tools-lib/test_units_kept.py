"""cluster_tools.units_kept: what a node kept up before a rolling update's upgrade must
run on the new boot, or the node's health check fails and Slurm does not resume it.

The rolling update upgrades inside Slurm's RebootProgram, where no play watches. A full
upgrade may remove packages and runs their scripts (a removed package's purge stopped the
accounting database, 2026-12-05), so the same units Ansible holds a removal to are
written down before the upgrade and read again after the reboot."""

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles" / "cluster_tools_lib" / "files"))
from cluster_tools import unit_guard, units_kept  # noqa: E402

LISTING = "default.target\n  docker.service\n  nvidia-persistenced.service\n  slurmd.service\n  ssh.socket\n  system.slice\n  fwupd.service\n  ldconfig.service\n  driver.service\n"


UNMET = "Type=oneshot\nConditionResult=no\n"


def block(name, active="active", load="loaded", enabled="enabled", job="", more=""):
    return f"Id={name}\nLoadState={load}\nActiveState={active}\nUnitFileState={enabled}\nJob={job}\n{more}\n"


class Host:
    """A systemctl that answers LISTING and the states given, and a boot id."""

    def __init__(self, test):
        environment = mock.patch.dict(os.environ)
        environment.start()
        test.addCleanup(environment.stop)
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.file = str(self.d / "state" / "units.json")
        self.boot = self.d / "boot_id"
        self.boot.write_text("boot-1\n")
        self.states({})

    def states(self, changed):
        # ssh.service runs because its socket started it: not among the boot's units.
        units = {"docker.service": {}, "nvidia-persistenced.service": {}, "slurmd.service": {}, "ssh.socket": {},
                 "fwupd.service": {}, "ssh.service": {}}  # fmt: skip
        units.update({name: {} for name in changed if name not in units})
        states = {name: {**fields, **changed.get(name, {})} for name, fields in units.items()}
        shown = "".join(block(name, **fields) for name, fields in states.items())
        running = "".join(f"{name} loaded active running x\n" for name, f in states.items()
                          if f.get("active", "active") == "active")  # fmt: skip
        path = self.d / "systemctl"
        path.write_text(
            '#!/bin/sh\ncase "$*" in\n'
            f"  *list-dependencies*) cat <<'END'\n{LISTING}END\n ;;\n"
            f"  *list-units*) cat <<'END'\n{running}END\n ;;\n"
            f"  *show*) cat <<'END'\n{shown}END\n ;;\nesac\n"
        )
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        self.systemctl = str(path)

    def manager(self, conditions):
        """A busctl that gives CONDITIONS of their units, and a systemd-analyze that holds none."""
        cases = "".join(
            f"*{name.replace('.', '_2e')}*) echo '{json.dumps({'data': given})}' ;;\n"
            for name, given in conditions.items()
        )
        for program, does in {
            "busctl": f'case "$*" in\n{cases}esac\n',
            "systemd-analyze": "exit 1\n",
        }.items():
            (self.d / program).write_text("#!/bin/sh\n" + does)
            (self.d / program).chmod(0o755)
        os.environ["PATH"] = f"{self.d}:{os.environ['PATH']}"

    def snapshot(self):
        return units_kept.snapshot(self.file, self.systemctl, str(self.boot), now=1796400000)

    def verify(self):
        return units_kept.verify(self.file, self.systemctl, str(self.boot))


class Kept(unittest.TestCase):
    def test_the_snapshot_holds_the_running_units_and_the_boot(self):
        h = Host(self)
        record = h.snapshot()
        self.assertEqual(sorted(record["units"]), ["docker.service", "fwupd.service", "nvidia-persistenced.service",
                                                   "slurmd.service", "ssh.service", "ssh.socket"])  # fmt: skip
        self.assertFalse(record["units"]["ssh.service"]["boot"])
        self.assertEqual(json.loads(Path(h.file).read_text())["boot_id"], "boot-1")

    def test_nothing_is_judged_without_a_snapshot_or_before_the_reboot(self):
        h = Host(self)
        self.assertEqual(h.verify(), (True, "no snapshot: nothing to judge"))
        h.snapshot()
        h.states({"docker.service": {"active": "inactive"}})  # the upgrade stopped it; the reboot is next
        ok, said = h.verify()
        self.assertTrue(ok, said)
        self.assertTrue(os.path.exists(h.file), "kept for the new boot")

    def test_a_unit_that_ran_before_and_does_not_after_the_reboot_fails(self):
        h = Host(self)
        h.snapshot()
        h.boot.write_text("boot-2\n")
        h.states(
            {"docker.service": {"active": "inactive"}, "nvidia-persistenced.service": {"active": "failed"}}
        )
        ok, said = h.verify()
        self.assertFalse(ok)
        self.assertIn("docker.service inactive, nvidia-persistenced.service failed", said)
        self.assertIn("ran before the upgrade of 2026-", said)
        self.assertTrue(os.path.exists(h.file), "judged again until it is as before")

    def test_after_the_reboot_only_the_boots_units_are_expected(self):
        """A service its socket started ran before; the new boot starts it when asked."""
        h = Host(self)
        h.snapshot()
        h.boot.write_text("boot-2\n")
        h.states({"ssh.service": {"active": "inactive"}})
        self.assertEqual(h.verify(), (True, "5 units run as before the upgrade"))

    def test_a_unit_the_upgrade_removed_is_its_own(self):
        h = Host(self)
        h.snapshot()
        h.boot.write_text("boot-2\n")
        h.states({"fwupd.service": {"active": "inactive", "load": "not-found"}})
        ok, said = h.verify()
        self.assertTrue(ok, said)
        self.assertEqual(said, "5 units run as before the upgrade")

    def test_a_unit_the_boot_has_not_reached_is_not_judged_yet(self):
        """NHC first runs as slurmd starts: what is ordered after it has a start job
        queued and is not running. Not a fault, and not yet a pass: the snapshot stays."""
        h = Host(self)
        h.snapshot()
        h.boot.write_text("boot-2\n")
        h.states({"docker.service": {"active": "inactive", "job": "412"}})
        self.assertEqual(h.verify(), (True, "1 units still starting: not judged yet"))
        self.assertTrue(os.path.exists(h.file))
        h.states({})
        self.assertTrue(h.verify()[0])
        self.assertFalse(os.path.exists(h.file), "retired once every unit runs")
        self.assertTrue(os.path.exists(h.file + ".verified"))

    def test_a_healthy_node_is_not_drained_for_what_ran_at_the_boot_before_alone(self):
        """2026-12-28: a node was back from its rolling update and drained 4.5 minutes later for
        systemd's units of a first boot."""
        h = Host(self)
        h.states({"ldconfig.service": {"enabled": "static"}})
        h.snapshot()
        h.boot.write_text("boot-2\n")
        h.states({"ldconfig.service": {"enabled": "static", "active": "inactive", "more": UNMET}})
        h.manager({"ldconfig.service": [["ConditionNeedsUpdate", True, False, "/etc", -1]]})
        self.assertEqual(h.verify(), (True, "5 units run as before the upgrade, 1 not due at this boot"))
        h = Host(self)
        h.states({"driver.service": {"enabled": "static"}})
        h.snapshot()
        h.boot.write_text("boot-2\n")
        h.states({"driver.service": {"enabled": "static", "active": "inactive", "more": UNMET}})
        h.manager({"driver.service": [["ConditionPathExists", False, False, "/dev/driver0", -1]]})
        ok, said = h.verify()
        self.assertFalse(ok)
        self.assertIn("not now: driver.service inactive", said)

    def test_the_command_says_one_line_and_fails_safe(self):
        h = Host(self)
        self.assertEqual(units_kept.main(["bogus", h.file]), 2)
        Path(h.file).parent.mkdir(parents=True)
        Path(h.file).write_text("not json")
        self.assertEqual(
            units_kept.main(["verify", h.file]), 2, "a snapshot that cannot be read is not a pass"
        )


class Due(unittest.TestCase):
    """Which one-shots a boot had no occasion to run. The conditions are those of the units as
    `busctl` gives them on Rocky Linux 9 and Ubuntu 24.04 (systemd 252 and 255)."""

    LDCONFIG = [
        ["ConditionFileNotEmpty", True, True, "/etc/ld.so.cache", 0],
        ["ConditionNeedsUpdate", True, False, "/etc", 0],
    ]
    HWDB = [
        ["ConditionPathExists", True, False, "/etc/udev/hwdb.bin", 0],
        ["ConditionPathExists", True, True, "/usr/lib/udev/hwdb.bin", 0],
        ["ConditionNeedsUpdate", False, False, "/etc", 0],
    ]
    MACHINE_ID = [["ConditionPathIsMountPoint", False, False, "/etc/machine-id", 0], ["ConditionPathIsReadWrite", False, False, "/etc", 0]]  # fmt: skip

    def due(self, conditions, holds=(), answers=True, **unit):
        """Whether a one-shot with CONDITIONS is held to its run before; HOLDS: the conditions
        that hold when asked anew; UNIT: what is not as usual of it."""
        shown = {"LoadState": "loaded", "ActiveState": "inactive", "Type": "oneshot", "ConditionResult": "no",
                 "UnitFileState": "static", **unit}  # fmt: skip
        self.asked = []

        def run(*argv):
            self.asked.append(argv)
            if argv[0] == "busctl":
                return (0, json.dumps({"type": "a(sbbsi)", "data": conditions})) if answers else (1, "")
            return (0 if argv[-1] in holds else 1), ""

        before = {"x.service": {"enabled": "static", "invocation": "a", "boot": True}}
        undue = unit_guard.not_due(run, before, {"x.service": shown})
        judged = unit_guard.judge(before, {"x.service": shown}, True, (), undue)
        self.assertEqual(judged["not_due"], undue)
        return not undue

    def test_systemd_s_own_are_not_due_where_the_occasion_is_gone(self):
        for conditions in (
            self.LDCONFIG,
            self.HWDB,
            self.MACHINE_ID,
            [["ConditionFirstBoot", False, False, "yes", -1]],
        ):
            with self.subTest(conditions=conditions):
                self.assertFalse(
                    self.due(
                        conditions,
                        holds=[
                            "ConditionPathIsReadWrite=/etc",
                            "ConditionPathExists=!/usr/lib/udev/hwdb.bin",
                        ],
                    )
                )

    def test_the_manager_s_result_goes_before_what_holds_now(self):
        """/usr may be updated again between the boot and the judgment."""
        self.assertFalse(
            self.due(
                [["ConditionNeedsUpdate", False, False, "/etc", -1]], holds=["ConditionNeedsUpdate=/etc"]
            )
        )
        self.assertTrue(self.due([["ConditionNeedsUpdate", False, False, "/etc", 1]]))
        self.assertEqual(len(self.asked), 1, "nothing asked anew")

    def test_a_fault_stays_one(self):
        gone = [["ConditionPathExists", False, False, "/dev/driver0", 0]]
        both = [["ConditionNeedsUpdate", False, False, "/etc", 0], *gone]
        other = [
            ["ConditionNeedsUpdate", True, False, "/etc", 0],
            ["ConditionPathExists", True, False, "/x", 0],
        ]
        for why, due in {
            "its device is gone": self.due(gone),
            "its device is gone, and /usr was updated": self.due(both, holds=["ConditionNeedsUpdate=/etc"]),
            "another of those that are enough held": self.due(other, holds=["ConditionPathExists=/x"]),
            "it is to run where nothing was updated": self.due(
                [["ConditionNeedsUpdate", False, True, "/etc", -1]]
            ),
            "a mount of the site's": self.due([["ConditionPathIsMountPoint", False, False, "/data", -1]]),
            "it has no condition": self.due([]),
            "systemd does not say": self.due(self.LDCONFIG, answers=False),
            "it is enabled": self.due(self.LDCONFIG, UnitFileState="enabled"),
            "it failed": self.due(self.LDCONFIG, ActiveState="failed"),
            "it is masked": self.due(self.LDCONFIG, LoadState="masked"),
            "its condition held": self.due(self.LDCONFIG, ConditionResult="yes"),
            "it is a service": self.due(self.LDCONFIG, Type="simple"),
        }.items():
            with self.subTest(why=why):
                self.assertTrue(due)

    def test_systemd_is_asked_by_the_unit_s_path_and_the_condition_as_it_is_written(self):
        run = []
        unit_guard.conditions(lambda *argv: run.append(argv) or (0, "{}"), "3x-a@b.service")
        self.assertEqual(run[0][4], "/org/freedesktop/systemd1/unit/_33x_2da_40b_2eservice")
        self.due(
            [["ConditionNeedsUpdate", True, False, "/etc", 0], ["ConditionPathExists", True, True, "/a%b", 0]]
        )
        self.assertEqual(
            [a[-1] for a in self.asked[1:]], ["ConditionNeedsUpdate=/etc", "ConditionPathExists=!/a%%b"]
        )


if __name__ == "__main__":
    unittest.main()
