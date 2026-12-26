"""cluster_tools.bmc_reachability: RMCP presence pings to each BMC, answered by a fake BMC
on the loopback network (documentation and loopback addresses only)."""

import json
import socket
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import bmc_reachability as br  # noqa: E402
from cluster_tools import config  # noqa: E402


def pong(ping, iana=br.ASF_IANA, kind=br.PONG):
    """A presence pong for PING as a BMC sends it (ipmitool lanplus.c ipmi_handle_pong)."""
    tag = ping[9]
    return struct.pack(">BBBBIBBBB", 0x06, 0, 0xFF, 0x06, iana, kind, tag, 0, 0x10) + bytes(16)


class FakeBmc(threading.Thread):
    """Answers every ping on ADDRESS (127.0.0.1), once WRONG pongs (another type) went first."""

    def __init__(self, wrong=0, address="127.0.0.1", port=0):
        super().__init__(daemon=True)
        self.sock = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((address, port))
        self.sock.settimeout(5)
        self.port, self.wrong, self.pings = self.sock.getsockname()[1], wrong, []

    def run(self):
        try:
            while True:
                data, peer = self.sock.recvfrom(512)
                self.pings.append(data)
                if self.wrong:
                    self.wrong -= 1
                    self.sock.sendto(pong(data, kind=br.PING), peer)
                self.sock.sendto(pong(data), peer)
        except OSError:
            pass


class Packets(unittest.TestCase):
    def test_the_ping_is_ipmitools(self):
        # rmcp ver 0x06, res 0, seq 0xff, class 0x06; asf iana 0x000011be, type 0x80, tag, res, len 0
        self.assertEqual(br.ping_packet(7).hex(), "0600ff06000011be80070000")

    def test_only_a_pong_has_a_tag(self):
        ping = br.ping_packet(9)
        self.assertEqual(br.pong_tag(pong(ping)), 9)
        self.assertIsNone(br.pong_tag(ping))
        self.assertIsNone(br.pong_tag(b"\x06\x00"))

    def test_a_pong_with_its_iana_in_the_other_byte_order(self):
        # As a healthy BMC sent it (2026-12-08).
        sent = bytes.fromhex("0600ff06be11000040010010be110000000000008100000000000000")
        self.assertEqual(br.pong_tag(sent), 1)


class Probe(unittest.TestCase):
    def test_an_answering_bmc_and_a_silent_one(self):
        bmc = FakeBmc(wrong=1)
        bmc.start()
        try:
            # 127.0.0.2 is on loopback too, but nothing listens on that port there.
            got = br.probe(
                {"node-a": "127.0.0.1", "node-b": "127.0.0.2"}, timeout=0.3, attempts=2, port=bmc.port
            )
        finally:
            bmc.sock.close()
        self.assertEqual(got, {"node-a": True, "node-b": False})
        self.assertEqual(len(bmc.pings), 1)  # answered at the first round: not pinged again

    @unittest.skipUnless(socket.has_ipv6, "no IPv6 on this host")
    def test_an_ipv6_bmc_beside_an_ipv4_one(self):
        """An AF_INET socket cannot send to an IPv6 address: every IPv6 BMC read as down."""
        try:
            six = FakeBmc(address="::1")
        except OSError:
            self.skipTest("no IPv6 loopback")
        four = FakeBmc(port=six.port)
        for bmc in (six, four):
            bmc.start()
        try:
            got = br.probe({"node-a": "::1", "node-b": "127.0.0.1"}, timeout=0.3, attempts=2, port=six.port)
        finally:
            six.sock.close()
            four.sock.close()
        self.assertEqual(got, {"node-a": True, "node-b": True})

    def test_textfile(self):
        text = br.textfile(
            {"node-a": "192.0.2.11", "node-b": "192.0.2.12"}, {"node-a": True, "node-b": False}, now=100
        )
        self.assertIn('bmc_reachability_up{target="node-a",address="192.0.2.11"} 1', text)
        self.assertIn('bmc_reachability_up{target="node-b",address="192.0.2.12"} 0', text)
        self.assertIn("bmc_reachability_last_success_timestamp_seconds{} 100", text)


class Config(unittest.TestCase):
    def write(self, cfg):
        f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump(cfg, f)
        f.close()
        self.addCleanup(Path(f.name).unlink)
        return f.name

    def test_good(self):
        cfg = br.load_config(self.write({"targets": {"node-a": "192.0.2.11"}, "attempts": 2}))
        self.assertEqual(cfg["targets"], {"node-a": "192.0.2.11"})

    def test_not_an_address(self):
        for address in ("bmc-a", "", True, 5, None, ["192.0.2.11"]):
            with self.subTest(address=address), self.assertRaisesRegex(config.ConfigError, "node-a"):
                br.load_config(self.write({"targets": {"node-a": address}}))

    def test_no_attempts(self):
        with self.assertRaisesRegex(config.ConfigError, "attempts"):
            br.load_config(self.write({"targets": {}, "attempts": 0}))


if __name__ == "__main__":
    unittest.main()
