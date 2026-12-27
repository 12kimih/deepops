"""cluster_tools.usage_bill and cluster_tools.xlsx: the period billed, the hours each run
counts within it, the groups, the report, the workbook and the mail. Slurm and the mail
server are stand-ins; nothing is sent."""

import contextlib
import datetime
import email
import io
import json
import os
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files"), str(ROOT / "tests/cluster-tools-lib")]
from cluster_tools import accounting  # noqa: E402
from cluster_tools import config  # noqa: E402
from cluster_tools import usage_bill as ub  # noqa: E402
from cluster_tools import xlsx  # noqa: E402
import test_energy_ledger  # noqa: E402

D = datetime.date
SPAN = (D(2026, 11, 10), D(2026, 12, 9))


def at(day, hour=0):
    return int(time.mktime(datetime.datetime(day.year, day.month, day.day, hour).timetuple()))


def job(job_id, user, start, end, cpus=4, gpus=0, account="acct", elapsed=None):
    alloc = [{"type": "cpu", "name": "", "count": cpus}, {"type": "billing", "name": "", "count": 9}]
    if gpus:
        alloc += [{"type": "gres", "name": "gpu", "count": gpus}, {"type": "gres", "name": "gpu:h100", "count": gpus},
                  {"type": "gres", "name": "gpumem", "count": 80000}]  # fmt: skip
    return {"cluster": "c", "job_id": job_id, "user": user, "account": account,
            "time": {"start": start, "end": end, "elapsed": (end - start) if elapsed is None else elapsed},
            "tres": {"allocated": alloc}}  # fmt: skip


def bill(**kw):
    return {"recipients": ["admin@example.org"], "start_day": 10, "rates": {"cpu": 1, "gpu": 170}, "currency": "",
            "groups": {"alice": "lab-a", "bob": "lab-b", "carol": "lab-a"}, "group_title": "연구실",
            "exclude": ["svc"], "admin_groups": ["wheel"], "smtp": {"host": "smtp.example.org", "port": 587, "security": "starttls",
                                          "user": "bills@example.org", "password": "pw"},
            "sender": "", "dir": "", "energy": "", **kw}  # fmt: skip


class Periods(unittest.TestCase):
    def test_the_last_period_that_ended(self):
        self.assertEqual(ub.period(D(2026, 12, 10), 10), SPAN)
        self.assertEqual(ub.period(D(2026, 12, 15), 10), SPAN)
        self.assertEqual(ub.period(D(2027, 1, 9), 10), SPAN)
        self.assertEqual(ub.period(D(2027, 1, 1), 1), (D(2026, 12, 1), D(2026, 12, 31)))
        self.assertEqual(ub.period(D(2026, 3, 1), 1), (D(2026, 2, 1), D(2026, 2, 28)))
        self.assertEqual(ub.before(SPAN), (D(2026, 10, 10), D(2026, 11, 9)))
        self.assertEqual(ub.key(SPAN), "20261110_20261209")


class Hours(unittest.TestCase):
    def runs(self, records, now=None):
        # sacct gives a run on every day it touched: each day's read holds it again.
        return ub.runs(SPAN, now or at(D(2026, 12, 15)), lambda day: records)

    def test_a_run_counts_its_part_within_the_period(self):
        inside = job(1, "alice", at(D(2026, 11, 20)), at(D(2026, 11, 20), 10), cpus=4, gpus=2)
        crossing = job(2, "bob", at(D(2026, 11, 9), 12), at(D(2026, 11, 10), 12), cpus=2)
        found = self.runs([inside, crossing])
        used = ub.hours(found, SPAN)
        self.assertEqual(used[("alice", "acct")], [40.0, 20.0])
        self.assertAlmostEqual(used[("bob", "acct")][0], 24.0)

    def test_suspended_time_is_left_out_in_proportion(self):
        r = job(1, "alice", at(D(2026, 11, 20)), at(D(2026, 11, 20), 10), cpus=1, elapsed=5 * 3600)
        self.assertEqual(ub.hours(self.runs([r]), SPAN)[("alice", "acct")], [5.0, 0.0])

    def test_never_started_and_requeued_runs(self):
        never = job(1, "alice", 0xFFFFFFFE, 0, cpus=8)
        first = job(2, "bob", at(D(2026, 11, 20)), at(D(2026, 11, 20), 1), cpus=1)
        again = job(2, "bob", at(D(2026, 11, 20), 2), at(D(2026, 11, 20), 4), cpus=1)
        found = self.runs([never, first, again, first])
        self.assertEqual(len(found), 2)
        self.assertEqual(ub.hours(found, SPAN)[("bob", "acct")], [3.0, 0.0])

    def test_the_hours_of_each_day_are_the_hours_of_the_period(self):
        """Runs across several midnights, requeued at one, ended within the second they began."""
        runs = [
            job(1, "alice", at(D(2026, 11, 14), 7), at(D(2026, 11, 20), 11) + 17, cpus=3, gpus=1),
            job(2, "alice", at(D(2026, 11, 20), 9), at(D(2026, 11, 21)), cpus=7),
            job(2, "alice", at(D(2026, 11, 21)), at(D(2026, 11, 23)) + 1, cpus=7),
            job(3, "alice", at(D(2026, 11, 21)), at(D(2026, 11, 21)), cpus=128, gpus=8),
            job(4, "alice", at(D(2026, 11, 7), 5), at(D(2026, 12, 11), 3), cpus=5, elapsed=1000001),
        ]
        found = self.runs(runs)
        days = {SPAN[0] + n * ub.DAY: {"alice": "lab-a"} for n in range(30)}
        [whole], [cut] = ub.hours(found, SPAN).values(), ub.hours(found, SPAN, groups=days).values()
        for one, other in zip(whole, cut):
            self.assertAlmostEqual(one, other, places=6)

    def test_a_run_read_after_now_is_given_no_more_than_up_to_now(self):
        start, now = at(D(2026, 11, 30)), at(D(2026, 12, 10), 9)
        going = job(1, "alice", start, 0, cpus=64, elapsed=now + 45 - start)
        ended = job(2, "bob", start, now + 30, cpus=64)
        used = ub.hours(self.runs([going, ended], now=now), SPAN)
        for user in ("alice", "bob"):
            self.assertAlmostEqual(used[(user, "acct")][0], 64 * 240.0, places=6)

    def test_a_run_still_going_counts_up_to_now(self):
        r = job(1, "alice", at(D(2026, 12, 9), 20), 0, cpus=1, elapsed=2 * 3600)
        used = ub.hours(self.runs([r], now=at(D(2026, 12, 9), 22)), SPAN)
        self.assertEqual(used[("alice", "acct")], [2.0, 0.0])

    def test_a_read_slurm_does_not_answer_is_tried_again(self):
        from cluster_tools import slurm

        calls, waits = [], []

        def read(day):
            calls.append(day)
            if len(calls) < 3:
                raise slurm.Failed("sacct: slurmdbd not answering")
            return []

        ub.runs((SPAN[0], SPAN[0]), 0, read, attempts=3, wait=7, sleep=waits.append)
        self.assertEqual(waits, [7, 7])
        with self.assertRaises(slurm.Failed):
            ub.runs(
                (SPAN[0], SPAN[0]),
                0,
                lambda d: (_ for _ in ()).throw(slurm.Failed("x")),
                2,
                0,
                lambda s: None,
            )


class CountedOnce(unittest.TestCase):
    """Each allocation's CPUs and untyped GPUs, times its elapsed time within the period,
    once: what Slurm reports beside them, and every record of the same run, adds nothing."""

    def hours(self, records):
        # sacct returns a run on each day it touched: every day's read holds all of them.
        return ub.hours(ub.runs(SPAN, at(D(2026, 12, 15)), lambda day: records), SPAN)

    def test_only_the_untyped_gpu_count_is_gpus(self):
        r = job(1, "alice", at(D(2026, 11, 20)), at(D(2026, 11, 20), 1), cpus=48, gpus=2)
        r["tres"]["allocated"] += [{"type": "gres", "name": "gpuutil", "count": 100},
                                   {"type": "mem", "name": "", "count": 512000}]  # fmt: skip
        self.assertEqual(self.hours([r])[("alice", "acct")], [48.0, 2.0])

    def test_steps_are_not_counted_beside_their_allocation(self):
        r = job(1, "alice", at(D(2026, 11, 20)), at(D(2026, 11, 20), 1), cpus=8, gpus=1)
        r["steps"] = [
            {"step": {"name": n}, "tres": {"allocated": r["tres"]["allocated"]}} for n in ("batch", "0")
        ]
        self.assertEqual(self.hours([r])[("alice", "acct")], [8.0, 1.0])

    def test_each_array_task_is_its_own_allocation(self):
        tasks = [job(101 + i, "alice", at(D(2026, 11, 20), i), at(D(2026, 11, 20), i + 1), cpus=2, gpus=1)
                 for i in range(3)]  # fmt: skip
        for i, r in enumerate(tasks):
            r["array"] = {"job_id": 100, "task_id": {"set": True, "number": i}}
        self.assertEqual(self.hours(tasks)[("alice", "acct")], [6.0, 3.0])

    def test_each_heterogeneous_component_is_its_own_allocation(self):
        parts = [job(200 + i, "alice", at(D(2026, 11, 20)), at(D(2026, 11, 20), 2), cpus=c, gpus=g)
                 for i, (c, g) in enumerate([(4, 0), (16, 2)])]  # fmt: skip
        for i, r in enumerate(parts):
            r["het"] = {"job_id": 200, "job_offset": {"set": True, "number": i}}
        self.assertEqual(self.hours(parts)[("alice", "acct")], [40.0, 4.0])

    def test_a_requeued_or_preempted_job_counts_each_run_once(self):
        first = job(7, "alice", at(D(2026, 11, 20)), at(D(2026, 11, 20), 3), cpus=4, gpus=1)
        second = job(7, "alice", at(D(2026, 11, 21)), at(D(2026, 11, 21), 2), cpus=4, gpus=1)
        self.assertEqual(self.hours([first, second, first, second])[("alice", "acct")], [20.0, 5.0])

    def test_a_job_across_either_end_counts_its_part_inside_once(self):
        before = job(1, "alice", at(D(2026, 11, 9), 22), at(D(2026, 11, 10), 2), cpus=1, gpus=1)
        after = job(2, "alice", at(D(2026, 12, 9), 23), at(D(2026, 12, 10), 5), cpus=1, gpus=1)
        whole = job(3, "alice", at(D(2026, 11, 1)), at(D(2026, 12, 12)), cpus=1)
        used = self.hours([before, after, whole])[("alice", "acct")]
        self.assertAlmostEqual(used[0], 2 + 1 + 30 * 24)
        self.assertAlmostEqual(used[1], 3.0)


class Maintenance(unittest.TestCase):
    def test_maintenance_is_in_no_figure_and_on_its_own_line(self):
        maint = accounting.Maintenance(
            reservations=frozenset({"maintenance"}), partitions=frozenset({"maint"})
        )
        normal = job(1, "alice", at(D(2026, 11, 20)), at(D(2026, 11, 20), 1), cpus=4, gpus=1)
        reserved = job(2, "root", at(D(2026, 11, 21)), at(D(2026, 11, 21), 2), cpus=8, gpus=8)
        reserved["reservation"] = {"id": 3, "name": "maintenance", "requested": "maintenance"}
        hidden = job(3, "alice", at(D(2026, 11, 22)), at(D(2026, 11, 22), 1), cpus=2, gpus=1)
        hidden["partition"] = "maint"
        found = ub.runs(SPAN, at(D(2026, 12, 15)), lambda day: [normal, reserved, hidden], maint=maint)
        self.assertEqual(ub.hours(found, SPAN), {("alice", "acct"): [4.0, 1.0]})
        spent = ub.hours(found, SPAN, maintenance=True)
        self.assertEqual(spent, {("root", "acct"): [16.0, 16.0], ("alice", "acct"): [2.0, 1.0]})
        people, groups = ub.tally(ub.hours(found, SPAN), bill())
        m = ub.report(bill(), SPAN, people, groups, {}, {"cpu": 18.0, "gpu": 17.0})
        self.assertEqual((m["cpu"], m["gpu"]), (4.0, 1.0))
        self.assertIn("CPU 18.00 h, GPU 17.00 h", ub.render_html(m))
        self.assertIn("CPU 18.00 h, GPU 17.00 h", ub.text_body(m))
        self.assertIn(["유지보수 GPU 사용량(h, 합계 제외)", 17.0], ub.workbook_sheets(m)[0][1])


class Groups(unittest.TestCase):
    used = {("alice", "gpu"): [10.0, 5.0], ("alice", "cpu"): [20.0, 0.0], ("bob", "gpu"): [1.0, 1.0],
            ("dave", "cpu"): [3.0, 0.0], ("svc", "cpu"): [100.0, 0.0]}  # fmt: skip

    def test_by_the_roster_map(self):
        people, groups = ub.tally(self.used, bill())
        self.assertEqual(groups, {"lab-a": {"cpu": 30.0, "gpu": 5.0}, "lab-b": {"cpu": 1.0, "gpu": 1.0},
                                  ub.UNASSIGNED: {"cpu": 3.0, "gpu": 0.0}})  # fmt: skip
        self.assertEqual(people["alice"], {"group": "lab-a", "cpu": 30.0, "gpu": 5.0})
        self.assertNotIn("svc", people)

    def test_by_the_slurm_account_without_a_map(self):
        people, groups = ub.tally(self.used, bill(groups={}))
        self.assertEqual(set(groups), {"gpu", "cpu"})
        self.assertEqual(people["alice"]["group"], "gpu")


class Report(unittest.TestCase):
    def model(self, **kw):
        people, groups = ub.tally(Groups.used, bill(**kw))
        earlier = {"lab-a": {"cpu": 10.0, "gpu": 0.0}, "lab-b": {"cpu": 10.0, "gpu": 0.0}}
        return ub.report(bill(**kw), SPAN, people, groups, earlier)

    def test_sections_shares_and_the_change_since_before(self):
        m = self.model()
        self.assertEqual([s["title"] for s in m["sections"]],
                         ["사용자별 CPU", "사용자별 GPU", "연구실별 CPU", "연구실별 GPU", "연구실별 CPU, GPU 합산 사용 비율"])  # fmt: skip
        combined = m["sections"][-1]["rows"]
        self.assertEqual([r[0] for r in combined], ["lab-a", "lab-b", ub.UNASSIGNED])
        self.assertEqual(combined[0][2], 30 + 5 * 170)
        self.assertIn("금액 아님", m["note"])
        lab_cpu = m["sections"][2]["rows"]
        self.assertEqual(lab_cpu[0][0], "lab-a")
        self.assertAlmostEqual(lab_cpu[0][4], 50.0)  # lab-a held half of the CPU-hours before
        self.assertEqual(ub._trend(lab_cpu[0][3], lab_cpu[0][4]), "▲ +38.24%p")
        self.assertEqual(ub._trend(1.0, None), "-")

    def test_a_currency_makes_an_amount(self):
        m = self.model(currency="KRW", rates={"cpu": 10, "gpu": 1000})
        self.assertEqual(m["sections"][-1]["title"], "연구실별 청구 금액")
        self.assertEqual(m["sections"][-1]["unit"], "금액(KRW)")

    def test_a_rate_is_stated_to_its_last_digit(self):
        for rate, said in (
            (170, "170"),
            (0.5, "0.5"),
            (1234567.0, "1234567"),
            (12345.67, "12345.67"),
            (0.1, "0.1"),
        ):
            self.assertIn(
                f"GPU-hour x {said} (KRW)",
                self.model(currency="KRW", rates={"cpu": 1.0, "gpu": rate})["note"],
            )

    def test_by_energy_the_last_figure_is_the_ledgers(self):
        """Each lab pays what its runs reserved, at the power their nodes drew, and an even
        share of what no run held."""
        ledger = {"labs": [{"lab": "lab-a", "direct_kwh": 60.0, "common_kwh": 10.0, "total_kwh": 70.0, "percent": 70.0},
                           {"lab": ub.energy_ledger.UNASSIGNED, "direct_kwh": 20.0, "common_kwh": 10.0,
                            "total_kwh": 30.0, "percent": 30.0}],
                  "pool": {"total_kwh": 20.0}, "pool_split": "equal", "charged_by_rating_kwh": 5.0,
                  "charged_by_rating_days": ["2026-11-10", "2026-11-11", "2026-11-12", "2026-11-20"]}  # fmt: skip
        people, groups = ub.tally(Groups.used, bill())
        m = ub.report(bill(), SPAN, people, groups, {}, power=ledger,
                      power_before={"labs": [{"lab": "lab-a", "percent": 50.0}]})  # fmt: skip
        last = m["sections"][-1]
        self.assertEqual(
            (last["title"], last["unit"], m["combined"]), ("연구실별 전력량", "전력량(kWh)", 100.0)
        )
        self.assertEqual(last["rows"], [("lab-a", "직접 60.0 + 공동 10.0", 70.0, 70.0, 50.0),
                                        (ub.UNASSIGNED, "직접 20.0 + 공동 10.0", 30.0, 30.0, None)])  # fmt: skip
        self.assertIn("정격 전력 x 시간으로 계산: 5.0 kWh (2026-11-10 ~ 2026-11-12, 2026-11-20).", m["note"])
        self.assertNotIn("170", m["note"])
        self.assertIn("직접 60.0 + 공동 10.0", ub.render_html(m))

    def test_html_escapes_names_and_holds_every_section(self):
        people, groups = ub.tally({("<b>x</b>", "a"): [1.0, 0.0]}, bill(groups={}))
        page = ub.render_html(ub.report(bill(groups={}), SPAN, people, groups, {}), "hub")
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", page)
        self.assertNotIn("<b>x</b>", page)
        self.assertIn("2026-11-10 ~ 2026-12-09", page)
        self.assertNotIn("이전 기간 대비", page)  # nothing before to compare with

    def test_the_mail_holds_the_report_and_the_workbook(self):
        m = self.model()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "b.xlsx")
            xlsx.write(path, ub.workbook_sheets(m))
            msg = email.message_from_bytes(ub.message(bill(), m, ub.render_html(m), path).as_bytes())
        self.assertEqual(msg["To"], "admin@example.org")
        self.assertEqual(msg["From"], "bills@example.org")
        self.assertIn(
            "2026-11-10 ~ 2026-12-09",
            str(email.header.make_header(email.header.decode_header(msg["Subject"]))),
        )
        names = [p.get_filename() for p in msg.walk() if p.get_filename()]
        self.assertEqual(
            names, ["cluster_report_20261110_20261209.html", "cluster_report_20261110_20261209.xlsx"]
        )


class Running(unittest.TestCase):
    def test_a_refused_recipient_is_named_and_the_others_not_sent_again(self):
        r = job(1, "alice", at(D(2026, 11, 20)), at(D(2026, 11, 20), 1))
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(OSError, r"refused b@example.org \(550 no such user\)"):
                ub.run(bill(dir=d), today=D(2026, 12, 10), now=at(D(2026, 12, 10), 9), log=lambda *_: None,
                       sender=lambda b, m: {"b@example.org": (550, b"no such user")},
                       read=lambda day: [r], maint=accounting.Maintenance())  # fmt: skip
            self.assertIn("20261110_20261209", json.loads(Path(d, "state.json").read_text())["sent"])

    def test_sent_once_per_period_and_refused_without_jobs(self):
        sent = []
        r = job(1, "alice", at(D(2026, 11, 20)), at(D(2026, 11, 20), 1))
        with tempfile.TemporaryDirectory() as d:
            b = bill(dir=d)
            kw = dict(today=D(2026, 12, 10), now=at(D(2026, 12, 10), 9), sender=lambda b, m: sent.append(m),
                      log=lambda *_: None)  # fmt: skip
            ub.run(b, read=lambda day: [r], maint=accounting.Maintenance(), **kw)
            ub.run(b, read=lambda day: [r], maint=accounting.Maintenance(), **kw)
            self.assertEqual(len(sent), 1)
            ub.run(b, read=lambda day: [r], force=True, maint=accounting.Maintenance(), **kw)
            self.assertEqual(len(sent), 2)
            self.assertIn("20261110_20261209", json.loads(Path(d, "state.json").read_text())["sent"])
            self.assertEqual(os.stat(Path(d, "cluster_report_20261110_20261209.xlsx")).st_mode & 0o777, 0o600)
        with tempfile.TemporaryDirectory() as d, self.assertRaises(RuntimeError):
            ub.run(bill(dir=d), read=lambda day: [], maint=accounting.Maintenance(), **kw)

    def test_a_record_that_does_not_say_what_was_sent_sends_nothing(self):
        """It read as no bill sent yet: a disk that was full had everybody billed again."""
        r = job(1, "alice", at(D(2026, 11, 20)), at(D(2026, 11, 20), 1))
        for damaged in ("", "{", "[]", '{"sent": []}', "{}"):
            with self.subTest(damaged=damaged), tempfile.TemporaryDirectory() as d:
                sent, state = [], Path(d, "state.json")
                state.write_text(damaged)
                kw = dict(today=D(2026, 12, 10), now=at(D(2026, 12, 10), 9), sender=lambda b, m: sent.append(m),
                          log=lambda *_: None, read=lambda day: [r], maint=accounting.Maintenance())  # fmt: skip
                with self.assertRaisesRegex(RuntimeError, "does not say which bills were sent"):
                    ub.run(bill(dir=d), **kw)
                self.assertEqual((sent, state.read_text()), ([], damaged))
                ub.run(bill(dir=d), dry_run=True, **kw)
                ub.run(bill(dir=d), force=True, **kw)
                self.assertEqual(
                    (len(sent), list(json.loads(state.read_text())["sent"])), (1, ["20261110_20261209"])
                )
                self.assertEqual([p.read_text() for p in Path(d).glob("state.json.bad.*")], [damaged])

    def bills(self, d, sender, log=lambda *_: None, today=D(2026, 12, 10), **kw):
        """A run of the bill in D, its mail given to SENDER."""
        r = job(1, "alice", at(D(2026, 11, 20)), at(D(2026, 11, 20), 1))
        return ub.run(bill(dir=d), today=today, now=at(today, 9), sender=sender, log=log,
                      read=lambda day: [r], maint=accounting.Maintenance(), **kw)  # fmt: skip

    def record(self, d):
        return json.loads(Path(d, "state.json").read_text())

    def test_a_run_that_ends_after_the_mail_went_does_not_have_it_mailed_again(self):
        """The record was written after the mail alone: a run killed in between, or one whose
        disk was full, left the next to mail everybody the same bill."""
        key, sent = "20261110_20261209", []

        class Killed(BaseException):
            pass

        def killed(_, msg):
            sent.append(msg)
            raise Killed

        def full(_, msg):
            sent.append(msg)
            disk = mock.patch.object(ub, "write_atomic", side_effect=OSError(28, "No space left on device"))
            disk.start()
            self.addCleanup(disk.stop)

        for sender, error in ((killed, Killed), (full, OSError)):
            with self.subTest(sender.__name__), tempfile.TemporaryDirectory() as d:
                sent.clear()
                with self.assertRaises(error):
                    self.bills(d, sender)
                mock.patch.stopall()
                self.assertEqual((list(self.record(d)["sending"]), self.record(d)["sent"]), ([key], {}))
                before = Path(d, "state.json").read_bytes()
                for _ in range(2):  # every time, until a person settles it
                    with self.assertRaisesRegex(
                        RuntimeError, f"nothing sent.*--settle {key}.*--bill --force"
                    ):
                        self.bills(d, lambda b, m: sent.append(m))
                self.assertEqual((len(sent), Path(d, "state.json").read_bytes()), (1, before))
                self.bills(d, lambda b, m: sent.append(m), force=True)
                self.assertEqual((len(sent), sent[0]["Message-ID"]), (2, sent[1]["Message-ID"]))
                self.assertEqual((self.record(d)["sending"], list(self.record(d)["sent"])), ({}, [key]))

    def test_a_bill_being_sent_is_settled_by_a_person(self):
        key, sent = "20261110_20261209", []
        with tempfile.TemporaryDirectory() as d:
            unknown = mock.Mock(side_effect=ub.mail.Unknown(TimeoutError("timed out")))
            with self.assertRaisesRegex(
                RuntimeError, f"did not say whether it took the mail.*--settle {key}"
            ):
                self.bills(d, unknown)
            with self.assertRaisesRegex(RuntimeError, f"no bill of '2026' is being sent .being sent: {key}"):
                ub.settle(bill(dir=d), "2026")
            # The next period's bill goes, and the one nobody settled is said still.
            with self.assertRaisesRegex(RuntimeError, f"^the mail of {key} was being sent at 2026-12-10T09"):
                self.bills(d, lambda b, m: sent.append(m), today=D(2027, 1, 10))
            self.assertEqual((len(sent), list(self.record(d)["sent"])), (1, ["20261210_20270109"]))
            ub.settle(bill(dir=d), key, log=lambda *_: None)
            self.assertEqual((self.record(d)["sending"], len(self.record(d)["sent"])), ({}, 2))
            self.assertEqual(self.bills(d, lambda b, m: sent.append(m)), 0)
            self.assertEqual(len(sent), 1)

    def test_a_mail_the_server_refused_is_sent_by_the_next_run(self):
        sent = []
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ConnectionRefusedError):
                self.bills(d, mock.Mock(side_effect=ConnectionRefusedError(111, "Connection refused")))
            self.assertEqual(self.record(d), {"sending": {}, "sent": {}})
            self.assertEqual(self.bills(d, lambda b, m: sent.append(m)), 0)
            self.assertEqual(len(sent), 1)

    def test_a_forced_mail_that_is_refused_settles_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(RuntimeError):
                self.bills(d, mock.Mock(side_effect=ub.mail.Unknown(TimeoutError("timed out"))))
            before = self.record(d)
            with self.assertRaises(ConnectionRefusedError):
                self.bills(d, mock.Mock(side_effect=ConnectionRefusedError(111, "refused")), force=True)
            self.assertEqual(self.record(d), before)

    def test_it_is_being_sent_before_the_mail_server_is_asked(self):
        seen = []
        with tempfile.TemporaryDirectory() as d:
            self.bills(d, lambda b, m: seen.append(self.record(d)))
        self.assertEqual([(list(s["sending"]), s["sent"]) for s in seen], [(["20261110_20261209"], {})])

    def test_two_bills_of_other_figures_or_another_cluster_are_two_mails(self):
        def message_id(model, name="c1"):
            with mock.patch.object(ub.site, "info", return_value={"name": name}):
                return ub._message_id(bill(), model)

        model = Report.model(self)
        self.assertRegex(message_id(model), r"^<usage-bill\.20261110_20261209\.[0-9a-f]{16}@example\.org>$")
        self.assertEqual(message_id(model), message_id(Report.model(self)))
        others = {message_id({**model, "cpu": model["cpu"] + 1}), message_id(model, "c2"), message_id(model)}
        self.assertEqual(len(others), 3)

    def test_by_energy_the_hours_go_by_the_lab_of_each_day(self):
        """The energy went by the day's lab and the hours by the roster of now: one bill had a
        person's hours under one lab and their energy under another."""

        def lab(day, user):
            return {"alice": "lab-a" if day < D(2026, 11, 20) else "lab-b", "bob": "lab-b",
                    "carol": "" if day < D(2026, 11, 21) else "lab-c"}[user]  # fmt: skip

        users = ("alice", "bob", "carol")
        days = {}
        day = SPAN[0]
        while day <= SPAN[1]:
            days[day] = {"complete": True, "incomplete": [], "nodes": {}, "shared": {}, "labs_active": [],
                         "groups": {u: lab(day, u) for u in users}, "jobs": []}  # fmt: skip
            day += ub.DAY
        crossing = job(1, "alice", at(D(2026, 11, 19), 22), at(D(2026, 11, 20), 4), cpus=1, gpus=1)
        later = job(2, "carol", at(D(2026, 11, 25)), at(D(2026, 11, 25), 1), cpus=1)
        cfg = {"pool_split": "users", "bill_figure": "allocated"}

        def period_days(cfg, first, last):
            if first != SPAN[0]:
                raise ub.energy_ledger.Incomplete("the ledger began later")
            return days

        with (
            tempfile.TemporaryDirectory() as d,
            mock.patch.object(ub.energy_ledger, "load_config", return_value=cfg),
            mock.patch.object(ub.energy_ledger, "period_days", period_days),
        ):
            ub.run(bill(dir=d, energy="/e.json"), today=D(2026, 12, 10), now=at(D(2026, 12, 10), 9), log=lambda *_: None,
                   read=lambda day: [crossing, later], maint=accounting.Maintenance(), sender=lambda b, m: {})  # fmt: skip
            page = Path(d, "cluster_report_20261110_20261209.html").read_text()
            with zipfile.ZipFile(Path(d, "cluster_report_20261110_20261209.xlsx")) as z:
                groups, first = (
                    z.read("xl/worksheets/sheet2.xml").decode(),
                    z.read("xl/worksheets/sheet1.xml").decode(),
                )
        self.assertIn("alice (lab-a → lab-b, 2026-11-20부터)", page)
        self.assertIn("alice (lab-a → lab-b, 2026-11-20부터)", first)
        self.assertNotIn("carol (", page.split("사용자별")[0], "had no hours before the lab")
        for name, cpu in (("lab-a", 2.0), ("lab-b", 4.0), ("lab-c", 1.0)):
            self.assertRegex(groups, f">{name}</t></is></c><c r=.C.. *><v>{cpu}</v>")

    def test_a_roster_put_right_afterwards_is_no_move(self):
        """Somebody stood under the wrong lab from the middle of the period on. As the ledger has
        it they moved; once the roster is right and the days are put under it, they never did."""
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "ledger.json")
            right = test_energy_ledger.config(dir=d, textfile_dir=d, metrics_file=f"{d}/kept.prom",
                                              members={"alice": {"group": "lab-a", "ends": ""}}, bill_figure="allocated")  # fmt: skip
            path.write_text(json.dumps(right))
            Path(d, "days").mkdir()
            day = SPAN[0]
            while day <= SPAN[1]:
                led = test_energy_ledger.ledger(
                    jobs=[test_energy_ledger.row("alice", 2.0)],
                    groups={"alice": "lab-a" if day < D(2026, 11, 20) else "lab-b"},
                )
                Path(d, "days", f"{day}.json").write_text(json.dumps({**led, "end": 1, "computed": 5}))
                day += ub.DAY
            found = {
                n: job(n, "alice", at(on), at(on, 2), cpus=1)
                for n, on in enumerate((D(2026, 11, 11), D(2026, 11, 25)))
            }
            runs = ub.runs(
                SPAN, at(D(2026, 12, 10)), read=lambda _: list(found.values()), maint=accounting.Maintenance()
            )

            def billed():
                power, by_day = ub.energy(bill(energy=str(path)), SPAN)
                used = ub.hours(runs, SPAN, groups=by_day)
                labs = {r["lab"]: r["direct_kwh"] for r in power["labs"] if r["direct_kwh"]}
                return ub.moves(by_day, used), {group: v[0] for (_, group), v in used.items()}, labs

            self.assertEqual(billed(), ([("alice", "lab-a", "lab-b", D(2026, 11, 20))],
                                        {"lab-a": 2.0, "lab-b": 2.0}, {"lab-a": 20.0, "lab-b": 40.0}))  # fmt: skip
            words = ["day", str(path), "--from", "2026-11-20", "--to", "2026-12-09", "--labs-of-now"]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(ub.energy_ledger.main(words), 0)
            self.assertEqual(billed(), ([], {"lab-a": 4.0}, {"lab-a": 60.0}))

    def test_a_day_the_ledger_lacks_refuses_a_bill_by_energy(self):
        sent, r = [], job(1, "alice", at(D(2026, 11, 20)), at(D(2026, 11, 20), 1))
        missing = mock.patch.object(ub, "energy", side_effect=ub.energy_ledger.Incomplete("no 2026-11-30"))
        with (
            tempfile.TemporaryDirectory() as d,
            missing,
            self.assertRaisesRegex(RuntimeError, "nothing sent"),
        ):
            ub.run(bill(dir=d, energy="/e.json"), today=D(2026, 12, 10), now=at(D(2026, 12, 10), 9),
                   read=lambda day: [r], maint=accounting.Maintenance(), log=lambda *_: None,
                   sender=lambda b, m: sent.append(m))  # fmt: skip
        self.assertEqual(sent, [])

    def test_the_config_is_checked(self):
        self.assertEqual(ub.check({}, "c"), {})
        ub.check(bill(), "c")
        for bad in (dict(recipients=[]), dict(start_day=29), dict(rates={"cpu": 1}), dict(energy="/e.json", currency="KRW"),
                    dict(smtp={**bill()["smtp"], "security": "none"}), dict(smtp={**bill()["smtp"], "password": ""})):  # fmt: skip
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                ub.check(bill(**bad), "c")


class Workbook(unittest.TestCase):
    def test_a_workbook_of_tables(self):
        self.assertEqual([xlsx.column(i) for i in (0, 25, 26, 701, 702)], ["A", "Z", "AA", "ZZ", "AAA"])
        self.assertEqual(xlsx.sheet_name("a/b:c", []), "a_b_c")
        self.assertEqual(xlsx.sheet_name("Sheet", ["sheet"]), "Sheet (2)")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "w.xlsx")
            xlsx.write(path, [("요약", [["항목", "값"], ["a & <b>", 1.5], [None, 3]], [10, 20])])
            with zipfile.ZipFile(path) as z:
                self.assertIn("xl/worksheets/sheet1.xml", z.namelist())
                sheet = z.read("xl/worksheets/sheet1.xml").decode()
                self.assertIn("a &amp; &lt;b&gt;", sheet)
                self.assertIn('<c r="B2"><v>1.5</v></c>', sheet)
                self.assertIn('name="요약"', z.read("xl/workbook.xml").decode())

    def test_a_sheet_of_any_title_opens(self):
        """A quote in the group's title ended the attribute, and no program opened the file."""
        for title in ('그룹 "A"별 <사용량> & 비율', "'quoted'", "'", "a" * 40):
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "w.xlsx")
                xlsx.write(path, [(title, [["a"]], [])])
                with zipfile.ZipFile(path) as z:
                    book = ElementTree.fromstring(z.read("xl/workbook.xml"))
            name = book[0][0].get("name")
            self.assertEqual(name, title.strip("'")[:31] or "Sheet")


if __name__ == "__main__":
    unittest.main()
