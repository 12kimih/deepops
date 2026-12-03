"""cluster_tools.raid_policy against the fake storcli (tests/lib/fake_storcli.py): master's
two virtual drives as created, write-through, set to write back by the declared policy
and nothing else; always write-back refused; a policy naming no drive refused."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
import fake_storcli  # noqa: E402
from cluster_tools import raid_policy as rp  # noqa: E402
from cluster_tools.config import ConfigError  # noqa: E402
from cluster_tools.exits import CannotRun  # noqa: E402
from fake_storcli import ANSWERS, VALL, ok  # noqa: E402

SET = ok({})


def write_back(vall=VALL):
    """VALL with both drives set to write back (what a set leaves)."""
    data = json.loads(json.dumps(vall))
    for name, props in data["Controllers"][0]["Response Data"].items():
        if name.endswith("Properties"):
            props["Write Cache(initial setting)"] = "WriteBack"
    return data


class Run(unittest.TestCase):
    def config(self, storcli, vd=None, vds=None):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, d)
        cfg = {"storcli": storcli, "vd": {"write": "WB"} if vd is None else vd}
        if vds is not None:
            cfg["vds"] = vds
        (d / "c.json").write_text(json.dumps(cfg))
        return rp.load_config(str(d / "c.json")), str(d / "c.json")

    def run_tool(self, command, cfg):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = command(cfg)
        return status, out.getvalue(), err.getvalue()

    def test_masters_drives_as_created_differ_in_write_only(self):
        path, _ = fake_storcli.storcli(self, ANSWERS)
        cfg, _ = self.config(path)
        status, out, _ = self.run_tool(rp.check, cfg)
        self.assertEqual(status, rp.AT_RISK)
        self.assertEqual(out.splitlines(), ["/c0/v238 (/dev/sda) write: WT, wanted WB",
                                            "/c0/v239 (/dev/sdb) write: WT, wanted WB"])  # fmt: skip

    def test_apply_sets_only_what_differs(self):
        # The fake changes nothing, so the check after says the set did not hold.
        answers = fake_storcli.answers(**{"/c0/v238 set wrcache=WB": SET, "/c0/v239 set wrcache=WB": SET})
        path, d = fake_storcli.storcli(self, answers)
        cfg, _ = self.config(path, vd={"write": "WB", "read": "RA", "io": "direct"})
        status, out, err = self.run_tool(rp.apply, cfg)
        sets = [c for c in fake_storcli.calls(d) if " set " in c]
        self.assertEqual(
            sets, ["/c0/v238 set wrcache=WB", "/c0/v239 set wrcache=WB"], "read and io already held"
        )
        self.assertIn("set /c0/v239 (/dev/sdb) write: WT, wanted WB", out)
        self.assertEqual(status, rp.AT_RISK)
        self.assertIn("still /c0/v239", err)

    def test_held_policy_sets_nothing(self):
        path, d = fake_storcli.storcli(self, fake_storcli.answers(**{"/c0/vall show all": write_back()}))
        cfg, _ = self.config(path)
        self.assertEqual(self.run_tool(rp.check, cfg), (0, "", ""))
        self.assertEqual(self.run_tool(rp.apply, cfg)[0], 0)
        self.assertFalse([c for c in fake_storcli.calls(d) if " set " in c])

    def test_a_drive_named_by_device_or_number_gets_its_own(self):
        path, _ = fake_storcli.storcli(self, fake_storcli.answers(**{"/c0/vall show all": write_back()}))
        cfg, _ = self.config(path, vds={"/dev/sdb": {"disk_cache": "off"}, "238": {"disk_cache": "default"}})
        status, out, _ = self.run_tool(rp.check, cfg)
        self.assertEqual(out.splitlines(), ["/c0/v239 (/dev/sdb) disk_cache: on, wanted off"])
        self.assertEqual(status, rp.AT_RISK)

    def test_a_policy_naming_no_drive_or_one_twice_is_refused(self):
        path, _ = fake_storcli.storcli(self, ANSWERS)
        cfg, _ = self.config(path, vds={"/dev/sdz": {"write": "WT"}})
        with self.assertRaisesRegex(CannotRun, "/dev/sdz: no virtual drive"):
            rp.check(cfg)
        cfg, _ = self.config(path, vds={"/dev/sdb": {"write": "WT"}, "239": {"write": "WB"}})
        with self.assertRaisesRegex(CannotRun, "twice"):
            rp.check(cfg)

    def test_always_write_back_and_unknown_settings_are_refused(self):
        with self.assertRaisesRegex(ConfigError, "AWB .*power cut"):
            self.config("/x", vd={"write": "AWB"})
        with self.assertRaisesRegex(ConfigError, r"vds\[239\]\.write is 'AWB'|vds\[239\]\.write AWB"):
            self.config("/x", vds={"239": {"write": "AWB"}})
        with self.assertRaisesRegex(ConfigError, "no setting"):
            self.config("/x", vd={"strip": "256"})
        with self.assertRaisesRegex(ConfigError, "not one of"):
            self.config("/x", vd={"disk_cache": "maybe"})

    def test_a_refused_set_fails_the_apply(self):
        answers = fake_storcli.answers(**{"/c0/v238 set wrcache=WB": fake_storcli.failed("busy")})
        path, _ = fake_storcli.storcli(self, answers)
        cfg, _ = self.config(path)
        with self.assertRaisesRegex(CannotRun, "busy"):
            self.run_tool(rp.apply, cfg)

    def test_the_command(self):
        path, _ = fake_storcli.storcli(self, ANSWERS)
        _, conf = self.config(path)
        env = {**os.environ, "PYTHONPATH": str(ROOT / "roles/cluster_tools_lib/files")}
        done = subprocess.run([sys.executable, "-m", "cluster_tools.raid_policy", "check", conf],
                              env=env, capture_output=True, text=True)  # fmt: skip
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("/c0/v239 (/dev/sdb) write: WT, wanted WB", done.stdout)
        done = subprocess.run([sys.executable, "-m", "cluster_tools.raid_policy", "show", conf],
                              env=env, capture_output=True, text=True)  # fmt: skip
        self.assertEqual(done.returncode, 2)


if __name__ == "__main__":
    unittest.main()
