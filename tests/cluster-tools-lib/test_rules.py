"""cluster_tools.rules: every enforcer has its rule, and each rule's overview agrees with
its enforcer on the same figures (the owner's self-service rules)."""

import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "roles/cluster_tools_lib/files"
sys.path[:0] = [str(LIB), str(ROOT / "tests/lib")]
from cluster_tools import (  # noqa: E402
    disk_report,
    io_report,
    order,
    person_alerts,
    rules,
    scratch_space,
    submit_holds,
    usage_report,
    user_quota,
)
import site_facts  # noqa: E402
from tool_config import rules_file  # noqa: E402

DOCS = "https://docs.example.org"
# The site's facts (cluster_tools.site: the docs URL a rule's name links to) are the
# host's own file: the tests state theirs, so a run reads the same on any host.
_site = mock.patch("cluster_tools.site.info", return_value={})


def setUpModule():
    _site.start()
    site_facts.given(service_uids=[])


def tearDownModule():
    _site.stop()


# What acts on a person: cancels a job, sends a notice, purges files, holds submissions.
ACTS = re.compile(r"\bscancel\b|\.dm\(|def dm_text|def purge\(|def holds\(")
# Modules that act so and are not a rule a person is measured against, and why.
NOT_A_RULE = {
    "slack": "the Slack client every notice is sent through",
    "job_notice": "tells a job's owner the job ended (--mail-type): no limit",
    "ladder": "the steps every cancelling rule shares (gpu-idle, io-heavy), no rule of its own",
    "maintenance_window": "cancels the jobs an announced window must stop, once: no level a person is measured against",
}
NOW = 1_800_000_000


class FakeProm:
    """Instant queries over a node_exporter textfile: NAME, NAME{label="value"} or max(NAME)."""

    def __init__(self, text):
        from cluster_tools import prom

        self.values = prom.parse(text)

    def query(self, expr, at=None):
        expr = re.sub(r"^max\((.*)\)$", r"\1", expr)  # one series each here: max is the series
        name, _, want = expr.partition("{")
        wanted = dict(re.findall(r'(\w+)="([^"]*)"', want))
        return [{"metric": dict(labels), "value": [0, value]} for (n, labels), value in self.values.items()
                if n == name and wanted.items() <= dict(labels).items()]  # fmt: skip


def judging(cfg):
    """A Prometheus that publishes the I/O rule's share and slow nodes as CFG's io states
    them (the rule's one copy, io_report.judged)."""
    io = cfg["io"]
    return FakeProm(
        f"deepops_io_heavy_share {io['share']}\ndeepops_io_heavy_slow_nodes {io.get('slow_nodes', 1)}\n"
    )


class Registry(unittest.TestCase):
    def test_every_enforcer_has_a_rule(self):
        acting = {p.stem for p in (LIB / "cluster_tools").glob("*.py") if ACTS.search(p.read_text())}
        covered = {r.enforcer for r in rules.RULES}
        self.assertEqual(
            sorted(acting - covered - set(NOT_A_RULE)), [], "add the rule to cluster_tools.rules"
        )
        self.assertEqual(sorted(set(NOT_A_RULE) - acting), [], "stale NOT_A_RULE entries")

    def test_each_rule_names_a_usage_subcommand_and_its_settings(self):
        from cluster_tools import usage

        for r in rules.RULES:
            with self.subTest(rule=r.id):
                words = r.check.split()
                self.assertEqual(words[0], "usage")
                self.assertTrue(len(words) == 1 or words[1] in usage.GROUP.subs, r.check)
                self.assertTrue(r.settings and r.title)

    def test_every_text_a_row_shows_is_a_noun_phrase(self):
        """ "끝나는 날 없음" and "GPU 유휴가 2시간 이어지면 취소" read as
        clauses. Every Korean text rules.py writes into a row (mine, limit, when, a
        reason) is a noun phrase: no clause before a noun ("끝나는 날"), no condition
        ("이어지면", "이르면") and no sentence end ("없습니다")."""
        import ast

        clause = re.compile(
            r"[가-힣](?:면|니다|어요|아요)(?![가-힣])|[가-힣]는 [가-힣]+ (?:없음|있음)|끝나는|이어지"
        )
        tree = ast.parse((LIB / "cluster_tools/rules.py").read_text())
        docs = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}  # docstrings: English
        found = [f"{n.lineno}: {n.value!r}" for n in ast.walk(tree)
                 if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs
                 and re.search("[가-힣]", n.value) and clause.search(n.value)]  # fmt: skip
        self.assertEqual(found, [])

    def test_the_json_keys_are_pinned(self):
        doc = rules.document("usage", "kim", [rules.row("disk", "a", "b", "ok")], NOW, extra=1)
        self.assertEqual(list(doc)[: len(rules.JSON_KEYS)], list(rules.JSON_KEYS))
        self.assertEqual(tuple(doc["rules"][0]), rules.ROW_KEYS)
        self.assertEqual(doc["schema"], 1)


class Agreement(unittest.TestCase):
    """Each measure against its enforcer's own decision on the same figures."""

    def test_gpu_idle_is_the_usage_reports_idle(self):
        cfg = {"gpu_idle": {"idle_hours": 2, "idle_util_threshold": 0, "cancel": "off"}}
        job = {
            "id": "7",
            "label": "7",
            "user": "kim",
            "running": True,
            "runtime": 3 * 3600,
            "gpus": [("g1", 0)],
        }
        for util, idle in ((0.0, True), (50.0, False)):
            gpu = {"util_max": {("g1", 0): util}, "util": {("g1", 0): util}, "mem_gib": {}}
            with self.subTest(util=util), mock.patch.object(usage_report, "parse_jobs", return_value=([dict(job)], {})), \
                    mock.patch.object(usage_report, "collect_gpus", return_value=gpu):  # fmt: skip
                found = usage_report.analyze([dict(job)], gpu, 7200, 0)
                state = rules.gpu_idle("kim", cfg, {"jobs": []}, object(), NOW).state
                self.assertEqual(bool(found), idle)
                self.assertEqual(state, "warn" if idle else "ok")
        cfg["gpu_idle"]["cancel"] = "enforce"
        gpu = {"util_max": {("g1", 0): 0.0}, "util": {}, "mem_gib": {}}
        with mock.patch.object(usage_report, "parse_jobs", return_value=([dict(job)], {})), \
                mock.patch.object(usage_report, "collect_gpus", return_value=gpu):  # fmt: skip
            self.assertEqual(
                rules.gpu_idle("kim", cfg, {"jobs": []}, object(), NOW).state, "act", "a cancel follows"
            )

    def test_disk_is_the_disk_reports_levels_and_the_hold(self):
        entry = {"used": 5, "hard": 5, "warn": 4, "inodes": 1, "inode_hard": 0, "inode_warn": 0}
        data = {"users": {("nfs1", "/home", "kim"): entry}}
        with mock.patch.object(disk_report, "collect", return_value=data):
            self.assertEqual(disk_report.past(entry)[0][3], "hard")
            row = rules.disk("kim", {"disk": {"holds_on": True}}, object(), NOW)
            self.assertEqual((row.state, row.when),
                             ("act", "쓰기 거부, 새 잡 제출 보류 (한도 아래로 내려가면 해제)"))  # fmt: skip
            entry["used"] = 4.5
            self.assertEqual(disk_report.past(entry)[0][3], "warn")
            self.assertEqual(rules.disk("kim", {"disk": {"holds_on": True}}, object(), NOW).state, "warn")
            entry["used"] = 1
            self.assertEqual(disk_report.past(entry), [])
            self.assertEqual(rules.disk("kim", {"disk": {"holds_on": True}}, object(), NOW).state, "ok")
            entry.update(used=5, **{"from": NOW + 86400})  # announced: its day to come
            row = rules.disk("kim", {"disk": {"holds_on": True}}, object(), NOW)
            self.assertEqual(row.state, "warn", "past an announced hard limit: shown, nothing refused")
            # The amount over, the moment and what happens then.
            self.assertEqual(row.when, f"{disk_report.starts_text(entry)} {disk_report.consequences(True)}")
            entry["used"] = 7
            row = rules.disk("kim", {"disk": {"holds_on": False}}, object(), NOW)
            self.assertEqual(
                (row.parts[0].mine, row.when),
                ("7B, 파일 1개 (2B 초과)", f"{disk_report.starts_text(entry)} 쓰기 거부"),
            )
            entry["used"] = 5
            entry["used"] = 4.5  # past warn only: the state says where, the limit when it starts
            row = rules.disk("kim", {"disk": {"holds_on": True}}, object(), NOW)
            self.assertNotIn("부터", row.when)
            self.assertTrue(row.limit.endswith("부터)"), row.limit)

    def test_every_filesystem_is_shown_not_only_the_worst(self):
        """The Home tab showed /scratch alone, /home hidden behind it.
        Every filesystem the person is counted on is a part, in the inventory's order,
        each with its own limit; the row's own fields are the worst part's."""
        home = {"used": 1, "hard": 10, "warn": 9, "inodes": 1, "inode_hard": 0, "inode_warn": 0}
        scratch = {"used": 4.6, "hard": 5, "warn": 4.5, "inodes": 1, "inode_hard": 0, "inode_warn": 0}
        data = {"users": {("s1", "/scratch", "kim"): scratch, ("nfs1", "/home", "kim"): home,
                          ("nfs1", "/home", "lee"): home}}  # fmt: skip
        with mock.patch.object(disk_report, "collect", return_value=data), \
                mock.patch.object(disk_report.order, "host", side_effect=lambda h: ("nfs1", "s1").index(h)):  # fmt: skip
            row = rules.disk("kim", {"disk": {"holds_on": False}}, object(), NOW)
        self.assertEqual([p.name for p in row.parts], ["nfs1:/home", "s1:/scratch"])
        self.assertEqual([p.state for p in row.parts], ["ok", "warn"])
        self.assertEqual((row.state, row.mine), ("warn", "s1:/scratch 5B, 파일 1개"))
        lines = rules.lines([row])[0].splitlines()
        self.assertEqual(lines[0], "- **스토리지 한도**", "no mark before the rule's name")
        self.assertEqual(lines[1], "  - nfs1:/home: 1B, 파일 1개, 기준 10B")
        self.assertTrue(
            lines[2].startswith("  - :large_orange_circle: s1:/scratch: 5B, 파일 1개, 경고 수준"), lines[2]
        )
        self.assertTrue(lines[2].endswith(", 기준 5B"), lines[2])
        self.assertEqual(lines[3], "  - 자세히: `usage storage`")
        self.assertEqual(
            tuple(rules.as_dict([row])[0]["parts"][0]), ("name", "mine", "limit", "state", "when")
        )

    def test_a_filesystem_only_counted_is_no_limit(self):
        counted = {"used": 7, "hard": 0, "warn": 0, "inodes": 1, "inode_hard": 0, "inode_warn": 0}
        with mock.patch.object(disk_report, "collect", return_value={"users": {("n1", "/", "kim"): counted}}):
            row = rules.disk("kim", {"disk": {"holds_on": False}}, object(), NOW)
        self.assertEqual((row.mine, row.parts), ("한도 적용 파일시스템 없음", []))

    def test_the_login_limits_are_limits_not_switches(self):
        text = rules.login_limits(
            {"CPUQuota": "800%", "IOAccounting": "yes", "MemoryMax": "64G", "TasksMax": 4096}
        )
        self.assertEqual(text, "메모리 64G, 프로세스 4,096개, CPU 8개")

    def test_a_limit_every_place_shares_is_said_once(self):
        parts = [
            rules.Part("login1", "3번", "10분에 100번", "ok"),
            rules.Part("login2", "0번", "10분에 100번", "ok"),
        ]
        self.assertEqual(rules.lines([rules.places("ssh-rate", parts)]),
                         ["- **SSH 접속 빈도**\n  - login1: 3번\n  - login2: 0번\n  - 기준: 10분에 100번"])  # fmt: skip

    def test_a_rules_name_links_its_page_in_the_docs_where_the_site_has_them(self):
        """No message ends with a line naming a command; the Home tab's
        and /cluster usage's rows name each rule by a link to its page, which says what
        the rule is and the command that shows more. A site without docs shows the name."""
        row = rules.row("disk", "5T", "10T", "ok")
        self.assertEqual(rules.lines([row]), ["- **스토리지 한도**: 5T\n  - 기준: 10T"])
        with mock.patch("cluster_tools.site.info", return_value={"docs_url": f"{DOCS}/"}):
            link = rules.doc_link("disk")
            self.assertTrue(link.startswith(f"{DOCS}/"), link)
            self.assertEqual(rules.lines([row]), [f"- **[스토리지 한도]({link})**: 5T\n  - 기준: 10T"])

    def test_scratch_is_the_purge_runs_own_figures(self):
        """What the purge run published for each person (scratch_space.metrics, from the
        plan it writes their list from): every caller reads it, the bot too (the list
        is in the person's own directory: Permission denied)."""
        cfg = rules_file({"scratch": {"root": "/s", "stale_days": 60, "grace_days": 3, "above_fill": 0.8}})
        due = {"/s/kim/a": {"user": "kim", "due": NOW + 9 * 86400, "dated": NOW, "bytes": 100},
               "/s/kim/b": {"user": "kim", "due": NOW + 2 * 86400, "dated": NOW, "bytes": 50},
               "/s/lee/c": {"user": "lee", "due": NOW + 86400, "dated": NOW, "bytes": 7},
               "/s/choi/d": {"user": "choi", "due": None, "dated": None, "bytes": 2048}}  # fmt: skip
        text = scratch_space.metrics(
            {"root": "/s", "stale_days": 60}, due, scratch_space.NOTHING_DONE, 3, False, NOW, None
        )
        prom = FakeProm(text)
        row = rules.scratch("kim", cfg, prom, NOW)
        first = time.strftime("%Y-%m-%d", time.localtime(NOW + 2 * 86400))
        self.assertEqual((row.state, row.detail["first"]), ("act", first))
        self.assertIn("2개", row.mine)
        self.assertIn("/s 사용률 80% 초과 시 알림 3일 뒤 정리", row.limit)
        self.assertEqual(rules.scratch("park", cfg, prom, NOW).state, "ok", "nothing of theirs due")
        listed = rules.scratch("choi", cfg, prom, NOW)
        self.assertEqual((listed.state, listed.mine), ("ok", "정리 예정 파일 없음 (미사용 파일 1개 2K)"))
        self.assertEqual(rules.scratch("kim", cfg, prom, NOW + 3 * 86400).state, "?", "the run stopped")
        self.assertEqual(
            rules.scratch("kim", cfg, FakeProm(""), NOW).state, "off", "never ran: not in effect"
        )
        self.assertEqual(rules.scratch("kim", cfg, None, NOW).state, "?")
        report = scratch_space.metrics(
            {"root": "/s", "stale_days": 60, "mode": "report"},
            due,
            scratch_space.NOTHING_DONE,
            3,
            False,
            NOW,
            None,
        )
        row = rules.scratch("kim", cfg, FakeProm(report), NOW)
        self.assertEqual(row.state, "warn", "on report: listed, nothing removed, no date")
        self.assertEqual(row.when, "삭제 없음", "said once: the limit already says nothing is taken")

    def test_ssh_rate_is_the_login_nodes_own_counts(self):
        """The row reads what cluster_tools.ssh_rate publishes from the counts it decides
        by: the warning level it computed, the refusal it applies."""
        from cluster_tools import ssh_rate

        with tempfile.TemporaryDirectory() as d:
            cfg = {"mode": "refuse", "window_minutes": 10, "warn_sessions": 90, "refuse_sessions": 100,
                   "block_minutes": 10, "block_factor": 1, "block_max_minutes": 60, "repeat_hours": 0, "exempt_users": [], "state_dir": d,
                   "textfile": os.path.join(d, "out.prom"), "docs_url": ""}  # fmt: skip
            for login, n, blocked in (("kim", 95, False), ("lee", 101, True), ("park", 3, False)):
                state = {"sessions": [NOW - 60 + i * 0.1 for i in range(n)]}
                if blocked:
                    allowed, state = ssh_rate.decide(state, cfg, NOW)
                    self.assertFalse(allowed)
                Path(d, login).write_text(__import__("json").dumps(state))
            ssh_rate.metrics(cfg, NOW)
            prom = FakeProm(Path(cfg["textfile"]).read_text())
        on = {"ssh": {"on": True}}
        states = {who: rules.ssh(who, on, prom, NOW).state for who in ("kim", "lee", "park", "nobody")}
        self.assertEqual(states, {"kim": "warn", "lee": "act", "park": "ok", "nobody": "ok"})
        self.assertIn("새 접속 거부", rules.ssh("lee", on, prom, NOW).when)
        self.assertEqual(rules.ssh("kim", {}, prom, NOW).state, "off")
        self.assertEqual(
            rules.ssh("kim", on, FakeProm(""), NOW).state, "off", "no login node runs it: not in effect"
        )

    def test_an_alert_naming_the_person_is_their_row_as_their_dm_reads_it(self):
        """The rules an alert enforces: the row is the alerts firing for
        the caller, read as the DMs are (person_alerts.collect), a part each host."""
        prom = FakeProm(
            'ALERTS{alertname="EgressTunnelRunning",alertstate="firing",user_rule="tunnel",'
            'user="kim",process="ngrok",host="n1"} 1\n'
            'ALERTS{alertname="EgressTunnelRunning",alertstate="pending",user_rule="tunnel",'
            'user="lee",process="ngrok",host="n1"} 1\n'
            'ALERTS{alertname="HostDown",alertstate="firing",host="n2"} 1\n'
        )
        on = {"person_alerts": ["tunnel"]}
        kim = rules.person_alert("tunnel", "kim", on, prom)
        self.assertEqual((kim.state, [(p.name, p.mine, p.when) for p in kim.parts]),
                         ("warn", [("n1", "터널 프로그램 `ngrok` 실행 중", "금지 (종료 필요)")]))  # fmt: skip
        self.assertEqual(kim.parts[0].mine, person_alerts.fact(person_alerts.collect(prom, "kim")[0]))
        self.assertEqual(kim.parts[0].limit, "금지")
        self.assertEqual(rules.person_alert("tunnel", "lee", on, prom).state, "ok", "pending: not told yet")
        self.assertEqual(rules.person_alert("gpu-outside-job", "kim", on, prom).state, "off")
        self.assertEqual(rules.person_alert("tunnel", "kim", on, None).state, "?")

    def test_a_project_the_caller_answers_for_is_a_place_of_the_disk_row(self):
        """A project past a level is its owners' to act on, so their
        `usage storage` shows it, judged as disk_report.projects_owned judges it; past its
        warn level it gets no DM."""
        prom = FakeProm(
            'disk_quota_project_used_bytes{filesystem="/home",project="data",host="n1"} 950\n'
            'disk_quota_project_limit_bytes{filesystem="/home",project="data",host="n1",kind="warn"} 900\n'
            'disk_quota_project_limit_bytes{filesystem="/home",project="data",host="n1",kind="hard"} 1000\n'
            'disk_quota_project_owner{filesystem="/home",project="data",host="n1",owner="kim"} 1\n'
        )
        cfg = {"disk": {"holds_on": True}}
        kim = rules.disk("kim", cfg, prom, NOW)
        self.assertEqual([(p.name, p.state) for p in kim.parts], [("n1:/home 프로젝트 data", "warn")])
        self.assertEqual(rules.disk("lee", cfg, prom, NOW).state, "ok", "not an owner: not theirs")
        rows = disk_report.projects_owned(disk_report.collect(prom, NOW))
        self.assertEqual([(r[2], r[5]) for r in rows], [("data", "kim")])
        self.assertFalse(disk_report.at_hard(disk_report.project_key(rows[0])), "past its warn level: no DM")
        text = disk_report.project_dm_text(rows[0])
        self.assertIn("프로젝트 `data`", text)
        self.assertNotIn("내 현황", text)

    def test_the_parts_of_a_shared_tree_a_person_holds_are_theirs_to_see_and_to_be_told_of(self):
        """Nobody is written down for the shared data; each entry is
        its requester's (the ledger), the larger holders answer for the budget, and each
        is told of their own entries."""
        part = 'disk_quota_project_part_bytes{filesystem="/home",project="data",host="n1",part="%s",user="%s",held="%s"} %d\n'
        prom = FakeProm(
            'disk_quota_project_used_bytes{filesystem="/home",project="data",host="n1"} 950\n'
            'disk_quota_project_limit_bytes{filesystem="/home",project="data",host="n1",kind="warn"} 900\n'
            'disk_quota_project_limit_bytes{filesystem="/home",project="data",host="n1",kind="hard"} 1000\n'
            'disk_quota_project_owner{filesystem="/home",project="data",host="n1",owner="kim"} 1\n'
            + part % ("datasets/big", "kim", "person", 600)
            + part % ("models/mid", "kim", "person", 200)
            + part % ("datasets/small", "lee", "person", 50)
            + part % ("datasets/gone", "old", "left", 100)
        )
        cfg = {"disk": {"holds_on": True}}
        data = disk_report.collect(prom, NOW)
        text = disk_report.project_dm_text(disk_report.projects_owned(data)[0], data)
        self.assertIn("내 폴더 2개 800B:\n- `datasets/big`: 600B\n- `models/mid`: 200B", text)
        self.assertNotIn("small", text, "another person's entry is not theirs")
        kim, lee = rules.disk("kim", cfg, prom, NOW), rules.disk("lee", cfg, prom, NOW)
        self.assertEqual([p.name for p in kim.parts], ["n1:/home 프로젝트 data (내 폴더 2개 800B)"])
        self.assertEqual(
            [(p.name, p.state) for p in lee.parts],
            [("n1:/home 프로젝트 data (내 폴더 1개 50B)", "warn")],
            "a small holder is not told, and still sees where the tree they hold a part of stands",
        )
        self.assertEqual(
            rules.disk("old", cfg, prom, NOW).state, "ok", "a part held by someone who left is not a person's"
        )
        self.assertEqual(
            [r[5] for r in disk_report.projects_owned(data)], ["kim"], "the DM is the larger holders'"
        )

    @staticmethod
    def io_report_of(held, now=True, proven=True):
        kim = [("n1", "7", 0.3), ("n2", "8", 0.22)]
        return {"minutes": 15, "window": 10800,
                "mounts": {"/home": {"total": 1.0, "slow": ["n4"], "slow_at": 0.1},
                           "/data": {"total": 0.0, "slow": [], "slow_at": None}},
                "people": [{"user": "kim", "mount": "/home", "share": 0.52, "seconds": 0.52, "held": held,
                            "now": now, "jobs": kim, "logins": [],
                            "proven": kim if proven else [(h, j, 0.0) for h, j, _ in kim]},
                           {"user": "lee", "mount": "/home", "share": 0.1, "seconds": 0.1, "held": 0.0,
                            "now": False, "jobs": [("n3", "9", 0.1)], "proven": [("n3", "9", 0.1)], "logins": []}]}  # fmt: skip

    def test_io_is_the_callers_share_and_time_held_of_each_measured_disk(self):
        """A part per measured mount: the caller's share of its disk time and how long
        they held it (the share or more while its clients were slow) within the rule's
        window, warned from io_minutes of it, as the enforcer judges it (a share alone tells no one; no DM comes before a cancel)."""
        cfg = {"io": {"share": 0.4, "minutes": 15, "mounts": ["/data", "/home"]}}
        with mock.patch.object(io_report, "collect", return_value=self.io_report_of(1200)) as asked:
            kim = rules.io("kim", cfg, judging(cfg))
            park = rules.io("park", cfg, judging(cfg))
        self.assertEqual(asked.call_args.args[3], 10800, "the rule's window")
        self.assertEqual(kim.state, "warn")
        self.assertEqual(
            [(p.name, p.mine, p.state) for p in kim.parts],
            [("/data", "I/O 점유율 0%", "ok"), ("/home", "I/O 점유율 52%, 누적 20분", "warn")],
        )
        self.assertEqual(
            kim.parts[1].limit,
            "I/O 점유율 40% 이상, 응답 시간 0.1초 초과 노드 1대 이상",
            "how slow is slow, in figures",
        )
        self.assertEqual(
            kim.parts[0].limit,
            "I/O 점유율 40% 이상, 응답 지연 노드 1대 이상",
            "no figure known",
        )
        self.assertEqual(kim.parts[1].when, "", "no DM said")
        self.assertEqual(park.state, "ok")
        with mock.patch.object(io_report, "collect", return_value=self.io_report_of(600)):
            self.assertEqual(rules.io("kim", cfg, judging(cfg)).state, "ok", "under io_minutes")
        with mock.patch.object(io_report, "collect", return_value=self.io_report_of(1200, now=False)):
            self.assertEqual(rules.io("kim", cfg, judging(cfg)).state, "ok", "nothing held now")

    def test_io_says_a_cancel_ahead_from_io_minutes(self):
        """The I/O cancel: from io_minutes held
        the caller's jobs there are on their way to the cancel."""
        cfg = {"io": {"share": 0.25, "minutes": 15, "mounts": ["/home"], "cancel_after_hours": 1,
                      "cancel_window_hours": 3}}  # fmt: skip
        with mock.patch.object(io_report, "collect", return_value=self.io_report_of(1800, proven=False)):
            self.assertEqual(
                rules.io("kim", cfg, judging(cfg)).state, "warn", "no proven part: no cancel ahead"
            )
        with mock.patch.object(io_report, "collect", return_value=self.io_report_of(1800)):
            kim = rules.io("kim", cfg, judging(cfg))
        self.assertEqual((kim.state, kim.when), ("act", "자동 취소 대상"))
        self.assertEqual(
            kim.limit,
            "I/O 점유율 25% 이상, 응답 시간 0.1초 초과 노드 1대 이상: 누적 1시간 자동 취소 (최근 3시간)",
        )
        with mock.patch.object(io_report, "collect", return_value=self.io_report_of(600)):
            self.assertEqual(rules.io("kim", cfg, judging(cfg)).state, "ok", "under io_minutes")

    def test_the_io_row_says_which_cancel_is_on_report_only(self):
        """A cancel the site only records for now is said as that wherever
        the rule's levels are, so nobody reads a cancel that is not in force."""
        both = rules.io_limit(0.25, 1, 3, 0.1)
        self.assertNotIn("기록만", both)
        self.assertEqual(
            rules.io_limit(0.25, 1, 3, 0.1, rules.io_report_only({"end_processes": "report"})),
            both + ", 로그인 노드 프로세스: 시행 전 (기록만)",
        )
        self.assertEqual(
            rules.io_report_only({"cancel_jobs": "report", "end_processes": "report"}), ("job", "process")
        )

    def test_io_says_a_cancel_ahead_for_logins_the_report_names_by_process(self):
        """Login processes are cancelled like jobs. `usage io` cannot
        name them (another account, another node), so a login on a node the report names
        processes on (login_hosts) counts as one the cancel will take."""
        people = [{"user": "kim", "mount": "/home", "share": 0.3, "seconds": 0.3, "held": 1800, "now": True,
                   "jobs": [], "logins": [("srv", 0.3)]}]  # fmt: skip
        data = {"minutes": 15, "window": 10800, "people": people,
                "mounts": {"/home": {"total": 1.0, "slow": ["n1"], "slow_at": 0.1}}}  # fmt: skip
        cfg = {"io": {"share": 0.25, "minutes": 15, "mounts": ["/home"], "cancel_after_hours": 1,
                      "cancel_window_hours": 3}}  # fmt: skip
        with mock.patch.object(io_report, "collect", return_value=data):
            self.assertEqual(
                rules.io("kim", cfg, judging(cfg)).state, "warn", "no node named: no cancel ahead"
            )
            cfg["io"]["login_hosts"] = ["srv"]
            kim = rules.io("kim", cfg, judging(cfg))
        self.assertEqual((kim.state, kim.when), ("act", "자동 취소 대상"))

    def test_login_reads_the_user_slice(self):
        with tempfile.TemporaryDirectory() as root:
            base = Path(root, "user.slice", "user-1000.slice")
            base.mkdir(parents=True)
            for name, value in (("memory.current", "95"), ("memory.max", "100"), ("pids.current", "1"),
                                ("pids.max", "100"), ("cpu.max", "max 100000")):  # fmt: skip
                (base / name).write_text(value)
            row = rules.login(
                "kim",
                rules_file({"login": {"MemoryMax": "100"}}),
                1000,
                cgroup_root=root,
                sleep=lambda s: None,
            )
            self.assertEqual(row.state, "warn")
            (base / "memory.current").write_text("100")
            row = rules.login(
                "kim",
                rules_file({"login": {"MemoryMax": "100"}}),
                1000,
                cgroup_root=root,
                sleep=lambda s: None,
            )
            self.assertEqual(row.state, "act")

    def test_the_cpu_sample_runs_alongside_and_leaves_out_this_runs_own_work(self):
        """`usage` took the one-second CPU sample before its other reads (1.4 s on a login
        node); it now runs while they do, and what this run used is not the person's."""
        with tempfile.TemporaryDirectory() as root:
            base = Path(root, "user.slice", "user-1000.slice")
            base.mkdir(parents=True)
            for name, value in (("cpu.max", "800000 100000"), ("cpu.stat", "usage_usec 1000000")):
                (base / name).write_text(value)
            now, slept = [100.0], []
            start = rules.login_sample(1000, cgroup_root=root, clock=lambda: now[0], own=lambda: 5.0)
            # The other reads take 1.5 s; the slice used 3.5 s of CPU, 0.5 s of it this run's.
            now[0] += 1.5
            (base / "cpu.stat").write_text("usage_usec 4500000")
            row = rules.login("kim", rules_file({"login": {"CPUQuota": "800%"}}), 1000, cgroup_root=root, start=start,
                              sleep=slept.append, clock=lambda: now[0], own=lambda: 5.5)  # fmt: skip
            self.assertEqual(slept, [], "the sample had run its second already")
            self.assertEqual([(p.name, p.mine, p.limit) for p in row.parts], [("CPU", "2.0", "8")])
            # Without a start it samples SAMPLE seconds from now.
            rules.login("kim", rules_file({"login": {"CPUQuota": "800%"}}), 1000, cgroup_root=root, sleep=slept.append,
                        clock=lambda: now[0], own=lambda: 5.5)  # fmt: skip
            self.assertEqual(slept, [1.0])

    def test_login_shows_each_limit_by_itself_and_the_files_in_tmp(self):
        """One text held memory, processes and CPU together, and the limit on /tmp was
        nowhere: each limit is a part, the worst first in the row's own fields."""
        cfg = rules_file({"login": {"MemoryMax": "100", "TasksMax": "100"},
               "login_tmp": {"bytes": 50 << 30, "files": 1_000_000}})  # fmt: skip
        held = user_quota.Held(50 << 30, 80_401, 50 << 30, 1_000_000)
        with tempfile.TemporaryDirectory() as root:
            base = Path(root, "user.slice", "user-1000.slice")
            base.mkdir(parents=True)
            for name, value in (("memory.current", "50"), ("memory.max", "100"), ("pids.current", "95"),
                                ("pids.max", "100")):  # fmt: skip
                (base / name).write_text(value)
            row = rules.login("kim", cfg, 1000, cgroup_root=root, quota=lambda path, uid: held)
            self.assertEqual(
                [(p.name, p.mine, p.limit, p.state, p.when) for p in row.parts],
                [("메모리", "50B", "100B", "ok", ""), ("프로세스", "95개", "100개", "warn", "한도 근접"),
                 ("/tmp, /var/tmp", "50G, 파일 80,401개", "50G, 파일 100만 개", "act", "한도 도달: 쓰기 거부")],
            )  # fmt: skip
            self.assertEqual(row.state, "act")

            def refused(path, uid):
                raise PermissionError

            row = rules.login("kim", cfg, 1000, cgroup_root=root, quota=refused)
            self.assertEqual((row.parts[-1].state, row.state), ("elsewhere", "warn"), "another person's")

            def none(path, uid):
                raise OSError

            self.assertEqual(len(rules.login("kim", cfg, 1000, cgroup_root=root, quota=none).parts), 2)
        self.assertIn("/tmp, /var/tmp 50G, 파일 100만 개", rules.login_limits(cfg["login"], cfg["login_tmp"]))

    def test_running_is_every_limit_a_persons_jobs_start_within(self):
        """The CPUs, GPUs and jobs a person may hold at once were in `qos` as limits alone,
        never beside what they hold now."""

        def cap(n):
            return {"set": True, "infinite": False, "number": n}

        def qos(name, tres=(), jobs=None, total=()):
            per = {"user": [dict(zip(("type", "name", "count"), t, strict=True)) for t in tres]}
            limits = {"max": {"tres": {"per": per, "total": [dict(zip(("type", "name", "count"), t, strict=True)) for t in total]},
                              "jobs": {"active_jobs": {"per": {"user": cap(jobs)}}} if jobs else {}}}  # fmt: skip
            return {"name": name, "limits": limits, "priority": cap(1)}

        data = {
            "qos": {"qos": [qos("cpu", [("cpu", "", 256), ("mem", "", 2048)]), qos("high", jobs=3), qos("lab"),
                            qos("gpu", [("license", "high", 1)])]},
            "associations": {"associations": [
                {"user": "kim", "account": "a", "qos": ["cpu", "high", "lab"], "max": {"jobs": {"active": cap(5)}}},
                {"user": "lee", "account": "a", "qos": ["high"], "max": {}}]},
            "partitions": {"partitions": [{"name": "g", "qos": {"assigned": "gpu", "allowed": ""}, "maximums": {}}]},
        }  # fmt: skip
        jobs = {"jobs": [
            {"user_name": "kim", "account": "a", "qos": "cpu", "partition": "c", "job_state": ["RUNNING"],
             "tres_alloc_str": "cpu=256,mem=1G,node=1"},
            {"user_name": "kim", "account": "a", "qos": "lab", "partition": "g", "job_state": ["RUNNING"],
             "tres_alloc_str": "cpu=8,gres/gpu=4,license/high=1"},
            {"user_name": "lee", "account": "a", "qos": "high", "partition": "g", "job_state": ["RUNNING"],
             "tres_alloc_str": "cpu=8,gres/gpu=4,license/high=1"}]}  # fmt: skip
        cfg = rules_file({"qos_licenses": {"high": "high", "lab": "high"}})
        row = rules.running("kim", cfg, jobs, data.__getitem__)
        full = "한도 도달: 다음 잡 대기"
        self.assertEqual(
            {p.name: (p.mine, p.limit, p.when) for p in row.parts},
            {"QoS cpu CPU": ("256개", "256개", full), "QoS cpu 메모리": ("1G", "2G", ""),
             "QoS high 실행 잡": ("0개", "3개", ""), "QoS high, lab 실행 GPU 잡": ("1개", "1개", full),
             "a 실행 잡": ("2개", "5개", "")},
        )  # fmt: skip
        self.assertEqual(row.state, "ok", "a full limit makes the next job wait, no risk")
        self.assertEqual(rules.running("none", cfg, jobs, data.__getitem__).state, "off")

    def test_a_qos_of_both_kinds_of_jobs_caps_the_cpus_of_those_without_gpus(self):
        """The submit policy's cpu_job_license: Slurm counts it, not the GPU job's CPUs."""
        per = {"max": {"tres": {"per": {"user": [{"type": "license", "name": "cpu", "count": 256}]}}}}
        data = {
            "qos": {"qos": [{"name": "high", "priority": {"set": True, "number": 1}, "limits": per}]},
            "associations": {"associations": [{"user": "kim", "account": "a", "qos": ["high"], "max": {}}]},
            "partitions": {"partitions": []},
        }
        jobs = {"jobs": [{"user_name": "kim", "account": "a", "qos": "high", "partition": "p", "job_state": ["RUNNING"],
                          "tres_alloc_str": tres} for tres in ("cpu=192,gres/gpu=8,license/high=1", "cpu=64,license/cpu=64")]}  # fmt: skip
        cfg = rules_file({"qos_licenses": {"high": "high"}, "cpu_job_license": "cpu"})
        parts = rules.running("kim", cfg, jobs, data.__getitem__).parts
        self.assertEqual([(p.name, p.mine, p.limit) for p in parts], [("QoS high CPU", "64개", "256개")])

    def test_a_person_with_a_roles_limits_is_shown_their_own(self):
        cfg = {"login": {"CPUQuota": "800%"}, "login_people": {"boss": {"CPUQuota": "1600%"}}}
        with tempfile.TemporaryDirectory() as root:
            limit = {user: rules.login(user, cfg, 1000, cgroup_root=root).limit for user in ("boss", "kim")}
        self.assertEqual(limit, {"boss": "CPU 16개", "kim": "CPU 8개"})

    def test_the_queue_is_slurms_max_submit_with_array_tasks(self):
        jobs = {"jobs": [{"user_name": "kim", "account": "a", "job_state": ["PENDING"], "array_task_string": "0-8"},
                         {"user_name": "kim", "account": "a", "job_state": ["RUNNING"]}]}  # fmt: skip
        cap = {"set": True, "infinite": False, "number": 10}
        assoc = {"associations": [{"user": "kim", "account": "a", "max": {"jobs": {"total": cap}}}]}
        self.assertEqual(rules.queued("kim", jobs, assoc, {}, rules_file({})).state, "act")
        cap["number"] = 100
        self.assertEqual(rules.queued("kim", jobs, assoc, {}, rules_file({})).state, "ok")

    def test_an_account_jobs_are_not_charged_to_is_told_only_while_it_holds_some(self):
        cap = {"max": {"jobs": {"total": {"set": True, "infinite": False, "number": 10}}}}
        assoc = {"associations": [{"user": "kim", "account": a, **cap} for a in ("cpu", "staff")]}

        def told(*accounts):
            jobs = [{"user_name": "kim", "account": a, "job_state": ["RUNNING"]} for a in accounts]
            return [
                p.name
                for p in rules.queued(
                    "kim", {"jobs": jobs}, assoc, {}, rules_file({"job_accounts": ["cpu"]})
                ).parts
            ]

        self.assertEqual(told(), ["cpu"])
        self.assertEqual(told("staff"), ["cpu", "staff"])

    def test_a_qos_cap_on_each_person_counts_too(self):
        """A cluster whose caps sit on the QoS (MaxSubmitJobsPerUser) showed no limit."""
        jobs = {"jobs": [{"user_name": "kim", "account": "a", "qos": "normal", "job_state": ["PENDING"],
                          "array_task_string": "0-9"}]}  # fmt: skip
        assoc = {"associations": [{"user": "kim", "account": "a", "qos": ["normal"], "max": {}}]}
        qos = {"qos": [{"name": "normal", "limits": {"max": {"jobs": {"per": {"user": {"set": True, "number": 10}}}}}},
                       {"name": "other", "limits": {"max": {"jobs": {"per": {"user": {"set": True, "number": 1}}}}}}]}  # fmt: skip
        found = rules.queued("kim", jobs, assoc, qos, rules_file({}))
        self.assertEqual((found.state, [p.name for p in found.parts]), ("act", ["QoS normal"]))
        self.assertEqual(
            rules.queued("kim", jobs, assoc, {}, rules_file({})).limit, "제한 없음", "without the QoS"
        )

    def test_a_waiting_job_of_several_qos_counts_on_the_highest(self):
        """Slurm counts it there (acct_policy.c); the list as one name counted toward none."""
        job = {"user_name": "kim", "account": "a", "qos": "low,high", "job_state": ["PENDING"], "array_task_string": "1-95"}  # fmt: skip
        assoc = {"associations": [{"user": "kim", "account": "a", "qos": ["low", "high"], "max": {}}]}
        cap = {"max": {"jobs": {"per": {"user": {"set": True, "number": 100}}}}}
        qos = {"qos": [{"name": n, "limits": cap} for n in ("low", "high")]}
        with mock.patch.object(order, "_rules", lambda path: {"qos_order": ["low", "high"]}):
            found = rules.queued("kim", {"jobs": [job]}, assoc, qos, rules_file({}))
        self.assertEqual([(p.name, p.mine) for p in found.parts], [("QoS low", "0개"), ("QoS high", "95개")])

    def test_membership_is_the_submit_holds_end(self):
        with tempfile.TemporaryDirectory() as d:
            ends = {"ends": "2020-01-01", "login_expires": "2020-02-01"}
            Path(d, "kim").write_text(json.dumps(ends))
            self.assertTrue(submit_holds.ends_holds({"kim": ends}, NOW))
            self.assertEqual(rules.membership("kim", {"ends_dir": d}, NOW).state, "act")
            self.assertEqual(rules.membership("lee", {"ends_dir": d}, NOW).state, "ok")
            self.assertEqual(
                rules.membership("kim", {}, NOW, ends={"kim": ends}).state, "act", "the bot's copy"
            )


class Overview(unittest.TestCase):
    def test_a_source_down_is_unknown_never_ok_and_exits_3(self):
        from cluster_tools import slurm
        from cluster_tools.exits import AT_RISK, OK, UNKNOWN

        def load(kind):
            raise slurm.Error("slurmctld down")

        rows = rules.overview("kim", rules_file({"prometheus_url": "", "gpu_idle": {"idle_hours": 2, "idle_util_threshold": 0, "cancel": "enforce"}}),
                              uid=1000, prom=None, load=load, now=NOW, here=False)  # fmt: skip
        by = {r.rule: r.state for r in rows}
        self.assertEqual((by["gpu-idle"], by["queued-jobs"]), ("?", "?"))
        self.assertEqual(rules.exit_status(rows), UNKNOWN)
        self.assertEqual(rules.exit_status([rules.row("disk", "", "", "warn"), *rows]), AT_RISK)
        self.assertEqual(rules.exit_status([rules.row("disk", "", "", "ok")]), OK)
        self.assertEqual([r.rule for r in rows], [r.id for r in rules.RULES], "every rule, in order")

    def test_a_cluster_without_slurm_asks_it_nothing(self):
        """A standalone server's rules file has the Slurm rules' parts empty (gpu_idle,
        queued): they say off, Slurm is never asked, and usage submit says the same."""
        from cluster_tools import submit_usage

        def load(kind):
            raise AssertionError(f"Slurm asked for {kind}")

        cfg = rules_file({"prometheus_url": "", "gpu_idle": {}, "queued": {}})
        rows = rules.overview("kim", cfg, uid=1000, prom=None, load=load, now=NOW, here=False)
        by = {r.rule: r.state for r in rows}
        self.assertEqual((by["gpu-idle"], by["queued-jobs"]), ("off", "off"))
        got = submit_usage.rows("kim", cfg, None, NOW, load=load)
        self.assertEqual(got[0].state, "off")

    def test_two_rules_of_one_reply_read_slurm_once(self):
        """The limits of running and of queued jobs are read from the same QoS and associations,
        as `usage` and `usage submit` show them side by side: each reply is asked for once, and
        a database that does not answer is waited for once."""
        from cluster_tools import slurm, submit_usage

        empty = {"jobs_detail": {"jobs": []}, "qos": {"qos": []}, "associations": {"associations": []},
                 "partitions": {"partitions": []}}  # fmt: skip
        cfg = rules_file({"prometheus_url": "", "queued": {"warn_percent": 80}})
        for down in (None, "qos"):
            asked = []

            def load(kind, down=down, asked=asked):
                asked.append(kind)
                if kind == down:
                    raise slurm.Error("no answer")
                return empty[kind]

            for name, read in (
                (
                    "usage",
                    lambda load=load: rules.overview("kim", cfg, uid=1000, load=load, now=NOW, here=False),
                ),
                ("usage submit", lambda load=load: submit_usage.rows("kim", cfg, None, NOW, load=load)),
            ):
                asked.clear()
                by = {r.rule: r.state for r in read()}
                with self.subTest(command=name, down=down):
                    self.assertEqual(sorted(asked), sorted(set(asked)), "asked twice")
                    self.assertIn("qos", asked)
                    states = {by["running-limits"], by["queued-jobs"]}
                    self.assertEqual("?" in states, bool(down))

    def test_the_io_rules_figures_come_from_the_settings_and_the_code(self):
        """ "응답이 느린 동안" and "거의 쓰지 않는 잡" are figures (0.1 s,
        5 %); the docs state them from the registry, not typed by hand."""
        from cluster_tools import io_report

        got = rules.figures("io-heavy", {
            "io_fairness_models": {"/home": {}, "/data": {}}, "prometheus_nfs_client_slow_ms": {"/home": 100},
            "slurm_usage_report_io_share": 0.25,
        })  # fmt: skip
        self.assertEqual(got, {"io_mounts": ["/data", "/home"], "io_shared_mounts": [], "io_slow_seconds": {"/home": 0.1},
                               "io_over_minutes": io_report.OVER_MINUTES, "io_slow_minutes": io_report.SLOW_MINUTES,
                               "io_cancel_spared_share": io_report.MATERIAL * 0.25})  # fmt: skip
        self.assertEqual(rules.figures("io-heavy", {}), {
            "io_mounts": [], "io_shared_mounts": [], "io_slow_seconds": {}, "io_over_minutes": 15, "io_slow_minutes": 5,
        })  # fmt: skip
        shared = rules.figures("io-heavy", {"io_shared_filesystems": ["/data"], "prometheus_fs_slow_ms": 100})
        self.assertEqual((shared["io_mounts"], shared["io_shared_mounts"], shared["io_slow_seconds"]),
                         (["/data"], ["/data"], {"/data": 0.1}))  # fmt: skip
        self.assertEqual(rules.figures("disk", {"io_fairness_models": {"/home": {}}}), {})

    def test_the_outbound_rule_states_the_ports_no_one_reaches(self):
        self.assertEqual(rules.figures("outbound-connections", {"egress_policy_denied_tcp_ports": [587, 25]}),
                         {"egress_policy_denied_tcp_ports": [25, 587]})  # fmt: skip
        self.assertEqual(rules.figures("outbound-connections", {}), {"egress_policy_denied_tcp_ports": []})

    def test_a_reader_who_is_not_the_person_gets_reasons_never_errors(self):
        """rules.overview as the bot reads it (another account, not on the login node):
        each source that fails is "?" with a short Korean reason, never an errno, a path
        or a URL; each that answers is measured."""
        from cluster_tools import prometheus, slurm

        class Down:
            def query(self, expr, at=None):
                raise prometheus.Error("http://prom.example.invalid:9090: connection refused")

        def load(kind):
            raise slurm.Error("slurm.example.invalid:6820: [Errno 111] Connection refused")

        with tempfile.TemporaryDirectory() as d:
            Path(d, "kim").write_text('{"ends": "2020-01-01", "login_expires": "2020-02-01"}')
            os.chmod(Path(d, "kim"), 0)
            if os.access(Path(d, "kim"), os.R_OK):
                self.skipTest("root reads every file")
            cfg = rules_file({"gpu_idle": {"idle_hours": 2, "idle_util_threshold": 0, "cancel": "enforce"},
                   "disk": {"holds_on": False}, "scratch": {"root": d, "stale_days": 60, "grace_days": 14},
                   "container_cache": {"unused_days": 7, "max_used_percent": 80},
                   "io": {"share": 0.4, "minutes": 15, "mounts": {"/home": {}}}, "ssh": {"on": True}, "ends_dir": d,
                   "person_alerts": ["container-outside-slurm", "tunnel", "gpu-outside-job", "process-outside-job", "login-leftovers", "login-load",
                                     "outbound-connections", "gpu-per-node", "unrunnable-job"],
                   "login": {"MemoryMax": "64G", "CPUQuota": "800%", "TasksMax": 4096}})  # fmt: skip
            rows = rules.overview("kim", cfg, prom=Down(), load=load, now=NOW, here=False)
            for r in rows:
                with self.subTest(rule=r.rule):
                    if r.rule == "login-limits":  # measured on the login node only: its limit
                        self.assertEqual(
                            (r.state, r.limit), ("elsewhere", "메모리 64G, 프로세스 4,096개, CPU 8개")
                        )
                        continue
                    self.assertEqual(r.state, "?")
                    said = f"{r.mine} {r.limit} {r.when}"
                    self.assertNotRegex(said, r"Errno|/|https?:|\.invalid", "a reason, not the error")
                    self.assertRegex(r.when, "[가-힣]")
            os.chmod(Path(d, "kim"), 0o644)
            jobs = {"jobs": [], "associations": []}
            login_node = (
                "ssh_rate_refuse_sessions 100\nssh_rate_warn_sessions 90\nssh_rate_window_seconds 600\n"
            )
            answers = FakeProm(
                scratch_space.metrics(
                    {"root": d, "stale_days": 60}, {}, scratch_space.NOTHING_DONE, 0, False, NOW, None
                )
                + login_node
                + "deepops_io_heavy_share 0.4\n"
            )
            with mock.patch.object(
                io_report, "collect", return_value={"minutes": 15, "mounts": {}, "people": []}
            ):  # beyond FakeProm
                rows = rules.overview("kim", cfg, prom=answers, load=lambda kind: jobs, now=NOW, here=False)
            states = {r.rule: r.state for r in rows}
            self.assertEqual(states.pop("login-limits"), "elsewhere", "measured on the login node only")
            self.assertNotIn("?", states.values(), states)
            self.assertEqual(states["membership-end"], "act", "readable: read")


class ContainerCache(unittest.TestCase):
    """The container image cleanup states its terms while it runs, with no figure of the
    person's (its metrics count stores)."""

    CFG = {"container_cache": {"unused_days": 7, "max_used_percent": 80}}

    def test_its_terms_while_it_runs(self):
        ran = FakeProm(f"container_storage_gc_last_success_timestamp_seconds {NOW - 3600}\n")
        r = rules.container_cache(self.CFG, ran, NOW)
        self.assertEqual((r.state, r.mine), ("ok", ""))
        self.assertIn("7일 미사용 시 삭제", r.limit)
        self.assertIn("80%", r.limit)

    def test_off_unknown_and_stalled(self):
        self.assertEqual(rules.container_cache({}, None, NOW).state, "off", "not this cluster's")
        self.assertEqual(rules.container_cache(self.CFG, None, NOW).state, "?", "no Prometheus")
        self.assertEqual(rules.container_cache(self.CFG, FakeProm(""), NOW).state, "off", "never ran")
        old = FakeProm(f"container_storage_gc_last_success_timestamp_seconds {NOW - 3 * 86400}\n")
        self.assertEqual(rules.container_cache(self.CFG, old, NOW).state, "?", "stalled")


class NobodyTold(unittest.TestCase):
    """Where the cluster tells nobody (notify_medium none, cluster_notify_medium), usage
    still shows each person where they stand against every rule and what the enforcer
    does, and promises no DM and no notice."""

    def test_usages_help_names_a_notice_only_where_one_is_sent(self):
        """`usage --help` said a rule acts by a notice on a cluster that sends none."""
        from cluster_tools import usage

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "usage.json"
            for medium, said in (("none", False), ("slack", True)):
                path.write_text(
                    json.dumps(rules_file({"prometheus_url": "http://p", "notify_medium": medium}))
                )
                with (
                    self.subTest(medium=medium),
                    mock.patch.dict(os.environ, {"CLUSTER_TOOLS_USAGE_CONFIG": str(path)}),
                ):
                    note = usage.states_note()
                    self.assertEqual("a notice" in note, said)
                    self.assertIn("a cancel, a hold, a removal", note)
            with mock.patch.dict(os.environ, {"CLUSTER_TOOLS_USAGE_CONFIG": str(Path(d) / "none.json")}):
                self.assertIn(
                    "(a notice, a cancel", usage.states_note(), "no rules file: as a cluster that tells"
                )

    def test_the_actions_lose_their_notice(self):
        self.assertEqual(rules.action(rules.BY_ID["gpu-idle"], "slack"), "cancel", "no notice before it")
        self.assertEqual(rules.action(rules.BY_ID["tunnel"], "slack"), "notice, end, refuse")
        self.assertEqual(rules.action(rules.BY_ID["tunnel"], "none"), "end, refuse")
        self.assertEqual(rules.action(rules.BY_ID["ssh-rate"], "none"), "refuse")

    def test_an_idle_job_is_shown_as_its_cancel_takes_it_and_never_with_a_notice(self):
        """No notice before the idle cancel, so none is promised; the row
        says the cancel on enforce, that it is not in force on report, the jobs alone off."""
        job = {
            "id": "7",
            "label": "7",
            "user": "kim",
            "running": True,
            "runtime": 3 * 3600,
            "gpus": [("g1", 0)],
        }
        gpu = {"util_max": {("g1", 0): 0.0}, "util": {}, "mem_gib": {}}
        for mode, state, when in (("enforce", "act", "GPU 유휴 2시간에 자동 취소 (7)"),
                                  ("report", "warn", "시행 전 (기록만) (7)"), ("off", "warn", "7")):  # fmt: skip
            cfg = {
                "notify_medium": "slack",
                "gpu_idle": {"idle_hours": 2, "idle_util_threshold": 0, "cancel": mode},
            }
            with self.subTest(mode=mode), \
                    mock.patch.object(usage_report, "parse_jobs", return_value=([dict(job)], {})), \
                    mock.patch.object(usage_report, "collect_gpus", return_value=gpu):  # fmt: skip
                row = rules.gpu_idle("kim", cfg, {"jobs": []}, object(), NOW)
            self.assertEqual((row.state, row.when), (state, when))

    def test_the_io_limit_names_no_dm(self):
        """No DM comes before the cancel, on any cluster."""
        alone = rules.io_limit(0.25, 0, 3, 0.1)
        cancel = rules.io_limit(0.25, 1, 3, 0.1)
        self.assertNotIn("알림", alone + cancel)
        self.assertEqual(alone, "I/O 점유율 25% 이상, 응답 시간 0.1초 초과 노드 1대 이상")
        self.assertIn("누적 1시간 자동 취소 (최근 3시간)", cancel)

    def test_the_scratch_cleanup_goes_from_its_listing(self):
        cfg = {
            "notify_medium": "none",
            "scratch": {"root": "/s", "stale_days": 60, "grace_days": 3, "above_fill": None},
        }
        due = {"/s/kim/a": {"user": "kim", "due": NOW + 2 * 86400, "dated": NOW, "bytes": 100}}
        text = scratch_space.metrics(
            {"root": "/s", "stale_days": 60}, due, scratch_space.NOTHING_DONE, 3, False, NOW, None
        )
        row = rules.scratch("kim", cfg, FakeProm(text), NOW)
        self.assertEqual(row.limit, "60일 미사용 파일, 목록 등재 3일 뒤 정리")


if __name__ == "__main__":
    unittest.main()
