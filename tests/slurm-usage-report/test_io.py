"""The I/O rule, cluster_tools.io_report, and their run in cluster_tools.usage_report
--io (no cluster needed). A person is judged by their own share of the
disk time, their jobs on every node and their logins summed; bytes per node missed one
person on five nodes and a login scanning small files."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROLES = Path(__file__).resolve().parents[2] / "roles"
sys.path.insert(0, str(ROLES / "cluster_tools_lib/files"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/lib"))
from fake_slack import FakeDM, stopped_at  # noqa: E402
from slurm_reply import Controller, job_reply, record  # noqa: E402
from cluster_tools import cards, io_report, rich  # noqa: E402
from cluster_tools import usage_report as report  # noqa: E402
from tool_config import REPORT  # noqa: E402

NOW = 1_800_000_000
MOUNTS = ["/data", "/home"]


def sample(value, **labels):
    return {"metric": labels, "value": [NOW, str(value)]}


class Prom:
    """What Prometheus recorded (roles/prometheus rules io-usage.yml). alice's jobs load
    /home from five nodes at 0.18 s a second each, none of them a large share alone;
    carol scans small files at the server's login (0.3); bob's job on n6 loads /home and
    /data. Everyone on /home costs 1.26 s a second by the model, past the disk's one:
    the shares are over that. /home's clients n1 and n2 were slow in the window (SLOW),
    unless told none were. HELD: how long each person held a mount within the rule's
    window ({(user, mount): seconds}); they hold it now unless NOW says who does.
    UNPROVEN: the jobs whose part is only an estimate (PROVEN 0: a node shared with other
    people whose split the job's own fetches do not bear out); PROVEN False: rules older
    than the guard, which record no proven part at all."""

    HELD = {("alice", "/home"): 1800, ("carol", "/home"): 1200}

    # The jobs Slurm says are running (squeue), and the share Prometheus' rule judges by
    # (None: the tool's own, set by the run).
    RUNNING = ("101", "102", "103", "104", "105", "50", "51", "52")

    def __init__(self, busy=0.95, quiet=False, slow=("n1", "n2"), held=None, now=None, big=None, judged=None,
                 running=RUNNING, unproven=(), proven=True):  # fmt: skip
        self.busy, self.quiet, self.slow, self.big, self.asked = busy, quiet, slow, big, []
        self.unproven, self.proven = set(unproven), proven
        self.judged, self.running = judged, running
        self.held = self.HELD if held is None else held
        self.now = set(self.held if slow else ()) if now is None else set(now)

    def query(self, expr, at=None):
        self.asked.append(expr)
        if io_report.JUDGED in expr:
            return [] if self.judged is False else [sample(self.judged)]
        if self.quiet:
            return []
        rest = expr.split("(", 1)[1]
        record = rest.split("{", 1)[0].split("[", 1)[0]
        span = rest.split("[", 1)[1].split("]", 1)[0]

        def mine(rows):
            return [r for r in rows if 'user="' not in expr or f'user="{r["metric"]["user"]}"' in expr]

        if record == io_report.PROVEN:
            if not self.proven:
                return []
            rows = self.query(expr.replace(io_report.PROVEN, io_report.JOB, 1))
            self.asked.pop()
            for r in rows:
                if r["metric"]["job_id"] in self.unproven:
                    r["value"] = [NOW, "0"]
            return rows
        if record == io_report.JOB:
            rows = [sample(0.18, host=f"n{i}", job_id=str(100 + i), user="alice", mountpoint="/home")
                    for i in range(1, 6)]  # fmt: skip
            if self.big is not None:  # alice's job 101 alone takes BIG s a second
                rows[0]["value"] = [NOW, str(self.big)]
            rows += [
                sample(0.05, host="n6", job_id="50", user="bob", mountpoint="/home"),
                sample(0.05, host="n6", job_id="50", user="bob", mountpoint="/data"),
                sample(0.001, host="n6", job_id="51", user="root", mountpoint="/home"),
                sample(9.0, host="n6", job_id="52", user="erin", mountpoint="/scratch"),
            ]
            return mine(rows)
        if record == io_report.LOGIN:
            return mine([sample(0.3, host="srv", user="carol", mountpoint="/home"),
                         sample(0.01, host="srv", user="dave", mountpoint="/home"),
                         sample(5.0, host="srv", user="erin", mountpoint="/var")])  # fmt: skip
        if record == io_report.SHARE:
            alice = 0.9 + (self.big - 0.18 if self.big is not None else 0.0)
            return mine([sample(alice / 1.26, user="alice", mountpoint="/home"),
                         sample(0.3 / 1.26, user="carol", mountpoint="/home"),
                         sample(0.05 / 1.26, user="bob", mountpoint="/home"),
                         sample(0.05, user="bob", mountpoint="/data"),
                         sample(0.01 / 1.26, user="dave", mountpoint="/home")])  # fmt: skip
        if record == io_report.HEAVY:
            if span.startswith(f"{io_report.NOW}s"):
                return mine([sample(io_report.NOW, user=u, mountpoint=m) for u, m in self.now])
            return mine([sample(v, user=u, mountpoint=m) for (u, m), v in self.held.items()])
        if record == io_report.TOTAL:
            return [sample(1.26, mountpoint="/home"), sample(0.05, mountpoint="/data")]
        if record == io_report.BUSY:
            return [sample(self.busy, mountpoint="/home"), sample(0.1, mountpoint="/data")]
        if record == io_report.SLOW_AT:  # prometheus_nfs_client_slow_ms: /home at 100 ms, /data unwatched
            return [sample(0.1, mountpoint="/home")]
        if record == io_report.SLOW:
            return [
                sample(1.2, host=h, mountpoint="/home", operation=op)
                for h in self.slow
                for op in ("READ", "WRITE")
            ]
        return []


WINDOW = 3 * 3600


def share(rows, user, mount):
    return next(r["share"] for r in rows if r["user"] == user and r["mount"] == mount)


class Collect(unittest.TestCase):
    def test_a_persons_share_is_the_recorded_one_with_every_source(self):
        rep = io_report.collect(Prom(), MOUNTS, 15, WINDOW)
        rows = rep["people"]
        self.assertAlmostEqual(share(rows, "alice", "/home"), 0.9 / 1.26)
        self.assertAlmostEqual(share(rows, "carol", "/home"), 0.3 / 1.26)
        self.assertAlmostEqual(share(rows, "bob", "/home"), 0.05 / 1.26)
        self.assertAlmostEqual(share(rows, "bob", "/data"), 0.05)
        self.assertNotIn("root", {r["user"] for r in rows}, "the system's own: no person")
        self.assertNotIn("erin", {r["user"] for r in rows}, "an unmeasured mount")
        self.assertEqual(rows[0]["user"], "alice", "the heaviest first")
        self.assertEqual([j[0] for j in rows[0]["jobs"]], ["n1", "n2", "n3", "n4", "n5"])
        self.assertEqual((rows[0]["held"], rows[0]["now"]), (1800, True))
        self.assertEqual(
            rep["mounts"]["/home"], {"total": 1.26, "busy": 0.95, "slow": ["n1", "n2"], "slow_at": 0.1}
        )
        self.assertEqual(rep["mounts"]["/data"]["slow"], [])

    def test_the_time_held_is_counted_by_prometheus_over_the_window(self):
        prom = Prom()
        io_report.collect(prom, MOUNTS, 15, WINDOW)
        self.assertIn(f"count_over_time({io_report.HEAVY}[10800s:60s]) * 60", prom.asked)
        self.assertIn(f"count_over_time({io_report.HEAVY}[300s:60s]) * 60", prom.asked)
        for expr in prom.asked:
            self.assertNotIn(" / ", expr, "no share worked out here: the record is the one")

    def test_the_bug_it_fixes_five_nodes_each_below_the_share(self):
        """2026-11-29 05:22: one person's jobs read 1.1 GB/s from five nodes, each node
        under the share, and nobody was told."""
        heavy = io_report.heavy(io_report.collect(Prom(), MOUNTS, 15, WINDOW), 1500)
        self.assertEqual([(p["user"], p["mount"]) for p in heavy], [("alice", "/home")])

    def test_holding_counts_only_while_the_clients_are_slow(self):
        """A share is a load on the others only while someone waits; the
        disk was 60 to 80 % busy through that day's stalls, so how busy does not tell.
        Prometheus records nobody as holding a mount whose clients are fast."""
        quiet = io_report.collect(Prom(slow=(), held={}), MOUNTS, 15, WINDOW)
        self.assertEqual(io_report.heavy(quiet, 900), [], "alice past the share, every client fast")
        self.assertAlmostEqual(share(quiet["people"], "alice", "/home"), 0.9 / 1.26, msg="still measured")

    def test_time_held_earlier_is_not_named_while_nothing_is_held_now(self):
        rep = io_report.collect(Prom(now=()), MOUNTS, 15, WINDOW)
        self.assertEqual(io_report.heavy(rep, 900), [], "held half an hour, an hour ago: nobody now")

    def test_a_login_scanning_small_files_is_a_person_like_any_other(self):
        """A login's du and rm -rf on /home took most of the disk's I/Os at
        5 MB/s; the disk time counts its I/Os, and the share names it."""
        heavy = io_report.heavy(io_report.collect(Prom(), MOUNTS, 15, WINDOW), 900)
        self.assertEqual([p["user"] for p in heavy], ["alice", "carol"])
        self.assertEqual(heavy[1]["logins"], [("srv", 0.3)])
        self.assertEqual(io_report.targets(heavy[1], 0.2), [], "no job to cancel")

    def test_only_the_callers_rows_when_asked_for_one(self):
        rep = io_report.collect(Prom(), MOUNTS, 15, WINDOW, user="carol")
        self.assertEqual({r["user"] for r in rep["people"]}, {"carol"})
        self.assertAlmostEqual(rep["people"][0]["share"], 0.3 / 1.26)

    def test_a_busy_disk_with_nobody_holding_it_is_said_without_a_name(self):
        rep = io_report.collect(Prom(), MOUNTS, 15, WINDOW)
        self.assertEqual(
            io_report.saturated(rep, 0.9, io_report.heavy(rep, 7200)), [{"mount": "/home", "busy": 0.95}]
        )
        self.assertEqual(
            io_report.saturated(rep, 0.9, io_report.heavy(rep, 900)), [], "the person is said instead"
        )
        self.assertEqual(
            io_report.saturated(io_report.collect(Prom(busy=0.5), MOUNTS, 15, WINDOW), 0.9, []), []
        )

    def test_nothing_measured_is_nobody(self):
        rep = io_report.collect(Prom(quiet=True), MOUNTS, 15, WINDOW)
        self.assertEqual(rep["people"], [])
        self.assertEqual(io_report.saturated(rep, 0.9, []), [])

    def test_the_jobs_to_cancel_are_the_largest_until_the_rest_is_under_the_share(self):
        """One person's load split over many jobs (57 % in all, the
        largest job 37 %) passed a rule that judged each job alone."""
        alice = io_report.collect(Prom(), MOUNTS, 15, WINDOW)["people"][0]
        # 71 % over five jobs of 14 % each: under 40 % once three are gone
        self.assertEqual([j["job"] for j in io_report.targets(alice, 0.4)], ["101", "102", "103"])
        # A job cancelled or ended is no part of what is left, though the
        # mean still holds its I/O; counted in, a third job was named for a share the
        # person no longer had.
        self.assertEqual([j["job"] for j in io_report.targets(alice, 0.4, gone={"101"})], ["102", "103"])
        self.assertEqual(io_report.targets(alice, 0.4, gone={"101", "102", "103"}), [])
        big = io_report.collect(Prom(big=0.6), MOUNTS, 15, WINDOW)["people"][0]
        self.assertEqual(io_report.targets(big, 0.5)[0]["job"], "101", "the largest first")
        self.assertEqual(io_report.targets(big, 0.5)[0]["hosts"], ["n1"])

    def test_a_job_that_hardly_touches_the_mount_is_not_cancelled(self):
        """A person at the share by their logins on the server (27 %) also ran
        jobs that hardly wrote there; cancelling those would take nothing off the disk."""
        person = {"share": 0.30, "seconds": 0.30,
                  "jobs": [("n1", "7", 0.01), ("n2", "8", 0.02)], "logins": [("srv", 0.27)]}  # fmt: skip
        person["proven"] = person["jobs"]
        self.assertEqual(io_report.targets(person, 0.25), [])
        jobs = [("n1", "7", 0.01), ("n2", "8", 0.17)]
        mixed = {**person, "share": 0.45, "seconds": 0.45, "jobs": jobs, "proven": jobs}
        self.assertEqual([j["job"] for j in io_report.targets(mixed, 0.25)], ["8"], "the one that matters")

    def test_a_job_whose_part_is_only_an_estimate_is_not_cancelled(self):
        """A job reading its dataset from its local /tmp weighs much by
        its calls, so the split of a node it shares with others charges it their NFS
        traffic. Only a proven part (Prometheus' job:io_split:proven) is a cancel's ground;
        the jobs the estimate alone would take are named to the caller."""
        alice = io_report.collect(Prom(big=0.6, unproven={"101"}), MOUNTS, 15, WINDOW)["people"][0]
        unproven = []
        # without 101's 0.6 s, alice's proven 0.72 s of 1.26 is under 60 %: nothing to take
        self.assertEqual(io_report.targets(alice, 0.6, unproven=unproven), [])
        self.assertEqual([j["job"] for j in unproven], ["101"])
        unproven = []
        took = io_report.targets(alice, 0.4, unproven=unproven)
        self.assertNotIn("101", [j["job"] for j in took], "never the unproven one")
        self.assertEqual([j["job"] for j in took], ["102", "103"], "the proven ones, until under the share")
        self.assertEqual([j["job"] for j in unproven], ["101"])
        whole = io_report.collect(Prom(big=0.6), MOUNTS, 15, WINDOW)["people"][0]
        self.assertEqual(
            [j["job"] for j in io_report.targets(whole, 0.4)], ["101", "102", "103"], "proven: as before"
        )
        self.assertFalse(io_report.collect(Prom(proven=False), MOUNTS, 15, WINDOW)["proven_known"])
        self.assertTrue(io_report.collect(Prom(), MOUNTS, 15, WINDOW)["proven_known"])

    def test_slow_is_said_in_figures_from_the_alerts_own_threshold(self):
        """ "응답 지연" told no one how slow. The threshold is the
        NfsClientSlow alert's (SLOW_AT, by mount), read from Prometheus; a mount it names
        no figure for keeps the word."""
        rep = io_report.collect(Prom(), MOUNTS, 15, WINDOW)
        self.assertEqual({m: d["slow_at"] for m, d in rep["mounts"].items()}, {"/data": None, "/home": 0.1})
        self.assertEqual(io_report.slow_words(0.1), "응답 시간 0.1초 초과")
        self.assertEqual(io_report.slow_words(2), "응답 시간 2초 초과")
        self.assertEqual(io_report.slow_words(None), "응답 지연")
        self.assertEqual(
            io_report.over_words(0.25, 0.1, 3), "I/O 점유율 25% 이상, 응답 시간 0.1초 초과 노드 3대 이상"
        )

    def test_the_minutes_the_texts_state_are_the_records(self):
        """The docs state the minutes holding a mount is judged over and a response is
        averaged over (rules.figures) from these constants: they are the rule file's."""
        rules = (ROLES / "prometheus/files/rules/io-usage.yml").read_text()
        heavy = rules.split("- record: user_mount:disk_share:heavy", 1)[1].split("- alert:", 1)[0]
        heavy = heavy.split("- record:", 1)[0]
        self.assertEqual(
            heavy.count(f"[{io_report.OVER_MINUTES}m]"), 2, "the share's mean and the slow nodes"
        )
        nfs = rules.split("- record: host_mount_operation:nfs_response_seconds:slow", 1)[1].split(
            "- alert:", 1
        )[0]
        self.assertIn(f"nfs_response_seconds:mean{io_report.SLOW_MINUTES}m", nfs)
        parallel = (ROLES / "prometheus/files/rules/fs-usage.yml").read_text()
        slow = parallel.split("- record: host_mount:fs_slow", 1)[1].split("- record:", 1)[0]
        self.assertIn(f"host_mount:fs_meta_seconds:mean{io_report.SLOW_MINUTES}m", slow)

    def test_the_sources_are_each_job_the_largest_first(self):
        """One list for the cancel and its DM (parts): a job on several nodes is one
        source."""
        person = {"mount": "/home", "share": 0.8, "seconds": 0.8, "held": 1800, "logins": [("srv", 0.1)],
                  "jobs": [("n1", "1", 0.2), ("n2", "1", 0.1), *[("n3", str(j), 0.05) for j in range(2, 10)]]}  # fmt: skip
        parts = io_report.parts(person)
        self.assertEqual(
            (parts[0]["job"], parts[0]["hosts"], round(parts[0]["share"], 2)), ("1", ["n1", "n2"], 0.3)
        )
        self.assertEqual(
            parts[1], {"login": "srv", "named": False, "hosts": ["srv"], "share": 0.1, "proven": 0.1}
        )
        self.assertEqual(
            [io_report.source_line(r) for r in parts[:2]],
            ["- `n1`, `n2` 잡 `1`: 30%", "- `srv` 로그인 노드 프로세스: 10%"],
        )

    def test_the_dm_shows_in_slack_as_written(self):
        """A message renders in Slack with no raw marker. Each line of a
        list is a rich_text list item (cluster_tools.rich, the one renderer), a label a
        paragraph; the card is the rule's title, then the text. The rule's one DM, after
        its cancel, states facts and no condition."""
        rep = io_report.collect(Prom(), MOUNTS, 15, WINDOW)
        alice = io_report.heavy(rep, 900)[0]
        jobs = io_report.targets(alice, 0.4)
        gone = io_report.cancelled_text(alice, jobs, 0.4, ["n1", "n2"], WINDOW, 3600)
        text, blocks = cards.notice("io-heavy", gone)
        self.assertEqual(rich.problems({"text": text, "blocks": blocks}), [])
        self.assertEqual(blocks[0]["type"], "header")
        self.assertEqual(blocks[0]["text"]["text"], "공유 스토리지 I/O 과다 점유")
        kinds = [e["type"] for b in blocks[1:] for e in b["elements"]]
        self.assertEqual(kinds, ["rich_text_section", "rich_text_list", "rich_text_section", "rich_text_list",
                                 "rich_text_section"])  # fmt: skip
        self.assertNotIn("- ", rich.read(blocks).replace("\n- ", "\n"), "no bullet left as typed text")
        for word in ("내 현황", "usage io", "문서", "조건", "제외", "가장 이른", "추정"):
            self.assertNotIn(word, gone, "no command, page or condition line (12-05)")
        self.assertEqual(
            gone.splitlines(),
            ["자동 취소: `/home` I/O 과다 점유 누적 1시간 (최근 3시간)", "- 내 I/O 점유율: 71% (기준 40%)",
             "- 응답 시간 0.1초 초과 노드: 2대", "취소:", "- `n1` 잡 `101`: 14%", "- `n2` 잡 `102`: 14%",
             "- `n3` 잡 `103`: 14%", "남은 내 I/O 점유율: 29%"],
        )  # fmt: skip

    def test_the_hours_line_says_each_disk_with_what_was_said_of_it(self):
        data = {"jobs": [], "idle": [], "total_gpus": 8, "now": NOW, "pending": {}}
        line = report.hour_line(data, hot=[("/home", ["I/O share alice 71%", "I/O share carol 24%"])])
        self.assertIn("`/home` I/O share alice 71%, I/O share carol 24%", line)
        self.assertIn("`/home` disk busy 95%",
                      report.hour_line(data, hot=[("/home", ["disk busy 95%"])]))  # fmt: skip


class Run(unittest.TestCase):
    CFG = dict(REPORT, prometheus_url="", dm_log_channel="", slack_token="t", email_domain="",
               user_map={"alice": "UALICE", "bob": "UBOB", "carol": "UCAROL"},
               admin_channel="#admins", admin_mention="", io_mounts=MOUNTS, io_share=0.2, io_minutes=15,
               io_busy=0.9, io_cancel_after_hours=0, io_cancel_window_hours=3,
               io_login_host="", io_cancel_jobs="enforce",
               io_end_processes="enforce")  # fmt: skip

    def run_io(self, prom, state, now=NOW, to=None, fail=(), **cfg):
        posted = []

        class Slack(FakeDM):
            token = "t"

            def __init__(self, *_, **__):
                pass

            def post(self, channel, text, blocks=None, thread_ts=None, cls=None):
                assert not str(channel).startswith("#"), "nothing in a channel"
                if channel in fail:
                    raise RuntimeError("Slack chat.postMessage failed: channel_not_found")
                posted.append((channel, text))
                return "ts"

        cfg = dict(self.CFG, state_file=f"{state}/state.json", **cfg)
        share = cfg.pop("io_share")  # the share Prometheus publishes, the rule's one
        if prom.judged is None:
            prom.judged = share
        args = mock.Mock(dry_run=False, to=to)
        with (
            mock.patch.object(report, "Prometheus", lambda url: prom),
            mock.patch.object(report, "Slack", Slack),
            mock.patch.object(report.time, "time", lambda: now),
        ):
            try:
                report.io(cfg, args)
                error = None
            except RuntimeError as e:
                error = str(e)
        saved = Path(f"{state}/io.json")
        return posted, error, json.loads(saved.read_text()) if saved.exists() else None

    def test_the_people_past_the_share_are_recorded_and_sent_nothing(self):
        """Decision 12: they and their shares go in the status channel's
        hourly line (io.json "recent"), nothing in the admin channel; no
        DM before a cancel, and none here, where the cancel is off."""
        with tempfile.TemporaryDirectory() as d:
            posted, error, saved = self.run_io(Prom(), d)
            self.assertIsNone(error)
            self.assertEqual(posted, [])
            self.assertNotIn("told", saved)
            with mock.patch.dict(self.CFG, state_file=f"{d}/state.json"):
                self.assertEqual(
                    report.io_recent(self.CFG, NOW - 3600),
                    [("/home", ["I/O share alice 71%", "I/O share carol 24%"])],
                )
                self.assertEqual(report.io_recent(self.CFG, NOW + 1), [], "only what was heavy since")
            later, _, saved = self.run_io(Prom(), d, now=NOW + 3600)
            self.assertEqual(later, [])
            self.assertEqual(len(saved["recent"]), 2, "one record per person and disk")

    def test_a_busy_disk_with_nobody_past_the_share_is_recorded_without_a_dm(self):
        with tempfile.TemporaryDirectory() as d:
            posted, _, saved = self.run_io(Prom(held={}), d)
            self.assertEqual(posted, [])
            with mock.patch.dict(self.CFG, state_file=f"{d}/state.json"):
                self.assertEqual(report.io_recent(self.CFG, NOW - 3600), [("/home", ["disk busy 95%"])])

    def test_no_record_while_every_client_is_fast(self):
        """Today's 40 % share alone told a person every hour of a day the
        disk was idle for everyone else; a share counts only while the clients wait."""
        with tempfile.TemporaryDirectory() as d:
            posted, _, saved = self.run_io(Prom(slow=(), held={}), d)
            self.assertEqual(posted, [])
            self.assertEqual(
                [k for k in saved["recent"] if k.startswith("io ")], [], "not on the hourly line"
            )
            posted, _, saved = self.run_io(Prom(), d, now=NOW + 300)
            self.assertEqual(posted, [])
            self.assertEqual(sorted(k for k in saved["recent"] if k.startswith("io ")),
                             ["io alice /home", "io carol /home"], "slow now: on the hourly line")  # fmt: skip

    def test_no_measured_mount_does_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            prom = Prom()
            posted, _, _ = self.run_io(prom, d, io_mounts=[])
            self.assertEqual((posted, prom.asked), ([], []))


class IoCancel(unittest.TestCase):
    """By person and added-up time 2026-12-04: a person who holds a disk
    whose clients are slow for io_cancel_after_hours within the window, added up, has
    their largest jobs there cancelled in the run that finds it, with no notice waited
    for, the rule the GPU-idle cancel keeps (cluster_tools.ladder), and are told after.
    Here alice's five jobs take 71 % of /home while n1 and n2 wait; under the 40 % share
    takes three of them."""

    CFG = dict(Run.CFG, io_share=0.4, io_cancel_after_hours=1)
    CANCELS = [(verb, *rest) for job in ("101", "102", "103") for verb, rest in (
        ("scontrol", ("--all", "--json", "show", "jobs", job)), ("scancel", ("--admin-comment=cluster-rule-cancel io-heavy", job)),
        ("scontrol", ("--all", "--json", "show", "jobs", job)))]  # fmt: skip

    def run_io(self, prom, d, now, member=True, fail=False, to=None, **cfg):
        posted, calls = [], []

        class Slack(FakeDM):
            token = "t"

            def __init__(self, *_, **__):
                pass

            def post(self, channel, text, blocks=None, thread_ts=None, cls=None):
                if fail:
                    raise RuntimeError("Slack chat.postMessage failed: channel_not_found")
                posted.append((channel, text))
                return "ts"

        cfg = dict(self.CFG, state_file=f"{d}/state.json", **cfg)
        if not member:
            cfg["user_map"] = {}
        share = cfg.pop("io_share")  # the share Prometheus publishes, the rule's one
        if prom.judged is None:
            prom.judged = share

        def slurm(*argv):
            if argv[0] != "squeue":
                calls.append(argv)
                # Slurm's record of a job, before and after its scancel (ladder.cancel reads both).
                state = (
                    ("CANCELLED", "COMPLETING")
                    if ("scancel", argv[-1]) in [(c[0], c[-1]) for c in calls]
                    else ("RUNNING",)
                )
                return (
                    job_reply(argv[-1], *state, user="alice")
                    if argv[:3] == ("scontrol", "--all", "--json")
                    else ""
                )
            if prom.running is None:
                raise report.Error("squeue: slurmctld does not answer")
            return "\n".join(prom.running) + "\n"

        with (
            mock.patch.object(report, "Prometheus", lambda url: prom),
            mock.patch.object(report, "Slack", Slack),
            mock.patch.object(report.time, "time", lambda: now),
            mock.patch.object(report, "run", slurm),
        ):
            try:
                report.io(cfg, mock.Mock(dry_run=False, to=to))
            except RuntimeError:
                self.assertTrue(fail or prom.running is None or prom.judged is False or not prom.proven,
                                "only a failed DM, a silent Slurm or Prometheus' rules older than the tool fail the run")  # fmt: skip
        saved = Path(f"{d}/io.json")
        return posted, calls, json.loads(saved.read_text()) if saved.exists() else None

    def held(self, minutes, **kw):
        return Prom(held={("alice", "/home"): minutes * 60}, **kw)

    def steps(self, d, minutes, start=0, **kw):
        """A run every 5 minutes from START to MINUTES after NOW, alice holding /home all
        the while: everything posted and called, and the last run's state."""
        all_posted, all_calls = [], []
        for m in range(start, minutes + 1, 5):
            p, c, saved = self.run_io(self.held(m), d, NOW + m * 60, **kw)
            all_posted += p
            all_calls += c
        return all_posted, all_calls, saved

    def test_a_person_holding_a_slow_disk_has_their_largest_jobs_cancelled_then_is_told(self):
        """No DM before the cancel. The cancel comes in the run that
        finds the hour held, and its DM, the rule's only one, follows it."""
        with tempfile.TemporaryDirectory() as d:
            posted, calls, _ = self.steps(d, 55)
            self.assertEqual((posted, calls), ([], []), "nothing before the cancel")
            posted, calls, saved = self.run_io(self.held(60), d, NOW + 3600)
            self.assertEqual(calls, self.CANCELS)
            self.assertEqual(len(posted), 1, "the cancel's DM alone")
            self.assertTrue(
                posted[0][1].startswith("자동 취소: `/home` I/O 과다 점유 누적 1시간 (최근 3시간)")
            )
            self.assertIn("취소:\n- `n1` 잡 `101`: 14%", posted[0][1])
            self.assertTrue(posted[0][1].endswith("남은 내 I/O 점유율: 29%"))
            self.assertEqual(sorted(saved["cancelled"]), ["101", "102", "103"])
            self.assertEqual(saved["holders"], {})

    def test_time_held_adds_up_over_breaks(self):
        """The stalls came and went, and a clock that began again after a
        15-minute lull never reached two hours in a seven-hour afternoon."""
        with tempfile.TemporaryDirectory() as d:
            self.run_io(self.held(30), d, NOW)
            for m in range(5, 60, 5):  # every client fast for an hour: nothing held now
                posted, calls, _ = self.run_io(self.held(30, now=()), d, NOW + m * 60)
                self.assertEqual((posted, calls), ([], []))
            _, calls, _ = self.run_io(self.held(60), d, NOW + 3600)
            self.assertEqual(calls, self.CANCELS, "the half hour before the lull counts")

    def test_first_seen_past_its_time_the_cancel_comes_at_once(self):
        """No notice comes first: the run that finds the time held past cancels, then
        tells the person, in one DM."""
        with tempfile.TemporaryDirectory() as d:
            posted, calls, _ = self.run_io(self.held(90), d, NOW)
        self.assertEqual(calls, self.CANCELS)
        self.assertEqual(len(posted), 1, posted)
        self.assertTrue(posted[0][1].startswith("자동 취소: `/home` I/O 과다 점유 누적 1시간"))

    def test_the_cancel_comes_at_its_time_whatever_slack_does(self):
        """A cancel never waits on a notice: with Slack away
        throughout, or nobody linked, it comes at the same time as ever."""
        for how in ({"fail": True}, {"member": False}):
            with self.subTest(how), tempfile.TemporaryDirectory() as d:
                _, calls, _ = self.steps(d, 55, **how)
                self.assertEqual(calls, [])
                _, calls, _ = self.run_io(self.held(60), d, NOW + 3600, **how)
                self.assertEqual(calls, self.CANCELS)

    def test_with_the_cancel_off_nothing_is_sent(self):
        with tempfile.TemporaryDirectory() as d:
            posted, calls, _ = self.steps(d, 180, io_cancel_after_hours=0)
            self.assertEqual((posted, calls), ([], []))

    def test_a_preview_posts_the_cancels_dm_there_and_cancels_and_records_nothing(self):
        """--to: what each cancel due now would tell, nothing cancelled or recorded."""
        with tempfile.TemporaryDirectory() as d:
            posted, calls, saved = self.run_io(self.held(30), d, NOW, to="UME")
            self.assertEqual((posted, calls, saved), ([], [], None), "no cancel due: nothing")
            posted, calls, saved = self.run_io(self.held(60), d, NOW, to="UME")
            self.assertEqual([c for c, _ in posted], ["UME"])
            self.assertTrue(posted[0][1].startswith("자동 취소: `/home` I/O 과다 점유 누적 1시간"))
            self.assertEqual((calls, saved), ([], None))

    def test_a_job_cancelled_is_not_named_again_while_the_window_still_holds_its_io(self):
        with tempfile.TemporaryDirectory() as d:
            self.run_io(self.held(30), d, NOW)
            self.run_io(self.held(60), d, NOW + 1800)
            posted, calls, _ = self.run_io(self.held(65), d, NOW + 2100)
            # The three jobs gone took the person under the share; the mean
            # of the last minutes still shows their I/O, and the two left were named for
            # a cancel five minutes after the DM that said what remained.
            self.assertEqual((posted, calls), ([], []), "what is left is under the share: nothing named")

    def test_a_job_that_ended_by_itself_is_no_target_and_no_cancel_is_said_of_it(self):
        """The 15-minute mean holds a job's I/O after it ended. scancel of
        one Slurm still remembers succeeds, so the rule said it had cancelled a job that
        had gone by itself; of one Slurm forgot it fails, every run until the mean lets go."""
        with tempfile.TemporaryDirectory() as d:
            self.run_io(self.held(30), d, NOW)
            gone = self.held(60, running=("102", "103", "104", "105", "50"))
            posted, calls, _ = self.run_io(gone, d, NOW + 1800)
            self.assertEqual([c[-1] for c in calls if c[0] == "scancel"], ["102", "103"])
            self.assertNotIn("`101`", posted[0][1].split("취소:", 1)[1])

    def test_a_cancel_on_report_only_is_worked_out_and_cancels_nothing(self):
        """A new cancel is watched on the site's own load before it acts.
        With the jobs' cancel on report only nothing is cancelled at its time, so the
        person gets no DM (none comes before a cancel), the
        administrators get the day's list once, and no job is in the public record of
        cancels."""
        with tempfile.TemporaryDirectory() as d:
            posted, calls, _ = self.run_io(self.held(30), d, NOW, io_cancel_jobs="report")
            self.assertEqual(posted, [])
            posted, calls, saved = self.run_io(self.held(60), d, NOW + 1800, io_cancel_jobs="report")
            self.assertEqual((posted, calls), ([], []), "nothing is cancelled, nobody is told")
            self.assertEqual(saved["cancelled"], {}, "and nothing is in the record of cancels")
            self.assertEqual(sorted(saved["would"]), ["101", "102", "103"])
            # the next day's first run tells the administrators, once
            day = 86400
            posted, calls, saved = self.run_io(self.held(0, now=()), d, NOW + day, io_cancel_jobs="report")
            lists = [t for c, t in posted if c == "#admins"]
            self.assertEqual(len(lists), 1)
            self.assertIn("Notice: Heavy I/O on ", lists[0])
            self.assertIn(", nothing cancelled", lists[0])
            self.assertIn("alice: job 101", lists[0])
            posted, _, saved = self.run_io(self.held(0, now=()), d, NOW + day + 300, io_cancel_jobs="report")
            self.assertEqual(([t for c, t in posted if c == "#admins"], saved["would"]), ([], {}))

    def test_a_damaged_entry_of_the_days_list_ends_no_run(self):
        """The first run of the next day ended on it before it wrote its state, and so did
        every one after it: the rule cancelled and forgot."""
        with tempfile.TemporaryDirectory() as d:
            left = {"would": {"5": 5, "6": {"t": NOW, "user": "bob", "mount": "/home", "share": 0.5, "what": "job 6"}},
                    "would_day": {"day": "2000-01-01"}}  # fmt: skip
            Path(d, "io.json").write_text(json.dumps(left))
            _, _, saved = self.run_io(self.held(0, now=()), d, NOW, io_cancel_jobs="report")
            self.assertEqual(list(saved["would"]), ["6"])

    def test_nothing_is_cancelled_while_slurm_does_not_say_which_jobs_run(self):
        with tempfile.TemporaryDirectory() as d:
            self.run_io(self.held(30), d, NOW)
            _, calls, _ = self.run_io(self.held(60, running=None), d, NOW + 1800)
            self.assertEqual(calls, [])
            _, calls, _ = self.run_io(self.held(65), d, NOW + 2100)
            self.assertEqual(calls, self.CANCELS, "the next run that knows cancels")

    def test_jobs_whose_part_is_only_an_estimate_are_never_cancelled(self):
        """Cancel stays on, on what is proven. alice's five jobs each
        share their node with another person and fetch nothing of the NFS traffic the
        split charges them: she is on the hourly line, and no job is named or cancelled."""
        everyone = {str(100 + i) for i in range(1, 6)}
        with tempfile.TemporaryDirectory() as d:
            for m in range(30, 125, 5):
                posted, calls, saved = self.run_io(self.held(m, unproven=everyone), d, NOW + (m - 30) * 60)
                self.assertEqual((posted, calls), ([], []), "nothing cancelled, nothing said")
            self.assertIn("io alice /home", saved["recent"])
            self.assertNotIn("cancelled", {k for k, v in saved.items() if v})

    def test_what_the_server_measured_from_a_node_with_no_job_is_never_cancelled(self):
        """On the measured basis a person's NFS I/O from a node they run no job on (a
        process outside Slurm) is their own source: in their share, never a cancel's
        target."""
        person = {"mount": "/home", "share": 0.5, "seconds": 0.5, "logins": [], "held": 1800,
                  "jobs": [("n1", "7", 0.1)], "proven": [("n1", "7", 0.1)], "nodes": [("n2", 0.4)]}  # fmt: skip
        rows = io_report.parts(person)
        self.assertEqual(rows[0], {"node": "n2", "hosts": ["n2"], "share": 0.4, "proven": 0.4})
        self.assertEqual(io_report.source_name(rows[0]), "Slurm 잡 밖 프로세스")
        self.assertEqual(
            [s["job"] for s in io_report.targets(person, 0.25)], ["7"], "the job, never the node's own"
        )
        self.assertEqual(io_report.targets(person, 0.6), [], "under the share")
        self.assertEqual(io_report.source_line(rows[0]), "- `n2` Slurm 잡 밖 프로세스: 40%")

    def test_rules_that_record_no_proven_part_cancel_nothing_and_fail_the_run(self):
        with tempfile.TemporaryDirectory() as d:
            self.run_io(self.held(30), d, NOW)
            _, calls, _ = self.run_io(self.held(60, proven=False), d, NOW + 1800)
            self.assertEqual(calls, [])

    def test_rules_prometheus_does_not_have_tell_and_cancel_nobody(self):
        """The tools package reached the server by another playbook while
        Prometheus kept its older rules, which record nobody as holding a disk: the rule
        was silently off. Without the share Prometheus judges by, the run fails saying so,
        before anyone is cancelled by half a rule."""
        with tempfile.TemporaryDirectory() as d:
            Path(f"{d}/io.json").write_text("{}")
            posted, calls, _ = self.run_io(self.held(60, judged=False), d, NOW)
            self.assertEqual((posted, calls), ([], []))

    def test_the_share_is_the_one_prometheus_judges_by(self):
        """A copy of the share in this tool's config, deployed minutes after
        Prometheus' (30 % there, 33 % here), failed every run between the two playbooks.
        The tool reads the share Prometheus publishes: the cancel's DM says it, whatever
        the config held."""
        with tempfile.TemporaryDirectory() as d:
            Path(f"{d}/io.json").write_text("{}")
            posted, _, _ = self.run_io(self.held(60, judged=0.3), d, NOW, io_share=0.2)
            self.assertTrue(posted and all("30%" in t for _, t in posted), posted)

    def test_logins_no_process_is_named_for_are_never_cancelled(self):
        """Where this node is not the one the logins are on (no io_login_host), a login is
        one source without a name: nothing to end, so nothing is said to the person."""
        with tempfile.TemporaryDirectory() as d:
            prom = Prom(held={("carol", "/home"): 7200})
            posted, calls, saved = self.run_io(prom, d, NOW, io_share=0.2)
            self.assertEqual((posted, calls, saved["cancelled"]), ([], [], {}))
            self.assertIn("io carol /home", saved["recent"])

    def logins(self, d, minutes, now, samples, ended, slice_read=True, gone=True):
        """A run with carol holding /home from srv, this node: SAMPLES[0] is what her
        login processes had moved by now ({key: (comm, bytes, keep)}). SLICE_READ: her
        slice's io.stat is there; GONE: a process ended is gone (not one stuck in D)."""
        procs = {key: {"pid": int(key.split(":")[0]), "comm": comm, "bytes": moved, "keep": keep}
                 for key, (comm, moved, keep) in samples.pop(0).items()}  # fmt: skip

        def end(key, uid):
            ended.append((key, uid))
            return gone

        with (
            mock.patch.object(report.pwd, "getpwnam", lambda user: mock.Mock(pw_uid=1003)),
            mock.patch.object(report.login_procs, "sample", lambda uid, device=None: procs),
            mock.patch.object(report.login_procs, "devices", lambda mount: (2065, "8:16")),
            mock.patch.object(
                report.login_procs,
                "slice_bytes",
                lambda uid, disk=None: sum(p["bytes"] or 0 for p in procs.values()) if slice_read else None,
            ),
            mock.patch.object(report.login_procs, "end", end),
        ):
            return self.run_io(Prom(held={("carol", "/home"): minutes * 60}), d, now, io_share=0.2,
                               io_login_host="srv")  # fmt: skip

    def test_a_login_process_is_a_source_like_a_job_and_is_ended_the_same_way(self):
        """A rule that only told people who load the disk from a login
        taught them to. carol's logins on srv take 24 % of /home: rsync moved nine tenths
        of it between the runs, her shell (a session's leader) the rest. An hour held,
        rsync is ended and named in the DM after: the shell never."""
        G = 2**30
        samples = [{"51234:9": ("rsync", 1 * G, False), "400:1": ("bash", 0, True)},
                   {"51234:9": ("rsync", 10 * G, False), "400:1": ("bash", 1 * G, True)},
                   {"51234:9": ("rsync", 19 * G, False), "400:1": ("bash", 2 * G, True)}]  # fmt: skip
        ended = []
        with tempfile.TemporaryDirectory() as d:
            posted, calls, saved = self.logins(d, 10, NOW, samples, ended)
            self.assertEqual((posted, ended), ([], []), "the first sample: no figure yet, nothing said")
            self.assertEqual(sorted(saved["procs"]["carol /home"]["bytes"]), ["400:1", "51234:9"])
            posted, calls, saved = self.logins(d, 15, NOW + 300, samples, ended)
            self.assertEqual((posted, ended), ([], []), "not ended yet, nothing said")
            posted, calls, saved = self.logins(d, 60, NOW + 2100, samples, ended)
            self.assertEqual((ended, calls), ([("51234:9", 1003)], []), "ended here, nothing asked of Slurm")
            self.assertIn("취소:\n- `srv` 프로세스 `rsync` (PID 51234): 21%", posted[0][1])
            self.assertTrue(posted[0][1].endswith("남은 내 I/O 점유율: 2%"))
            self.assertEqual(
                saved["cancelled"]["srv 51234:9"]["label"], "process rsync", "recorded like a job"
            )

    def test_a_process_still_there_after_sigkill_is_not_said_gone_and_fails_the_run(self):
        """A process in uninterruptible sleep takes no signal until its I/O returns: a
        sent SIGKILL is not an ended process (login_procs.end says whether it went)."""
        G = 2**30
        samples = [{"7:1": ("tar", 0, False)}, {"7:1": ("tar", 5 * G, False)}, {"7:1": ("tar", 9 * G, False)}]
        ended = []
        with tempfile.TemporaryDirectory() as d:
            self.logins(d, 25, NOW, samples, ended)
            self.logins(d, 30, NOW + 300, samples, ended)
            with self.assertRaisesRegex(AssertionError, "only a failed DM"):
                self.logins(d, 60, NOW + 2100, samples, ended, gone=False)
            saved = json.loads(Path(f"{d}/io.json").read_text())
        self.assertEqual(ended, [("7:1", 1003)], "it was signalled")
        self.assertEqual(saved["cancelled"], {}, "and is not recorded as ended")

    def test_a_process_whose_io_was_not_measured_is_said_and_never_ended(self):
        """Without the slice's io.stat a process's part is its bytes on every disk: an
        estimate on an unread figure. It is still named among the sources; the cancel
        neither names it nor ends it, and the run says so."""
        G = 2**30
        samples = [{"51234:9": ("rsync", 1 * G, False)}, {"51234:9": ("rsync", 10 * G, False)},
                   {"51234:9": ("rsync", 19 * G, False)}]  # fmt: skip
        ended = []
        with tempfile.TemporaryDirectory() as d:
            self.logins(d, 25, NOW, samples, ended, slice_read=False)
            with self.assertRaisesRegex(AssertionError, "only a failed DM"):
                self.logins(d, 30, NOW + 300, samples, ended, slice_read=False)
            with self.assertRaisesRegex(AssertionError, "only a failed DM"):
                self.logins(d, 60, NOW + 2100, samples, ended, slice_read=False)
            saved = json.loads(Path(f"{d}/io.json").read_text())
        self.assertEqual((ended, saved["cancelled"]), ([], {}))

    def test_a_holder_whose_state_came_and_went_is_still_sampled(self):
        """The state comes and goes with the stalls: a person who held the mount within
        the window keeps a fresh sample while it does not hold, so the cancel of the run
        it holds again names their processes."""
        G = 2**30
        samples = [{"7:1": ("tar", 0, False)}, {"7:1": ("tar", 5 * G, False)}]
        with tempfile.TemporaryDirectory() as d:
            procs = {"7:1": {"pid": 7, "comm": "tar", "bytes": 0, "keep": False}}
            with (
                mock.patch.object(report.pwd, "getpwnam", lambda user: mock.Mock(pw_uid=1003)),
                mock.patch.object(report.login_procs, "sample", lambda uid, device=None: procs),
                mock.patch.object(report.login_procs, "devices", lambda mount: (2065, "8:16")),
                mock.patch.object(report.login_procs, "slice_bytes", lambda uid, disk=None: 0),
            ):
                lull = Prom(held={("carol", "/home"): 1500}, now=())
                posted, _, saved = self.run_io(lull, d, NOW, io_share=0.2, io_login_host="srv")
            self.assertEqual(
                (posted, sorted(saved["procs"])), ([], ["carol /home"]), "not holding now: sampled"
            )
            ended = []
            posted, _, _ = self.logins(d, 60, NOW + 300, samples[1:], ended)
            self.assertEqual(ended, [("7:1", 1003)])
            self.assertIn("취소:\n- `srv` 프로세스 `tar` (PID 7): 24%", posted[0][1])

    def test_a_process_that_cannot_be_ended_fails_the_run_and_is_not_said_gone(self):
        G = 2**30
        samples = [{"7:1": ("tar", 0, False)}, {"7:1": ("tar", 5 * G, False)}, {"7:1": ("tar", 9 * G, False)}]
        with tempfile.TemporaryDirectory() as d:
            self.logins(d, 25, NOW, samples, [])
            self.logins(d, 30, NOW + 300, samples, [])
            with mock.patch.object(report.login_procs, "end", side_effect=PermissionError("not theirs")):
                procs = {"7:1": {"pid": 7, "comm": "tar", "bytes": 9 * G, "keep": False}}
                with (
                    mock.patch.object(report.pwd, "getpwnam", lambda user: mock.Mock(pw_uid=1003)),
                    mock.patch.object(report.login_procs, "sample", lambda uid, device=None: procs),
                    mock.patch.object(report.login_procs, "devices", lambda mount: (2065, "8:16")),
                    mock.patch.object(report.login_procs, "slice_bytes", lambda uid, disk=None: 9 * G),
                    self.assertRaisesRegex(AssertionError, "only a failed DM"),
                ):
                    self.run_io(Prom(held={("carol", "/home"): 3600}), d, NOW + 2100, io_share=0.2,
                                io_login_host="srv")  # fmt: skip
            saved = json.loads(Path(f"{d}/io.json").read_text())
            self.assertEqual(saved["cancelled"], {})

    def stopped(self, d, now, ctld, at=None, minutes=60):
        """(DMs, whether it ended) of a run against CTLD that is killed AT: "the scancel", before
        it is asked; "the answer", once it is done; "the DM", while Slack is told."""
        told, prom = [], self.held(minutes)
        prom.judged = self.CFG["io_share"]

        def run(*cmd):
            if cmd[0] == "squeue":
                return "".join(f"{j['job_id']}\n" for j in ctld.jobs if "RUNNING" in j["job_state"])
            if cmd[0] == "scancel" and at == "the scancel":
                raise KeyboardInterrupt
            out = ctld(*cmd)
            if cmd[0] == "scancel" and at == "the answer":
                raise KeyboardInterrupt
            return out

        class Slack(FakeDM):
            token = "t"

            def __init__(self, *_, **__):
                pass

            def dm(self, member, text, *_, **__):
                told.append(text)
                if at == "the DM":
                    raise KeyboardInterrupt

        with mock.patch.object(report, "Prometheus", lambda url: prom), mock.patch.object(report, "Slack", Slack), \
                mock.patch.object(report.time, "time", lambda: now), mock.patch.object(report, "run", run), \
                mock.patch("sys.stderr"):  # fmt: skip
            try:
                report.io(dict(self.CFG, state_file=f"{d}/state.json"), mock.Mock(dry_run=False, to=None))
            except KeyboardInterrupt:
                return told, False
        return told, True

    def test_a_cancel_whose_run_was_killed_is_told_by_the_next_and_once(self):
        """The mark holds the job's own end notice back: without this nobody ever said it."""
        for at in ("the answer", "the scancel", "the DM"):
            with self.subTest(at=at), tempfile.TemporaryDirectory() as d:
                ctld = Controller(*(record(100 + n, "RUNNING", user_name="alice") for n in range(1, 6)))
                told, ended = self.stopped(d, NOW, ctld, at)
                self.assertFalse(ended)
                first = ctld.cancelled()
                self.assertEqual(
                    first, {"the answer": [101], "the scancel": [], "the DM": [101, 102, 103]}[at]
                )
                self.assertEqual(len(told), 1 if at == "the DM" else 0)
                later, ended = self.stopped(d, NOW + 300, ctld, minutes=0)
                self.assertTrue(ended)
                self.assertEqual(ctld.cancelled(), first, "a holder no more: nothing else goes")
                self.assertEqual(["`101`" in text for text in later], [True] if at == "the answer" else [])
                saved = json.loads(Path(f"{d}/io.json").read_text())
                self.assertEqual(saved["begun"], {})
                if at == "the answer":
                    self.assertEqual(saved["cancelled"]["101"], {"t": NOW, "user": "alice", "label": "101"},
                                     "the hour's record names it")  # fmt: skip
                self.assertEqual(self.stopped(d, NOW + 600, ctld, minutes=0), ([], True), "told once")

    def test_a_run_that_is_stopped_tells_nobody_again_and_the_rest_next(self):
        """Everybody left the record before the first DM: a run stopped after it told no other."""
        begun = {n: {"t": NOW - 60, "user": user, "rule": "io-heavy", "label": n, "said": f"to {user}", "went": True}
                 for n, user in (("1", "alice"), ("2", "bob"), ("3", "carol"))}  # fmt: skip
        with tempfile.TemporaryDirectory() as d:
            Path(d, "io.json").write_text(json.dumps({"begun": begun}))
            with stopped_at("bob"):
                self.stopped(d, NOW, Controller(), minutes=0)
            self.assertEqual(sorted(json.loads(Path(d, "io.json").read_text())["begun"]), ["2", "3"])
            told, _ = self.stopped(d, NOW + 300, Controller(), minutes=0)
            self.assertEqual(["to bob" in told[0], "to carol" in told[1], len(told)], [True, True, 2])

    def test_of_a_process_only_its_own_run_knew(self):
        """No record of the kernel's says who ended a process: told only where the run that did it
        still wrote that down."""
        left = {"t": NOW - 60, "user": "carol", "rule": "io-heavy", "label": "process rsync", "said": "x", "process": True}  # fmt: skip
        for went, told in ((True, ["x"]), (None, [])):
            with self.subTest(went=went), tempfile.TemporaryDirectory() as d:
                entry = {**left, **({"went": went} if went else {})}
                Path(d, "io.json").write_text(
                    json.dumps({"begun": {"srv 7:1": entry, "bad": 5, "odd": {"t": 1}}})
                )
                self.assertEqual(self.stopped(d, NOW, Controller(), minutes=0), (told, True))
                saved = json.loads(Path(f"{d}/io.json").read_text())
                self.assertEqual(
                    (saved["begun"], sorted(saved["cancelled"])), ({}, ["srv 7:1"] if went else [])
                )

    def test_the_hour_records_each_cancel_once(self):
        with tempfile.TemporaryDirectory() as d:
            self.steps(d, 60)
            cfg = dict(self.CFG, state_file=f"{d}/state.json")
            recorded = {}
            self.assertEqual(
                [c["label"] for c in report.rule_cancelled(cfg, recorded)], ["101", "102", "103"]
            )
            self.assertEqual(report.rule_cancelled(cfg, recorded), [], "named once")

    def test_off_tracks_but_never_acts(self):
        with tempfile.TemporaryDirectory() as d:
            posted, calls, saved = self.steps(d, 180, io_cancel_after_hours=0)
            self.assertEqual((posted, calls), ([], []))
            self.assertEqual(sorted(saved["holders"]), ["io alice /home"], "tracked")


class CancelMode(unittest.TestCase):
    def test_the_cancel_refuses_but_on_enforce(self):
        """cluster_tools.enforcement: the function that cancels asks the mode itself."""
        failures = []
        with mock.patch.object(report.ladder, "cancel", return_value=True) as cancel:
            with self.assertRaises(report.enforcement.NotEnforced):
                report.io_cancel({"job": "7"}, {"user": "kim", "uid": 1001}, failures, "report")
            cancel.assert_not_called()
            self.assertTrue(report.io_cancel({"job": "7"}, {"user": "kim", "uid": 1001}, failures, "enforce"))


if __name__ == "__main__":
    unittest.main()
