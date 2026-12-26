"""cluster_tools.node_recovery: which node is power-cycled, which is left alone and why,
the cap and the hold, and what is written. Slurm, the probes and the BMC are stand-ins."""

import errno
import json
import os
import sys
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import config  # noqa: E402
from cluster_tools import node_recovery as nr  # noqa: E402

NOW = 1_800_000_000
QUIET = lambda *_: None  # noqa: E731
BMC = {"address": "192.0.2.1", "user": "ADMIN", "password": "pw"}
CFG = {"mode": "enforce", "after_seconds": 600, "cooldown_seconds": 1800, "max_cycles": 3,
       "window_seconds": 86400, "max_nodes": 2, "ssh_port": 22, "cipher_suite": 3, "slurm_user": "slurm",
       "targets": {f"n{i}": dict(BMC) for i in range(1, 6)}}  # fmt: skip


def node(name, *flags, reason="", by=""):
    return {
        "name": name,
        "state": ["DOWN", *flags],
        "reason": reason,
        "reason_set_by_user": by,
        "address": name,
    }


def gone(name, *flags, **kw):
    return node(name, "NOT_RESPONDING", *flags, **kw)


def probe(alive=False, power=True):
    calls = []

    def p(name, n):
        calls.append(name)
        return alive, power, "Chassis Power is on" if power else "Chassis Power is off"

    p.calls = calls
    return p


def kept_since(*names, since=NOW - 3600, **extra):
    return {
        n: {
            "since": since,
            "silent": since,
            "cycles": [],
            "total": 0,
            "last": 0,
            "unpowered": 0,
            "status": "",
            **extra,
        }
        for n in names
    }


class Looking(unittest.TestCase):
    def test_a_node_is_due_only_past_the_threshold(self):
        kept = {}
        found = nr.look([gone("n1")], kept, CFG, NOW, probe(), QUIET)
        self.assertEqual(found, {})
        self.assertEqual(kept["n1"]["since"], NOW)
        found = nr.look([gone("n1")], kept, CFG, NOW + 600, probe(), QUIET)
        self.assertEqual(found, {"n1": "silent"})

    def test_a_node_is_due_only_when_every_run_for_five_minutes_found_it_silent(self):
        """One run that heard nothing cycled a node that lost a packet or was slow for a moment."""
        kept, minutes = kept_since("n1", silent=None), []
        for minute, alive in enumerate((False, False, True, *[False] * 6)):
            found = nr.look([gone("n1")], kept, CFG, NOW + 60 * minute, probe(alive=alive), QUIET)
            minutes.append(found["n1"])
        self.assertEqual(minutes, ["silent", "silent", "answers", *["silent"] * 5, "due"])
        for alive, power in ((None, None), (False, None), (False, False)):
            with self.subTest(alive=alive, power=power):
                kept = kept_since("n1")
                nr.look([gone("n1")], kept, CFG, NOW, probe(alive, power), QUIET)
                self.assertIsNone(kept["n1"]["silent"])

    def test_a_registration_of_slurmd_starts_the_count_anew(self):
        """Slurm keeps a node NOT_RESPONDING that registered a moment ago and fell silent again."""
        for key in ("boot_time", "slurmd_start_time"):
            at = {"set": True, "infinite": False, "number": NOW - 100}
            p, kept = probe(), kept_since("n1")
            with self.subTest(key=key):
                self.assertEqual(nr.look([{**gone("n1"), key: at}], kept, CFG, NOW, p, QUIET), {})
                self.assertEqual((kept["n1"]["since"], p.calls), (NOW - 100, []))
        for at in ({"set": False, "number": 0}, {"set": True, "number": NOW + 9}, {"set": True, "number": 5}):
            with self.subTest(at=at):
                n = {**gone("n1"), "boot_time": at}
                self.assertEqual(nr.look([n], kept_since("n1"), CFG, NOW, probe(), QUIET), {"n1": "due"})

    def test_silent_nodes_are_asked_at_once(self):
        """Asked in turn, some seventeen nodes that are gone with their BMCs outlasted the unit's
        ten minutes: the run was killed, and nothing was published of a cluster that was down."""
        names = [f"n{i}" for i in range(nr.WORKERS)]
        cfg = {**CFG, "targets": {n: dict(BMC) for n in names}}
        together = threading.Barrier(nr.WORKERS)

        def p(name, n):
            together.wait(timeout=10)  # fails unless all of them are asked meanwhile
            return False, None, "no answer"

        found = nr.look([gone(n) for n in names], kept_since(*names), cfg, NOW, p, QUIET)
        self.assertEqual(found, dict.fromkeys(names, "bmc_error"))

    def test_a_run_ends_within_its_units_time(self):
        cfg = {**CFG, "targets": {f"n{i}": dict(BMC) for i in range(2)}}
        times = iter((0, nr.ASK_SECONDS - 1, nr.ASK_SECONDS))
        p, said = probe(), []
        with mock.patch.object(nr, "WORKERS", 1):
            found = nr.look([gone("n0"), gone("n1")], kept_since("n0", "n1"), cfg, NOW, p, said.append,
                            clock=lambda: next(times))  # fmt: skip
        self.assertEqual((found, p.calls), ({"n0": "due", "n1": "unasked"}, ["n0"]))
        self.assertIn("too many nodes", said[0])
        unit = (ROOT / "roles/node_recovery/templates/node-recovery.service.j2").read_text()
        self.assertIn("TimeoutStartSec=10min", unit)
        last = nr.PING_SECONDS + 3 + 3 * nr.TCP_SECONDS + nr.BMC_SECONDS
        # And those it cycles: setting each DOWN and asking its BMC.
        defaults = yaml.safe_load((ROOT / "roles/node_recovery/defaults/main.yml").read_text())
        cycles = defaults["node_recovery_max_nodes"] * (nr.slurm.TIMEOUT + nr.BMC_SECONDS)
        self.assertLess(nr.STATE_WAIT + nr.slurm.TIMEOUT + nr.ASK_SECONDS + last + cycles, 600)

    def test_a_node_that_responds_again_is_forgotten(self):
        kept = kept_since("n1")
        self.assertEqual(nr.look([node("n1")], kept, CFG, NOW, probe(), QUIET), {})
        self.assertIsNone(kept["n1"]["since"])

    def test_a_node_without_a_bmc_is_not_looked_at(self):
        self.assertEqual(nr.look([gone("other")], {}, CFG, NOW, probe(), QUIET), {})

    def test_a_node_whose_power_returned_is_left_to_boot(self):
        """After a power cut the node's BMC answers again minutes before its operating
        system, which first checks its file systems: cycled then, it is cut in the middle."""
        kept = kept_since("n1", since=NOW - 7200)
        for power, status in ((None, "bmc_error"), (False, "off")):
            self.assertEqual(nr.look([gone("n1")], kept, CFG, NOW, probe(power=power), QUIET), {"n1": status})
        for later, status in ((1400, "cooldown"), (1799, "cooldown"), (1800, "due")):
            self.assertEqual(nr.look([gone("n1")], kept, CFG, NOW + later, probe(), QUIET), {"n1": status})

    def test_a_plan_or_a_person_holds_the_node_without_asking_it(self):
        nodes = [gone("n1", "MAINTENANCE"), gone("n2", "REBOOT_ISSUED"), gone("n3", "POWERED_DOWN"),
                 gone("n4", reason="BIOS update", by="root"), gone("n5", reason="NHC: gpu missing", by="root")]  # fmt: skip
        p = probe()
        found = nr.look(nodes, kept_since(*[n["name"] for n in nodes]), CFG, NOW, p)
        self.assertEqual(
            found, {"n1": "planned", "n2": "planned", "n3": "planned", "n4": "person", "n5": "person"}
        )
        self.assertEqual(p.calls, [])

    def test_slurms_own_reason_and_its_own_do_not_hold(self):
        nodes = [gone("n1", reason="Not responding", by="slurm"),
                 gone("n2", reason="node-recovery: power cycle: not responding 10 min", by="root")]  # fmt: skip
        self.assertEqual(
            nr.look(nodes, kept_since("n1", "n2"), CFG, NOW, probe(), QUIET), {"n1": "due", "n2": "due"}
        )

    def test_a_persons_reason_slurm_added_to_still_holds(self):
        # slurmctld adds " : Not responding" to a reason already set and records itself
        # as its setter: the node in its BIOS is still the person's.
        nodes = [gone("n1", "DRAIN", reason="in BIOS setup : Not responding", by="slurm"),
                 gone("n2", reason="node-recovery: power cycle: no answer : Not responding", by="slurm")]  # fmt: skip
        self.assertEqual(
            nr.look(nodes, kept_since("n1", "n2"), CFG, NOW, probe(), QUIET), {"n1": "person", "n2": "due"}
        )

    def test_a_node_that_answers_is_never_cycled(self):
        self.assertEqual(
            nr.look([gone("n1")], kept_since("n1"), CFG, NOW, probe(alive=True), QUIET), {"n1": "answers"}
        )

    def test_power_off_and_an_unreadable_bmc_are_not_cycled(self):
        self.assertEqual(
            nr.look([gone("n1")], kept_since("n1"), CFG, NOW, probe(power=False), QUIET), {"n1": "off"}
        )
        self.assertEqual(
            nr.look([gone("n1")], kept_since("n1"), CFG, NOW, probe(power=None), QUIET), {"n1": "bmc_error"}
        )

    def test_a_node_booting_after_its_cycle_is_left_to_boot(self):
        p = probe()
        kept = kept_since("n1", last=NOW - 600, cycles=[NOW - 600])
        self.assertEqual(nr.look([gone("n1")], kept, CFG, NOW, p), {"n1": "cooldown"})
        self.assertEqual(p.calls, [])

    def test_the_cap_counts_the_cycles_within_the_window(self):
        cycles = [NOW - 80000, NOW - 40000, NOW - 2000]
        fresh = kept_since("n1", last=NOW - 2000, cycles=cycles, silent=None)
        self.assertEqual(nr.look([gone("n1")], fresh, CFG, NOW, probe(), QUIET), {"n1": "silent"})
        kept = kept_since("n1", last=NOW - 2000, cycles=cycles)
        self.assertEqual(nr.look([gone("n1")], kept, CFG, NOW, probe(), QUIET), {"n1": "capped"})
        kept = kept_since("n1", last=NOW - 2000, cycles=[NOW - 90000, *cycles[1:]])
        self.assertEqual(nr.look([gone("n1")], kept, CFG, NOW, probe(), QUIET), {"n1": "due"})

    def test_a_node_left_for_a_person_stays_so_after_the_window(self):
        reason = nr.CAPPED + "3 power cycles within 24 h"
        found = nr.look([gone("n1", reason=reason, by="root")], kept_since("n1"), CFG, NOW, probe(), QUIET)
        self.assertEqual(found, {"n1": "capped"})

    def test_more_nodes_gone_at_once_than_max_nodes_holds_them_all(self):
        nodes = [gone(f"n{i}") for i in range(1, 4)]
        found = nr.look(nodes, kept_since("n1", "n2", "n3"), CFG, NOW, probe(), QUIET)
        self.assertEqual(found, {"n1": "held", "n2": "held", "n3": "held"})


class Acting(unittest.TestCase):
    def setUp(self):
        self.downs, self.cycles = [], []

    def down(self, name, reason):
        self.downs.append((name, reason))

    def bmc(self, ok=True):
        def call(target, cfg, action):
            self.cycles.append(action)
            return ok, "Chassis Power Control: Cycle"

        return call

    def test_enforce_sets_it_down_with_a_reason_then_cycles(self):
        kept = kept_since("n1", since=NOW - 900)
        found = {"n1": "due"}
        nr.act(found, [gone("n1")], kept, CFG, NOW, log=lambda *_: None, bmc_call=self.bmc(), down=self.down)
        self.assertEqual(found, {"n1": "cycled"})
        self.assertEqual(self.downs, [("n1", "node-recovery: power cycle: not responding 15 min, no answer")])
        self.assertEqual(self.cycles, ["cycle"])
        self.assertEqual((kept["n1"]["total"], kept["n1"]["last"], kept["n1"]["cycles"]), (1, NOW, [NOW]))

    def test_report_and_a_dry_run_cycle_nothing(self):
        for cfg, dry in (({**CFG, "mode": "report"}, False), (CFG, True)):
            found = {"n1": "due"}
            nr.act(found, [gone("n1")], kept_since("n1"), cfg, NOW, dry, log=lambda *_: None,
                   bmc_call=self.bmc(), down=self.down)  # fmt: skip
            self.assertEqual(found, {"n1": "would_cycle"})
        self.assertEqual((self.downs, self.cycles), ([], []))

    def test_a_cycle_that_cannot_be_kept_is_not_done(self):
        def full():
            raise OSError(28, "No space left on device")

        with self.assertRaises(OSError):
            nr.act({"n1": "due"}, [gone("n1")], kept_since("n1"), CFG, NOW, log=QUIET, bmc_call=self.bmc(),
                   down=self.down, save=full)  # fmt: skip
        self.assertEqual((self.downs, self.cycles), ([], []))

    def test_the_cycle_is_kept_before_the_bmc_is_asked(self):
        kept, order = kept_since("n1"), []

        def call(target, cfg, action):
            order.append("bmc")
            return True, ""

        nr.act({"n1": "due"}, [gone("n1")], kept, CFG, NOW, log=QUIET, bmc_call=call, down=self.down,
               save=lambda: order.append(list(kept["n1"]["cycles"])))  # fmt: skip
        self.assertEqual(order, [[NOW], "bmc"])

    def test_a_cycle_its_bmc_did_not_confirm_starts_the_cooldown(self):
        kept = kept_since("n1")
        nr.act(
            {"n1": "due"}, [gone("n1")], kept, CFG, NOW, log=QUIET, bmc_call=self.bmc(False), down=self.down
        )
        self.assertEqual(nr.look([gone("n1")], kept, CFG, NOW + 60, probe(), QUIET), {"n1": "cooldown"})

    def test_a_node_not_set_down_was_not_tried(self):
        def refuse(name, reason):
            raise nr.slurm.Error("no controller")

        kept = kept_since("n1")
        nr.act({"n1": "due"}, [gone("n1")], kept, CFG, NOW, log=QUIET, bmc_call=self.bmc(), down=refuse)
        self.assertEqual((kept["n1"]["cycles"], kept["n1"]["last"], self.cycles), ([], 0, []))

    def test_a_refused_cycle_is_a_bmc_error_and_not_counted(self):
        kept, found = kept_since("n1"), {"n1": "due"}
        nr.act(
            found, [gone("n1")], kept, CFG, NOW, log=lambda *_: None, bmc_call=self.bmc(False), down=self.down
        )
        self.assertEqual((found, kept["n1"]["total"]), ({"n1": "bmc_error"}, 0))

    def test_a_capped_node_gets_its_reason_once(self):
        found = {"n1": "capped"}
        nr.act(
            found,
            [gone("n1")],
            kept_since("n1"),
            CFG,
            NOW,
            log=lambda *_: None,
            bmc_call=self.bmc(),
            down=self.down,
        )
        self.assertEqual(self.downs, [("n1", nr.CAPPED + "3 power cycles within 24 h")])
        nr.act({"n1": "capped"}, [gone("n1", reason=self.downs[0][1])], kept_since("n1"), CFG, NOW,
               log=lambda *_: None, bmc_call=self.bmc(), down=self.down)  # fmt: skip
        self.assertEqual(len(self.downs), 1)
        self.assertEqual(self.cycles, [])


class Probes(unittest.TestCase):
    def test_power_words(self):
        self.assertTrue(nr.power_on("Chassis Power is on"))
        self.assertFalse(nr.power_on("Chassis Power is off"))
        self.assertIsNone(nr.power_on("Error: Unable to establish IPMI v2 / RMCP+ session"))

    def test_the_password_goes_in_the_environment_never_the_command_line(self):
        seen = {}

        def run(argv, timeout, env):
            seen.update(argv=argv, env=env)
            return 0, "Chassis Power is on", ""

        os.environ["IPMITOOL_PASSWORD"] = "other"
        try:
            ok, text = nr.bmc(BMC, CFG, "status", run=run)
        finally:
            del os.environ["IPMITOOL_PASSWORD"]
        self.assertTrue(ok)
        self.assertNotIn("pw", seen["argv"])
        self.assertEqual(seen["env"]["IPMI_PASSWORD"], "pw")
        self.assertNotIn("IPMITOOL_PASSWORD", seen["env"])
        self.assertEqual(seen["argv"][-4:], ["-E", "chassis", "power", "status"])

    def pinged(self, code, out="", err=""):
        return nr.pinged("n1", run=lambda *a, **k: (code, out, err))

    def test_what_comes_back_to_a_ping(self):
        begin = "PING n1 (192.0.2.7) 56(84) bytes of data."
        self.assertEqual(self.pinged(0), (True, ""))
        self.assertEqual(self.pinged(1, begin), (False, ""))
        nobody = f"{begin}\nFrom 192.0.2.1 icmp_seq=1 Destination Host Unreachable"
        self.assertEqual(self.pinged(1, nobody), (False, nr.NOWHERE))
        for words in ("Destination Host Prohibited", "Destination Host Unreachable", "Packet filtered"):
            with self.subTest("the node's own firewall", words=words):
                self.assertEqual(self.pinged(1, f"{begin}\nFrom 192.0.2.7 icmp_seq=1 {words}"), (True, ""))
        for words in ("Packet filtered", "Destination Net Unreachable", "Time to live exceeded"):
            with self.subTest("the network", words=words):
                got = self.pinged(1, f"{begin}\nFrom 192.0.2.1 icmp_seq=1 {words}")
                self.assertEqual(got, (None, f"ping: 192.0.2.1: {words}"))
        six = "PING n1(n1 (2001:db8::7)) 56 data bytes\nFrom 2001:db8::7 icmp_seq=1 Destination unreachable: Port unreachable"
        self.assertEqual(self.pinged(1, six), (True, ""))

    def test_a_ping_that_could_not_ask_is_no_silence(self):
        """No ping here, no route, a name nobody knows, a firewall here: with its SSH port closed
        to this host a live node looked dead, and was cycled."""
        for code, said in ((127, "command not found: ping"), (126, "ping: Permission denied"),
                           (2, "ping: n1: Name or service not known"), (124, "timeout after 5s"), (2, ""),
                           (1, "ping: sendmsg: Operation not permitted")):  # fmt: skip
            with self.subTest(code=code, said=said):
                self.assertEqual(self.pinged(code, err=said), (None, said or f"ping ended with {code}"))

    def knocked(self, failure, address="192.0.2.7"):
        def connect(place, timeout):
            raise failure

        return nr.knocked(address, 22, connect=connect)

    def test_a_connection_refused_is_a_sign_of_life(self):
        """A node whose sshd was down, or refused more connections, and that let no ping through
        was dead for node_recovery, and was power-cycled with its jobs."""
        with socket.create_server(("127.0.0.1", 0)) as taking:
            port = taking.getsockname()[1]
            self.assertEqual(nr.knocked("127.0.0.1", port), (True, ""))
        self.assertEqual(nr.knocked("127.0.0.1", port), (True, ""), "nobody listens there any more")
        self.assertEqual(self.knocked(OSError(errno.ECONNRESET, "reset")), (True, ""))

    def test_only_what_gets_no_answer_is_silent(self):
        self.assertEqual(self.knocked(socket.timeout("timed out")), (False, ""))
        self.assertEqual(self.knocked(OSError(errno.ETIMEDOUT, "x")), (False, ""))
        self.assertEqual(self.knocked(OSError(errno.EHOSTUNREACH, "x")), (False, nr.NOWHERE))
        for code in (errno.ENETUNREACH, errno.EPERM, errno.EMFILE):
            with self.subTest(code=code):
                self.assertEqual(self.knocked(OSError(code, "no")), (None, f"port 22: [Errno {code}] no"))
        for name in ("", "a" * 64, "no-such-host.invalid"):
            with self.subTest(name=name), mock.patch.object(
                nr.socket, "getaddrinfo", side_effect=socket.gaierror(-2, "unknown") if name else UnicodeError("no")
            ):  # fmt: skip
                self.assertIsNone(self.knocked(None, name)[0])

    def test_each_address_of_a_name_is_tried(self):
        both = [(0, 0, 0, "", (place, 22)) for place in ("192.0.2.7", "2001:db8::7")]
        for alive in ("192.0.2.7", "2001:db8::7"):

            def connect(place, timeout, alive=alive):
                raise (
                    ConnectionRefusedError(errno.ECONNREFUSED, "x") if place[0] == alive else socket.timeout()
                )

            with self.subTest(alive=alive), mock.patch.object(nr.socket, "getaddrinfo", return_value=both):
                self.assertEqual(nr.knocked("n1", 22, connect=connect), (True, ""))

    def test_one_sign_of_life_is_enough_and_silence_takes_every_way(self):
        def answers(ping, *ports):
            said = iter(ports)
            return nr.answers("n1", range(len(ports)), ping=lambda a: ping, knock=lambda a, p: next(said))

        silent, alive, unasked = (False, ""), (True, ""), (None, "no route")
        nobody = (False, nr.NOWHERE)
        self.assertEqual(answers(silent, silent, silent, silent), silent)
        self.assertEqual(answers(nobody, nobody, silent), silent)
        for ways in ((alive, silent), (silent, silent, alive), (unasked, alive), (silent, unasked, alive)):
            with self.subTest(ways=ways):
                self.assertEqual(answers(*ways), alive)
        self.assertEqual(answers(unasked, silent), unasked)
        self.assertEqual(answers(silent, silent, unasked), unasked)
        # A firewall's no arrives as the same error as an address nobody has.
        self.assertEqual(answers(silent, nobody)[0], None)

    def test_a_node_is_asked_on_its_ssh_slurmds_and_exporters_port(self):
        asked = []

        def answers(address, ports):
            asked.append((address, ports))
            return True, ""

        with mock.patch.object(nr, "answers", answers):
            nr.probe_with({**CFG, "exporter_port": 9100})("n1", {"address": "a1", "port": 6818})
            nr.probe_with(CFG)("n1", {})
        self.assertEqual(asked, [("a1", [22, 6818, 9100]), ("n1", [22])])

    def test_a_node_that_could_not_be_asked_is_left_alone_and_its_bmc_too(self):
        with (
            mock.patch.object(nr, "answers", lambda *a: (None, "no ping")),
            mock.patch.object(nr, "bmc") as bmc,
        ):
            said, kept = [], kept_since("n1")
            found = nr.look([gone("n1")], kept, CFG, NOW, nr.probe_with(CFG), said.append)
        self.assertEqual((found, bmc.called), ({"n1": "unasked"}, False))
        self.assertEqual(kept["n1"]["unpowered"], 0, "nothing was learned of its power")
        self.assertIn("could not be asked whether it is alive: no ping", said[0])


class Files(unittest.TestCase):
    def test_config_is_checked_and_state_and_metrics_are_written(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = {**CFG, "textfile": f"{d}/nr.prom", "state_file": f"{d}/s/state.json"}
            Path(f"{d}/c.json").write_text(json.dumps(cfg))
            self.assertEqual(nr.load_config(f"{d}/c.json")["mode"], "enforce")
            Path(f"{d}/bad.json").write_text(json.dumps({**cfg, "targets": {"n1": {"address": "a"}}}))
            with self.assertRaises(config.ConfigError):
                nr.load_config(f"{d}/bad.json")
            for port in (0, -1, 65536):
                Path(f"{d}/port.json").write_text(json.dumps({**cfg, "ssh_port": port}))
                with self.subTest(port=port), self.assertRaisesRegex(config.ConfigError, "ssh_port"):
                    nr.load_config(f"{d}/port.json")
            kept = kept_since(
                "n1", cycles=[NOW - 90000, NOW - 100], total=4, last=NOW - 100, status="cooldown"
            )
            nr.keep(cfg, kept, NOW)
            state = nr.read_state(cfg["state_file"])["nodes"]["n1"]
            self.assertEqual((state["cycles"], state["total"]), ([NOW - 100], 4))
            text = Path(cfg["textfile"]).read_text()
            self.assertIn('node_recovery_status{node="n1",status="cooldown"} 1', text)
            self.assertIn('node_recovery_cycles_total{node="n1"} 4', text)
            self.assertIn('node_recovery_window_cycles{node="n1"} 1', text)
            self.assertEqual(os.stat(cfg["state_file"]).st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
