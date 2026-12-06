"""scripts/validation/nfs_tls_report.py: the NFS mutual TLS test's verdict from what the
playbook gathered (playbooks/utilities/nfs-tls-test.yml)."""

import copy
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("nfs_tls_report", ROOT / "scripts/validation/nfs_tls_report.py")
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)


def cpu(t, busy, idle):
    # EPOCH cpu user nice system idle iowait irq softirq steal guest guest_nice
    return f"{t} cpu {busy} 0 0 {idle} 0 0 0 0 0 0"


GOOD = {
    "mtls_mount": {"rc": 0, "options": "rw,relatime,vers=4.2,xprtsec=mtls,nconnect=4"},
    "plain_mount": {"rc": 0},
    "refused": {"none": "refused", "tls": "refused"},
    "down": "refused",
    "back": {"rc": 0},
    "expiry": {
        "node-a": ["nfs_tls_test_tls_cert_not_after_seconds 1900000000", "nfs_tls_test_tls_cert_readable 1"],
        "node-b": ["nfs_tls_test_tls_cert_not_after_seconds 1900000000", "nfs_tls_test_tls_cert_readable 1"],
    },
    "mib": 1000,
    "transfers": [
        [["tls", "write"], "100.0 110.0"],
        [["tls", "read"], "120.0 128.0"],
        [["plain", "write"], "130.0 139.0"],
        [["plain", "read"], "140.0 147.0"],
    ],
    "server_cpu": [cpu(100.5, 0, 0), cpu(109.5, 450, 450), cpu(130.5, 450, 450), cpu(138.5, 450, 1250)],
}


class Verdict(unittest.TestCase):
    def test_a_pass(self):
        got, rows = report.verdict(GOOD, 0.8)
        self.assertTrue(all(ok for ok, _ in got.values()), got)
        self.assertEqual(rows[0], {"export": "tls", "direction": "write", "seconds": 10.0, "mib_per_s": 100.0,
                                   "server_busy_share": 0.5})  # fmt: skip
        self.assertEqual(rows[2]["server_busy_share"], 0.0)
        self.assertIsNone(rows[1]["server_busy_share"])  # no two samples inside

    def failing(self, change):
        results = copy.deepcopy(GOOD)
        change(results)
        got, _ = report.verdict(results, 0.8)
        return sorted(c for c, (ok, _) in got.items() if not ok)

    def test_each_criterion_fails_alone(self):
        self.assertEqual(
            self.failing(lambda r: r["mtls_mount"].update(options="rw,vers=4.2")), ["mtls_mount"]
        )
        self.assertEqual(self.failing(lambda r: r["mtls_mount"].update(rc=32)), ["mtls_mount"])
        self.assertEqual(self.failing(lambda r: r["refused"].update(none="mounted")), ["refused_plain"])
        self.assertEqual(self.failing(lambda r: r["refused"].update(tls="mounted")), ["refused_no_cert"])
        self.assertEqual(self.failing(lambda r: r.update(down="mounted")), ["tlshd_down"])
        self.assertEqual(self.failing(lambda r: r.update(back={"rc": 32})), ["tlshd_back"])
        self.assertEqual(self.failing(lambda r: r["expiry"].update({"node-b": []})), ["expiry_published"])

    def test_slow_tls_fails_throughput(self):
        slow = lambda r: r["transfers"].__setitem__(0, [["tls", "write"], "100.0 120.0"])  # noqa: E731
        self.assertEqual(self.failing(slow), ["throughput"])

    def test_a_transfer_that_never_ran_fails_throughput(self):
        self.assertEqual(self.failing(lambda r: r.update(transfers=[])), ["throughput"])

    def test_rc_as_text(self):
        results = copy.deepcopy(GOOD)
        results["back"] = {"rc": "0"}
        self.assertTrue(report.verdict(results, 0.8)[0]["tlshd_back"][0])


class Main(unittest.TestCase):
    def run_on(self, results):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(results, f)
        self.addCleanup(Path(f.name).unlink)
        return report.main([f.name, "--json"])

    def test_exit_status(self):
        out = sys.stdout
        try:
            sys.stdout = open("/dev/null", "w")
            self.addCleanup(sys.stdout.close)
            self.assertEqual(self.run_on(GOOD), 0)
            bad = copy.deepcopy(GOOD)
            bad["down"] = "mounted"
            self.assertEqual(self.run_on(bad), 1)
        finally:
            sys.stdout = out


if __name__ == "__main__":
    unittest.main()
