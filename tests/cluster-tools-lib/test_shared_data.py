"""cluster_tools.shared_data: public https sources only (every redirect too), a download
kept as published within what was asked and the budget (downloads still running
count), checked by its sha256, started as the writer; the ledger records it and the uses
people report; the usage is the budget's project series."""

import fcntl
import hashlib
import http.client
import io
import json
import os
import signal
import socket
import ssl
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import bot_serve, prom, shared_data  # noqa: E402

DAY = 86400
PUBLIC = "93.184.215.14"  # a global address (any would do: the resolver is faked)


def resolver(table):
    def resolve(host, port, proto=0):
        return [(2, 1, 6, "", (a, port)) for a in table.get(host, [PUBLIC])]

    return resolve


class Page(io.BytesIO):
    def __init__(self, body, url):
        super().__init__(body)
        self.url = url

    def geturl(self):
        return self.url


class SharedData(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.join(tmp.name, "shared")
        for kind in ("datasets", "models"):
            os.makedirs(os.path.join(self.root, kind))
        self.cfg = {"root": self.root, "kinds": ["datasets", "models"], "writer": "shared",
                    "budget": 10 << 20, "warn_fraction": 0.9, "ledger": os.path.join(tmp.name, "ledger.json"),
                    "hosts": [], "command": "/usr/local/sbin/cluster-shared-data", "config": "/etc/c.json",
                    "project": "shared-data", "usage_metrics": True,
                    "textfile": os.path.join(tmp.name, "prom", "shared-data.prom"), "textfile_kept": ""}  # fmt: skip
        self.started = []
        self.resolve = resolver({"intra.example": ["10.1.2.3"], "dual.example": [PUBLIC, "127.0.0.1"]})

    def fetch(self, name, size=1 << 20, sha="-", url="https://data.example/set.tar"):
        return shared_data.fetch(self.cfg, "datasets", name, url, sha, str(size), "alice", 1000,
                                 start=self.started.append, resolve=self.resolve)  # fmt: skip

    def test_only_public_https_sources(self):
        ok = shared_data.public_url("https://data.example/a.tar", (), self.resolve)
        self.assertEqual(ok, "https://data.example/a.tar")
        for url in ("http://data.example/a.tar", "file:///etc/shadow", "https://u:p@data.example/a",
                    "https://intra.example/a", "https://dual.example/a", "ftp://data.example/a"):  # fmt: skip
            with self.subTest(url), self.assertRaises(shared_data.Error):
                shared_data.public_url(url, (), self.resolve)
        hosts = ("huggingface.co",)
        shared_data.public_url("https://cdn.huggingface.co/x", hosts, self.resolve)
        with self.assertRaises(shared_data.Error):
            shared_data.public_url("https://huggingface.co.evil.example/x", hosts, self.resolve)

    def test_an_address_that_stands_for_another_is_judged_as_that_one(self):
        """A NAT64 gateway, a mapped and a 6to4 address lead to the IPv4 address inside: a
        private host behind one was taken for a public one."""
        for address, public in (
            ("93.184.215.14", True), ("10.1.2.3", False), ("192.0.0.9", True), ("100.64.0.1", False),
            ("224.0.0.251", False), ("ff0e::1", False), ("2606:4700::1111", True), ("fe80::1%eth0", False),
            ("64:ff9b::5db8:d70e", True), ("64:ff9b::a01:203", False), ("64:ff9b::7f00:1", False),
            ("::ffff:93.184.215.14", True), ("::ffff:10.1.2.3", False),
            ("2002:5db8:d70e::1", True), ("2002:a01:203::1", False), ("64:ff9b:1::a01:203", False),
        ):  # fmt: skip
            with self.subTest(address):
                self.assertEqual(shared_data.public_address(address), public)
        behind = resolver({"nat.example": ["64:ff9b::a01:203"]})
        with self.assertRaisesRegex(shared_data.Error, "not a public host"):
            shared_data.public_url("https://nat.example/a", (), behind)

    def test_a_port_that_is_no_number_is_a_refusal(self):
        for url in ("https://data.example:x/a", "https://data.example:99999/a"):
            with self.subTest(url), self.assertRaisesRegex(shared_data.Error, "not a URL"):
                shared_data.public_url(url, (), self.resolve)

    def test_a_refused_url_could_not_run_and_a_silent_resolver_is_retry_later(self):
        with self.assertRaises(shared_data.Error) as refused:
            shared_data.public_url("http://data.example/a.tar", (), self.resolve)
        self.assertEqual(refused.exception.status, 2)

        def silent(*_a, **_k):
            raise OSError("Temporary failure in name resolution")

        with self.assertRaises(shared_data.Error) as unanswered:
            shared_data.public_url("https://data.example/a.tar", (), silent)
        self.assertEqual(unanswered.exception.status, 3)

    def test_a_fetch_is_recorded_and_runs_as_the_writer(self):
        self.assertEqual(self.fetch("imagenet")["started"], "shared-data-datasets-imagenet")
        argv = self.started[0]
        self.assertEqual(argv[0], "systemd-run")
        self.assertIn("--uid=shared", argv)
        self.assertEqual(argv[-3:], ["download", "datasets", "imagenet"])
        self.assertFalse([a for a in argv if a.startswith(("--slice", "--property=Nice"))], argv)
        entry = shared_data.read_ledger(self.cfg)["datasets/imagenet"]
        self.assertEqual(
            (entry["state"], entry["requester"], entry["max_bytes"]), ("fetching", "alice", 1 << 20)
        )

    def test_a_fetch_runs_in_the_services_slice_the_config_names(self):
        """deepops' services' one budget (docs/deepops/service-budget.md): no nice of its
        own, which orders only the processes inside its unit."""
        self.cfg["slice"] = "system-deepops.slice"
        self.fetch("imagenet")
        self.assertIn("--slice=system-deepops.slice", self.started[0])

    def test_the_requester_is_any_login_the_roster_takes(self):
        """plugins/filter/logins.py, shipped in the package: a dot, a capital, a digit first."""
        for i, who in enumerate(("a.b", "Ab", "1ab")):
            shared_data.fetch(self.cfg, "datasets", f"set{i}", "https://data.example/set.tar", "-", "1", who,
                              1000, start=self.started.append, resolve=self.resolve)  # fmt: skip
            self.assertEqual(shared_data.read_ledger(self.cfg)[f"datasets/set{i}"]["requester"], who)
        for who in ("1234", ".ab", "a b", "a/b"):
            with self.subTest(who=who), self.assertRaisesRegex(shared_data.Error, "not a login"):
                shared_data.fetch(self.cfg, "datasets", "other", "https://data.example/set.tar", "-", "1", who,
                                  1000, start=self.started.append, resolve=self.resolve)  # fmt: skip

    def test_refused_names_duplicates_and_what_overruns_the_budget(self):
        for kind, name in (
            ("datasets", "../etc"),
            ("datasets", ".hidden"),
            ("secrets", "x"),
            ("datasets", ""),
        ):
            with self.subTest(name=name), self.assertRaises(shared_data.Error):
                shared_data.fetch(self.cfg, kind, name, "https://data.example/a", "-", "1", "alice", 0,
                                  start=self.started.append, resolve=self.resolve)  # fmt: skip
        self.fetch("one", size=6 << 20)
        with self.assertRaises(shared_data.Error):
            self.fetch("one")
        # 6M still downloading plus 6M asked overruns 10M, though the disk holds nothing yet.
        with self.assertRaises(shared_data.Error) as e:
            self.fetch("two", size=6 << 20)
        self.assertIn("coming", str(e.exception))
        self.assertEqual(len(self.started), 1)

    def test_the_download_lands_whole_checked_or_not_at_all(self):
        body = b"x" * 3000
        good = hashlib.sha256(body).hexdigest()
        self.fetch("ok", sha=good)
        opened = lambda req, timeout: Page(body, "https://data.example/set.tar")  # noqa: E731
        out = shared_data.download(
            self.cfg, "datasets", "ok", now=lambda: 2000, opener=opened, resolve=self.resolve
        )
        self.assertEqual(out["bytes"], 3000)
        self.assertEqual(Path(self.root, "datasets/ok/set.tar").read_bytes(), body)
        entry = shared_data.read_ledger(self.cfg)["datasets/ok"]
        self.assertEqual((entry["state"], entry["file"], entry["bytes"]), ("done", "set.tar", 3000))
        self.fetch("bad", sha="0" * 64)
        with self.assertRaises(shared_data.Error):
            shared_data.download(
                self.cfg, "datasets", "bad", now=lambda: 2000, opener=opened, resolve=self.resolve
            )
        self.fetch("big", size=1000)
        with self.assertRaises(shared_data.Error):
            shared_data.download(
                self.cfg, "datasets", "big", now=lambda: 2000, opener=opened, resolve=self.resolve
            )
        ledger = shared_data.read_ledger(self.cfg)
        self.assertEqual(
            (ledger["datasets/bad"]["state"], ledger["datasets/big"]["state"]), ("failed", "failed")
        )
        self.assertEqual(sorted(os.listdir(os.path.join(self.root, "datasets"))), ["ok"])
        # A failed entry may be asked for again.
        self.fetch("bad")

    def test_the_listing_reads_each_entrys_last_use_from_its_files_and_a_removal_takes_them(self):
        self.fetch("ok")
        page = lambda req, timeout: Page(b"y", "https://data.example/set.tar")  # noqa: E731
        # Times past the file's change time (now, as the test writes it), which counts too.
        later = int(time.time()) + 1000 * DAY
        shared_data.download(self.cfg, "datasets", "ok", now=lambda: later + 2000, opener=page,
                             resolve=self.resolve)  # fmt: skip
        target = os.path.join(self.root, "datasets/ok/set.tar")
        os.utime(target, (later + 1000, later + 1000))  # older than its arrival: the arrival counts
        self.assertEqual(shared_data.listing(self.cfg)["entries"]["datasets/ok"]["used"], later + 2000)
        os.utime(target, (later + 9000, later + 1000))  # someone read it
        entries = shared_data.listing(self.cfg)["entries"]
        self.assertEqual(entries["datasets/ok"]["used"], later + 9000)
        with shared_data.ledger(self.cfg) as doc:  # a button's record from before
            doc["datasets/ok"]["uses"] = {"bob": 3000}
        self.assertNotIn("uses", shared_data.listing(self.cfg)["entries"]["datasets/ok"])
        self.assertEqual(
            shared_data.remove(self.cfg, "datasets", "ok"), {"removed": "datasets/ok", "recorded": True}
        )
        self.assertFalse(os.path.lexists(os.path.join(self.root, "datasets/ok")))
        self.assertEqual(shared_data.read_ledger(self.cfg), {})

    def test_a_download_cut_short_is_failed(self):
        """2026-12-07: http.client ends read(n) at an early end of the connection and raises
        nothing: 1000 of 1000000 bytes were recorded as done."""

        def short(req, timeout):
            page = Page(b"x" * 1000, "https://data.example/set.tar")
            page.headers = {"Content-Length": "1000000"}
            return page

        def broken(req, timeout):
            raise http.client.IncompleteRead(b"")

        for name, opener, why in (
            ("short", short, "broke off at 1000 of 1000000"),
            ("chunked", broken, "Incomplete"),
        ):
            self.fetch(name)
            with self.assertRaisesRegex(shared_data.Unanswered, why):
                shared_data.download(
                    self.cfg, "datasets", name, now=lambda: 2000, opener=opener, resolve=self.resolve
                )
            self.assertEqual(shared_data.read_ledger(self.cfg)[f"datasets/{name}"]["state"], "failed")
        self.assertEqual(os.listdir(os.path.join(self.root, "datasets")), [])

    def test_a_download_whose_unit_is_gone_frees_its_name_and_budget(self):
        self.fetch("lost")
        partial = Path(self.root, "datasets/.lost.partial")
        partial.mkdir()
        state = lambda: shared_data.read_ledger(self.cfg)["datasets/lost"]["state"]  # noqa: E731
        shared_data.settle(self.cfg, 1010, gone=lambda *a: True)
        self.assertEqual(state(), "fetching", "its unit may still be starting")
        shared_data.settle(self.cfg, 5000, gone=lambda *a: False)
        self.assertEqual(state(), "fetching", "it runs, or systemd does not say")
        shared_data.settle(self.cfg, 5000, gone=lambda *a: True)
        self.assertEqual((state(), partial.exists()), ("failed", False))
        for rc, out, gone in ((0, "inactive", True), (0, "active", False), (1, "", False), (124, "", False)):
            with mock.patch.object(shared_data.proc, "outcome", return_value=(rc, out, "")):
                self.assertEqual(shared_data.unit_gone("datasets", "x"), gone)

    def test_the_listing_takes_the_sizes_the_metrics_run_measured(self):
        Path(self.root, "models", "w.bin").write_bytes(b"z" * 8192)
        shared_data.metrics(self.cfg, 5000)
        with mock.patch.object(shared_data, "sizes", side_effect=AssertionError("walked")):
            before = shared_data.serve(self.cfg, "list", 6000)["kinds"]
            self.assertGreaterEqual(before["models"], 8192)
            late = {
                "datasets/a": {"kind": "datasets", "name": "a", "state": "done", "ended": 5500, "bytes": 700}
            }
            self.assertEqual(shared_data.measured(self.cfg, late)["datasets"], before["datasets"] + 700)
            with self.assertRaisesRegex(shared_data.Unanswered, "last measured"):
                shared_data.fetch(self.cfg, "datasets", "b", "https://data.example/a", "-", "1", "alice",
                                  5001 + shared_data.MEASURED_WITHIN, start=self.started.append, resolve=self.resolve)  # fmt: skip

    def test_a_listing_ends_itself_and_waits_for_another_no_longer(self):
        with (
            mock.patch.object(shared_data, "LIST_LIMIT", 1),
            open(self.cfg["ledger"] + ".list.lock", "a") as other,
        ):
            fcntl.flock(other, fcntl.LOCK_EX)
            with self.assertRaisesRegex(shared_data.Unanswered, "no listing within 1 s"):
                shared_data.serve(self.cfg, "list", 0)

    def test_a_place_is_on_the_disk_before_the_ledger_says_done(self):
        """A power cut keeps what was synced: the ledger is, so the rename before it has to be."""
        steps, fsync, rename = [], os.fsync, os.rename
        kind = Path(self.root, "datasets")

        def synced(fd):
            steps.append(("sync", os.readlink(f"/proc/self/fd/{fd}")))
            return fsync(fd)

        def renamed(src, dst, **kw):
            steps.append(("rename", str(dst)))
            return rename(src, dst, **kw)

        with mock.patch.object(os, "fsync", synced), mock.patch.object(os, "rename", renamed):
            self.fetch("a")
            page = lambda req, timeout: Page(b"y", "https://data.example/set.tar")  # noqa: E731
            shared_data.download(
                self.cfg, "datasets", "a", now=lambda: 2000, opener=page, resolve=self.resolve
            )
        kind = os.path.realpath(kind)
        at = steps.index(("rename", str(Path(self.root, "datasets/a"))))
        ledger = [i for i, (_, path) in enumerate(steps) if i > at and "ledger.json" in path]
        self.assertIn(("sync", kind), steps[at : ledger[0]])
        self.assertIn(("sync", f"{kind}/.a.partial"), steps[:at])

    def test_nobody_else_may_open_the_ledgers_locks(self):
        """Whoever can open a lock can hold it: one from before, open to all, is closed too."""
        locks = [Path(self.cfg["ledger"] + end) for end in (".lock", ".list.lock")]
        for before in (None, 0o644):
            for lock in locks:
                lock.unlink(missing_ok=True)
                if before:
                    lock.touch()
                    lock.chmod(before)
            with shared_data.one_listing(self.cfg), shared_data.ledger(self.cfg):
                pass
            self.assertEqual([lock.stat().st_mode & 0o777 for lock in locks], [0o600, 0o600], before)

    def test_a_ledger_in_use_is_waited_for_so_long_and_left_as_it_is(self):
        with shared_data.ledger(self.cfg) as doc:
            doc["models/a"] = {"state": "done"}
        before = Path(self.cfg["ledger"]).read_text()

        def late(*_):
            raise AssertionError("it waits without end")

        self.addCleanup(signal.signal, signal.SIGALRM, signal.signal(signal.SIGALRM, late))
        self.addCleanup(signal.alarm, 0)
        with open(self.cfg["ledger"] + ".lock", "a") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            signal.alarm(5)
            with (
                mock.patch.object(shared_data, "LEDGER_WAIT", 0.3, create=True),
                self.assertRaisesRegex(shared_data.Unanswered, "in use for 0.3 s"),
                shared_data.ledger(self.cfg) as doc,
            ):
                doc.clear()
        self.assertEqual(Path(self.cfg["ledger"]).read_text(), before)

    def test_the_bot_may_no_longer_record_a_use(self):
        with self.assertRaises(bot_serve.Error):
            shared_data.serve(self.cfg, "use datasets ok bob", 0)

    def test_the_bot_may_ask_for_these_three_only(self):
        self.assertIn("entries", shared_data.serve(self.cfg, "list", 0))
        for request in ("download datasets x", "remove datasets", "metrics", "list extra", ""):
            with self.subTest(request), self.assertRaises(bot_serve.Error):
                shared_data.serve(self.cfg, request, 0)

    def test_the_usage_is_the_budgets_project_series(self):
        Path(self.root, "models", "w.bin").write_bytes(b"z" * 8192)
        shared_data.metrics(self.cfg, 5000)
        values = prom.parse(Path(self.cfg["textfile"]).read_text())
        series = {(name, dict(labels).get("kind")): float(v) for (name, labels), v in values.items()}
        self.assertGreaterEqual(series[("disk_quota_project_used_bytes", None)], 8192)
        self.assertEqual(series[("disk_quota_project_limit_bytes", "hard")], 10 << 20)
        self.assertEqual(series[("disk_quota_project_limit_bytes", "warn")], int((10 << 20) * 0.9))
        project = {dict(labels).get("project") for (name, labels) in values if name.startswith("disk_quota")}
        self.assertEqual(project, {"shared-data"})
        self.cfg["usage_metrics"] = False  # project quotas on: disk_quota exports it
        shared_data.metrics(self.cfg, 5000)
        self.assertNotIn("disk_quota_project_used_bytes", Path(self.cfg["textfile"]).read_text())

    def test_each_part_is_its_requesters_by_the_ledger_and_the_larger_holders_answer(self):
        """No list of owners written by hand. An entry is its
        requester's while they are one of the people; what the site declares is the
        site's; a name no entry records is nobody's."""
        for part, size in (("datasets/a", 6), ("datasets/b", 3), ("datasets/c", 1), ("datasets/gone", 2),
                           ("models/hub", 4), ("datasets/by-hand", 5)):  # fmt: skip
            where = Path(self.root, part)
            where.mkdir()
            (where / "f.bin").write_bytes(b"z" * size * 65536)
        ledger = {f"datasets/{n}": {"kind": "datasets", "name": n, "requester": who, "state": "done"}
                  for n, who in (("a", "alice"), ("b", "bob"), ("c", "carol"), ("gone", "olda"))}  # fmt: skip
        Path(self.cfg["ledger"]).write_text(json.dumps(ledger))
        cfg = {**self.cfg, "people": ["alice", "bob", "carol"], "declared": ["models/hub"]}
        found = shared_data.sizes(cfg)
        self.assertEqual(shared_data.usage(cfg, found), shared_data.usage(cfg))
        held = {p["part"]: (p["owner"], p["held"]) for p in shared_data.parts(cfg, found, ledger)}
        self.assertEqual(held, {"datasets/a": ("alice", "person"), "datasets/b": ("bob", "person"),
                                "datasets/c": ("carol", "person"), "datasets/gone": ("olda", "left"),
                                "models/hub": ("", "site"), "datasets/by-hand": ("", "none")})  # fmt: skip
        self.assertEqual(shared_data.answering(shared_data.parts(cfg, found, ledger)), ["alice"],
                         "alice alone holds more than half of what people hold")  # fmt: skip
        everyone = shared_data.parts({**cfg, "people": []}, found, ledger)
        self.assertEqual({p["held"] for p in everyone if p["owner"]}, {"person"}, "no roster: whoever asked")
        shared_data.metrics(cfg, 5000)
        values = prom.parse(Path(cfg["textfile"]).read_text())
        parts = {
            dict(lb)["part"]: dict(lb)["held"] for (n, lb) in values if n == "disk_quota_project_part_bytes"
        }
        self.assertEqual(parts["datasets/by-hand"], "none")
        owners = [dict(lb)["owner"] for (n, lb) in values if n == "disk_quota_project_owner"]
        self.assertEqual(owners, ["alice"])
        cfg["usage_metrics"] = False  # project quotas count the bytes; whose they are is still the ledger's
        shared_data.metrics(cfg, 5000)
        text = Path(cfg["textfile"]).read_text()
        self.assertIn("disk_quota_project_part_bytes", text)
        self.assertNotIn("disk_quota_project_used_bytes", text)

    def test_a_list_of_owners_written_by_hand_is_no_longer_read(self):
        path = Path(self.cfg["ledger"]).with_name("c.json")
        path.write_text(json.dumps({**self.cfg, "owners": ["alice"]}))
        self.assertNotIn("owners", shared_data.load_config(str(path)))

    def test_the_connection_goes_to_the_address_that_was_checked(self):
        # The check resolves the name once; a second lookup (rebinding to a private
        # address) must never be what the connection uses.
        connected, named = [], []

        class Stop(Exception):
            pass

        class Context:
            # What HTTPSConnection reads of a context before it connects (Python 3.9,
            # Rocky Linux 9's, reads both)
            verify_mode = ssl.CERT_REQUIRED
            check_hostname = True

            def wrap_socket(self, sock, server_hostname):
                named.append(server_hostname)
                raise Stop

        def create_connection(address, timeout=None, *rest):
            connected.append(address)
            return object()

        def rebound(*args, **kwargs):
            raise AssertionError("the name was looked up again for the connection")

        open_url = shared_data.opener_for([], self.resolve, Context())
        with (
            mock.patch.object(socket, "create_connection", create_connection),
            mock.patch.object(socket, "getaddrinfo", rebound),
            self.assertRaises(Stop),
        ):
            open_url("https://data.example:8443/set.tar", timeout=5)  # fmt: skip
        self.assertEqual((connected, named), ([(PUBLIC, 8443)], ["data.example"]))
        # A name that resolves to a private address is refused before any connection.
        with (
            mock.patch.object(socket, "create_connection", create_connection),
            self.assertRaises(shared_data.Error),
        ):
            shared_data.opener_for([], self.resolve, Context())("https://intra.example/x", timeout=5)  # fmt: skip
        self.assertEqual(len(connected), 1)

    def test_a_listing_is_no_success_of_the_bots_round(self):
        """The bot's round records its own success, only when it did all it had to
        (cluster_bot.rounds): a stamp of each listing said a round that failed after it
        was healthy. A config from before still loads (bot_service retired)."""
        shared_data.serve(self.cfg, "list", 4000)
        shared_data.metrics(self.cfg, 5000)
        self.assertNotIn("shared_data_bot", Path(self.cfg["textfile"]).read_text())
        self.assertEqual(
            sorted(p.name for p in Path(self.cfg["ledger"]).parent.iterdir() if "round" in p.name), []
        )
        self.assertIn("bot_service", shared_data.CONFIG_RETIRED)

    def test_the_config_the_role_writes_is_checked(self):
        path = Path(self.cfg["ledger"]).with_name("c.json")
        path.write_text(json.dumps(self.cfg))
        self.assertEqual(shared_data.load_config(str(path))["budget"], 10 << 20)
        path.write_text(json.dumps({**self.cfg, "kinds": ["../x"]}))
        with self.assertRaises(ValueError):
            shared_data.load_config(str(path))


class Cleanup(SharedData):
    """The cleanup's mode and its clock (cluster_tools.enforcement, cleanup.clock_known)."""

    def test_on_report_a_removal_is_refused_and_the_listing_says_so(self):
        where = os.path.join(self.root, "datasets", "keep")
        os.makedirs(where)
        with shared_data.ledger(self.cfg) as doc:
            doc["datasets/keep"] = {"kind": "datasets", "name": "keep", "state": "done", "requester": "alice"}
        self.cfg["cleanup"] = "report"
        with self.assertRaises(shared_data.enforcement.NotEnforced):
            shared_data.remove(self.cfg, "datasets", "keep")
        self.assertTrue(os.path.isdir(where))
        self.assertIn("datasets/keep", shared_data.read_ledger(self.cfg))
        seen = shared_data.listing(self.cfg, clock_known=lambda root, clock: (True, "relatime"))
        self.assertEqual((seen["cleanup"], seen["clock"], seen["clock_known"]), ("report", "access", True))

    def test_each_entrys_last_use_is_exported_as_the_listing_judged_it(self):
        """2026-12-17: the shared data is kept (the cleanup off by default) and what goes
        unused is told to the administrators (SharedDataUnused): the metrics export each
        finished entry's last use as the bot's last listing judged it, never their own
        walk of every entry each hour, and nothing while that clock was unknown."""
        os.makedirs(os.path.join(self.root, "datasets", "old"))
        with shared_data.ledger(self.cfg) as doc:
            doc["datasets/old"] = {"kind": "datasets", "name": "old", "state": "done", "requester": "alice",
                                   "ended": 1000}  # fmt: skip
            doc["datasets/new"] = {"kind": "datasets", "name": "new", "state": "fetching", "requester": "bob"}

        def exported():
            text = Path(self.cfg["textfile"]).read_text()
            return sorted(
                line
                for line in text.splitlines()
                if line.startswith(("shared_data_last_used", "shared_data_stale"))
            )

        shared_data.metrics(self.cfg, 5000)
        self.assertEqual(exported(), [], "no listing yet, no stale_days")
        self.cfg["stale_days"] = 60
        known = lambda root, clock: (True, "relatime")  # noqa: E731
        when = shared_data.listing(self.cfg, clock_known=known)["entries"]["datasets/old"]["used"]
        with mock.patch.object(shared_data, "last_used", side_effect=AssertionError("walked")):
            shared_data.metrics(self.cfg, 5000, clock_known=known)
        self.assertEqual(exported(), [f'shared_data_last_used_timestamp_seconds{{part="datasets/old",user="alice"}} {when}',
                                      f"shared_data_stale_seconds{{}} {60 * 86400}"])  # fmt: skip
        shared_data.listing(self.cfg, clock_known=lambda root, clock: (False, "noatime"))
        shared_data.metrics(self.cfg, 5000, clock_known=known)
        self.assertEqual(exported(), [f"shared_data_stale_seconds{{}} {60 * 86400}"], "an unknown clock")

    def test_last_uses_that_are_no_record_export_none(self):
        for text in ('{"used": [1]}', '{"used": 5}', "[]", "{", '{"at": 5}'):
            with self.subTest(text):
                Path(shared_data.used_file(self.cfg)).write_text(text)
                done = {"datasets/a": {"state": "done"}}
                self.assertEqual(shared_data.unused({**self.cfg, "stale_days": None}, done), {})

    def test_a_noatime_filesystem_is_said_unknown(self):
        seen = shared_data.listing(self.cfg, clock_known=lambda root, clock: (False, "noatime"))
        self.assertFalse(seen["clock_known"])
        shared_data.metrics(self.cfg, 1000, clock_known=lambda root, clock: (False, "noatime"))
        self.assertIn("shared_data_clock_known{} 0", Path(self.cfg["textfile"]).read_text())

    def test_the_mode_is_checked_at_load(self):
        path = os.path.join(os.path.dirname(self.cfg["ledger"]), "c.json")
        for value in ("report", "off", "enforce"):
            Path(path).write_text(json.dumps({**self.cfg, "cleanup": value}))
            self.assertEqual(shared_data.load_config(path)["cleanup"], value)
        Path(path).write_text(json.dumps(self.cfg))
        self.assertEqual(shared_data.load_config(path)["cleanup"], "enforce", "an older config: as before")
        Path(path).write_text(json.dumps({**self.cfg, "cleanup": "maybe"}))
        with self.assertRaises(shared_data.config.ConfigError):
            shared_data.load_config(path)


class FakePrometheus:
    def __init__(self, beats=None, opens=None, error=None):
        self.beats, self.opens, self.error = beats or {}, opens or {}, error

    def query(self, expr):
        if self.error:
            raise shared_data.prometheus.Error(self.error)
        if expr.startswith("shared_data_watch_last_success"):
            return [{"metric": {"host": h}, "value": [0, str(t)]} for h, t in self.beats.items()]
        return [{"metric": {"entry": e}, "value": [0, str(t)]} for e, t in self.opens.items()]


class WatchClock(unittest.TestCase):
    """The hosts' open watch as the cleanup's clock (roles/shared_data_watch)."""

    NOW = 1_800_000_000

    def setUp(self):
        SharedData.setUp(self)
        self.cfg["watch"] = {"prometheus": "http://metrics:9090", "hosts": ["head", "node1"]}
        where = os.path.join(self.root, "datasets", "set")
        os.makedirs(where)
        Path(where, "a.tar").write_text("x")
        os.utime(Path(where, "a.tar"), (1000, 1000))
        os.utime(where, (1000, 1000))
        with shared_data.ledger(self.cfg) as doc:
            doc["datasets/set"] = {
                "kind": "datasets",
                "name": "set",
                "state": "done",
                "requester": "alice",
                "ended": 500,
            }

    def test_every_host_heard_the_newest_open_is_the_use(self):
        api = FakePrometheus(
            {"head": self.NOW - 30, "node1": self.NOW - 50}, {"datasets/set": self.NOW - DAY}
        )
        seen = shared_data.listing(self.cfg, now=self.NOW, api=api)
        self.assertEqual((seen["clock"], seen["clock_known"]), ("watch", True))
        self.assertEqual(seen["entries"]["datasets/set"]["used"], self.NOW - DAY)

    def test_a_host_not_heard_or_no_prometheus_makes_the_clock_unknown(self):
        for why, api, said in (
            ("node1 silent", FakePrometheus({"head": self.NOW, "node1": self.NOW - 3600}), "node1"),
            ("node1 never", FakePrometheus({"head": self.NOW}), "node1"),
            ("no answer", FakePrometheus(error="connection refused"), "Prometheus"),
        ):
            with self.subTest(why):
                seen = shared_data.listing(self.cfg, now=self.NOW, api=api)
                self.assertFalse(seen["clock_known"])
                self.assertIn(said, seen["clock_how"])

    def test_the_use_is_never_before_the_files_own_times(self):
        api = FakePrometheus({"head": self.NOW, "node1": self.NOW}, {"datasets/set": 10})
        changed = int(os.stat(os.path.join(self.root, "datasets", "set", "a.tar")).st_ctime)
        used = shared_data.listing(self.cfg, now=self.NOW, api=api)["entries"]["datasets/set"]["used"]
        self.assertGreaterEqual(used, changed)

    def test_no_hosts_is_the_access_clock(self):
        self.cfg["watch"] = {"prometheus": "", "hosts": []}
        seen = shared_data.listing(self.cfg, clock_known=lambda root, clock: (True, "relatime"))
        self.assertEqual(seen["clock"], "access")

    def test_the_metric_says_the_watch_clock(self):
        api = FakePrometheus({"head": self.NOW})
        shared_data.metrics(self.cfg, self.NOW, api=api)
        self.assertIn("shared_data_clock_known{} 0", Path(self.cfg["textfile"]).read_text())

    def test_the_watch_setting_is_checked_at_load(self):
        path = os.path.join(os.path.dirname(self.cfg["ledger"]), "c.json")
        for bad in ({"hosts": ["a"]}, {"prometheus": "", "hosts": ["a"]}, {"prometheus": "u", "hosts": [""]}):
            Path(path).write_text(json.dumps({**self.cfg, "watch": bad}))
            with self.assertRaises(shared_data.config.ConfigError):
                shared_data.load_config(path)


if __name__ == "__main__":
    unittest.main()
