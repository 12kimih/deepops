"""cluster_tools.boots: which of a host's boots came after no shutdown, by its journal."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import boots  # noqa: E402
from cluster_tools.exits import NoAnswer  # noqa: E402

HOUR = 3600
NOW = 1798281778


class Host:
    """A host whose journal has BOOTS, oldest first: (hours ago it began, whether it ended in a
    shutdown). journalctl's replies as read in four guests (Ubuntu 24.04 and 26.04, Rocky Linux
    9 and 10; 2026-12-26)."""

    def __init__(self, test, *ends, listed=None, on_disk=True, lost=(), says=""):
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.kept, self.machine = Path(tmp.name, "journal"), Path(tmp.name, "machine-id")
        self.machine.write_text("36cc1f142ec5483cbb12cd1e37bc511c\n")
        if on_disk:
            (self.kept / "36cc1f142ec5483cbb12cd1e37bc511c").mkdir(parents=True)
        first = 1 - len(ends)
        self.record = Path(tmp.name, "state", "boots.json")
        if lost:  # LOST: the hours ago a boot written down began that the journal has not
            self.record.parent.mkdir()
            self.record.write_text(json.dumps({f"lost{ago}": NOW - ago * HOUR for ago in lost}))
        boots_ = [
            {
                "index": first + n,
                "boot_id": f"b{n}",
                "first_entry": int((NOW - ago * HOUR) * 1e6),
                "last_entry": 0,
            }
            for n, (ago, _) in enumerate(ends)
        ]
        down = [{"_BOOT_ID": f"b{n}", "MESSAGE": "Reached target shutdown.target - System Shutdown."}
                for n, (_, clean) in enumerate(ends) if clean]  # fmt: skip
        self.command = str(Path(tmp.name, "journalctl"))
        Path(tmp.name, "boots").write_text(json.dumps(boots_) if listed is None else listed)
        Path(tmp.name, "down").write_text("".join(json.dumps(d) + "\n" for d in down))
        Path(self.command).write_text(f"""#!/bin/sh
[ -z "{says}" ] || echo "{says}" >&2
case "$*" in
  *--list-boots*) cat {tmp.name}/boots ;;
  *"_PID=1 UNIT=shutdown.target MESSAGE_ID=39f53479d3a045ac8e11786248231fbf"*) cat {tmp.name}/down ;;
  *) exit 2 ;;
esac
""")
        Path(self.command).chmod(0o755)

    READ = staticmethod(boots.read)

    def read(self, **how):
        return self.READ(self.command, str(self.kept), str(self.machine), str(self.record), **how)

    def unclean(self, hours=24):
        return len(boots.unclean(self.read(), NOW - hours * HOUR))


class Boots(unittest.TestCase):
    def test_the_boots_after_no_shutdown_are_counted(self):
        for ends, want in (
            ([(9, False), (5, False), (3, False), (1, False)], 3),  # three crashes, this boot after them
            ([(9, True), (5, True), (3, True), (1, False)], 0),
            ([(9, False), (5, True), (1, False)], 1),
            ([(99, False), (60, False), (40, False), (1, False)], 1),  # back within the day: one
            ([(1, False)], 0),  # this boot alone: it has not ended
        ):
            with self.subTest(ends=ends):
                self.assertEqual(Host(self, *ends).unclean(), want)

    def test_a_boot_whose_journal_the_crash_took_is_counted(self):
        """Rocky Linux 10, 2026-12-26: a power cut within the journal's five minutes left no
        entry of the boot at all, and a node that kept crashing right after its boot passed."""
        self.assertEqual(Host(self, (9, True), (1, False), lost=(5, 4, 3)).unclean(), 3)
        self.assertEqual(
            Host(self, (9, True), (1, False), lost=(5,)).read()[-2:],
            [(NOW - 5 * HOUR, False), (NOW - HOUR, None)],
        )
        self.assertEqual(
            Host(self, (9, True), (1, False), lost=(12, 10)).unclean(), 0, "older than the journal"
        )

    def test_each_boot_is_written_down_once(self):
        with tempfile.TemporaryDirectory() as d:
            record, this, up = Path(d, "state", "boots.json"), Path(d, "boot_id"), Path(d, "uptime")
            up.write_text("100.5 700.0\n")
            for n, boot in enumerate(("0f-a", "0f-a", "1b-c")):
                this.write_text(boot + "\n")
                boots.write_down(str(record), str(this), str(up), now=1000 * (n + 1))
            self.assertEqual(json.loads(record.read_text()), {"0fa": 900, "1bc": 2900})
            record.write_text(json.dumps({f"b{n}": n for n in range(500)}))
            boots.write_down(str(record), str(this), str(up), now=9000)
            self.assertEqual(
                (len(boots.recorded(str(record))), "b499" in boots.recorded(str(record))), (boots.KEPT, True)
            )
            record.write_text("{")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(boots.recorded(str(record)), {})

    def test_this_boot_is_not_judged(self):
        self.assertEqual([clean for _, clean in Host(self, (5, True), (3, False), (1, False)).read()],
                         [True, False, None])  # fmt: skip

    def test_what_cannot_be_judged_is_no_count(self):
        for what, host in (
            ("a journal in memory", Host(self, (5, False), (1, False), on_disk=False)),
            ("a reply that is no list", Host(self, (1, False), listed="{")),
            ("no boot at all", Host(self, (1, False), listed="[]")),
        ):
            with self.subTest(what=what), self.assertRaises(NoAnswer):
                host.read()
        host = Host(self, (1, False))
        host.command = "/nonexistent/journalctl"
        with self.assertRaisesRegex(NoAnswer, "the journal was not read"):
            host.read()

    def test_a_file_journalctl_left_out_is_passed_on_and_its_boot_counts(self):
        """journalctl says it on stderr and exits 0, and nobody heard of it. The boot stays a crash: one
        that cut its own file short is no less one."""
        left_out = "Journal file /var/log/journal/x/system.journal is truncated, ignoring file."
        host, told = Host(self, (9, True), (1, False), lost=(5,), says=left_out), []
        self.assertEqual(len(boots.unclean(host.read(told=told), NOW - 24 * HOUR)), 1)
        self.assertEqual(told, [left_out], "once, though the journal is asked twice")
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(boots, "read", host.read),
            mock.patch.object(boots.time, "time", lambda: NOW),
            mock.patch.object(boots, "write_down"),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(boots.main(["unclean"]), 0)
        self.assertEqual((out.getvalue(), err.getvalue()), ("1\n", f"boots: {left_out}\n"))

    def test_the_command(self):
        host, out = Host(self, (9, False), (5, False), (1, False)), io.StringIO()
        noted = mock.patch.object(boots, "write_down")
        with (
            mock.patch.object(boots, "read", host.read),
            mock.patch.object(boots.time, "time", lambda: NOW),
            noted as down,
        ):
            with contextlib.redirect_stdout(out):
                self.assertEqual(boots.main(["unclean", "--hours", "24"]), 0)
        self.assertEqual(out.getvalue(), "2\n")
        down.assert_called_once_with()
        said = io.StringIO()
        host = Host(self, (1, False), on_disk=False)
        with mock.patch.object(boots, "read", host.read), contextlib.redirect_stderr(said), noted:
            self.assertEqual(boots.main(["unclean"]), 3)
        self.assertIn("boots: no boot before this one can be judged", said.getvalue())


if __name__ == "__main__":
    unittest.main()
