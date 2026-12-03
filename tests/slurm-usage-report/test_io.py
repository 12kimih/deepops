"""The I/O notices, cluster_tools.io_report, and their run in cluster_tools.usage_report
--io (no cluster needed). Owner 2026-12-01: a person is judged by their own share of the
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
from fake_slack import FakeDM  # noqa: E402
from cluster_tools import io_report  # noqa: E402
from cluster_tools import usage_report as report  # noqa: E402

NOW = 1_800_000_000
MOUNTS = ["/data", "/home"]


def sample(value, **labels):
    return {"metric": labels, "value": [NOW, str(value)]}


class Prom:
    """alice's jobs load /home from five nodes at 0.18 s a second each, none of them
    past the share alone; carol scans small files at the server's login (0.3); bob's job
    on n6 splits by n6's own disk time between /home and /data. Everyone on /home costs
    1.26 s a second by the model, past the disk's one: the shares are scaled to sum to 1.
    /home's clients n1 and n2 were slow in the window (SLOW), unless told none were."""

    def __init__(self, busy=0.95, quiet=False, slow=("n1", "n2"), big=None):
        self.busy, self.quiet, self.slow, self.big, self.asked = busy, quiet, slow, big, []

    def _sized(self, rows):
        """With BIG, alice's job 101 on n1 (and n1 itself) takes BIG s a second."""
        if self.big is not None:
            for r in rows:
                if r["metric"].get("host") == "n1" and r["metric"].get("mountpoint", "/home") == "/home":
                    r["value"] = [NOW, str(self.big)]
        return rows

    def query(self, expr, at=None):
        self.asked.append(expr)
        if self.quiet:
            return []
        record = expr.split("(", 1)[1].split("{", 1)[0].split("[", 1)[0]
        if record == io_report.NODE:
            return self._sized([sample(0.18, host=f"n{i}", mountpoint="/home") for i in range(1, 6)]) + [
                sample(0.05, host="n6", mountpoint="/home"), sample(0.05, host="n6", mountpoint="/data"),
                sample(1.0, host="n6", mountpoint="/scratch")]  # fmt: skip
        if record == io_report.JOB:
            rows = self._sized(
                [sample(0.18, host=f"n{i}", job_id=str(100 + i), user="alice") for i in range(1, 6)]
            )
            rows += [
                sample(0.1, host="n6", job_id="50", user="bob"),
                sample(0.001, host="n6", job_id="51", user="root"),
            ]
            return [r for r in rows if 'user="' not in expr or f'user="{r["metric"]["user"]}"' in expr]
        if record == io_report.LOGIN:
            rows = [sample(0.3, host="srv", user="carol", mountpoint="/home"),
                    sample(0.01, host="srv", user="dave", mountpoint="/home"),
                    sample(5.0, host="srv", user="erin", mountpoint="/var")]  # fmt: skip
            return [r for r in rows if 'user="' not in expr or f'user="{r["metric"]["user"]}"' in expr]
        if record == io_report.TOTAL:
            return [sample(1.26, mountpoint="/home"), sample(0.05, mountpoint="/data")]
        if record == io_report.BUSY:
            return [sample(self.busy, mountpoint="/home"), sample(0.1, mountpoint="/data")]
        if record == io_report.SLOW:
            return [
                sample(1.2, host=h, mountpoint="/home", operation=op)
                for h in self.slow
                for op in ("READ", "WRITE")
            ]
        return []


def share(rows, user, mount):
    return next(r["share"] for r in rows if r["user"] == user and r["mount"] == mount)


class Collect(unittest.TestCase):
    def test_a_persons_share_sums_every_node_and_login_over_the_disks_time(self):
        rep = io_report.collect(Prom(), MOUNTS, 15)
        rows = rep["people"]
        self.assertAlmostEqual(share(rows, "alice", "/home"), 0.9 / 1.26)
        self.assertAlmostEqual(share(rows, "carol", "/home"), 0.3 / 1.26)
        # bob's job on n6 halves between /home and /data by n6's own disk time there
        self.assertAlmostEqual(share(rows, "bob", "/home"), 0.05 / 1.26)
        self.assertAlmostEqual(
            share(rows, "bob", "/data"), 0.05 / 1.0, msg="below one second: the disk's own"
        )
        self.assertNotIn("root", {r["user"] for r in rows}, "the system's own: no person")
        self.assertNotIn("erin", {r["user"] for r in rows}, "an unmeasured mount")
        self.assertEqual(rows[0]["user"], "alice", "the heaviest first")
        self.assertEqual([j[0] for j in rows[0]["jobs"]], ["n1", "n2", "n3", "n4", "n5"])
        self.assertEqual(rep["mounts"]["/home"], {"total": 1.26, "busy": 0.95, "slow": ["n1", "n2"]})
        self.assertEqual(rep["mounts"]["/data"]["slow"], [])
        prom = Prom()
        io_report.collect(prom, MOUNTS, 15)
        for expr in prom.asked:
            self.assertTrue(expr.startswith("avg_over_time(") and expr.endswith("[15m])"), expr)

    def test_the_bug_it_fixes_five_nodes_each_below_the_share(self):
        """2026-11-29 05:22: one person's jobs read 1.1 GB/s from five nodes, each node
        under the share, and nobody was told."""
        heavy = io_report.heavy(io_report.collect(Prom(), MOUNTS, 15), 0.4)
        self.assertEqual([(p["user"], p["mount"]) for p in heavy], [("alice", "/home")])

    def test_a_heavy_share_is_heavy_only_while_the_clients_are_slow(self):
        """Owner 2026-12-03: a share is a load on the others only while someone waits; the
        disk was 60 to 80 % busy through that day's stalls, so how busy does not tell."""
        quiet = io_report.collect(Prom(slow=()), MOUNTS, 15)
        self.assertEqual(io_report.heavy(quiet, 0.4), [], "alice past the share, every client fast")
        self.assertAlmostEqual(share(quiet["people"], "alice", "/home"), 0.9 / 1.26, msg="still measured")
        slow = io_report.heavy(io_report.collect(Prom(slow=("n7",)), MOUNTS, 15), 0.4)
        self.assertEqual([p["user"] for p in slow], ["alice"], "any one client slow")

    def test_a_login_scanning_small_files_is_a_person_like_any_other(self):
        """2026-12-01: a login's du and rm -rf on /home took most of the disk's I/Os at
        5 MB/s; the disk time counts its I/Os, and the share names it."""
        heavy = io_report.heavy(io_report.collect(Prom(), MOUNTS, 15), 0.2)
        self.assertEqual([p["user"] for p in heavy], ["alice", "carol"])
        self.assertEqual(heavy[1]["logins"], [("srv", 0.3)])

    def test_only_the_callers_rows_when_asked_for_one(self):
        rep = io_report.collect(Prom(), MOUNTS, 15, user="carol")
        self.assertEqual({r["user"] for r in rep["people"]}, {"carol"})
        self.assertAlmostEqual(
            rep["people"][0]["share"], 0.3 / 1.26, msg="the disk's whole total, not carol's"
        )

    def test_a_busy_disk_with_nobody_past_the_share_is_said_without_a_name(self):
        rep = io_report.collect(Prom(), MOUNTS, 15)
        self.assertEqual(
            io_report.saturated(rep, 0.9, io_report.heavy(rep, 0.8)), [{"mount": "/home", "busy": 0.95}]
        )
        self.assertEqual(
            io_report.saturated(rep, 0.9, io_report.heavy(rep, 0.4)), [], "the person is said instead"
        )
        self.assertEqual(io_report.saturated(io_report.collect(Prom(busy=0.5), MOUNTS, 15), 0.9, []), [])

    def test_nothing_measured_is_nobody(self):
        rep = io_report.collect(Prom(quiet=True), MOUNTS, 15)
        self.assertEqual(rep["people"], [])
        self.assertEqual(io_report.saturated(rep, 0.9, []), [])

    def test_the_dm_states_the_share_the_level_and_where_it_came_from(self):
        rep = io_report.collect(Prom(), MOUNTS, 15)
        alice = io_report.dm_text(io_report.heavy(rep, 0.4)[0], 0.4, 15, ["n1", "n2"])
        self.assertEqual(
            alice.splitlines()[:2],
            ["`/home` I/O 점유율: 71% (최근 15분, 알림 기준 40%)", "같은 시각 `/home` 응답 지연: 노드 2대"],
            "the figure first, never the title again; why it was sent (owner 2026-12-03)",
        )
        self.assertIn("- `n1` 잡 `101`: 14%", alice)
        self.assertNotIn("추정", alice, "how a job's part is estimated is the docs'")
        self.assertTrue(alice.endswith("내 현황: `usage io`"), "the rule's own check, last")
        carol = io_report.dm_text(io_report.heavy(rep, 0.2)[1], 0.2, 15)
        self.assertIn("- `srv` 로그인 세션: 24%", carol)
        self.assertNotIn("추정", carol, "a login's disk time is its own, not split")

    def test_the_hours_line_says_each_disk_with_what_was_said_of_it(self):
        data = {"jobs": [], "idle": [], "total_gpus": 8, "now": NOW, "pending": {}}
        line = report.hour_line(data, hot=[("/home", ["I/O 점유율 alice 71%", "I/O 점유율 carol 24%"])])
        self.assertIn("`/home` I/O 점유율 alice 71%, I/O 점유율 carol 24%", line)
        self.assertIn("`/home` 디스크 사용률 95%",
                      report.hour_line(data, hot=[("/home", ["디스크 사용률 95%"])]))  # fmt: skip


class Run(unittest.TestCase):
    CFG = dict(prometheus_url="", dm_log_channel="", slack_token="t", email_domain="",
               user_map={"alice": "UALICE", "bob": "UBOB", "carol": "UCAROL"},
               admin_channel="#admins", admin_mention="", io_mounts=MOUNTS, io_share=0.2, io_minutes=15,
               io_busy=0.9, io_cancel_after_hours=0, io_cancel_warn_hours=1,
               notice_repeat_hours={})  # fmt: skip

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

    def test_the_people_past_the_share_are_told_once_then_when_due_and_recorded(self):
        """Decision 12 (2026-11-28): the people by DM; they and their shares go in the
        status channel's hourly line (io.json "recent"), nothing in the admin channel."""
        with tempfile.TemporaryDirectory() as d:
            posted, error, saved = self.run_io(Prom(), d)
            self.assertIsNone(error)
            self.assertEqual(sorted(p[0] for p in posted), ["UALICE", "UCAROL"], "bob below the share: no DM")
            self.assertEqual(sorted(saved["told"]), ["io alice /home", "io carol /home"])
            with mock.patch.dict(self.CFG, state_file=f"{d}/state.json"):
                self.assertEqual(
                    report.io_recent(self.CFG, NOW - 3600),
                    [("/home", ["I/O 점유율 alice 71%", "I/O 점유율 carol 24%"])],
                )
                self.assertEqual(report.io_recent(self.CFG, NOW + 1), [], "only what was heavy since")
            again, _, _ = self.run_io(Prom(), d, now=NOW + 1800)
            self.assertEqual(again, [], "within the resource tier's hour")
            later, _, saved = self.run_io(Prom(), d, now=NOW + 3600)
            self.assertEqual(len(later), 2)
            self.assertEqual(len(saved["recent"]), 2, "one record per person and disk")

    def test_a_busy_disk_with_nobody_past_the_share_is_recorded_without_a_dm(self):
        with tempfile.TemporaryDirectory() as d:
            posted, _, saved = self.run_io(Prom(), d, io_share=0.8)
            self.assertEqual(posted, [])
            with mock.patch.dict(self.CFG, state_file=f"{d}/state.json"):
                self.assertEqual(report.io_recent(self.CFG, NOW - 3600), [("/home", ["디스크 사용률 95%"])])

    def test_a_short_cool_spell_is_not_told_again_before_the_repeat(self):
        """2026-12-03: a share hovering at the level dipped under for one run and the
        person was told again 50 minutes later. A spell after a whole repeat is told."""
        with tempfile.TemporaryDirectory() as d:
            self.run_io(Prom(), d)
            _, _, saved = self.run_io(Prom(quiet=True), d, now=NOW + 600)
            self.assertEqual(set(saved["told"]), {"io alice /home", "io carol /home"})
            posted, _, _ = self.run_io(Prom(), d, now=NOW + 1200)
            self.assertEqual(posted, [])
            _, _, saved = self.run_io(Prom(quiet=True), d, now=NOW + 3600)
            self.assertEqual(saved["told"], {})
            posted, _, _ = self.run_io(Prom(), d, now=NOW + 3600 + 600)
            self.assertEqual(len(posted), 2)

    def test_no_dm_and_no_record_while_every_client_is_fast(self):
        """Owner 2026-12-03: today's 40 % share alone told a person every hour of a day the
        disk was idle for everyone else; a share is told only while the clients wait."""
        with tempfile.TemporaryDirectory() as d:
            posted, _, saved = self.run_io(Prom(slow=()), d)
            self.assertEqual(posted, [])
            self.assertEqual(saved["told"], {})
            self.assertEqual(
                [k for k in saved["recent"] if k.startswith("io ")], [], "not on the hourly line"
            )
            posted, _, _ = self.run_io(Prom(), d, now=NOW + 300)
            self.assertEqual(sorted(p[0] for p in posted), ["UALICE", "UCAROL"], "slow now: told at once")

    def test_one_failed_dm_does_not_stop_the_others(self):
        with tempfile.TemporaryDirectory() as d:
            posted, error, saved = self.run_io(Prom(), d, fail={"UCAROL"})
            self.assertIn("notifying carol", error)
            self.assertEqual([p[0] for p in posted], ["UALICE"])
            self.assertNotIn("io carol /home", saved["told"])

    def test_a_preview_posts_each_dm_there_and_records_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            posted, _, saved = self.run_io(Prom(), d, to="UME")
            self.assertEqual([p[0] for p in posted], ["UME", "UME"], "each DM, previewed")
            self.assertIsNone(saved)

    def test_no_measured_mount_does_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            prom = Prom()
            posted, _, _ = self.run_io(prom, d, io_mounts=[])
            self.assertEqual((posted, prom.asked), ([], []))


class IoCancel(unittest.TestCase):
    """Owner 2026-12-03: a job that stays the largest on a disk whose clients are slow is
    cancelled after io_cancel_after_hours, warned io_cancel_warn_hours ahead, on the ladder
    the GPU-idle cancel uses (cluster_tools.ladder). Here alice's job 101 takes 0.6 of
    /home's 1.26 s a second (48 %) while n1 and n2 wait."""

    CFG = dict(Run.CFG, io_share=0.4, io_cancel_after_hours=2, io_cancel_warn_hours=1)

    def run_io(self, prom, d, now, member=True, **cfg):
        posted, calls = [], []

        class Slack(FakeDM):
            token = "t"

            def __init__(self, *_, **__):
                pass

            def post(self, channel, text, blocks=None, thread_ts=None, cls=None):
                posted.append((channel, text))
                return "ts"

        cfg = dict(self.CFG, state_file=f"{d}/state.json", **cfg)
        if not member:
            cfg["user_map"] = {}
        with (
            mock.patch.object(report, "Prometheus", lambda url: prom),
            mock.patch.object(report, "Slack", Slack),
            mock.patch.object(report.time, "time", lambda: now),
            mock.patch.object(report, "run", lambda *argv: calls.append(argv)),
        ):
            report.io(cfg, mock.Mock(dry_run=False, to=None))
        return posted, calls, json.loads(Path(f"{d}/io.json").read_text())

    def steps(self, d, minutes, prom=None, **kw):
        """Every 5-minute run over MINUTES from NOW; the last run's (posted, calls, saved)
        and everything posted and called."""
        all_posted, all_calls = [], []
        for m in range(0, minutes + 1, 5):
            p, c, saved = self.run_io(prom or Prom(big=0.6), d, NOW + m * 60, **kw)
            all_posted += p
            all_calls += c
        return all_posted, all_calls, saved

    def test_the_largest_job_on_a_slow_disk_is_warned_then_cancelled(self):
        with tempfile.TemporaryDirectory() as d:
            posted, calls, saved = self.steps(d, 55)
            self.assertEqual(calls, [])
            self.assertFalse(any("자동 취소" in t for _, t in posted), "not yet an hour")
            posted, calls, saved = self.run_io(Prom(big=0.6), d, NOW + 3600)
            warn = [t for _, t in posted if "자동 취소 예정 시각" in t]
            self.assertEqual(len(warn), 1, posted)
            self.assertIn("- `101`: `/home` I/O 점유율 48%", warn[0])
            self.assertEqual(calls, [], "warned, not cancelled")
            for m in range(65, 120, 5):
                _, c, _ = self.run_io(Prom(big=0.6), d, NOW + m * 60)
                self.assertEqual(c, [], f"before two hours ({m} min)")
            posted, calls, saved = self.run_io(Prom(big=0.6), d, NOW + 7200)
            self.assertEqual(calls, [("scontrol", "update", "JobId=101", "AdminComment=cluster-rule-cancel io-heavy"),
                                     ("scancel", "101")])  # fmt: skip
            self.assertTrue(any(t.startswith("자동 취소된 잡") for _, t in posted), posted)
            self.assertEqual(list(saved["cancelled"]), ["101"])
            self.assertNotIn("101", saved["hogs"])

    def test_the_hour_records_each_cancel_once(self):
        with tempfile.TemporaryDirectory() as d:
            self.steps(d, 120)
            cfg = dict(self.CFG, state_file=f"{d}/state.json")
            recorded = {}
            self.assertEqual(
                report.io_cancelled(cfg, recorded), [{"user": "alice", "label": "101", "gpus": []}]
            )
            self.assertEqual(report.io_cancelled(cfg, recorded), [], "named once")

    def test_one_missed_run_keeps_the_clock(self):
        with tempfile.TemporaryDirectory() as d:
            self.steps(d, 30)
            self.run_io(Prom(big=0.6, slow=()), d, NOW + 35 * 60)  # clients fast for one run
            _, _, saved = self.run_io(Prom(big=0.6), d, NOW + 40 * 60)
            self.assertEqual(saved["hogs"]["101"]["since"], NOW)

    def test_a_stress_that_ends_resets_the_clock(self):
        with tempfile.TemporaryDirectory() as d:
            self.steps(d, 30)
            for m in range(35, 60, 5):
                self.run_io(Prom(big=0.6, slow=()), d, NOW + m * 60)
            _, _, saved = self.run_io(Prom(big=0.6), d, NOW + 60 * 60)
            self.assertEqual(saved["hogs"]["101"]["since"], NOW + 3600)

    def test_a_job_no_longer_the_largest_resets_the_clock(self):
        with tempfile.TemporaryDirectory() as d:
            self.steps(d, 30)
            for m in range(35, 60, 5):
                self.run_io(Prom(), d, NOW + m * 60)  # 101 at 14 %: under the share
            _, _, saved = self.run_io(Prom(big=0.6), d, NOW + 60 * 60)
            self.assertEqual(saved["hogs"]["101"]["since"], NOW + 3600)

    def test_no_warning_delivered_means_no_cancel(self):
        with tempfile.TemporaryDirectory() as d:
            _, calls, _ = self.steps(d, 180, member=False)
            self.assertEqual(calls, [])

    def test_off_tracks_but_never_acts(self):
        with tempfile.TemporaryDirectory() as d:
            posted, calls, saved = self.steps(d, 180, io_cancel_after_hours=0)
            self.assertEqual(calls, [])
            self.assertFalse(any("자동 취소" in t for _, t in posted))


if __name__ == "__main__":
    unittest.main()
