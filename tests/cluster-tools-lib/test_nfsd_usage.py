"""cluster_tools.nfsd_usage: what the NFS server's nfsd did for each client and person,
from a stand-in bpftrace that prints what the role's program prints (its maps in text,
then the end marker)."""

import contextlib
import io
import json
import os
import re
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import nfsd_usage  # noqa: E402

UID = os.getuid()
NAME = nfsd_usage.user_of(UID, {})
HOME = (8 << 20) | 17  # the kernel's dev_t of 8:17


def key(ip):
    """The program's key of IPv4 address IP: its bytes read as a little-endian u32."""
    return struct.unpack("<I", bytes(int(b) for b in ip.split(".")))[0]


def block(rows, n=1):
    lines = [
        f"@{name}[{key(ip) if ip else 0}, {uid}, {dev}]: {value * n}" for name, ip, uid, dev, value in rows
    ]
    return "\n".join(["", *lines, "", f"nfsd-usage end {n}"])


ROWS = [
    ("requests", "10.9.0.1", UID, HOME, 40),
    ("service_ns", "10.9.0.1", UID, HOME, 2_000_000_000),
    ("read_bytes", "10.9.0.1", UID, HOME, 4096),
    ("reads", "10.9.0.1", UID, HOME, 1),
    ("requests", "10.9.0.1", UID, 7, 5),  # another filesystem
    ("requests", "10.9.0.1", UID, 0, 3),  # no file: counted with the other filesystems
    ("written_bytes", "10.9.0.2", 0, HOME, 100),
    ("requests", "10.9.0.9", UID, HOME, 1),  # no inventory host
]


class Host:
    def __init__(self, d, prints=2, tail="sleep 30"):
        self.d = Path(d)
        body = "\n".join(f"cat <<'EOF'\n{block(ROWS, n + 1)}\nEOF\nsleep 0.2" for n in range(prints))
        self.bpftrace = self.d / "bpftrace"
        self.bpftrace.write_text(f"#!/bin/sh\n{body}\n{tail}\n")
        self.bpftrace.chmod(0o755)
        (self.d / "mountinfo").write_text(
            "29 1 8:4 / / rw,relatime shared:1 - ext4 /dev/sda4 rw\n"
            "40 29 8:17 / /home rw,relatime shared:20 - ext4 /dev/sdb1 rw\n"
        )

    def cfg(self, **kw):
        return {"bpftrace": str(self.bpftrace), "program": "nfsd-usage.bt", "textfile": str(self.d / "nfsd-usage.prom"),
                "clients": {"10.9.0.1": "n1", "10.9.0.2": "n2"}, "mounts": ["/home"],
                "mountinfo": str(self.d / "mountinfo"), **kw}  # fmt: skip


class Parse(unittest.TestCase):
    def test_keys_become_hosts_logins_and_mounts(self):
        rows, unknown = nfsd_usage.series(nfsd_usage.parse(block(ROWS).splitlines()), {"10.9.0.1": "n1", "10.9.0.2": "n2"},
                                          {"8:17": "/home"})  # fmt: skip
        self.assertEqual(rows["requests"][("n1", NAME, "/home")], 40)
        self.assertEqual(rows["requests"][("n1", NAME, "")], 8, "another filesystem and no file: one row")
        self.assertEqual(rows["written_bytes"][("n2", "root", "/home")], 100)
        self.assertEqual(rows["requests"][("10.9.0.9", NAME, "/home")], 1, "an unknown client by its address")
        self.assertEqual(unknown, {"10.9.0.9"})

    def test_a_failed_lookup_is_asked_again_never_kept(self):
        """An sssd not up yet at boot: the uid stands for its login only until a lookup
        answers, never until the program restarts."""
        answers = [KeyError(UID), NAME]

        def getpwuid(uid):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return mock.Mock(pw_name=answer)

        cache = {}
        with mock.patch.object(nfsd_usage.pwd, "getpwuid", getpwuid):
            self.assertEqual(nfsd_usage.user_of(UID, cache), str(UID))
            self.assertEqual(nfsd_usage.user_of(UID, cache), NAME, "asked again")
            self.assertEqual(nfsd_usage.user_of(UID, cache), NAME, "kept once found")
        self.assertEqual(answers, [])

    def test_the_kernels_device_numbers(self):
        self.assertEqual(nfsd_usage.kernel_device(HOME), "8:17")
        self.assertEqual(nfsd_usage.address(key("10.0.2.1")), "10.0.2.1")
        self.assertEqual(nfsd_usage.address(0), "")


class Run(unittest.TestCase):
    def test_a_mount_whose_path_the_kernel_escapes(self):
        with tempfile.TemporaryDirectory() as d:
            table = Path(d, "mountinfo")
            table.write_text("40 29 8:17 / /srv/my\\040data rw - xfs /dev/sdb1 rw\n")
            self.assertEqual(nfsd_usage.devices(["/srv/my data"], str(table)), {"8:17": "/srv/my data"})

    def test_the_textfile_holds_the_last_print_then_goes_when_the_program_exits(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d, tail="exit 3")
            seen = []
            real = nfsd_usage.write_textfile

            def keep(path, text, *a):
                seen.append(text)
                real(path, text, *a)

            nfsd_usage.write_textfile = keep
            try:
                self.assertEqual(
                    nfsd_usage.run(h.cfg()), 1, "the program exited: so does this, its unit restarts it"
                )
            finally:
                nfsd_usage.write_textfile = real
            self.assertEqual(len(seen), 2)
            labels = f'client_host="n1",user="{NAME}",mountpoint="/home"'
            self.assertIn(
                f"nfsd_usage_requests_total{{{labels}}} 80", seen[-1], "the totals of the last print"
            )
            self.assertIn(f"nfsd_usage_service_seconds_total{{{labels}}} 4", seen[-1])
            self.assertIn("nfsd_usage_unknown_clients 1", seen[-1])
            self.assertIn("nfsd_usage_up 1", seen[-1])
            self.assertFalse(Path(h.cfg()["textfile"]).exists(), "no frozen counts once it stopped")

    def test_a_bpftrace_that_does_not_start_is_said_in_a_line(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "config.json")
            path.write_text(json.dumps(Host(d).cfg(bpftrace="/none/bpftrace")))
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(nfsd_usage.main([str(path)]), 3)
            self.assertEqual(err.getvalue(), "nfsd-usage: /none/bpftrace: No such file or directory\n")

    def test_a_program_that_stops_printing_is_stopped(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d, prints=1, tail="sleep 60")
            self.assertEqual(nfsd_usage.run(h.cfg(stall_seconds=1)), 1)
            self.assertFalse(Path(h.cfg()["textfile"]).exists())

    def test_once_prints_the_totals_and_writes_no_textfile(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d, prints=2)
            out = Path(d) / "out"
            with open(out, "w") as f:
                stdout, sys.stdout = sys.stdout, f
                try:
                    self.assertEqual(nfsd_usage.run(h.cfg(), once=0), 0)
                finally:
                    sys.stdout = stdout
            got = json.loads(out.read_text())
            self.assertEqual(got["devices"], {"8:17": "/home"})
            self.assertIn(
                {"client_host": "n1", "user": NAME, "mountpoint": "/home", "value": 40},
                got["totals"]["requests"],
            )
            self.assertFalse(Path(h.cfg()["textfile"]).exists())

    def test_a_config_maps_addresses_to_hosts_and_names_mounts(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "c.json"
            path.write_text(json.dumps(Host(d).cfg(mounts=["home"])))
            with self.assertRaises(nfsd_usage.config.ConfigError):
                nfsd_usage.load_config(str(path))
            path.write_text(json.dumps(Host(d).cfg(stall_seconds=0)))
            with self.assertRaisesRegex(nfsd_usage.config.ConfigError, "stall_seconds"):
                nfsd_usage.load_config(str(path))


class Program(unittest.TestCase):
    """The role's program as the kernels take it."""

    def test_a_tracepoint_s_pointer_is_checked_before_its_use(self):
        """6.12 (Rocky Linux 10) and 7.0 (Ubuntu 26.04) load no program that computes with a
        raw tracepoint's pointer it did not check: the service never started there."""
        text = re.sub(r"//.*", "", (ROOT / "roles/nfsd_usage/files/nfsd-usage.bt").read_text())
        probes = re.findall(r"^rawtracepoint:\w+\n\{\n(.*?)^\}", text, re.S | re.M)
        self.assertEqual(len(probes), 2)
        for body in probes:
            read = re.findall(r"^\t(\$\w+) = \(struct \w+ \*\)arg\d;\n", body, re.M)
            self.assertEqual(
                len(read), len(re.findall(r"\*\)arg\d", body)), "each pointer in a variable of its own"
            )
            rest = body.split(";\n", len(read))[-1]
            self.assertTrue(
                rest.startswith("\tif (" + " && ".join(f"{v} != 0" for v in read) + ") {\n"), rest[:60]
            )


if __name__ == "__main__":
    unittest.main()
