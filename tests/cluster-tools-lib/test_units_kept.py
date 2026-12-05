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

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles" / "cluster_tools_lib" / "files"))
from cluster_tools import units_kept  # noqa: E402

LISTING = "default.target\n  docker.service\n  nvidia-persistenced.service\n  slurmd.service\n  ssh.socket\n  system.slice\n  fwupd.service\n"


def block(name, active="active", load="loaded", enabled="enabled", job=""):
    return f"Id={name}\nLoadState={load}\nActiveState={active}\nUnitFileState={enabled}\nJob={job}\n\n"


class Host:
    """A systemctl that answers LISTING and the states given, and a boot id."""

    def __init__(self, test):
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

    def test_the_command_says_one_line_and_fails_safe(self):
        h = Host(self)
        self.assertEqual(units_kept.main(["bogus", h.file]), 2)
        Path(h.file).parent.mkdir(parents=True)
        Path(h.file).write_text("not json")
        self.assertEqual(
            units_kept.main(["verify", h.file]), 2, "a snapshot that cannot be read is not a pass"
        )


if __name__ == "__main__":
    unittest.main()
