"""The grant of the GPUs' performance counters (roles/nvidia_driver,
files/nvidia-profiling-counters) against a driver's files as NVIDIA's page shows them: a
grant opens the three capabilities' nodes and holds the mode, a revoke closes them, and a
driver without the capabilities is an error, not a silent nothing."""

import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import host_guard  # noqa: E402

COMMAND = Path(__file__).resolve().parents[2] / "roles/nvidia_driver/files/nvidia-profiling-counters"
MINORS = {"fabric-imex-mgmt": 4323, "profiler-device": 4324, "profiler-context": 4325, "trace-device": 4326}


class Counters(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        root = Path(self.dir.name)
        self.proc, self.dev = root / "proc", root / "dev"
        (self.proc / "driver/nvidia-caps").mkdir(parents=True)
        (self.proc / "driver/nvidia/capabilities").mkdir(parents=True)
        (self.dev / "nvidia-caps").mkdir(parents=True)
        (self.proc / "devices").write_text("Character devices:\n195 nvidia\n510 nvidia-caps\n")
        self.minors(MINORS)
        # A plain file stands for each node: making a device takes root.
        for minor in MINORS.values():
            self.node(minor).touch(mode=0o400)

    def minors(self, minors):
        text = "".join(f"{cap} {minor}\n" for cap, minor in minors.items())
        (self.proc / "driver/nvidia-caps/sys-minors").write_text(text)

    def node(self, minor):
        return self.dev / f"nvidia-caps/nvidia-cap{minor}"

    def run_it(self, *args):
        env = {
            "PATH": host_guard.path("/usr/bin:/bin"),
            "NVIDIA_PROFILING_PROC": str(self.proc),
            "NVIDIA_PROFILING_DEV": str(self.dev),
        }
        return subprocess.run(["sh", COMMAND, *args], env=env, capture_output=True, text=True, check=False)

    def modes(self):
        return {cap: oct(stat.S_IMODE(self.node(minor).stat().st_mode)) for cap, minor in MINORS.items()}

    def held(self):
        folder = self.proc / "driver/nvidia/capabilities"
        return {p.name: p.read_text().strip() for p in folder.iterdir()}

    def test_a_grant_opens_the_three_and_nothing_else(self):
        done = self.run_it("grant")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(
            self.modes(),
            {
                "fabric-imex-mgmt": "0o400",
                "profiler-device": "0o444",
                "profiler-context": "0o444",
                "trace-device": "0o444",
            },
        )
        self.assertEqual(
            self.held(),
            dict.fromkeys(("profiler-device", "profiler-context", "trace-device"), "DeviceFileModify: 0"),
        )

    def test_a_revoke_closes_them_and_lets_the_driver_set_the_mode_again(self):
        self.run_it("grant")
        self.assertEqual(self.run_it("revoke").returncode, 0)
        self.assertEqual(set(self.modes().values()), {"0o400"})
        self.assertEqual(set(self.held().values()), {"DeviceFileModify: 1"})

    def test_a_revoke_makes_no_node(self):
        self.node(4326).unlink()
        self.assertEqual(self.run_it("revoke").returncode, 0)
        self.assertFalse(self.node(4326).exists())

    def test_a_driver_without_the_capabilities_is_an_error(self):
        self.minors({"fabric-imex-mgmt": 1})
        done = self.run_it("grant")
        self.assertEqual(done.returncode, 1)
        self.assertIn("profiler-device", done.stderr)

    def test_no_word_is_a_usage_error(self):
        self.assertEqual(self.run_it().returncode, 2)


if __name__ == "__main__":
    unittest.main()
