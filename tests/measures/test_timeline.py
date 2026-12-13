"""Every automatic measure over simulated time: the real tool, run by run at its timer's
interval, from the first sign to the act and past it. Each test asserts when the person
is told, when the act comes, that it comes once, and that the times are the settings' the
user docs render. Only the edges are stand-ins: Slurm, Prometheus, Slack, the clock.

2026-12-07: the idle GPU cancel had never acted. Each run's reminder reset what the cancel
waited for, and every test looked at one run. So the settings here are the roles'
defaults, the reminders' repeat among them."""

import io
import json
import os
import re
import sys
import tempfile
import time
import unittest
from collections import defaultdict
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
for part in ("roles/cluster_bot/files", "roles/cluster_tools_lib/files", "tests/lib", "tests/slurm-usage-report",
             "tests/cluster-tools-lib"):  # fmt: skip
    sys.path.insert(0, str(ROOT / part))
import in_tree  # noqa: E402
import test_disk  # noqa: E402
import test_disk_quota  # noqa: E402
import test_io  # noqa: E402
import test_report  # noqa: E402
from cluster_bot import accounts_blocks, app, reminders, rounds  # noqa: E402
from cluster_tools import container_gc, disk_quota, prom, scratch_space, shared_data, submit_holds  # noqa: E402
from cluster_tools import usage_report as report  # noqa: E402
from fake_slack import FakeDM  # noqa: E402
from slurm_reply import Controller, record, value  # noqa: E402

people = in_tree.load("plugins/filter/people.py", "people_filter")  # by its path: never on sys.path
MIN, HOUR, DAY = 60, 3600, 86400
ME = os.getuid()


def defaults(role):
    return yaml.safe_load((ROOT / f"roles/{role}/defaults/main.yml").read_text())


CLUSTER = defaults("deploy_defaults")
STALE, GRACE = CLUSTER["cluster_user_stale_days"], CLUSTER["cluster_user_grace_days"]
REPORT = defaults("slurm_usage_report")
REPEAT = defaults("slurm_usage_report_defaults")["slurm_usage_report_notice_repeat_hours"]
# test_disk's Prometheus answers a query at or after its NOW with the present figures.
test_disk.NOW = 0
MIDNIGHT = time.mktime(time.strptime("2027-01-15", "%Y-%m-%d"))


def daily(calendar):
    """Seconds after midnight of a daily OnCalendar ("*-*-* 03:30:00")."""
    h, m, s = map(int, re.fullmatch(r"\*-\*-\* (\d+):(\d+):(\d+)", calendar).groups())
    return h * HOUR + m * MIN + s


def quiet():
    return redirect_stderr(io.StringIO())


def rows(text, host):
    """The textfile TEXT as Prometheus answers for it, scraped from HOST: {name: rows}."""
    out = defaultdict(list)
    for (name, labels), v in prom.parse(text).items():
        out[name].append(
            {"metric": {"instance": f"{host}:9100", "host": host, **dict(labels)}, "value": [0, v]}
        )
    return out


class Chat(FakeDM):
    """A Slack that takes every DM: [(when, member, kind)] in Chat.sent."""

    token, counts, sent, now = "t", None, [], 0

    def __init__(self, *_, **__):
        pass

    def post(self, channel, text, blocks=None, **_):
        return "ts"

    def dm(self, member, text, blocks=None, *, kind, login, **_):
        Chat.sent.append((Chat.now, member, kind))
        return member, "ts"


class Timeline(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = tmp.name
        Chat.sent = []

    def at(self, now):
        Chat.now = now
        return mock.patch("time.time", lambda: now)


class IdleGpu(Timeline):
    """Docs: cancelled in the run that finds the GPUs idle cancel_after_hours, told after;
    while the cancel is later than idle_hours, told from idle_hours by the hourly tier."""

    IDLE, AFTER = 2, 6

    def run_from(self, idle_from, after=None):
        """Hourly runs of a job busy until IDLE_FROM, cancelled at AFTER hours idle
        (default AFTER): when it was cancelled."""
        job = record(7, "RUNNING", nodes="gpu1", gres_detail=["gpu:a10:1(IDX:0)"], start_time=value(int(MIDNIGHT)),
                     user_name="alice")  # fmt: skip
        ctld, cancelled = Controller(job), []
        cfg = {**test_report.CONFIG, "notice_repeat_hours": REPEAT, "idle_hours": self.IDLE, "idle_util_threshold": 0, "cancel_after_hours": after or self.AFTER,
               "state_file": f"{self.d}/state.json", "user_map": {"alice": "UALICE"}}  # fmt: skip
        Path(f"{self.d}/c.json").write_text(json.dumps(cfg))

        def query(expr, at=None):
            if "DCGM_FI_DEV_GPU_UTIL_RATIO" not in expr:
                return []
            busy = (
                Chat.now - self.IDLE * HOUR < idle_from if "max_over_time" in expr else Chat.now < idle_from
            )
            v = 10**6 if "count_over_time" in expr else 90 if busy else 0
            return [{"metric": {"host": "gpu1", "gpu": "0", "device": "nvidia0"}, "value": [0, str(v)]}]

        def run(*cmd):
            if cmd[0] == "scancel":
                cancelled.append(Chat.now)
            return ctld(*cmd)

        def load(kind, *names):
            nodes = [{"name": "gpu1", "state": ["MIXED"], "gres": "gpu:a10:8", "reason": ""}]
            return {"jobs": ctld.jobs} if kind == "jobs_detail" else {"nodes": nodes}

        with (
            mock.patch.object(report, "Prometheus", lambda url: mock.Mock(query=query)),
            mock.patch.object(report, "Slack", Chat),
            mock.patch.object(report, "load", load),
            mock.patch.object(report, "run", run),
            mock.patch.object(report, "record_day", lambda *a: None),
            mock.patch.object(report, "site_info", lambda: {}),
            mock.patch.object(sys, "argv", ["r", "--config", f"{self.d}/c.json"]),
        ):
            for hour in range(24):
                with self.at(MIDNIGHT + hour * HOUR):
                    self.assertEqual(report.main(), 0)
        return cancelled

    def test_told_hourly_then_cancelled_at_the_settings_time_once(self):
        start = MIDNIGHT + 3 * HOUR
        self.assertEqual(self.run_from(start), [start + self.AFTER * HOUR])
        hours = [((t - start) / HOUR, kind) for t, _, kind in Chat.sent]
        self.assertEqual(hours[:-1], [(h, "idle") for h in range(self.IDLE, self.AFTER)], "hourly")
        self.assertEqual(hours[-1], (self.AFTER, "idle-cancelled"), "nothing after it")

    def test_by_default_the_run_that_first_finds_it_idle_cancels_it(self):
        """The roles' default: cancel_after_hours is idle_hours. No DM before the cancel."""
        start = MIDNIGHT + 3 * HOUR
        self.assertEqual(self.run_from(start, after=self.IDLE), [start + self.IDLE * HOUR])
        self.assertEqual(
            [((t - start) / HOUR, kind) for t, _, kind in Chat.sent], [(self.IDLE, "idle-cancelled")]
        )

    def test_never_sooner_than_the_setting_between_two_runs(self):
        start = MIDNIGHT + 3 * HOUR + 20 * MIN
        [when] = self.run_from(start)
        self.assertTrue(self.AFTER * HOUR <= when - start < (self.AFTER + 1) * HOUR)


class SharedDiskIo(Timeline):
    """Docs: told at io_minutes held, cancelled in the run that finds io_cancel_after_hours
    held, told after. Runs every 5 minutes (io_schedule)."""

    def test_jobs(self):
        self.assertEqual(REPORT["slurm_usage_report_io_schedule"], "*:0/5")
        rule = test_io.IoCancel("steps")
        after, notice = rule.CFG["io_cancel_after_hours"] * 60, rule.CFG["io_minutes"]
        told, acted = [], []
        for minute in range(0, 180, 5):
            posted, calls, _ = rule.run_io(rule.held(minute), self.d, test_io.NOW + minute * MIN)
            told += [(minute, c) for c, _ in posted]
            acted += [(minute, c[1]) for c in calls if c[0] == "scancel"]
        self.assertEqual(acted, [(after, j) for j in ("101", "102", "103")], "each once")
        self.assertEqual([t for t in told if t[0] <= after], [(notice, "UALICE"), (after, "UALICE")])

    def test_login_processes(self):
        rule, ended, told = test_io.IoCancel("steps"), [], []
        after, notice = rule.CFG["io_cancel_after_hours"] * 60, rule.CFG["io_minutes"]
        for n, minute in enumerate(range(0, 180, 5)):
            gone = []
            sample = {"1:1": ("bash", 0, True), **({} if ended else {"7:1": ("tar", n * 5 * 2**30, False)})}
            posted, _, _ = rule.logins(self.d, minute, test_io.NOW + minute * MIN, [sample], gone)
            told += [minute for _ in posted]
            ended += [(minute, key) for key, _ in gone]
        self.assertEqual(ended, [(after, "7:1")], "the process, once; the shell never")
        self.assertEqual([t for t in told if t <= after], [notice, after])


class Scratch(Timeline):
    """Docs: a file nobody used for cluster_user_stale_days is told of by DM, and goes when
    nobody used it for cluster_user_grace_days after that. The cleanup and the daily disk
    report run on their own timers."""

    def test_told_then_removed_the_grace_period_after_the_notice(self):
        clean, tell = (daily(c) for c in (defaults("scratch_space")["scratch_space_purge_on_calendar"],
                                          REPORT["slurm_usage_report_disk_schedule"]))  # fmt: skip
        root, told = f"{self.d}/scratch", f"{self.d}/told.prom"
        old = Path(root, "alice", "run", "out.bin")
        old.parent.mkdir(parents=True)
        os.mkdir(f"{root}/projects")
        old.write_text("x")
        for p in (old, old.parent, old.parent.parent):
            os.utime(p, (MIDNIGHT, MIDNIGHT))
        cfg = {**scratch_space.CONFIG_DEFAULTS, "root": root, "projects": f"{root}/projects", "people": {"alice": ME},
               "list_name": ".purge-list", "stale_days": STALE, "grace_days": GRACE, "max_entries": 10**6, "cleanup_top": 5,
               "state": f"{self.d}/scratch.json", "textfile": f"{self.d}/scratch.prom", "textfile_kept": "",
               "prometheus_url": "http://p", "notice_host": "s1"}  # fmt: skip

        class Host(scratch_space.Host):
            def running_users(self):
                return set()

        def record_(name):
            return rows(Path(told).read_text(), "head")[name] if os.path.exists(told) else []

        runs = test_disk.RunTests("run_disk")
        gone, dms = None, []
        with (
            mock.patch.dict(runs.CFG, {"purge_told_textfile": told}),
            mock.patch.object(scratch_space, "Prometheus", lambda url: mock.Mock(query=record_)),
        ):
            for day in range(STALE + GRACE + 10):
                now = MIDNIGHT + day * DAY + clean
                scratch_space.purge(Host(), cfg, now, say=lambda s: None, clock_known=lambda *a: (True, ""))
                if gone is None and not old.exists():
                    gone = now
                now = MIDNIGHT + day * DAY + tell
                site = test_disk.site()
                site.now.update(rows(Path(cfg["textfile"]).read_text(), "s1"))
                with quiet():
                    posted, _, _ = runs.run_disk(site, state=self.d, now=now)
                dms += [now for c, text, _ in posted if c == "UALICE" and "삭제 예정" in text]
        self.assertEqual(
            [(t - MIDNIGHT - tell) / DAY for t in dms], [STALE], "told once, the day it is listed"
        )
        self.assertTrue(
            GRACE * DAY <= gone - dms[0] < (GRACE + 1) * DAY, "the first run after the grace period"
        )


class SharedData(Timeline):
    """As on /scratch, by the cluster bot's rounds."""

    def test_told_then_removed_the_grace_period_after_the_notice(self):
        root = f"{self.d}/shared"
        os.makedirs(f"{root}/datasets/a")
        data = Path(root, "datasets/a/set.tar")
        data.write_text("x")
        os.utime(data, (MIDNIGHT, MIDNIGHT))
        service = {"root": root, "kinds": ["datasets"], "budget": 1, "ledger": f"{self.d}/ledger.json"}
        entry = {
            "kind": "datasets",
            "name": "a",
            "requester": "alice",
            "state": "done",
            "ended": int(MIDNIGHT),
        }
        Path(service["ledger"]).write_text(json.dumps({"datasets/a": entry}))

        class Feature:
            root = "/shared"

            def run(self, *words):
                return shared_data.serve(service, " ".join(words), Chat.now)

        settings = {"stale_days": STALE, "grace_days": GRACE, "seen": f"{self.d}/seen.json"}
        cfg = {"data": settings, "channels": {"admin": "#a"}, "admin_mention": ""}
        round_ = rounds.data_rounds(Chat(), Feature(), cfg, {"alice": "UALICE"}.get)
        # Every round near the two moments (its timer's interval), twice a day between them.
        timers = yaml.safe_load((ROOT / "roles/cluster_bot/vars/main.yml").read_text())["_cluster_bot_rounds"]
        step = next(int(r["every"]) for r in timers if r["name"] == "shared-data")
        near = (STALE * DAY, (STALE + GRACE) * DAY)
        moments = sorted({s for n in near for s in range(n - 2 * HOUR, n + 2 * HOUR, step)}
                         | set(range(0, (STALE + GRACE + 20) * DAY, DAY // 2)))  # fmt: skip
        gone = []
        known = lambda *a: (True, "")  # noqa: E731
        with (
            mock.patch.object(rounds, "DailyLog"),
            mock.patch.object(shared_data.listing, "__defaults__", (known,)),
        ):
            for after in moments:
                with self.at(MIDNIGHT + after):
                    round_()
                if not gone and not data.exists():
                    gone.append(after)
        told = [((t - MIDNIGHT), kind) for t, _, kind in Chat.sent]
        self.assertEqual(told, [(STALE * DAY, "data-unused"), ((STALE + GRACE) * DAY, "data-removed")])
        self.assertEqual(gone, [(STALE + GRACE) * DAY])


class DiskHold(Timeline):
    """Docs: from the limit's day, someone at a hard limit writes no more there and their new
    jobs are held; under it again they are freed at once (the next runs)."""

    def test_held_from_the_limits_day_until_the_space_is_freed(self):
        starts, used = MIDNIGHT + 10 * HOUR, 21 * test_disk_quota.GB
        limit = {"alice": {"block_hard": "20G", "from": starts}}
        cfg = {"filesystems": {"/": limit}, **test_disk_quota.LEVELS}
        kernel = [0, 0]

        class Host(test_disk_quota.FakeHost):
            def run(self, argv, check=True, timeout=None):
                if argv[0] == "setquota":
                    kernel[:] = [int(argv[4]), int(argv[6])]
                return super().run(argv, check, timeout)

        holds = {"disk": True, "ends": {}, "prometheus_url": "http://p", "file": f"{self.d}/holds",
                 "textfile": f"{self.d}/h.prom", "max_age": 1800}  # fmt: skip
        Path(f"{self.d}/c.json").write_text(json.dumps(holds))
        text, seen, told = "", [], []
        tell, runs = daily(REPORT["slurm_usage_report_disk_schedule"]), test_disk.RunTests("run_disk")
        freed = starts + 5 * HOUR
        for now in range(int(MIDNIGHT), int(MIDNIGHT) + 20 * HOUR, 5 * MIN):
            if now >= freed:
                used = 10 * test_disk_quota.GB
            if (now - MIDNIGHT) % (15 * MIN) == 0:  # disk_quota_metrics_interval
                host = Host(
                    quota_file=True, on=True, csv=f"alice,ok,ok,{used},0,{kernel[0]},,5,0,{kernel[1]},\n"
                )
                for _, act in disk_quota.due_steps(host, cfg, now):
                    act()
                host.csv = f"alice,ok,ok,{used},0,{kernel[0]},,5,0,{kernel[1]},\n"
                text = disk_quota.metrics(host, cfg, now)
            site = test_disk.Prom(rows(text, "login"), disks=False)
            with (
                mock.patch.object(submit_holds, "Prometheus", lambda url: site),
                mock.patch.object(submit_holds, "uid_of", {"alice": 1001}.get),
                self.at(now),
            ):
                self.assertEqual(submit_holds.main(["submit-holds", f"{self.d}/c.json"]), 0)
            if now - MIDNIGHT == tell:
                with quiet():
                    posted, _, _ = runs.run_disk(site, state=self.d, now=now)
                told += [
                    (now, "한도 적용 시작" in text_) for member, text_, _ in posted if member == "UALICE"
                ]
            held = "\n1001 " in Path(holds["file"]).read_text()
            if held != (seen[-1][1] if seen else False):
                seen.append((now, held))
        self.assertEqual(disk_quota_interval(), 15 * MIN)
        self.assertEqual(seen, [(starts, True), (freed, False)], "held once, freed once")
        self.assertEqual(told, [(MIDNIGHT + tell, True)], "by the day's report, with the moment it starts")


def disk_quota_interval():
    return int(defaults("disk_quota")["disk_quota_metrics_interval"].removesuffix("min")) * MIN


class MembershipEnd(Timeline):
    """Docs: new jobs are refused from the day after the end; the login stops
    people_leave_grace_days after the end. The bot reminds before."""

    def test_reminded_then_held_from_the_day_after(self):
        self.assertEqual(
            defaults("people_defaults")["people_leave_grace_days"], "{{ cluster_user_stale_days }}"
        )
        grace = STALE
        end = MIDNIGHT + 30 * DAY
        person = {"ends": time.strftime("%Y-%m-%d", time.localtime(end))}
        leaving = people.people_leaving({"alice": {**person, "state": "active"}}, grace)
        self.assertEqual(
            leaving["alice"]["login_expires"],
            time.strftime("%Y-%m-%d", time.localtime(end + grace * DAY + HOUR)),
        )
        holds = {"disk": False, "ends": leaving, "prometheus_url": "", "file": f"{self.d}/holds",
                 "textfile": f"{self.d}/h.prom", "max_age": 1800}  # fmt: skip
        Path(f"{self.d}/c.json").write_text(json.dumps(holds))
        stages = defaults("cluster_bot")["cluster_bot_remind_days"]
        source = {
            "leave": reminders.Source(
                stages, lambda: app.leaving_deadlines(leaving), accounts_blocks.leave_reminder
            )
        }
        [(deadline, *_)] = app.leaving_deadlines(leaving).values()
        state, held = {}, []
        for now in range(int(MIDNIGHT), int(MIDNIGHT) + 40 * DAY, HOUR):
            with mock.patch.object(submit_holds, "uid_of", {"alice": 1001}.get), self.at(now):
                reminders.remind(source, Chat(), {"alice": "UALICE"}.get, state, now)
                self.assertEqual(submit_holds.main(["submit-holds", f"{self.d}/c.json"]), 0)
            if "\n1001 " in Path(holds["file"]).read_text():
                held.append(now)
        self.assertEqual(
            held, list(range(int(end) + DAY, int(MIDNIGHT) + 40 * DAY, HOUR)), "from the day after, on"
        )
        self.assertEqual([(deadline - t) / DAY for t, _, _ in Chat.sent], sorted(stages, reverse=True))


class ContainerStore(Timeline):
    """A store nobody used for container_storage_gc_unused_days goes at the next daily run; no
    notice (owner 2026-12-07: it stays so)."""

    def test_removed_once_after_the_period(self):
        self.assertEqual(
            defaults("container_storage_gc")["container_storage_gc_unused_days"],
            "{{ cluster_user_cache_days }}",
        )
        stores, conf = Path(self.d, "stores"), Path(self.d, "storage.conf")
        image = stores / str(ME) / "image"
        image.mkdir(parents=True)
        (image / "layer").write_text("x")
        conf.write_text(f'[storage]\nrootless_storage_path = "{stores}/$UID"\n')
        os.mkdir(f"{self.d}/proc")
        start = time.time()
        for p in (image / "layer", image, image.parent):
            os.utime(p, (start, start))
        cfg = {"unused_days": GRACE, "max_used_percent": 100, "uid_min": 0,
               "stores": [{"name": "podman", "kind": "podman", "config": str(conf), "busy": ["podman"]}]}  # fmt: skip
        removed = []
        for day in range(2 * GRACE):
            now = start + day * DAY + HOUR
            before = image.exists()
            with quiet(), redirect_stdout(io.StringIO()):
                container_gc.run(cfg, now=now, proc_root=f"{self.d}/proc", clock_known=lambda *a: (True, ""))
            if before and not image.exists():
                removed.append(day)
        self.assertEqual(removed, [GRACE])


if __name__ == "__main__":
    unittest.main()
