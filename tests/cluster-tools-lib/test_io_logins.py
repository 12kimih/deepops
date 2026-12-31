"""cluster_tools.io_logins: a login's processes measured when the I/O rule asks, and the
largest ended: only for a person, on a mount of the rule's, while they still do what the rule
judged, and only where both the request and the host say enforce."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import bot_serve, config, files, fs_usage, io_logins, proc  # noqa: E402

UID = 1003
CFG = {"mounts": ["/data"], "mode": "enforce", "fs_usage": "/etc/fs.json"}
MB = 1_000_000


def process(pid, comm, **more):
    return {"key": f"{pid}:7", "pid": pid, "uid": UID, "slice_uid": UID, "comm": comm, "keep": False,
            "ended": False, **more}  # fmt: skip


class Shed(unittest.TestCase):
    """A person's rsync moves nine tenths of the bytes and find asks nearly every operation of
    metadata; tar runs in a job, bash leads their session, and 99 is gone since."""

    HERE = {
        1: process(1, "rsync"),
        2: process(2, "find"),
        3: None,  # tar, in a job
        4: process(4, "bash", keep=True),
        5: process(5, "cp"),
        99: None,
    }
    ASKED = {1: (54 * MB, 10), 2: (0, 5000), 3: (0, 0), 4: (MB, 5), 5: (5 * MB, 10), 99: (0, 40)}

    def setUp(self):
        self.before = {f"{pid}:7": {} for pid in self.HERE}
        self.fresh()

    def fresh(self):
        """A host that ended nobody yet."""
        kept = tempfile.TemporaryDirectory()
        self.addCleanup(kept.cleanup)
        self.state = kept.name

    def shed(self, request, cfg=None, end=True, asked=None):
        """(the answer, the keys ended) of REQUEST."""
        ended = []
        asked = self.ASKED if asked is None else asked

        def stop(key, uid):
            ended.append((key, uid))
            if isinstance(end, Exception):
                raise end
            return end

        rows = {pid: {"bytes": b, "meta": m} for pid, (b, m) in asked.items()}
        with (
            mock.patch.object(io_logins.accounts, "is_person", lambda uid: uid >= 1000),
            mock.patch.object(fs_usage, "load_config", lambda path: {}),
            mock.patch.object(fs_usage, "by_process", lambda cfg, uid, mount: rows),
            mock.patch.object(io_logins.login_procs, "describe", lambda root, pid: self.HERE[pid]),
            mock.patch.object(io_logins.login_procs, "end", stop),
            mock.patch.object(io_logins.login_procs, "sample", lambda uid, root="/proc": self.before),
        ):
            return io_logins.shed(
                cfg or CFG, *io_logins.parse(request), state=f"{self.state}/ended.json"
            ), ended

    def test_a_request_behind_another_gives_up_while_its_asker_still_waits(self):
        """One that ended a process after its asker was gone would tell nobody of it."""
        measures = 2 * io_logins.SECONDS  # with the probe's start
        self.assertLess(io_logins.WAIT + measures, io_logins.TIMEOUT)
        with (
            files.alone(f"{self.state}/ended.json", "another", 1),
            mock.patch.object(io_logins, "WAIT", 0.1),
            self.assertRaisesRegex(files.StillHeld, "another"),
        ):
            self.shed(f"end {UID} /data bytes 1 1 enforce", {})

    def test_the_largest_by_the_rules_measure_goes_and_no_more_than_was_asked(self):
        answer, ended = self.shed(f"end {UID} /data bytes 0.5 2000000 enforce")
        self.assertEqual(answer["rows"], [{"pid": 1, "comm": "rsync", "part": 0.9, "done": "ended"}])
        self.assertEqual(ended, [("1:7", UID)])
        self.fresh()
        answer, ended = self.shed(f"end {UID} /data meta 0.5 168 enforce")
        self.assertEqual([r["comm"] for r in answer["rows"]], ["find"])
        self.fresh()
        answer, ended = self.shed(f"end {UID} /data bytes 0.95 2000000 enforce")
        self.assertEqual([r["comm"] for r in answer["rows"]], ["rsync"], "cp is no material part of it")

    def test_on_report_here_or_there_nothing_is_ended(self):
        for cfg, mode in ((CFG, "report"), ({**CFG, "mode": "report"}, "enforce")):
            answer, ended = self.shed(f"end {UID} /data bytes 0.5 2000000 {mode}", cfg)
            self.assertEqual((answer["mode"], answer["rows"][0]["done"], ended), ("report", "would", []))

    def test_a_load_that_went_by_itself_ends_nobody(self):
        """The largest process of next to nothing is still the largest."""
        answer, ended = self.shed(f"end {UID} /data bytes 1 5000000 enforce")
        self.assertEqual((answer["rows"], ended), ([], []))
        self.assertIn("they do 2000000 a second now", answer["why"])
        answer, _ = self.shed(f"end {UID} /data bytes 1 5000000 enforce", asked={})
        self.assertEqual(answer["rows"], [])

    def test_a_process_that_began_while_it_was_measured_is_left(self):
        """Its pid may have been another's when the measure began."""
        del self.before["1:7"]
        answer, _ = self.shed(f"end {UID} /data bytes 0.5 2000000 enforce")
        self.assertEqual(answer["rows"], [])

    def test_a_request_made_again_ends_no_second_round(self):
        """A report's run made again, or another report host after a failover."""
        request = f"end {UID} /data bytes 0.5 2000000 enforce"
        self.shed(request.replace("enforce", "report"))
        self.assertEqual(len(self.shed(request)[1]), 1, "a report marks nobody")
        answer, ended = self.shed(request)
        self.assertEqual((answer["rows"], ended), ([], []))
        self.assertIn("a moment ago", answer["why"])
        Path(self.state, "ended.json").write_text(json.dumps({f"{UID} /data": 0}))
        self.assertEqual(len(self.shed(request)[1]), 1, "past the rule's own mean")

    def test_what_could_not_be_ended_or_measured_is_said(self):
        for end, said in ((False, "still there after SIGKILL"), (PermissionError("no"), "not ended: no")):
            answer, _ = self.shed(f"end {UID} /data bytes 0.5 2000000 enforce", end=end)
            self.assertEqual(answer["rows"][0]["done"], said)
        answer, _ = self.shed(f"end {UID} /data bytes 0.5 2 enforce", {**CFG, "fs_usage": ""})
        self.assertTrue(answer["why"].startswith(io_logins.UNMEASURED))

    def test_only_a_person_and_a_mount_of_the_rule(self):
        for request in ("end 0 /data bytes 1 1 enforce", "end 81 /data bytes 1 1 enforce", f"end {UID} /home bytes 1 1 enforce"):  # fmt: skip
            with self.subTest(request), self.assertRaises(bot_serve.Error):
                self.shed(request)

    def test_a_request_of_any_other_form_is_refused(self):
        good = ["end", str(UID), "/data", "bytes", "0.5", "9", "enforce"]
        io_logins.parse(" ".join(good))
        for at, bad in ((0, "kill"), (1, "x"), (3, "all"), (4, "0"), (4, "1.1"), (4, "nan"), (5, "0"), (5, "inf"),
                        (6, "off"), (6, "enforce now")):  # fmt: skip
            with self.subTest(bad=bad), self.assertRaises(bot_serve.Error):
                io_logins.parse(" ".join([*good[:at], bad, *good[at + 1 :]]))


class OnDisk(unittest.TestCase):
    def test_two_samples_of_this_hosts_disk_tell_the_parts(self):
        files = {"keep": False, "on": True}
        samples = [{"1:7": {"pid": 1, "comm": "rsync", "bytes": 0, **files}},
                   {"1:7": {"pid": 1, "comm": "rsync", "bytes": 27 * MB, **files}}]  # fmt: skip
        slices = [10 * MB, 40 * MB]
        with (
            mock.patch.object(io_logins.login_procs, "devices", lambda mount: (2065, "8:16")),
            mock.patch.object(io_logins.login_procs, "sample", lambda uid, device=None: samples.pop(0)),
            mock.patch.object(io_logins.login_procs, "slice_bytes", lambda uid, disk=None: slices.pop(0)),
        ):
            rows, does = io_logins.on_disk(UID, "/data", sleep=lambda s: None)
        self.assertEqual([(r["comm"], r["part"]) for r in rows], [("rsync", 0.9)])
        self.assertEqual(does, 30 * MB / io_logins.SECONDS)

    def test_an_unread_figure_measures_nothing(self):
        with (
            mock.patch.object(io_logins.login_procs, "devices", lambda mount: (2065, "8:16")),
            mock.patch.object(io_logins.login_procs, "sample", lambda uid, device=None: {}),
            mock.patch.object(io_logins.login_procs, "slice_bytes", lambda uid, disk=None: None),
            self.assertRaises(OSError),
        ):
            io_logins.on_disk(UID, "/data", sleep=lambda s: None)


class ByProcess(unittest.TestCase):
    """The probe by process: a stand-in bpftrace that prints what the program prints."""

    def test_one_persons_processes_on_one_filesystem(self):
        dev = 50  # 0:50
        with tempfile.TemporaryDirectory() as d:
            said = Path(d, "said")
            said.write_text(f"@ops[11, {dev}, 1]: 4\n@ops[11, {dev}, 5]: 7\n@ops[12, {dev}, 7]: 2\n@ops[12, 99, 7]: 9\n"
                            f"@bytes[11, {dev}, 1]: 100\n@bytes[11, {dev}, 2]: 50\nfs-usage end 1\n")  # fmt: skip
            tool = Path(d, "bpftrace")
            tool.write_text(f'#!/bin/sh\necho "$@" >{d}/argv\ncat {said}\nexec sleep 60\n')
            tool.chmod(0o755)
            table = Path(d, "mountinfo")
            table.write_text("40 1 0:50 / /data rw - gpfs data rw\n")
            cfg = {"bpftrace": str(tool), "program": "/p.bt", "filesystems": ["nfs", "nfs4", "gpfs"],
                   "mountinfo": str(table), "cgroup_root": d}  # fmt: skip
            self.assertEqual(fs_usage.by_process(cfg, UID, "/data"),
                             {11: {"bytes": 150, "meta": 7}, 12: {"bytes": 0, "meta": 2}})  # fmt: skip
            words = Path(d, "argv").read_text().split()
            self.assertEqual(len(words[words.index("/p.bt") + 1 :]), 8, "$8 is the person's uid")
            self.assertEqual(words[-1], str(UID))
            tool.write_text("#!/bin/sh\nexit 1\n")
            with self.assertRaises(OSError):
                fs_usage.by_process(cfg, UID, "/data")


class Ask(unittest.TestCase):
    WAY = {"argv": ["/io-logins", "/c", "serve"], "hosts": {"here": "", "l2": "10.0.0.5"}, "key": "/k", "user": "bot",
           "known_hosts": "/h"}  # fmt: skip

    def ask(self, host, stdout='{"rows": []}', code=0, stderr=""):
        calls = []

        def run(argv, **kw):
            calls.append((argv, kw.get("env")))
            return mock.Mock(returncode=code, stdout=stdout, stderr=stderr)

        with mock.patch.object(proc, "run", run), mock.patch.object(io_logins.pwd, "getpwnam", lambda u: mock.Mock(pw_uid=UID)):  # fmt: skip
            answer = io_logins.ask(self.WAY, host, "carol", "/data", "bytes", 0.51234, 5e6, "enforce")
        return answer, calls[0]

    def test_here_the_command_and_elsewhere_the_same_request_over_the_key(self):
        request = f"end {UID} /data bytes 0.5123 5000000.0 enforce"
        io_logins.parse(request)
        _, (argv, env) = self.ask("here")
        self.assertEqual((argv, env["SSH_ORIGINAL_COMMAND"]), (self.WAY["argv"], request))
        _, (argv, env) = self.ask("l2")
        self.assertEqual((argv[0], argv[-2:], env), ("ssh", ["bot@10.0.0.5", f"io-logins {request}"], None))

    def test_no_answer_is_an_error_that_says_which_host(self):
        for kw in ({"code": 2, "stderr": "x\nio-logins: no\n"}, {"stdout": "[]"}, {"stdout": "oops"}):
            with self.subTest(kw=kw), self.assertRaises((OSError, ValueError)):
                self.ask("l2", **kw)
        with self.assertRaises(ValueError):
            io_logins.ask(self.WAY, "l9", "carol", "/data", "bytes", 1, 1, "enforce")


class Command(unittest.TestCase):
    def test_its_config_is_checked_and_a_refused_request_is_one_line(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "c.json")
            for bad in ({**CFG, "mode": "off"}, {**CFG, "mounts": ["data"]}, {"mounts": []}, {**CFG, "x": 1}):
                with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                    io_logins.checked(bad, "c.json")
            path.write_text(json.dumps({"io_logins": CFG}))
            err = io.StringIO()
            with (
                mock.patch.dict(os.environ, SSH_ORIGINAL_COMMAND="rm -rf /"),
                contextlib.redirect_stderr(err),
            ):
                self.assertEqual(io_logins.main([str(path), "serve"]), 2)
            self.assertEqual(err.getvalue(), "io-logins: not a request this key may make: 'rm -rf /'\n")
            path.write_text("{}")  # a host nobody logs in to
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(io_logins.main([str(path), "serve"]), 2)


if __name__ == "__main__":
    unittest.main()
