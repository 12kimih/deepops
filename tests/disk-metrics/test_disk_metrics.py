"""cluster_tools.disk_metrics against smartctl's own answers (7.4, 2026-12-30), cut to what it
reads: an NVMe disk past its rated life, a SATA SSD, a hard disk, a RAID volume and a drive
behind the controller."""

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import disk_metrics as dm  # noqa: E402
from cluster_tools import prom  # noqa: E402
from cluster_tools.exits import CannotRun  # noqa: E402

VIRTUAL = dm.virtual
LOG = {"critical_warning": 4, "available_spare": 100, "available_spare_threshold": 10, "percentage_used": 152,
       "data_units_written": 16026854257, "media_errors": 0}  # fmt: skip
WORN = {"device": {"name": "/dev/nvme0", "type": "nvme", "protocol": "NVMe"}, "model_name": "SSD 2TB", "serial_number": "S1",
        "smart_status": {"passed": False, "nvme": {"value": 4, "media_read_only": False, "reliability_degraded": True}},
        "nvme_smart_health_information_log": LOG}  # fmt: skip


def attributes(**counts):
    ids = {"reallocated": 5, "pending": 197, "uncorrectable": 198, "hours": 9}
    return {"table": [{"id": ids[k], "raw": {"value": v}} for k, v in counts.items()]}


SATA = {"device": {"name": "/dev/sdc", "type": "sat", "protocol": "ATA"}, "model_name": "SSD 4TB", "serial_number": "S2",
        "smart_status": {"passed": True}, "ata_smart_attributes": attributes(reallocated=0, pending=0, hours=34059),
        "ata_device_statistics": {"pages": [{"number": 7, "table": [
            {"name": dm.ENDURANCE, "value": 3, "flags": {"valid": True}}]}]}}  # fmt: skip
DISK = {"device": {"name": "/dev/sdb", "type": "sat", "protocol": "ATA"}, "model_name": "HDD 18TB", "serial_number": "S3",
        "smart_status": {"passed": True},
        "ata_smart_attributes": attributes(reallocated=8, pending=2, uncorrectable=1)}  # fmt: skip
VOLUME = {
    "device": {"name": "/dev/sda", "type": "scsi", "protocol": "SCSI"},
    "smart_support": {"available": False},
}
REFUSED = {"smartctl": {"version": [7, 2], "exit_status": 2, "messages": [{"severity": "error", "string":
           "Smartctl open device: /dev/sda failed: DELL or MegaRaid controller, please try adding '-d megaraid,N'"}]}}  # fmt: skip
HOST = {"/dev/nvme0": WORN, "/dev/sdc": SATA, "/dev/sdb": DISK, "/dev/sda": VOLUME}


def smartctl(disks, scan=None):
    """A run() that answers as smartctl on a host of DISKS ({device: its answer, or an exception})."""
    devices = [{"name": d, "type": "nvme" if "nvme" in d else "scsi"} for d in disks if "bus" not in d]
    devices.append({"name": "/dev/bus/0", "type": "megaraid,3"})

    def run(argv, **kwargs):
        if "--scan" in argv:
            answer = {"smartctl": {}, "devices": devices} if scan is None else scan
        else:
            answer = disks[argv[-1]]
        if isinstance(answer, Exception):
            raise answer
        return subprocess.CompletedProcess(
            argv, 4, answer if isinstance(answer, str) else json.dumps(answer), ""
        )

    return run


def shown(disks):
    """{series without its prefix: value}, the labels in words."""
    out = {}
    for (name, labels), value in dm.collect(now=7, run=smartctl(disks)).items():
        out[" ".join([name.removeprefix("disk_health_"), *(v for _, v in labels)])] = value
    return out


class DiskMetrics(unittest.TestCase):
    def setUp(self):
        here = unittest.mock.patch.object(dm, "virtual", return_value=False)  # whatever runs the tests
        here.start()
        self.addCleanup(here.stop)

    def test_a_virtual_machine_has_no_disk_to_ask(self):
        with unittest.mock.patch.object(dm, "virtual", return_value=True):
            got = dm.collect(now=7, run=smartctl({}, scan=FileNotFoundError("smartctl")))
        self.assertEqual(got, {prom.key("disk_health_last_success_timestamp_seconds"): 7})

    def test_a_guests_cpu_says_so(self):
        for flags, guest in (("fpu sse2 hypervisor lahf_lm", True), ("fpu sse2 lahf_lm", False)):
            with tempfile.NamedTemporaryFile("w") as f:
                f.write(f"processor\t: 0\nflags\t\t: {flags}\n")
                f.flush()
                self.assertIs(VIRTUAL(f.name), guest)

    def test_every_kind_of_disk(self):
        self.assertEqual(shown(HOST), {
            "read nvme0": 1, "passed nvme0": 0, "info nvme0 SSD 2TB NVMe S1": 1, "read_only nvme0": 0,
            "wear_ratio nvme0": 1.52, "spare_ratio nvme0": 1.0, "spare_minimum_ratio nvme0": 0.1,
            "media_errors nvme0": 0, "written_bytes nvme0": 16026854257 * 512000,
            "read sdc": 1, "passed sdc": 1, "info sdc SSD 4TB ATA S2": 1, "wear_ratio sdc": 0.03,
            "bad_sectors sdc reallocated": 0, "bad_sectors sdc pending": 0,
            "read sdb": 1, "passed sdb": 1, "info sdb HDD 18TB ATA S3": 1,
            "bad_sectors sdb reallocated": 8, "bad_sectors sdb pending": 2, "bad_sectors sdb uncorrectable": 1,
            "last_success_timestamp_seconds": 7,
        })  # fmt: skip

    def test_the_drives_behind_a_controller_are_asked_where_nobody_else_does(self):
        run = smartctl({"/dev/bus/0": SATA, "/dev/sda": VOLUME})
        asked = []
        got = dm.collect(now=7, run=lambda argv, **kw: asked.append(argv) or run(argv, **kw), raid=True)
        self.assertEqual(got[prom.key("disk_health_passed", device="bus/0 -d megaraid,3")], 1)
        self.assertIn(["-d", "megaraid,3", "/dev/bus/0"], [a[-3:] for a in asked])
        self.assertNotIn(prom.key("disk_health_read", device="sda"), got, "a volume is no unread disk")

    def test_a_volume_smartctl_does_not_open_is_no_unread_disk(self):
        """A PERC's volume, by smartctl 7.2: three healthy hosts had DiskNotAnswering for a day
        (2026-12-30). Any other refusal still is one."""
        unread = prom.key("disk_health_read", device="sda")
        for raid in (False, True):
            got = dm.collect(now=5, run=smartctl({"/dev/sda": REFUSED, "/dev/bus/0": SATA}), raid=raid)
            self.assertNotIn(unread, got)
        other = {"smartctl": {"messages": [{"severity": "error", "string": "Smartctl open device: /dev/sda failed: No such device"}]}}  # fmt: skip
        self.assertEqual(dm.collect(now=5, run=smartctl({"/dev/sda": other}))[unread], 0)

    def test_a_disk_that_does_not_answer_hides_no_other(self):
        for answer in (
            subprocess.TimeoutExpired("smartctl", 60),
            "",
            {"smartctl": {"messages": [{"severity": "error", "string": "open failed"}]}},
        ):
            with self.subTest(answer=answer):
                got = shown({"/dev/sdx": answer, "/dev/sdc": SATA})
                self.assertEqual((got["read sdx"], got["read sdc"], got["passed sdc"]), (0, 1, 1))
                self.assertNotIn("passed sdx", got)

    def test_what_a_disk_leaves_out_is_not_guessed(self):
        got = shown(
            {
                "/dev/nvme0": {
                    **WORN,
                    "nvme_smart_health_information_log": {},
                    "smart_status": {"passed": True},
                }
            }
        )
        self.assertEqual(set(got), {"read nvme0", "passed nvme0", "info nvme0 SSD 2TB NVMe S1", "last_success_timestamp_seconds"})  # fmt: skip

    def test_no_list_of_disks_is_no_success(self):
        for answer in ("", FileNotFoundError("smartctl")):
            with self.subTest(answer=answer), self.assertRaises(CannotRun):
                dm.collect(run=smartctl({}, scan=answer))

    def test_the_command_writes_the_textfile_or_says_how(self):
        with (
            tempfile.TemporaryDirectory() as d,
            unittest.mock.patch.object(dm, "collect", lambda raid: {prom.key("x"): int(raid)}),
        ):
            self.assertEqual(dm.main([f"{d}/a.prom"]), 0)
            self.assertEqual(Path(d, "a.prom").read_text(), "x{} 0\n")
            self.assertEqual(dm.main([f"{d}/a.prom", "--raid"]), 0)
            self.assertEqual(Path(d, "a.prom").read_text(), "x{} 1\n")
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual((dm.main([]), dm.main(["-h"]), dm.main(["f", "x"])), (2, 2, 2))
        self.assertIn("usage: disk-metrics TEXTFILE", said.getvalue())


if __name__ == "__main__":
    unittest.main()
