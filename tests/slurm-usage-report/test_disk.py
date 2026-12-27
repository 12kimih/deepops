"""The daily disk usage report, cluster_tools.disk_report, its run in
cluster_tools.usage_report --disk, and the runs that tell people about their files (--alerts
and --morning; no cluster needed)."""

import argparse
import contextlib
import io
import json
import os
import sys
import re
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROLES = Path(__file__).resolve().parents[2] / "roles"
sys.path.insert(0, str(ROLES / "cluster_tools_lib/files"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/lib"))
from cluster_tools import cards, disk_report, rich  # noqa: E402
from cluster_tools import usage_report as report  # noqa: E402
from fake_slack import FakeDM, stopped_at  # noqa: E402

NOW = 1_800_000_000
G = 2**30
# The last day that has ended at NOW, its midnight and the next.
START, END = report.last_day(NOW)
DAY = report.dates.day(START)


def row(value, **labels):
    return {
        "metric": {"instance": f"{labels.get('host', 'login')}:9100", **labels},
        "value": [NOW, str(value)],
    }


class Prom:
    """Answers by metric name: at the midnight that began the last whole day before NOW, and
    earlier, what was held BEFORE."""

    def __init__(self, now, before=None, disks=True):
        self.now, self.before, self.disks, self.asked = now, before or {}, disks, []

    def query(self, expr, at=None):
        # Of a host silent now what it last did (disk_report.lately): no host here is.
        if m := re.fullmatch(r"\((.*) or \(last_over_time\(.*\)\)", expr):
            expr = m.group(1)
        self.asked.append(expr)
        answers = self.before if at is not None and at <= NOW - disk_report.DAY else self.now
        if expr.startswith("max by (instance, host, mountpoint)"):
            if not self.disks:
                return []
            name = expr.split("(", 2)[2].split(")")[0]
            return answers.get(name, [])
        name = expr.split("{")[0]
        kind = expr.split('kind="')[1].split('"')[0] if 'kind="' in expr else None
        return [r for r in answers.get(name, []) if kind is None or r["metric"].get("kind") == kind]


def site():
    now = {
        "disk_quota_used_bytes": [
            row(18 * G, host="login", filesystem="/", user="alice"),
            row(21 * G, host="login", filesystem="/", user="bob"),
            row(2 * G, host="login", filesystem="/", user="carol"),
        ],
        "disk_quota_limit_bytes": [
            row(15 * G, host="login", filesystem="/", user=u, kind="warn") for u in ("alice", "bob", "carol")
        ]
        + [row(20 * G, host="login", filesystem="/", user=u, kind="hard") for u in ("alice", "bob", "carol")],
        "disk_quota_used_inodes": [
            row(10, host="login", filesystem="/", user=u) for u in ("alice", "bob", "carol")
        ],
        "disk_quota_project_used_bytes": [
            row(7 * G, host="nfs", filesystem="/home", project="/home/shared/datasets", project_id="101")
        ],
        "disk_quota_project_limit_bytes": [
            row(10 * G, host="nfs", filesystem="/home", project="/home/shared/datasets", kind="hard")
        ],
        "node_filesystem_size_bytes": [
            row(400 * G, host="login", mountpoint="/"),
            row(1000 * G, host="nfs", mountpoint="/home"),
        ],  # fmt: skip
        "node_filesystem_avail_bytes": [
            row(100 * G, host="login", mountpoint="/"),
            row(500 * G, host="nfs", mountpoint="/home"),
        ],  # fmt: skip
        "disk_quota_last_success_timestamp_seconds": [
            row(NOW - 60, host="login"),
            row(NOW - 7200, host="nfs"),
        ],
    }
    before = {
        "disk_quota_used_bytes": [
            row(15 * G, host="login", filesystem="/", user="alice"),
            row(21 * G, host="login", filesystem="/", user="bob"),
        ],  # fmt: skip
        "disk_quota_project_used_bytes": [
            row(7 * G, host="nfs", filesystem="/home", project="/home/shared/datasets", project_id="101")
        ],
        "node_filesystem_avail_bytes": [row(110 * G, host="login", mountpoint="/")],
    }
    return Prom(now, before)


def text_of(blocks):
    return rich.read([b for b in blocks if b["type"] != "header"])


class CollectTests(unittest.TestCase):
    def test_usage_levels_growth_and_disks(self):
        data = disk_report.collect(site(), NOW, since=START)
        alice = data["users"][("login", "/", "alice")]
        self.assertEqual(
            (alice["used"], alice["before"], alice["warn"], alice["hard"]), (18 * G, 15 * G, 15 * G, 20 * G)
        )
        self.assertIsNone(data["users"][("login", "/", "carol")]["before"], "not counted a day ago")
        self.assertEqual(
            data["disks"][("login", "/")], {"size": 400 * G, "avail": 100 * G, "avail_before": 110 * G}
        )
        self.assertEqual(set(data["disks"]), {("login", "/"), ("nfs", "/home")})
        self.assertEqual(data["projects"][("nfs", "/home", "/home/shared/datasets")]["hard"], 10 * G)

    def test_the_disks_in_the_inventorys_order(self):
        """The card, its thread and `usage storage` list the hosts in the inventory's order
        (cluster_tools.site hosts: the login node first), not by name."""
        from cluster_tools import site as site_facts

        self.assertEqual(list(disk_report.collect(site(), NOW)["disks"]), [("login", "/"), ("nfs", "/home")])
        with tempfile.TemporaryDirectory() as d:
            facts = Path(d) / "cluster.json"
            facts.write_text(json.dumps({"hosts": ["nfs", "login"]}))
            with mock.patch.object(site_facts, "PATH", str(facts)):
                data = disk_report.collect(site(), NOW)
                self.assertEqual(list(data["disks"]), [("nfs", "/home"), ("login", "/")])
                (_, card), _ = disk_report.render(data, DAY)
                shown = rich.read(card)
                self.assertLess(shown.index("nfs:/home"), shown.index("login:/"))

    def test_the_disks_are_only_those_counted(self):
        prom = site()
        disk_report.collect(prom, NOW)
        disk = [e for e in prom.asked if "node_filesystem_size_bytes" in e][0]
        self.assertIn("and on (instance, mountpoint) label_replace(", disk)
        self.assertIn('"mountpoint", "$1", "filesystem"', disk)

    def test_a_place_only_counted_is_the_operators(self):
        """A filesystem whose space nobody has a level on (a login node's
        own disk) is left out of the report, card, thread and folders alike, named in
        "hidden"; while no place has a level, every counted place shows."""
        prom = site()
        prom.now["disk_quota_used_bytes"].append(row(5 * G, host="nfs", filesystem="/", user="alice"))
        prom.now["node_filesystem_size_bytes"].append(row(100 * G, host="nfs", mountpoint="/"))
        prom.now["disk_cleanup_candidate_bytes"] = [
            row(G, host="nfs", filesystem="/", path="/x", user="alice")
        ]
        prom.now["disk_cleanup_candidate_unused_days"] = [
            row(90, host="nfs", filesystem="/", path="/x", user="alice")
        ]
        data = disk_report.collect(prom, NOW)
        self.assertEqual(list(data["disks"]), [("login", "/"), ("nfs", "/home")])
        self.assertEqual(data["hidden"], [("nfs", "/")])
        self.assertEqual(data["cleanup"], {})
        (text, card), thread = disk_report.render(data, DAY)
        for shown in (text, text_of(card), *(text_of(b) for _, b in thread)):
            self.assertNotIn("nfs:/ ", shown.replace("nfs:/home", ""))
        self.assertIn(("nfs", "/", "alice"), data["users"], "still counted: `usage storage` shows it")
        prom = Prom({"disk_quota_used_bytes": [row(5 * G, host="nfs", filesystem="/", user="alice")]})
        self.assertEqual(list(disk_report.collect(prom, NOW)["disks"]), [("nfs", "/")], "no level anywhere")

    def test_a_guard_on_a_hosts_own_disk_is_left_out_though_limited(self):
        """A login node's own disk gets everyone's limit, but is no place
        people keep data: disk_quota_filesystem_reported 0 leaves it out of the report,
        named in "hidden"; the person's own figures stay in "users" (`usage storage`, DMs)."""
        prom = site()
        prom.now["disk_quota_filesystem_reported"] = [row(0, host="login", filesystem="/"),
                                                      row(1, host="nfs", filesystem="/home")]  # fmt: skip
        data = disk_report.collect(prom, NOW)
        self.assertEqual(list(data["disks"]), [("nfs", "/home")])
        self.assertEqual(data["hidden"], [("login", "/")])
        self.assertEqual(disk_report.over_warn(data)[0][:3], ("login", "/", "bob"), "still told by DM")
        (text, card), _ = disk_report.render(data, DAY)
        self.assertNotIn("login:/", text + text_of(card))

    def test_the_largest_users_are_people(self):
        """The card's largest users are the roster's (PEOPLE): root and the services stay
        in the thread's table of everyone else."""
        prom = site()
        prom.now["disk_quota_used_bytes"].append(row(90 * G, host="login", filesystem="/", user="root"))
        (_, card), _ = disk_report.render(
            disk_report.collect(prom, NOW), DAY, people={"alice", "bob", "carol"}
        )
        top = text_of(card).split(cards.TOP_TITLE + "\n", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(top, "```\nUser   Used\nbob     21G\nalice   18G\ncarol    2G\n```")

    def test_nothing_counted_is_none(self):
        self.assertIsNone(disk_report.collect(Prom({}), NOW))

    def test_a_host_label_or_the_instance(self):
        self.assertEqual(disk_report.host_of({"host": "a", "instance": "b:9100"}), "a")
        self.assertEqual(disk_report.host_of({"instance": "b:9100"}), "b")


class LevelTests(unittest.TestCase):
    def entry(self, **kw):
        return dict({"used": 0, "warn": 0, "hard": 0, "inodes": 0, "inode_warn": 0, "inode_hard": 0}, **kw)

    def test_hard_first_then_warn_and_files_too(self):
        self.assertEqual(disk_report.past(self.entry(used=20, warn=15, hard=20))[0][3], "hard")
        self.assertEqual(disk_report.past(self.entry(used=16, warn=15, hard=20)), [("space", 16, 15, "warn")])
        self.assertEqual(
            disk_report.past(self.entry(used=15, warn=15, hard=20)), [], "at the warn level is not past it"
        )
        self.assertEqual(
            disk_report.past(self.entry(inodes=600, inode_warn=500)), [("files", 600, 500, "warn")]
        )
        self.assertEqual(disk_report.past(self.entry(used=99)), [], "no levels, nothing past")

    def test_worst_first(self):
        data = disk_report.collect(site(), NOW)
        self.assertEqual([r[2] for r in disk_report.over_warn(data)], ["bob", "alice"])


class RenderTests(unittest.TestCase):
    def test_card_and_thread(self):
        data = disk_report.collect(site(), NOW, since=START)
        (text, card), thread = disk_report.render(data, DAY)
        self.assertIn("login:/ 75%", text)
        self.assertIn("2 over the warning level", text)
        body = text_of(card)
        # A part per filesystem, its gauge, then its people as bullets,
        # named as text (the status channel mentions no one: decision 12).
        login = body[body.index("login:/\n") : body.index("nfs:/home\n")]
        self.assertIn("`████████░░  75%` 100G free of 400G, +10G in a day", login)
        self.assertIn(f"{disk_report.PAST_TITLE}\n- :red_circle: bob: 21G (over the limit 20G)", login)
        self.assertIn("- :large_orange_circle: alice: 18G (over the warning level 15G, limit 20G)", login)
        # The largest users first, then everyone past a level.
        self.assertIn(
            f"{cards.TOP_TITLE}\n```\nUser   Used\nbob     21G\nalice   18G\ncarol    2G\n```", login
        )
        self.assertNotIn("carol", login[login.index(disk_report.PAST_TITLE) :], "carol is past no level")
        self.assertNotIn("<@", str(card), "a record never mentions")
        self.assertIn("nfs: last figures ", body, "a host not reported lately is named")
        self.assertNotIn("login: last figures", body)
        details = text_of(thread[0][1])
        self.assertIn("Usage by user: login:/\n", details)
        self.assertIn("carol", details, "every person, none cut")
        self.assertNotIn("more", details)
        self.assertIn("alice   18G    +3G", details)
        self.assertIn("/home/shared/datasets  nfs:/home    7G      0", details)
        for blocks in [card] + [b for _, b in thread]:
            self.assertLessEqual(len(blocks), 50)

    def test_how_full_a_filesystem_is_shows_on_its_gauge_alone(self):
        """The "disk nearly full" part and its DM told the same people
        what their own levels do, twice; a fuller filesystem names nobody of its own. Its
        largest users show every day, however full, and are told nothing."""
        data = disk_report.collect(site(), NOW)
        (text, card), _ = disk_report.render(data, DAY)
        self.assertIn("`████████░░  75%`", text_of(card))
        self.assertNotIn("free space", text_of(card))
        self.assertFalse(hasattr(disk_report, "fill_rows"), "retired whole")
        for avail in (100, 390):
            prom = site()
            prom.now["node_filesystem_avail_bytes"][0] = row(avail * G, host="login", mountpoint="/")
            (_, card), _ = disk_report.render(disk_report.collect(prom, NOW), DAY)
            self.assertIn(f"{cards.TOP_TITLE}\n```\nUser   Used\nbob     21G", text_of(card))

    def test_rows_carry_the_circles_section_names_none(self):
        """An orange circle before a person or project past a warning
        level, a red one at a limit; none before a section's name; a divider between the
        filesystems and a blank line between the groups within one."""
        from cluster_tools import cards

        data = disk_report.collect(site(), NOW, since=START)
        (_, card), _ = disk_report.render(data, DAY)
        shown = rich.read(card)
        self.assertIn("- :red_circle: bob:", shown)
        self.assertIn("- :large_orange_circle: alice:", shown)
        for name in ("login:/", "nfs:/home", disk_report.PAST_TITLE):
            self.assertIn(f"\n{name}", "\n" + shown.replace(":bar_chart: ", ""))
            self.assertNotIn(f"circle: {name}", shown)
        self.assertEqual(
            sum(b == cards.DIVIDER for b in card),
            len(data["disks"]) + 1,
            "a divider before each filesystem and before what is missing",
        )
        self.assertIn("+10G in a day\n\n" + cards.TOP_TITLE, shown, "a blank line before a group")
        self.assertIn("carol    2G\n```\n\n" + disk_report.PAST_TITLE, shown, "and before the next")

    def test_past_an_enforced_limit_is_over_it_not_at_it(self):
        """2026-12-25: "19.9T (at the limit 5T)", from what stood before the limit came."""
        said = [disk_report.level_text("hard", used, 20, 20, lambda n: f"{n:.0f}T", *now)
                for used, now in ((20, ()), (20.3, ()), (60, ()), (20, (False,)))]  # fmt: skip
        self.assertEqual(said, ["한도 20T 도달", "한도 20T 도달", "한도 20T 초과", "한도 20T 초과"])

    def test_a_shared_filesystem_is_named_by_its_path_alone(self):
        """ "/home" is the same on every node, so no host before it; a
        node's own disk ("login:/") keeps its host. Shared means the nodes mount it over NFS
        (disk_report.EXPORTS, node_mountstats' export label)."""
        prom = site()
        prom.now["disk_quota_project_used_bytes"].append(
            row(19 * G, host="nfs", filesystem="/home", project="shared-data")
        )
        prom.now["disk_quota_project_limit_bytes"] += [
            row(20 * G, host="nfs", filesystem="/home", project="shared-data", kind="hard"),
            row(18 * G, host="nfs", filesystem="/home", project="shared-data", kind="warn"),
        ]
        prom.now[disk_report.EXPORTS] = [row(1, export="nfs:/home")]
        data = disk_report.collect(prom, NOW)
        (_, card), _ = disk_report.render(data, DAY)
        body = text_of(card)
        self.assertIn("shared-data (/home): 19G", body)
        self.assertNotIn("nfs:/home", body)
        self.assertIn("login:/", body, "a node's own disk keeps its host")
        self.assertEqual(disk_report.where("nfs", "/home", True), "/home")
        self.assertEqual(disk_report.where("login", "/"), "login:/")

    def test_a_project_past_its_warn_level_is_on_the_card(self):
        # The shared data's budget (cluster_tools.shared_data): 20G hard, warned at 90%.
        prom = site()
        prom.now["disk_quota_project_used_bytes"].append(
            row(19 * G, host="nfs", filesystem="/home", project="shared-data")
        )
        prom.now["disk_quota_project_limit_bytes"] += [
            row(20 * G, host="nfs", filesystem="/home", project="shared-data", kind="hard"),
            row(18 * G, host="nfs", filesystem="/home", project="shared-data", kind="warn"),
        ]
        (_, card), _ = disk_report.render(disk_report.collect(prom, NOW), DAY)
        body = text_of(card)
        self.assertIn(disk_report.PROJECTS_TITLE, body)
        self.assertIn(
            "- :large_orange_circle: shared-data (nfs:/home): 19G, over the warning level 18G, limit 20G",
            body,
        )
        self.assertNotIn("/home/shared/datasets*", body, "7G of a 10G limit is past nothing")

    def test_folders_worth_cleaning_in_the_thread(self):
        prom = site()
        prom.now["disk_cleanup_candidate_bytes"] = [
            row(300 * G, host="nfs", filesystem="/home", path="/home/alice/old", user="alice")
        ]
        prom.now["disk_cleanup_candidate_unused_days"] = [
            row(120, host="nfs", filesystem="/home", path="/home/alice/old", user="alice")
        ]
        data = disk_report.collect(prom, NOW)
        _, thread = disk_report.render(data, DAY, stale_days=60)
        details = text_of(thread[0][1])
        self.assertIn(f"{disk_report.CLEANUP_TITLE}: nfs:/home", details)
        self.assertIn("Folders nobody has used for over 60 days", details)
        self.assertIn("/home/alice/old  alice  300G    120d", details)

    def test_people_ranked_everyone_else_in_a_table_of_their_own(self):
        data = disk_report.collect(site(), NOW)
        data["users"][("login", "/", "root")] = dict(data["users"][("login", "/", "carol")], used=160 * G)
        data["users"][("login", "/", "mysql")] = dict(data["users"][("login", "/", "carol")], used=16 * G)
        _, thread = disk_report.render(data, DAY, people={"alice", "bob", "carol"})
        details = text_of(thread[0][1])
        self.assertIn("Usage by user: login:/\n", details, "no count in a title")
        people, others = details.split(f"{disk_report.OTHERS_TITLE}: login:/")
        self.assertNotIn("root", people, "root is not ranked with the people")
        self.assertIn("Total    176G", others)
        self.assertIn("root     160G", others)
        self.assertIn("mysql     16G", others)
        _, thread = disk_report.render(data, DAY)
        self.assertIn("Usage by user: login:/\n", text_of(thread[0][1]), "no roster: everyone is ranked")

    def test_a_hard_limit_says_what_it_means_for_slurm_by_dm_only(self):
        """The card is a public record of where each person stands; what a limit means
        for their jobs is the DM's (the line repeated on every row)."""
        data = disk_report.collect(site(), NOW)
        (_, card), _ = disk_report.render(data, DAY)
        self.assertNotIn("Slurm", text_of(card))
        self.assertIn("bob: 21G (over the limit 20G)\n", rich.plain(text_of(card)))
        bob = disk_report.over_warn(data)[0]
        self.assertEqual(disk_report.dm_text(bob, True).split("\n"),
                         ["`login:/` 사용량 21G: 한도 20G 초과", "- 초과량: 1G",
                          "- 현재: 쓰기 거부, 새 잡 제출 보류 (한도 아래로 내려가면 해제)"])  # fmt: skip
        self.assertEqual(disk_report.dm_text(bob).split("\n")[-1], "- 현재: 쓰기 거부", "no holds: none said")

    def test_an_announced_limit_is_shown_now_its_day_said_once(self):
        """People see where they stand against the announced limits at
        once; writes are refused and jobs held only from the limit's day (disk_quota
        "from"). The card says the day once, for its filesystems, never on each person's
        row. No DM before the limit is enforced."""
        prom = site()
        day = NOW + 2 * disk_report.DAY
        prom.now["disk_quota_limit_from_timestamp_seconds"] = [
            row(day, host="login", filesystem="/", user=u) for u in ("alice", "bob", "carol")
        ]
        data = disk_report.collect(prom, NOW)
        start = f"{datetime.fromtimestamp(day):%Y-%m-%d}"
        bob, alice = disk_report.over_warn(data)
        self.assertEqual(bob[4][0][3], "hard", "past the announced hard")
        self.assertFalse(disk_report.enforced(bob[3]))
        self.assertFalse(disk_report.told_of(bob, disk_report.row_key(bob)), "announced: no DM")
        (_, card), _ = disk_report.render(data, DAY)
        text = text_of(card)
        self.assertIn("bob: 21G (over the limit 20G)\n", rich.plain(text))
        self.assertIn("alice: 18G (over the warning level 15G, limit 20G)\n", rich.plain(text))
        # Every place a person reads says the moment the limit starts,
        # its time too where it is not the day's first minute (a limit from 10:00 read
        # "from the 9th" in the card while the DM said the hour): the card's note, the
        # DM and `usage storage` take it from the one reading, starts_at.
        moment = f"{datetime.fromtimestamp(day):%Y-%m-%d %H:%M}"
        self.assertEqual(text.count(start), 1, "the moment once, in the note")
        self.assertIn(f"{cards.TITLES['limits_ahead']}\n- login:/ from {moment}", text)
        self.assertNotIn("at the limit", text, "nothing is refused yet")
        self.assertEqual(disk_report.starts_at(bob[3]), moment)
        self.assertFalse(disk_report.told_of(alice, disk_report.row_key(alice)))
        # A site whose limits start at 10:00 of a day: the card and the row of `usage`
        # each say that hour.
        ten = datetime(2026, 12, 9, 10, 0).timestamp()
        prom.now["disk_quota_limit_from_timestamp_seconds"] = [
            row(ten, host="login", filesystem="/", user=u) for u in ("alice", "bob", "carol")
        ]
        at_ten = disk_report.collect(prom, NOW)
        (_, card), _ = disk_report.render(at_ten, DAY)
        self.assertIn("- login:/ from 2026-12-09 10:00", text_of(card))
        self.assertEqual(disk_report.starts_text(disk_report.over_warn(at_ten)[0][3]), "2026-12-09 10:00부터")
        midnight = datetime.fromtimestamp(day).replace(hour=0, minute=0, second=0).timestamp()
        self.assertEqual(disk_report.starts_at({"from": midnight}), start, "a day's first minute: the day")

    def test_change(self):
        self.assertEqual(disk_report.change(5 * G, None), "new")
        self.assertEqual(disk_report.change(5 * G, 5 * G + 1000), "0")
        self.assertEqual(disk_report.change(4 * G, 5 * G), "-1G")

    def test_dm(self):
        """A DM at a hard limit only; past a warn level, none."""
        data = disk_report.collect(site(), NOW)
        rows = disk_report.over_warn(data)
        self.assertEqual([(r[2], disk_report.at_hard(disk_report.row_key(r))) for r in rows],
                         [("bob", True), ("alice", False)])  # fmt: skip
        self.assertEqual(
            disk_report.dm_text(rows[0]),
            "`login:/` 사용량 21G: 한도 20G 초과\n- 초과량: 1G\n- 현재: 쓰기 거부",
        )


class RunTests(unittest.TestCase):
    """usage_report --disk: posts the report naming everyone past a level as text, tells
    each at a hard limit by DM when due (decision 12: never a mention; nobody at a warn level), and posts nothing when no disk usage is counted."""

    CFG = dict(channel="#status", dm_log_channel="", prometheus_url="", slack_token="t", email_domain="",
               user_map={"alice": "UALICE", "bob": "UBOB"},
               people=["alice", "bob", "carol"], holds_on=False,
               stale_days=60,
               repeat_weeks=2, repeat_idle_gpu_hours=50, repeat_idle_share=0.5,
               admin_channel="#admins", admin_mention="<!subteam^SADMINS>", sources=[])  # fmt: skip

    def run_morning(self, *args, **kw):
        return self.run_disk(*args, run=report.morning, **kw)

    def run_disk(self, prom, *extra, state=None, now=NOW, run=report.disk):
        """(posts [(channel, text, blocks as text)], the failure, disk.json): one run at
        NOW (RUN: --disk, or --morning by run_morning), keeping its state in the directory STATE
        (a fresh one when None)."""
        posted, self.pinned, self.marks = [], [], []

        class Slack(FakeDM):
            token = "t"

            def __init__(self, *_, **__):
                pass

            def post(self, channel, text, blocks=None, thread_ts=None, cls=None, key=None,
                     metadata=None):  # fmt: skip
                if channel == "UBOB":
                    raise RuntimeError("Slack chat.postMessage failed: channel_not_found")
                posted.append((channel, text, rich.read(blocks)))
                if metadata:
                    self_.marks.append(metadata)
                return "ts"

        self_ = self

        def keep(slack_, channel, key, card, thread=(), record=None, **kw):
            """The day's card, kept: posted as the card was, its key noted."""
            self_.marks.append(key)
            posted.append((channel, card[0], rich.read(card[1])))
            for t, b in thread:
                posted.append((channel, t, rich.read(b)))
            return {"channel": "C" + channel[1:].upper(), "ts": "ts"}

        with tempfile.TemporaryDirectory() as fresh:
            d = state or fresh
            cfg = dict(self.CFG, state_file=f"{d}/state.json")
            args = mock.Mock(dry_run=False, to=None, day=None)
            for flag in extra:
                setattr(args, *flag)
            with (
                mock.patch.object(report, "Prometheus", lambda url: prom),
                mock.patch.object(report, "Slack", Slack),
                mock.patch.object(report, "keep", keep),
                mock.patch.object(report, "pin_newest", lambda *a: self.pinned.append(a[1:])),
                mock.patch.object(report.time, "time", lambda: now),
            ):
                try:
                    run(cfg, args)
                    error = None
                except RuntimeError as e:
                    error = str(e)
            saved = Path(f"{d}/disk.json")
            return posted, error, json.loads(saved.read_text()) if saved.exists() else None

    def run_limits(self, prom, state=None, now=NOW):
        """(DMs [(member, text)], the failure, disk-notices.json): the 5-minute run
        (usage_report --alerts) at NOW with no alert firing, which tells the disk hard
        limits (disk_due)."""
        posted = []

        class Slack(FakeDM):
            token = "t"

            def __init__(self, *_, **__):
                pass

            def post(self, channel, text, blocks=None, **kw):
                if channel == "UBOB":
                    raise RuntimeError("Slack chat.postMessage failed: channel_not_found")
                posted.append((channel, text))
                return "ts"

        with tempfile.TemporaryDirectory() as fresh:
            d = state or fresh
            cfg = dict(self.CFG, state_file=f"{d}/state.json")
            with (
                mock.patch.object(report, "Prometheus", lambda url: prom),
                mock.patch.object(report, "Slack", Slack),
                mock.patch.object(report.person_alerts, "collect", lambda prom: []),
                mock.patch.object(report, "cancel_jobs", lambda items, *a: items),
                mock.patch.object(report.time, "time", lambda: now),
            ):
                try:
                    report.alerts(cfg, mock.Mock(dry_run=False, to=None))
                    error = None
                except RuntimeError as e:
                    error = str(e)
            saved = Path(f"{d}/disk-notices.json")
            return posted, error, json.loads(saved.read_text()) if saved.exists() else None

    def test_report_and_notes_one_failure_named_at_the_end(self):
        posted, error, saved = self.run_disk(site())
        self.assertEqual(posted[0][0], "#status")
        self.assertEqual([p[0] for p in posted if p[0].startswith("U")], [], "the card's run sends no DM")
        self.assertIsNone(error)
        self.assertIsNone(saved, "the card is all it leaves")
        posted, error, saved = self.run_limits(site())
        self.assertEqual(posted, [], "alice past her warn level: no DM")
        self.assertIn("notifying bob", error)
        self.assertEqual(saved["told"], {})

    def test_the_days_card_is_dated_by_its_day_and_drawn_again_in_place(self):
        """The card is of the day that ended last, as its midnights left it: posted right after,
        later the same day or tried again, it is the same one message."""
        midnight = datetime.fromtimestamp(END)
        seen = set()
        for now in (
            midnight,
            midnight.replace(minute=5),
            midnight.replace(hour=3),
            midnight.replace(hour=23, minute=59),
        ):
            posted, error, _ = self.run_disk(site(), now=now.timestamp())
            self.assertIsNone(error)
            self.assertEqual(self.marks, [f"disk-day {DAY}"], now)
            seen.add(json.dumps(posted))
        self.assertEqual(len(seen), 1, "the same words and figures")
        self.assertIn(f"Daily storage usage {DAY}: ", posted[0][1])
        self.run_disk(site(), now=END + disk_report.DAY)
        self.assertEqual(self.marks, [f"disk-day {datetime.fromtimestamp(END):%Y-%m-%d}"], "the next day's")

    def test_the_newest_days_card_is_pinned(self):
        self.run_disk(site())
        [(channel, kinds, oldest)] = self.pinned
        self.assertEqual((channel, oldest), ("CSTATUS", NOW - report.PIN_LOOKBACK))
        # One of each report, the day's on top; the config names none that is off.
        self.assertEqual(
            list(kinds.items()), [(k, True) for k in ("gpu-day", "disk-day", "gpu-week", "gpu-month")]
        )
        self.run_disk(site(), ("to", "UME"))
        self.assertEqual(self.pinned, [], "a preview pins nothing")

    def test_no_dm_at_a_warn_level_and_everyone_named_on_the_card_every_day(self):
        """No notice ahead of a limit. alice past her warn level gets no
        DM, bob at his hard limit is tried every run until it reached him; the card names
        both."""
        with tempfile.TemporaryDirectory() as d:
            dms, error, saved = self.run_limits(site(), state=d)
            self.assertEqual(saved["told"], {}, "bob's DM failed: not told; alice: no DM")
            self.assertEqual(dms, [])
            self.assertIn("notifying bob", error)
            _, error, _ = self.run_limits(site(), state=d, now=NOW + 300)
            self.assertIn("notifying bob", error, "tried again the next run")
            posted, error, _ = self.run_disk(site(), state=d)
            self.assertNotIn("<@", posted[0][2])
            posted, error, _ = self.run_disk(site(), state=d, now=NOW + disk_report.DAY)
            self.assertEqual([p[0] for p in posted if p[0].startswith("U")], [])
            self.assertIn("- :large_orange_circle: alice:", posted[0][2])
            self.assertIn("- :red_circle: bob:", posted[0][2])

    def test_a_hard_limit_is_told_when_it_starts_and_after_it_cleared(self):
        """alice, past her warn level (no DM), reaches her hard limit the next day: told at
        once, not again while it lasts; back under it she is not told,
        and at it again after that she is."""
        with tempfile.TemporaryDirectory() as d:
            prom = site()
            _, _, saved = self.run_limits(prom, state=d)
            self.assertEqual(saved["told"], {})
            prom.now["disk_quota_used_bytes"][0] = row(21 * G, host="login", filesystem="/", user="alice")
            posted, _, saved = self.run_limits(prom, state=d, now=NOW + 300)
            self.assertEqual(
                [p[0] for p in posted if p[0] == "UALICE"], ["UALICE"], "the hard limit, within the run"
            )
            self.assertEqual(set(saved["told"]), {"login / alice hard"})
            posted, _, _ = self.run_limits(prom, state=d, now=NOW + disk_report.DAY)
            self.assertEqual([p[0] for p in posted if p[0] == "UALICE"], [], "not again while it lasts")
            posted, _, _ = self.run_disk(prom, state=d, now=NOW + disk_report.DAY)
            self.assertEqual([p[0] for p in posted if p[0] == "UALICE"], [], "nor at the day's card")
            prom.now["disk_quota_used_bytes"][0] = row(18 * G, host="login", filesystem="/", user="alice")
            posted, _, _ = self.run_limits(prom, state=d, now=NOW + 2 * disk_report.DAY)
            self.assertEqual([p[0] for p in posted if p[0] == "UALICE"], [], "back under: no DM")
            prom.now["disk_quota_used_bytes"][0] = row(21 * G, host="login", filesystem="/", user="alice")
            posted, _, _ = self.run_limits(prom, state=d, now=NOW + 3 * disk_report.DAY)
            self.assertEqual(
                [p[0] for p in posted if p[0] == "UALICE"], ["UALICE"], "at it again: a new start"
            )

    def test_a_scratch_cleanup_run_is_told_after_it_once(self):
        """Each person whose files a run of the scratch cleanup removed is
        told after it in one DM, once: how many and how much."""
        prom = site()
        prom.now.update({
            "scratch_space_purge_user_removed_timestamp_seconds": [row(NOW - 60, host="s1", user="alice")],
            "scratch_space_purge_user_removed_files": [row(12, host="s1", user="alice")],
            "scratch_space_purge_user_removed_bytes": [row(3 * G, host="s1", user="alice")],
        })  # fmt: skip
        with tempfile.TemporaryDirectory() as d:
            posted, error, _ = self.run_limits(prom, state=d, now=NOW + 300)
            self.assertNotIn("alice", error or "")
            told = [t for c, t in posted if c == "UALICE"]
            self.assertEqual(len(told), 1, posted)
            self.assertIn("정리 완료", told[0])
            self.assertEqual(json.loads(Path(d, "purged.json").read_text())["told"],
                             {f"purged s1 alice {NOW - 60}": NOW + 300})  # fmt: skip
            posted, _, _ = self.run_limits(prom, state=d, now=NOW + 600)
            self.assertEqual([c for c, _ in posted if c == "UALICE"], [], "once")

    def removed_site(self):
        prom = site()
        prom.now.update({
            "scratch_space_purge_user_removed_timestamp_seconds": [row(NOW - 60, host="s1", user="alice")],
            "scratch_space_purge_user_removed_files": [row(12, host="s1", user="alice")],
            "scratch_space_purge_user_removed_bytes": [row(3 * G, host="s1", user="alice")],
        })  # fmt: skip
        return prom

    def test_the_dm_after_a_cleanup_run_names_its_units_from_the_hosts_record(self):
        """The DM after a run lists the top-level units it removed, the
        largest first, from the cleanup host's record of that run (read here when the
        report runs on it), matched by the run's time; a record of another run names none."""
        with tempfile.TemporaryDirectory() as d:
            record = Path(d, "removed.json")
            units = [[f"/scratch/alice/run{i}/", i * G // 4, 1] for i in range(1, 4)]
            record.write_text(json.dumps({"at": NOW - 60, "people": {"alice": units}}))
            self.CFG = dict(
                RunTests.CFG,
                scratch_removed={
                    "record": str(record),
                    "key": "/k",
                    "user": "cluster-bot",
                    "known_hosts": "/kh",
                    "hosts": {"s1": ""},
                },
            )
            try:
                with mock.patch.object(report.scratch_space.proc, "run") as ssh:
                    posted, error, _ = self.run_limits(self.removed_site(), state=d, now=NOW + 300)
                ssh.assert_not_called()
                [told] = [t for c, t in posted if c == "UALICE"]
                self.assertIn("정리 완료", told)
                self.assertLess(
                    told.index("/scratch/alice/run3/"), told.index("/scratch/alice/run1/"), "largest first"
                )
                record.write_text(json.dumps({"at": NOW - 86400, "people": {"alice": units}}))
                err, fresh = io.StringIO(), os.path.join(d, "fresh")
                os.mkdir(fresh)
                with contextlib.redirect_stderr(err):
                    posted, _, _ = self.run_limits(self.removed_site(), state=fresh, now=NOW + 300)
                [told] = [t for c, t in posted if c == "UALICE"]
                self.assertIn("정리 완료", told, "the DM goes all the same")
                self.assertNotIn("/scratch/alice/", told, "a record of another run names nothing")
                self.assertIn("not of its run", err.getvalue())
            finally:
                self.CFG = RunTests.CFG

    def test_an_unreachable_cleanup_host_leaves_the_dm_without_its_units(self):
        with tempfile.TemporaryDirectory() as d:
            self.CFG = dict(RunTests.CFG, scratch_removed={
                "record": "/nonexistent", "key": "/k", "user": "cluster-bot", "known_hosts": "/kh",
                "hosts": {"s1": "192.0.2.9"}})  # fmt: skip
            failed = mock.Mock(
                returncode=255, stdout="", stderr="ssh: connect to host: Connection timed out\n"
            )
            err = io.StringIO()
            try:
                with mock.patch.object(report.scratch_space.proc, "run", return_value=failed) as ssh, \
                        contextlib.redirect_stderr(err):  # fmt: skip
                    posted, error, _ = self.run_limits(self.removed_site(), state=d, now=NOW + 300)
            finally:
                self.CFG = RunTests.CFG
            self.assertEqual(ssh.call_count, 1)
            self.assertIn("cluster-bot@192.0.2.9", ssh.call_args.args[0])
            self.assertNotIn("alice", error or "", "not a failure of the run")
            [told] = [t for c, t in posted if c == "UALICE"]
            self.assertIn("정리 완료", told)
            self.assertIn(
                "record on s1 could not be read", err.getvalue(), "the administrators' journal says why"
            )

    def test_the_removed_dm_lists_ten_units_at_most_and_counts_the_rest(self):
        entry = {"files": 1234, "bytes": 5 * G}
        head = f"정리 완료: {disk_report.files(1234)} ({disk_report.size(5 * G)})"
        self.assertEqual(disk_report.removed_dm_text(entry), head, "no record: as before")
        self.assertEqual(
            disk_report.removed_dm_text({**entry, "parts": None}), disk_report.removed_dm_text(entry)
        )
        three = [{"part": f"/scratch/alice/d{i}/", "bytes": (4 - i) * G, "files": 1} for i in range(1, 4)]
        self.assertEqual(
            disk_report.removed_dm_text({**entry, "parts": three}).splitlines(),
            [head, f"- `/scratch/alice/d1/`: {disk_report.size(3 * G)}",
             f"- `/scratch/alice/d2/`: {disk_report.size(2 * G)}", f"- `/scratch/alice/d3/`: {disk_report.size(G)}"],
        )  # fmt: skip
        many = [{"part": f"/scratch/alice/d{i:02}/", "bytes": (20 - i) * G, "files": 1} for i in range(13)]
        lines = disk_report.removed_dm_text({**entry, "parts": many}).splitlines()
        self.assertEqual(len(lines), 1 + disk_report.PARTS_SHOWN + 1)
        self.assertEqual(lines[1], f"- `/scratch/alice/d00/`: {disk_report.size(20 * G)}")
        self.assertEqual(lines[10], f"- `/scratch/alice/d09/`: {disk_report.size(11 * G)}", "the ten largest")
        self.assertEqual(lines[-1], "- 외 3개")

    def test_a_projects_owner_is_told_at_its_hard_limit_only(self):
        """An owner of a project past its warn level gets no DM, at its
        limit one, as a person at their own."""
        prom = site()
        where = dict(host="nfs", filesystem="/home", project="/home/shared/datasets")
        prom.now["disk_quota_project_limit_bytes"] = [
            row(10 * G, kind="hard", **where),
            row(9 * G, kind="warn", **where),
        ]
        prom.now["disk_quota_project_owner"] = [row(1, owner="alice", **where)]
        with tempfile.TemporaryDirectory() as d:
            prom.now["disk_quota_project_used_bytes"] = [row(9.5 * G, project_id="101", **where)]
            posted, _, saved = self.run_limits(prom, state=d)
            self.assertEqual([p[0] for p in posted if p[0] == "UALICE"], [], "past its warn level")
            prom.now["disk_quota_project_used_bytes"] = [row(11 * G, project_id="101", **where)]
            posted, _, saved = self.run_limits(prom, state=d, now=NOW + disk_report.DAY)
            [dm] = [p for p in posted if p[0] == "UALICE"]
            self.assertIn("프로젝트 `/home/shared/datasets`", dm[1])
            self.assertEqual(list(saved["told"]), ["nfs /home project /home/shared/datasets alice hard"])

    def test_an_earlier_record_of_a_warn_notice_leaves_it(self):
        """A disk.json written before 2026-12-14 holds the warn levels' keys: the first
        5-minute run takes its record over, and they are not current any more, so they go."""
        with tempfile.TemporaryDirectory() as d:
            Path(f"{d}/disk.json").write_text(json.dumps({"told": {"login / alice": NOW - disk_report.DAY}}))
            posted, _, saved = self.run_limits(site(), state=d)
            self.assertEqual(saved["told"], {})
            self.assertEqual([p[0] for p in posted if p[0] == "UALICE"], [])
        with tempfile.TemporaryDirectory() as d:  # one told at the limit by the daily run before
            prom = site()
            prom.now["disk_quota_used_bytes"][0] = row(21 * G, host="login", filesystem="/", user="alice")
            Path(f"{d}/disk.json").write_text(
                json.dumps({"told": {"login / alice hard": NOW - disk_report.DAY}})
            )
            posted, _, saved = self.run_limits(prom, state=d)
            self.assertEqual([p[0] for p in posted if p[0] == "UALICE"], [], "not told again for the move")
            self.assertIn("login / alice hard", saved["told"])

    def test_the_largest_people_of_a_fuller_filesystem_get_no_dm(self):
        with tempfile.TemporaryDirectory() as d:
            self.CFG = dict(RunTests.CFG, user_map={"alice": "UALICE", "carol": "UCAROL"})
            posted, _, saved = self.run_limits(site(), state=d)
            self.assertFalse([k for k in saved["told"] if k.startswith("fill ")])
            self.assertEqual([p[0] for p in posted if p[0] == "UCAROL"], [], "carol is past no level")
            self.CFG = RunTests.CFG

    def test_an_earlier_days_report_drawn_again_as_its_own_message(self):
        """Each day's report is a message of its own, kept; one deleted is drawn again with --day
        from what Prometheus held, as that day's message; the pins go by the day in a key
        (cluster_tools.slack.pin_newest), so the newest keeps its own."""
        same, _, _ = self.run_disk(site())
        posted, error, _ = self.run_disk(site(), ("day", DAY), now=NOW + 3 * disk_report.DAY)
        self.assertEqual((posted, self.marks), (same, [f"disk-day {DAY}"]))
        self.assertIsNone(error)

    def test_day_is_one_that_has_ended(self):
        today = datetime.now().strftime("%Y-%m-%d")
        self.assertEqual(report.past_day("2026-11-27"), "2026-11-27")
        for wrong, why in (
            ("2026-11-27 09:00", "is not YYYY-MM-DD"),
            ("yesterday", "is not"),
            (today, "has not ended"),
        ):
            with self.assertRaisesRegex(argparse.ArgumentTypeError, why):
                report.past_day(wrong)

    def test_every_figure_is_of_the_days_midnights(self):
        """Whenever the run comes: what is held at the day's end, the growth since its start."""
        asked = []

        class Prom:
            def query(self, expr, at=None):
                asked.append(at)
                return (
                    [row(G, host="login", filesystem="/", user="a")]
                    if expr.startswith("(disk_quota_used_bytes")
                    else []
                )

        self.run_disk(Prom(), now=END + 3 * 3600)
        self.assertEqual(set(asked), {START, END})
        asked.clear()
        disk_report.collect(Prom(), NOW)
        self.assertEqual(set(asked), {NOW}, "a notice or a hold asks for no growth")

    def test_the_days_report_asks_what_a_silent_host_last_said_and_a_notice_does_not(self):
        """A host that was off when the report was drawn was in no part of it, and nothing said
        so: the report asks for its last figures of a day, and its note says since when."""
        asked = []

        class Prom:
            def query(self, expr, at=None):
                asked.append(expr)
                return []

        disk_report.collect(Prom(), NOW)
        self.assertNotIn("last_over_time", " ".join(asked), "a notice or a hold is of now")
        asked.clear()
        disk_report.collect(Prom(), NOW, since=START)
        used = "disk_quota_used_bytes"
        self.assertIn(f"({used} or (last_over_time({used}[1d]) unless on (instance) {used}))", asked)
        self.assertIn('last_over_time(disk_quota_limit_bytes{kind="warn"}[1d])', " ".join(asked))

    def test_a_preview_sends_and_records_nothing(self):
        posted, error, saved = self.run_disk(site(), ("to", "UME"))
        self.assertEqual({p[0] for p in posted}, {"UME"})
        self.assertIsNone(error)
        self.assertIsNone(saved)

    def test_scratch_cleanup_tells_each_person_once_per_date(self):
        prom = site()
        prom.now.update({
            "scratch_space_purge_due_files": [row(3, host="gpu8", user="alice")],
            "scratch_space_purge_due_bytes": [row(2 * G, host="gpu8", user="alice")],
            "scratch_space_purge_next_timestamp_seconds": [row(NOW + 14 * disk_report.DAY, host="gpu8", user="alice")],
            "scratch_space_purge_stale_days": [row(60, host="gpu8")],
        })  # fmt: skip
        with tempfile.TemporaryDirectory() as d:
            posted, _, saved = self.run_morning(prom, state=d)
            dm = [p for p in posted if p[0] == "UALICE" and "삭제 예정" in p[1]]
            self.assertEqual(len(dm), 1)
            self.assertIn("60일 넘게 쓰지 않은 파일 3개 (2G)", dm[0][1])
            self.assertNotIn("내 현황", dm[0][1], "facts only: no line naming a command")
            self.assertFalse([p for p in posted if p[0] == self.CFG["admin_channel"] and "스크래치" in p[1]],
                             "the cleanup is the person's business, never an administrator's")  # fmt: skip
            self.assertEqual(len(saved["purge_told"]), 1)
            # The next day, the same date: told already.
            posted, _, _ = self.run_morning(prom, state=d, now=NOW + disk_report.DAY)
            self.assertFalse([p for p in posted if "삭제 예정" in p[1] and p[0] == "UALICE"])

    def test_a_run_that_is_stopped_tells_of_the_cleanup_nobody_again_and_the_rest_next(self):
        """Who was told was written once all were: a Ctrl-C in between had them told again."""
        prom, users = site(), ("alice", "carol", "dave")
        due = {"files": 3, "bytes": G}
        prom.now.update({f"scratch_space_purge_due_{k}": [row(n, host="gpu8", user=u) for u in users]
                         for k, n in due.items()})  # fmt: skip
        prom.now["scratch_space_purge_next_timestamp_seconds"] = [
            row(NOW + 14 * disk_report.DAY, host="gpu8", user=u) for u in users
        ]
        people = {**self.CFG["user_map"], "carol": "UCAROL", "dave": "UDAVE"}
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(self.CFG, {"user_map": people}):
            with stopped_at("carol"):
                self.run_morning(prom, state=d)
            posted, _, _ = self.run_morning(prom, state=d, now=NOW + 300)
            self.assertEqual([p[0] for p in posted if "삭제 예정" in p[1]], ["UCAROL", "UDAVE"])

    def test_the_cleanup_reads_who_was_told_and_a_list_that_grew_is_told_again(self):
        """The cleanup removes a file only once a notice reached its owner while it was
        listed, so when each first reached them is exported for it, and
        whom one has not reached yet (a DM that failed, no Slack member): tried again each
        run. Entries listed after the last notice are told again, a week apart at least."""
        prom = site()
        due = NOW + 14 * disk_report.DAY

        def listed(at):
            prom.now.update({
                "scratch_space_purge_due_files": [row(3, host="gpu8", user=u) for u in ("alice", "bob", "zed")],
                "scratch_space_purge_due_bytes": [row(G, host="gpu8", user=u) for u in ("alice", "bob", "zed")],
                "scratch_space_purge_next_timestamp_seconds": [row(due, host="gpu8", user=u)
                                                               for u in ("alice", "bob", "zed")],
                "scratch_space_purge_listed_timestamp_seconds": [row(at, host="gpu8", user=u)
                                                                 for u in ("alice", "bob", "zed")],
                "scratch_space_purge_stale_days": [row(60, host="gpu8")],
            })  # fmt: skip

        listed(NOW - 3600)
        with tempfile.TemporaryDirectory() as d:
            told = os.path.join(d, "told.prom")
            with mock.patch.dict(self.CFG, {"purge_told_textfile": told}):
                self.run_morning(prom, state=d)
                first = Path(told).read_text()
                self.assertIn(f'{disk_report.PURGE_TOLD}{{scratch_host="gpu8",user="alice"}} {NOW}', first)
                self.assertNotIn(f'{disk_report.PURGE_MISSED}{{scratch_host="gpu8",user="alice"}}', first)
                for user in ("bob", "zed"):  # his DM failed; zed has no Slack member
                    self.assertNotIn(f'{disk_report.PURGE_TOLD}{{scratch_host="gpu8",user="{user}"}}', first)
                    self.assertIn(f'{disk_report.PURGE_MISSED}{{scratch_host="gpu8",user="{user}"}} 1', first)
                self.run_morning(prom, state=d, now=NOW + disk_report.DAY)
                self.assertEqual(Path(told).read_text(), first, "a retry does not move the first delivery")
                # entries listed since, three days on: not yet again
                listed(NOW + 2 * disk_report.DAY)
                posted, _, _ = self.run_morning(prom, state=d, now=NOW + 3 * disk_report.DAY)
                self.assertFalse([p for p in posted if p[0] == "UALICE" and "삭제 예정" in p[1]])
                posted, _, _ = self.run_morning(prom, state=d, now=NOW + 7 * disk_report.DAY)
                self.assertEqual(len([p for p in posted if p[0] == "UALICE" and "삭제 예정" in p[1]]), 1)
                again = NOW + 7 * disk_report.DAY
                self.assertIn(f'user="alice"}} {again}', Path(told).read_text())
                # nothing listed since the last notice: not again, however long
                posted, _, _ = self.run_morning(prom, state=d, now=NOW + 30 * disk_report.DAY)
                self.assertFalse([p for p in posted if p[0] == "UALICE" and "삭제 예정" in p[1]])

    def test_the_cleanups_notices_go_in_the_morning_and_never_with_the_report(self):
        """The report comes at midnight; a DM then would wake people."""
        prom = site()
        prom.now.update({
            "scratch_space_purge_due_files": [row(3, host="gpu8", user="alice")],
            "scratch_space_purge_due_bytes": [row(2 * G, host="gpu8", user="alice")],
            "scratch_space_purge_next_timestamp_seconds": [row(NOW + 14 * disk_report.DAY, host="gpu8", user="alice")],
        })  # fmt: skip
        posted, _, _ = self.run_disk(prom)
        self.assertEqual({p[0] for p in posted}, {"#status"})
        self.assertFalse([e for e in prom.asked if "scratch_space_purge" in e])
        posted, error, saved = self.run_morning(prom)
        self.assertIsNone(error)
        self.assertEqual([p[0] for p in posted], ["UALICE"], "the notice alone, no card")
        self.assertTrue(saved["purge_told"])

    def heavy(self, d, end):
        """The weeks of bob, who idled heavily in the two that ended a week before END and at END."""
        week = {"held": 120.0, "idle": 90.0}
        weeks = [{**week, "end": int(end) - 7 * disk_report.DAY}, {**week, "end": int(end)}]
        Path(d, "weekly.json").write_text(json.dumps({"weeks": {"bob": weeks}}))

    def test_the_administrators_hear_of_repeated_idle_use_once_a_week_in_the_morning(self):
        monday = report.last_week(NOW)[1]
        nine = [monday + n * disk_report.DAY + 9 * 3600 for n in range(9)]
        jobs = mock.patch.object(report, "load", lambda kind: {"jobs": []})
        with tempfile.TemporaryDirectory() as d, jobs:
            self.heavy(d, monday - 7 * disk_report.DAY)
            posted, _, _ = self.run_morning(site(), state=d, now=nine[0])
            self.assertEqual(posted, [], "the week that ended is not summed up yet")
            self.heavy(d, monday)
            posted, error, _ = self.run_morning(site(), ("to", "UME"), state=d, now=nine[1])
            self.assertEqual([p[0] for p in posted], ["UME"], "a preview, which records nothing")
            posted, error, saved = self.run_morning(site(), state=d, now=nine[1])
            self.assertIsNone(error)
            self.assertEqual([p[0] for p in posted], ["#admins"], "late, but the same week")
            self.assertIn("Repeated idle GPU use: bob, 2 weeks running", posted[0][1])
            self.assertEqual(saved["repeated"], {"end": int(monday)})
            for now in nine[2:7]:
                self.assertEqual(self.run_morning(site(), state=d, now=now)[0], [], "once a week")
            self.assertEqual(
                self.run_morning(site(), state=d, now=nine[7])[0], [], "nor on last week's figures"
            )

    def test_one_notice_that_fails_stops_no_other(self):
        class Silent:
            def query(self, expr, at=None):
                raise RuntimeError("no answer")

        monday = report.last_week(NOW)[1]
        jobs = mock.patch.object(report, "load", lambda kind: {"jobs": []})
        with tempfile.TemporaryDirectory() as d, jobs:
            self.heavy(d, monday)
            posted, error, _ = self.run_morning(Silent(), state=d)
        self.assertEqual([p[0] for p in posted], ["#admins"])
        self.assertIn("the scratch cleanup's notices: no answer", error)

    def test_a_cleanup_on_report_tells_no_one(self):
        """cluster_tools.enforcement: on report nothing is removed, so nobody is told
        (a DM only of what is done) and nothing is recorded: a removal
        later needs a notice of a removal."""
        prom = site()
        prom.now.update({
            "scratch_space_purge_due_files": [row(3, host="gpu8", user="alice")],
            "scratch_space_purge_due_bytes": [row(2 * G, host="gpu8", user="alice")],
            "scratch_space_purge_next_timestamp_seconds": [row(NOW + 14 * disk_report.DAY, host="gpu8", user="alice")],
            "scratch_space_purge_stale_days": [row(60, host="gpu8")],
            "scratch_space_purge_enforced": [row(0, host="gpu8")],
        })  # fmt: skip
        with tempfile.TemporaryDirectory() as d:
            told = os.path.join(d, "told.prom")
            with mock.patch.dict(self.CFG, {"purge_told_textfile": told}):
                posted, _, saved = self.run_morning(prom, state=d)
            self.assertEqual([p for p in posted if p[0] == "UALICE"], [])
            self.assertNotIn("alice", Path(told).read_text())
            self.assertEqual(saved["purge_told"], {})

    def test_a_deferral_for_running_jobs_is_said_in_the_notice(self):
        prom = site()
        prom.now.update({
            "scratch_space_purge_due_files": [row(3, host="gpu8", user="alice")],
            "scratch_space_purge_due_bytes": [row(2 * G, host="gpu8", user="alice")],
            "scratch_space_purge_next_timestamp_seconds": [row(NOW + 60 * disk_report.DAY, host="gpu8", user="alice")],
            "scratch_space_purge_stale_days": [row(60, host="gpu8")],
            "scratch_space_purge_deferred_files": [row(2, host="gpu8", user="alice")],
        })  # fmt: skip
        posted, _, _ = self.run_morning(prom)
        dm = [p for p in posted if p[0] == "UALICE" and "삭제 예정" in p[1]]
        self.assertIn("그중 연기: 2개 (실행 중인 잡이 쓰는 파일, 60일 연기)", dm[0][1])

    def test_nothing_counted_posts_nothing(self):
        posted, error, _ = self.run_disk(Prom({}))
        self.assertEqual(posted, [])
        self.assertIsNone(error)


if __name__ == "__main__":
    unittest.main()
