"""A site of several clusters, each with its own Prometheus (cluster_tools.site_usage and
usage_report's sources): the GPU and storage messages of them all, each in the thread."""

import sys
import unittest
from pathlib import Path
from unittest import mock

ROLES = Path(__file__).resolve().parents[2] / "roles"
sys.path[:0] = [str(ROLES / "cluster_tools_lib/files"), str(ROLES.parent / "tests/lib")]
from cluster_tools import rich, site_usage  # noqa: E402
from cluster_tools import usage_report as report  # noqa: E402
from cluster_tools.config import ConfigError  # noqa: E402
from tool_config import REPORT  # noqa: E402

SOURCES = [
    {"name": "s1", "url": "http://s1:9090"},
    {"name": "s2", "url": "http://s2:9090"},
    {"name": "other", "url": "https://other:8443/prometheus", "token": "t" * 32, "match": 'account=~"t1[0-9]*"',
     "qos": {"high_t1": "high"}},
]  # fmt: skip


def series(value, **labels):
    return {"metric": labels, "value": [0, str(value)]}


def setUpModule():
    """The site's hosts in an order of their own, and no order of its QoS: each stands by the
    word its name starts with."""
    unittest.enterModuleContext(mock.patch.object(report.order, "_rules", lambda path: {}))
    facts = {"hosts": ["s1", "s2", "other", "zeta", "alpha", "one", "off", "bare"]}
    unittest.enterModuleContext(mock.patch.object(report.order.site, "info", lambda path=None: facts))


class Prom:
    """A source's Prometheus: ANSWERS {a piece of the query: result}, the first that is in it."""

    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def query(self, expr, at=None):
        self.asked.append(expr)
        return next((r for k, r in self.answers.items() if k in expr), [])


class Load(unittest.TestCase):
    def test_sources_are_checked(self):
        sources = site_usage.load(SOURCES, "c.json")
        self.assertEqual(
            [s.name for s in site_usage.own(sources)], ["s1", "s2"], "a match is a share, not own"
        )
        self.assertEqual(sources[2].qos, {"high_t1": "high"})
        for bad in ([{"name": "a"}], [{"name": "a", "url": "u", "match": "account=l"}],
                    [{"name": "a", "url": "u"}, {"name": "a", "url": "v"}], [{"name": "a", "url": "u", "extra": 1}],
                    [{"name": "a", "url": "u", "qos": {"x": 1}}]):  # fmt: skip
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                site_usage.load(bad, "c.json")

    def test_a_config_written_before_mounts_was_retired_still_loads(self):
        older = [{"name": "a", "url": "u", "mounts": ["/"]}]
        self.assertEqual(
            site_usage.load(older, "c.json"), site_usage.load([{"name": "a", "url": "u"}], "c.json")
        )

    def test_a_share_is_read_by_its_match(self):
        share = report.held_util('account=~"t1[0-9]*"')
        self.assertEqual(share.count('account=~"t1[0-9]*"'), 5, "every series it reads")
        self.assertNotIn("account=", report.held_util())


class Hours(unittest.TestCase):
    def test_every_source_with_its_name_and_this_sites_qos(self):
        sources = site_usage.load(SOURCES, "c.json")
        seen = []

        def collect(prom, threshold, start, end, match="", qos_of=len):
            seen.append((prom.url, prom.headers, match, qos_of))
            if "s2" in prom.url:
                raise RuntimeError("down")
            return [{"user": "u", "gpu_type": "t1", "qos": "high_t1", "held": 2.0, "idle": 1.0}]

        missing = []
        rows = site_usage.hours(sources, 5, 0, 60, collect, missing)
        self.assertEqual([(r["source"], r["qos"]) for r in rows], [("s1", "high_t1"), ("other", "high")])
        self.assertEqual(missing, ["s2: down"])
        self.assertEqual(seen[2][1], {"Authorization": "Bearer " + "t" * 32})
        self.assertEqual(seen[2][2], 'account=~"t1[0-9]*"')
        # The accounting answers for the site's own clusters (collect's default), not for
        # a share of another.
        self.assertEqual([s[3] for s in seen], [len, len, None])
        self.assertIn("Missing figures\n- s2: no answer", rich.read(report.missing_part(missing)))
        self.assertEqual(report.missing_part([]), [])


class Now(unittest.TestCase):
    def test_the_gpus_held_now_and_a_shares_has_no_total(self):
        sources = site_usage.load(SOURCES, "c.json")
        proms = {
            "http://s1:9090": Prom(
                {
                    "count(max by (host, device) (user_device": [series(1)],
                    "count(max by (node) (slurm_node_out": [series(1)],
                    "count(": [series(3)],
                    "avg(": [series(0.5)],
                    "slurm_gpu_configured": [series(8)],
                    "slurm_waiting_jobs": [series(5)],
                    "slurm_waiting_gpus": [series(9)],
                }
            ),
            "http://s2:9090": Prom({"count(": [], "avg(": [], "slurm_gpu_configured": [series(4)]}),
            "https://other:8443/prometheus": Prom({"count(": [series(2)], "avg(": [series(1)]}),
        }
        with mock.patch.object(site_usage, "client", lambda s, timeout=None: proms[s.url]):
            got = site_usage.gpus_now(
                sources, [], lambda prom: ["7"] if prom is proms["http://s1:9090"] else []
            )
        self.assertEqual(got["s1"], {"held": 3, "configured": 8, "util": 0.5, "outside": 1,
                                     "waiting": (5, 9), "down": 1, "idle": ["7"]})  # fmt: skip
        self.assertEqual(got["s2"], {"held": 0, "configured": 4, "util": None, "outside": 0,
                                     "waiting": (0, 0), "down": 0, "idle": []})  # fmt: skip
        self.assertEqual((got["other"]["configured"], got["other"]["outside"]), (None, 0))
        share = proms["https://other:8443/prometheus"].asked
        self.assertIn('{account=~"t1[0-9]*"}', share[0])
        self.assertFalse([q for q in share if "user_device" in q], "a share is its jobs' alone")
        self.assertIn("user_device:outside_gpu_util_ratio:max", proms["http://s1:9090"].asked[1])
        text, blocks = report.site_card([], got, [], 1_800_000_000)
        line = "GPUs allocated 3/12 (25%), Average GPU utilization 50%, Idle GPU jobs 1"
        self.assertIn(line, text, "own clusters only")
        shown = report.rich.read(blocks)
        for fact in ("5 (9 GPUs)", report.DOWN_TITLE, report.OUTSIDE_GPUS):
            self.assertIn(fact, shown)
        _, blocks = report.site_card([], {**got, "s1": {**got["s1"], "outside": 0}}, [], 1_800_000_000)
        self.assertNotIn(report.OUTSIDE_GPUS, report.rich.read(blocks), "said only where there is any")

    def test_a_sites_card_has_the_facts_of_a_clusters_own(self):
        """The same figures read the same on every cluster: one list of facts, in one
        order; a site adds only its GPUs used outside Slurm."""
        own = {
            "held": 2,
            "configured": 8,
            "util": 0.5,
            "outside": 0,
            "waiting": (1, 4),
            "down": 1,
            "idle": ["7"],
        }
        mine = {
            "now": 1_800_000_000, "total_gpus": 8, "reasons": [("n", "down", "", "", "")], "hours": None,
            "jobs": [{"id": "7", "user": "u", "label": "7", "gpus": [("n", 0), ("n", 1)], "util": 50.0, "order": ()}],
            "pending": {"u": {"jobs": 1, "gpus": 4}},
        }  # fmt: skip
        mine["idle"] = mine["jobs"]
        text, blocks = report.status_card(mine, {})
        site_text, site_blocks = report.site_card([], {"s1": own}, [], 1_800_000_000)
        self.assertEqual(site_text, text)
        self.assertEqual(site_blocks[1], blocks[1])

    def test_the_mean_use_counts_each_gpu_once(self):
        base = {"configured": 8, "outside": 0, "waiting": (0, 0), "down": 0, "idle": []}
        s = report.site_sample(
            {"a": {**base, "held": 6, "util": 1.0}, "b": {**base, "held": 1, "outside": 1, "util": 0.2}}, 0
        )
        self.assertAlmostEqual(s["util"], 80.0, msg="six GPUs at 100%, two at 20%")

    def test_the_jobs_idle_now_by_the_hourly_rule(self):
        """A job is idle when it held its GPUs the whole window ago too and one of them
        stayed at the threshold; a job younger than the window is not judged."""

        def held(job, gpu):
            return {"metric": {"job_id": job, "node": "n", "gpu": gpu}, "value": [0, "1"]}

        prom = mock.Mock()
        prom.query = lambda q: [held("1", "0")] if "offset 3600s" in q else [held("1", "0"), held("2", "1")]
        peaks = {("n", 0): 0.0, ("n", 1): 0.0}
        gpus = {"util_max": peaks, "util": {}, "mem_gib": {}}
        with mock.patch.object(report, "collect_gpus", lambda p, window: gpus):
            self.assertEqual(report.idle_now(prom, 3600, 5), ["1"])
            peaks[("n", 0)] = 50.0
            self.assertEqual(report.idle_now(prom, 3600, 5), [])


class Disks(unittest.TestCase):
    def test_a_partition_is_on_its_disk(self):
        for device, disk in (("/dev/nvme0n1p1", "nvme0n1"), ("/dev/sda1", "sda"), ("/dev/sdb", "sdb"),
                             ("/dev/md0", "md0"), ("/dev/md0p2", "md0"), ("/dev/mapper/vg-root", "vg-root")):  # fmt: skip
            self.assertEqual(site_usage.disk_of(device), disk, device)

    def test_each_device_once_by_its_disks_kind(self):
        sources = site_usage.load(SOURCES, "c.json")
        size = {"node_filesystem_size_bytes": [
            series(100, device="/dev/nvme0n1p1", mountpoint="/media/ssd"),
            series(100, device="/dev/nvme0n1p1", mountpoint="/sw"),
            series(50, device="/dev/sdb1", mountpoint="/media/hdd"),
            series(10, device="/dev/nvme1n1p2", mountpoint="/")],
            "node_filesystem_avail_bytes": [
            series(40, device="/dev/nvme0n1p1", mountpoint="/media/ssd"),
            series(40, device="/dev/nvme0n1p1", mountpoint="/sw"),
            series(10, device="/dev/sdb1", mountpoint="/media/hdd"),
            series(5, device="/dev/nvme1n1p2", mountpoint="/")],
            "node_disk_info": [series(1, device="nvme0n1", rotational="0"), series(1, device="nvme1n1", rotational="0"),
                               series(1, device="sdb", rotational="1")]}  # fmt: skip
        proms = {"http://s1:9090": Prom(size), "http://s2:9090": Prom(size)}
        with mock.patch.object(site_usage, "client", lambda s, timeout=None: proms[s.url]):
            disks = site_usage.collect_disks(sources, "/|/media/.+", [])
        self.assertEqual(len(disks), 6, "two own sources, three devices each; the share is not read")
        s1 = sorted((d["mount"], d["kind"], d["used"]) for d in disks if d["source"] == "s1")
        self.assertEqual(s1, [("/", "SSD", 5.0), ("/media/hdd", "HDD", 40.0), ("/media/ssd", "SSD", 60.0)])
        card, thread = site_usage.disk_message("2027-01-15", sources, disks, {})
        said = rich.read(card[1])
        rows = [r.split()[:4] for r in said.splitlines()]
        self.assertEqual(rows.count(["/media/ssd", "SSD", "60B", "100B"]), 2, "a row a mount on each server")
        self.assertIn("s1 /media/hdd 80%, s2 /media/hdd 80%", card[0], "the fullest of each server")
        self.assertEqual(thread, [], "nobody is counted")

    def test_a_raid_volume_is_what_its_drives_are(self):
        """A controller's volume of SSDs read HDD, the controller's own rotational flag
        (2026-12-26)."""

        def drives(controller, dg, *media):
            return [series(1, controller=controller, dg=dg, media=m) for m in media]

        prom = Prom({
            "raid_pd_info": [*drives("0", "0", "SSD"), *drives("0", "1", "HDD"), *drives("0", "2", "HDD", "SSD"),
                             *drives("0", "3", "")],
            "raid_vd_info": [series(1, controller="0", dg=dg, device=device)
                             for dg, device in (("0", "/dev/sda"), ("1", "/dev/sdb"), ("2", "/dev/sdc"),
                                                ("3", "/dev/sdd"), ("4", "/dev/sde"), ("1", ""))]})  # fmt: skip
        self.assertEqual(site_usage.raid_media(prom), {"sda": "SSD", "sdb": "HDD", "sdc": "HDD"})


class EveryMount(unittest.TestCase):
    """Each server's every mount and its largest users on each, the servers in the sources'
    order (the site's failover order), never by name. Two mounts a server were chosen by
    the config, so a disk that filled up was the one nobody saw (2026-12-24)."""

    def test_each_servers_people_by_mount_in_the_sites_order(self):
        def used(user, filesystem, n):
            return series(n, user=user, filesystem=filesystem)

        sources = site_usage.load(
            [{"name": n, "url": f"http://{n}:9090"} for n in ("zeta", "alpha")], "c.json"
        )
        answers = {"disk_quota_used_bytes": [used("ann", "/", 30), used("bob", "/", 70), used("root", "/", 99),
                                             used("ann", "/media/ssd", 100), used("cat", "/media/hdd", 5)]}  # fmt: skip
        proms = {"http://zeta:9090": Prom(answers), "http://alpha:9090": Prom({})}
        disks = [{"source": s, "mount": m, "kind": "SSD", "size": 200, "used": 100}
                 for s in ("zeta", "alpha") for m in ("/", "/media/hdd", "/media/ssd")]  # fmt: skip
        with mock.patch.object(site_usage, "client", lambda s, timeout=None: proms[s.url]):
            people = site_usage.collect_people(sources, disks, {"ann", "bob", "cat"}, [])
        self.assertEqual(people[("zeta", "/")], [("bob", 70.0), ("ann", 30.0)], "the roster's, not root")
        (_, blocks), thread = site_usage.disk_message("2027-01-15", sources, disks, people)
        said = rich.read(blocks)
        self.assertLess(said.index("zeta"), said.index("alpha"), "the site's order of its hosts")
        rows = [line.split() for line in said.splitlines()]
        self.assertIn(["User", "Total", "/", "/media/hdd", "/media/ssd"], rows)
        self.assertIn(["ann", "130B", "30B", "-", "100B"], rows, "every mount in one row")
        self.assertIn(["cat", "5B", "-", "5B", "-"], rows)
        self.assertEqual(
            [t.split()[0] for t, _ in thread], ["zeta"], "a server nobody is counted on has none"
        )

    def test_copies_that_share_blocks_are_said_where_people_add_up_to_more_than_is_used(self):
        """One person's use was shown above the whole disk's (XFS reflinks, 2026-12-26)."""
        disk = {"source": "node1", "mount": "/data", "kind": "SSD", "size": 100.0, "used": 60.0}
        for held, said in ((90.0, True), (50.0, False)):
            note = site_usage.shared_note([disk], {"/data": [("kim", held)]})
            self.assertEqual(note.startswith("On /data people hold more than is used: copies"), said)

    def test_the_one_filling_a_small_disk_is_named_beside_the_largest_of_all(self):
        tops = {"/big": [(f"u{i}", 1000.0 - i) for i in range(20)], "/": [("small", 9.0), ("u1", 1.0)]}
        table = site_usage.people_table(["/", "/big"], tops, 5)
        self.assertEqual(
            [r.split()[0] for r in table.splitlines()[2:8]], ["u0", "u1", "u2", "u3", "u4", "small"]
        )


class TopPeople(unittest.TestCase):
    ROWS = [
        {"user": "ann", "gpu_type": "a40", "qos": "low", "held": 30.0, "idle": 3.0},
        {"user": "ann", "gpu_type": "a10", "qos": "high", "held": 60.0, "idle": 0.0},
        {"user": "ann", "gpu_type": "a10", "qos": report.OUTSIDE_SLURM, "held": 10.0, "idle": 7.0},
        {"user": "ann", "gpu_type": "a10", "qos": "low", "held": 0.01, "idle": 0.0},
        {"user": "bob", "gpu_type": "a40", "qos": "low", "held": 5.0, "idle": 5.0},
    ]

    def test_a_row_for_each_gpu_type_and_a_column_for_each_qos(self):
        """The type and the QoS were one phrase ("rtx medium: 130h"), hard to tell
        apart: each has its own column, a person's total on their first row alone."""
        text = rich.read(report.hours_part(self.ROWS))
        self.assertEqual(text.split("```")[1].strip("\n").splitlines(), [
            "User  Total  GPU   low  high  unmanaged  Idle",
            "ann    100h  a40   30h     -          -   10%",
            "             a10     -   60h        10h   10%",
            "bob    5.0h  a40  5.0h     -          -  100%",
        ])  # fmt: skip

    # Two teams' QoS of one priority in the site's own order, one named after neither tier.
    SITE = ("low", "medium", "high_b", "high_a", "team1", "urgent")

    def test_each_qos_is_a_column_by_its_own_name_in_the_sites_order(self):
        """2026-12-26: a team's QoS stood under High beside the QoS high, so neither
        figure could be read; never two QoS under one heading."""
        rows = [{"user": u, "gpu_type": "a40", "qos": q, "held": h, "idle": 0.0}
                for u, q, h in (("ann", "high_a", 30.0), ("ann", "low", 20.0), ("bob", "high_b", 11.0), ("bob", "gone", 10.0), ("bob", "high_x", 9.0), ("ann", "team1", 12.0))]  # fmt: skip
        with mock.patch.object(report.order, "_rules", lambda path: {"qos_order": self.SITE}):
            text = rich.read(report.hours_part(rows))
        self.assertEqual(text.split("```")[1].strip("\n").splitlines(), [
            "User  Total  GPU  low  high_b  high_a  high_x  team1  gone  Idle",
            "ann     62h  a40  20h       -     30h       -    12h     -    0%",
            "bob     30h  a40    -     11h       -    9.0h      -   10h    0%",
        ])  # fmt: skip

    def test_a_type_is_named_once_and_the_qos_below_it_in_the_sites_order(self):
        rows = [{"user": "ann", "gpu_type": kind, "qos": qos, "held": 10.0, "idle": 0}
                for kind in ("a40", "h100") for qos in ("low", "team1", "high_a", "high_b", "gone", "", report.OUTSIDE_SLURM)]  # fmt: skip
        with mock.patch.object(report.order, "_rules", lambda path: {"qos_order": self.SITE}):
            text = rich.read(report.kinds_part(rows))
        table = text.split("```")[1].strip("\n").splitlines()[1:]
        qos = ["low", "high_b", "high_a", "team1", "gone", report.OUTSIDE_SLURM, "-"]
        self.assertEqual([line[: line.index("  10h")].split() for line in table],
                         [["a40", "low"], *[[q] for q in qos[1:]], ["h100", "low"], *[[q] for q in qos[1:]]])  # fmt: skip

    def test_each_type_and_qos_names_its_largest_users(self):
        rows = [
            {"user": f"u{i}", "gpu_type": "a40", "qos": "low", "held": 10.0 + i, "idle": 0} for i in range(5)
        ]
        self.assertIn("u4 14h, u3 13h, u2 12h\n", rich.read(report.kinds_part(rows)))


class Lacking(unittest.TestCase):
    """A server that did not answer keeps its place in the message, which says so, and the
    message is drawn again once it does (2026-12-24: two servers that were off at nine were
    in the day's storage message neither then nor after they came back)."""

    CFG = {**REPORT, "sources": site_usage.load(SOURCES[:2], "c.json"), "channel": "C1", "idle_util_threshold": 5,
           "idle_hours": 1, "people": {}, "disk_mounts": "/"}  # fmt: skip

    def test_a_server_without_disks_has_its_part_and_says_why(self):
        sources = site_usage.load(
            [{"name": n, "url": f"http://{n}:9090"} for n in ("one", "off", "bare")], "c.json"
        )
        disks = [{"source": "one", "mount": "/", "kind": "SSD", "size": 200, "used": 100}]
        card, _ = site_usage.disk_message("2027-01-15", sources, disks, {}, ["off: refused: no route"])
        said = rich.read(card[1])
        self.assertLess(said.index("one"), said.index("off"), "in the sources' order")
        self.assertLess(said.index("off"), said.index(site_usage.NO_ANSWER))
        self.assertLess(said.index("bare"), said.index(site_usage.NO_FIGURES))
        self.assertIn("one / 50%, off no figures, bare no figures", card[0])

    def test_a_silent_server_is_a_node_out_and_never_a_page_of_zeros(self):
        class Off:
            def query(self, expr, at=None):
                raise RuntimeError("no route")

        with mock.patch.object(site_usage, "client", lambda s, timeout=None: Off()):
            missing = []
            figures = site_usage.gpus_now(self.CFG["sources"], missing)
        self.assertEqual(report.site_sample(figures, 1_800_000_000)["down"], 2)
        text, blocks = report.site_thread(self.CFG, [], figures, missing)[0]
        self.assertEqual(text, "s1: no answer")
        self.assertIn(site_usage.NO_ANSWER, rich.read(blocks))
        self.assertNotIn("0h", rich.read(blocks))

    def drawn_again(self, lacks, up):
        """What complete() draws of LACKS (slack.lacking's rows) with the servers UP answering."""
        now, drawn, failures = 1_800_000_000, [], []

        def draws(what):
            return lambda *a, **k: drawn.append((what, a))

        state = {"site_past": {report.dates.day(now - 86400): [{"t": 1}], "2020-01-01": []}}
        with mock.patch.multiple(
            report, channel_id=lambda s, c: c, lacking=lambda *a: lacks,
            site_disks=lambda cfg, day: (day, [], {}), keep_disk=draws("disk"),
            week_message=draws("week"), month_message=draws("month"), keep=draws("day"),
            site_hours=lambda *a, **k: [], site_day_summary=lambda c, d, r, m, samples: (samples, []),
        ), mock.patch.object(site_usage, "answers", lambda s: s.name in up):  # fmt: skip
            report.complete(None, self.CFG, None, state, now, failures)
        self.assertEqual(failures, [])
        self.assertNotIn("2020-01-01", state["site_past"], "kept no longer than it is drawn again")
        return drawn

    def test_each_message_that_lacks_a_server_is_drawn_again_once_it_answers(self):
        now = 1_800_000_000
        day = report.dates.day
        lacks = [
            (f"{report.MONTH_KEY} 2026-12-01", ["s1"]),
            (f"{report.WEEK_KEY} 2027-01-11", ["s1", "s2"]),
            (f"{report.DISK_KEY} {day(now - 86400)}", ["s1"]),
            (f"{report.DAY_KEY} {day(now - 86400)}", ["s1"]),
            (f"{report.DAY_KEY} {day(now)}", ["s1"]),
        ]
        self.assertEqual(self.drawn_again(lacks, ()), [], "none while the server is still off")
        got = self.drawn_again(lacks, ("s1",))
        self.assertEqual([k for k, _ in got], ["month", "week", "disk", "day"], "not today's day")
        # Each by the days its key names, never by when it was posted.
        minute = report.dates.minute
        self.assertEqual([minute(t) for t in got[0][1][3:]], ["2026-12-01 00:00", "2027-01-01 00:00"])
        self.assertEqual(minute(got[1][1][3]), "2027-01-11 00:00")
        self.assertEqual(got[2][1][2:4], (day(now - 86400), day(now - 86400)))
        self.assertEqual(got[-1][1][3], [{"t": 1}], "the day's own samples")


class Periods(unittest.TestCase):
    def test_a_sites_week_has_each_source_in_its_thread(self):
        cfg = {
            **REPORT,
            "sources": site_usage.load(SOURCES[:2], "c.json"),
            "channel": "C1",
            "idle_util_threshold": 5,
        }
        rows = [{"user": "u", "gpu_type": "t1", "qos": "high", "held": 2.0, "idle": 1.0, "source": "s1"}]
        posted = []

        class Slack:
            def post(self, channel, text, blocks=None, thread_ts=None, **kw):
                posted.append((channel, text, thread_ts))
                return "1.0"

        card = report.render_week(rows, 5, now=1_800_000_000)
        args = mock.Mock(to="C1", dry_run=False)
        with mock.patch.object(report, "preview_channel", lambda slack, to: to):
            report.post_period(Slack(), cfg, args, "gpu-week d", card, rows, ["s2: down"])
        self.assertEqual([p[2] for p in posted], [None, "1.0", "1.0"], "the card, then a page a source")
        self.assertEqual([p[1].split(":")[0] for p in posted[1:]], ["s1", "s2"])
        kept = []
        pinned = mock.Mock()
        with mock.patch.multiple(report, keep=lambda *a, **k: kept.append((a[2], k)) or {"channel": "C1"},
                                 pin_newest=pinned):  # fmt: skip
            args = mock.Mock(to=None, dry_run=False)
            report.post_period(None, cfg, args, "gpu-week d", card, rows, ["s2: down"])
        self.assertEqual(kept, [("gpu-week d", {"about": {"lacks": ["s2"]}})], "drawn again with s2 later")
        pinned.assert_called_once()


class Day(unittest.TestCase):
    def test_the_sites_day_message_is_kept_and_a_new_day_draws_the_last_once_more(self):
        cfg = {**REPORT, "sources": site_usage.load(SOURCES[:2], "c.json"), "channel": "C1", "idle_util_threshold": 5,
               "idle_hours": 1}  # fmt: skip
        rows = [{"user": "u", "gpu_type": "t1", "qos": "high", "held": 4.0, "idle": 1.0, "source": "s2"}]
        rest = {"outside": 0, "waiting": (0, 0), "down": 0, "idle": []}
        figures = {
            "s1": {"held": 1, "configured": 8, "util": 0.2, **rest},
            "s2": {"held": 3, "configured": 8, "util": 0.6, **rest},
        }
        kept, state = [], {"site_day": {}}

        def keep(slack, channel, key, card, thread, record, about=None):
            kept.append((key, card[0], [t for t, _ in thread], record))
            return {"channel": channel, "ts": key}

        def hours(cfg, start, end, missing, timeout=None):
            missing.append("s1: down")
            return rows

        with mock.patch.multiple(report, keep=keep, pin_newest=mock.Mock(), site_hours=hours), \
                mock.patch.object(site_usage, "gpus_now", lambda sources, missing, idle: figures):  # fmt: skip
            report.record_site_day(None, cfg, state, 1_800_000_000)
            report.record_site_day(None, cfg, state, 1_800_000_000 + 600)
            report.record_site_day(None, cfg, state, 1_800_000_000 + 86400)
        day = report.dates.day(1_800_000_000)
        self.assertEqual(
            [k[0] for k in kept],
            [f"{report.DAY_KEY} {day}"] * 3 + [f"{report.DAY_KEY} {report.dates.day(1_800_086_400)}"],
        )
        self.assertIn("GPUs allocated 4/16 (25%), Average GPU utilization 50%", kept[0][1])
        self.assertEqual(kept[0][2], ["s1: no answer", "s2: 4.0h"])
        self.assertIsNone(kept[0][3])
        self.assertEqual(
            kept[1][3], {"channel": "C1", "ts": f"{report.DAY_KEY} {day}"}, "drawn again in place"
        )
        self.assertIn("Peak GPUs allocated 4/16 (25%)", kept[2][1], "the last day's summary, as a cluster's")
        self.assertIsNone(kept[3][3], "a new day's message")
        self.assertEqual(state["site_day"]["date"], report.dates.day(1_800_086_400))

    def test_the_day_another_host_kept_is_finished_by_the_one_that_took_over(self):
        now, target = 1_800_086_400, {"posts_with": "x.target", "channel": "C1"}
        yesterday = report.dates.day(1_800_000_000)
        with mock.patch.multiple(report, channel_id=lambda s, c: c, find=lambda *a, **k: ["1.0"]):
            old = {"date": report.dates.day(now - 9 * 86400), "kept": {"ts": "0"}}
            self.assertEqual(
                report.unfinished_days(None, target, old, now),
                [(old["date"], {"ts": "0"}), (yesterday, None)],
            )
            self.assertEqual(report.unfinished_days(None, target, {}, now), [(yesterday, None)])
            mine = {"date": yesterday, "kept": {"ts": "2"}}
            self.assertEqual(report.unfinished_days(None, target, mine, now), [(yesterday, {"ts": "2"})])
        with mock.patch.multiple(report, channel_id=lambda s, c: c, find=lambda *a, **k: []):
            self.assertEqual(report.unfinished_days(None, target, {}, now), [], "never posted anew")
        self.assertEqual(report.unfinished_days(None, {"posts_with": "", "channel": "C1"}, {}, now), [])


class WhoPosts(unittest.TestCase):
    """2026-12-22: the site's messages were pinned to one server by its name in the config,
    so they stopped with it while every other one-host service moved on."""

    def stands_by(self, state, target="x.target", **args):
        given = mock.Mock(dry_run=args.get("dry_run", False), to=args.get("to"))
        with mock.patch.object(report.proc, "outcome", lambda *a, **k: (0, state, "")):
            return report.stands_by({"posts_with": target}, given)

    def test_the_host_the_one_host_services_run_on_posts(self):
        self.assertFalse(self.stands_by("active"))
        self.assertTrue(self.stands_by("inactive"))
        self.assertFalse(self.stands_by("inactive", target=""), "one host has the report")
        self.assertFalse(self.stands_by("inactive", to="C9"), "a preview posts where it runs")

    def test_no_answer_is_no_reason_to_be_silent(self):
        with self.assertRaises(RuntimeError):
            self.stands_by("")


if __name__ == "__main__":
    unittest.main()
