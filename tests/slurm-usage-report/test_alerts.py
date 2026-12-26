"""The notices of the alerts that name a person, cluster_tools.usage_report --alerts,
from the alerts Prometheus holds firing (cluster_tools.person_alerts; no cluster
needed)."""

import contextlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
from fake_slack import FakeDM, refuse_unlinked, stopped_at  # noqa: E402
from repo_scan import tracked  # noqa: E402
from slurm_reply import Controller, record, value  # noqa: E402
from cluster_tools import notices, person_alerts, rules, slurm  # noqa: E402
from cluster_tools import usage_report as report  # noqa: E402

os.environ["CLUSTER_TOOLS_USAGE_CONFIG"] = "/no/such/usage.json"  # never the rules of the host it runs on

NOW = 1_800_000_000
HOUR = 3600


def alert(rule, user, host="n1", state="firing", **labels):
    return {"metric": {"__name__": "ALERTS", "alertstate": state, "user_rule": rule, "user": user,
                       "host": host, **labels}, "value": [0, "1"]}  # fmt: skip


TUNNEL = alert("tunnel", "kim", alertname="EgressTunnelRunning", process="ngrok")
CONTAINER = alert("container-outside-slurm", "lee", host="n2", alertname="ContainerOutsideSlurm")


GPU = alert("gpu-outside-job", "kim", host="n3", alertname="GpuProcessOutsideJob", process="python",
            device="nvidia2", **{"class": "user"})  # fmt: skip
SSH = alert(
    "outbound-connections", "lee", host="n2", alertname="EgressConnectionsUserRejected", **{"class": "user"}
)
# What the hosts did: the alerts of an end (outcome ended), the ones a person is sent.
ENDED = alert("tunnel", "kim", alertname="EgressTunnelEnded", process="ngrok", outcome="ended")
STOPPED = alert("container-outside-slurm", "lee", host="n2", alertname="ContainerRemoved", process="web",
                outcome="ended")  # fmt: skip


class Prom:
    """The alerts SERIES to the query for them, and FIGURES ({query: series}) to the
    queries for what the hosts publish (none: no host publishes any)."""

    def __init__(self, series, figures=None):
        self.series, self.figures = series, figures or {}

    def query(self, expr, at=None):
        return list(self.series) if expr.startswith(person_alerts.ALERTS) else self.figures.get(expr, [])


def gauge(value, **labels):
    return {"metric": labels, "value": [0, str(value)]}


class Texts(unittest.TestCase):
    def test_each_dm_is_the_host_the_fact_and_the_rules_check(self):
        """Facts only: where, what runs, and the command that shows
        the person where they stand; nothing of what follows or what to do."""
        items = person_alerts.collect(Prom([TUNNEL, CONTAINER]))
        got = {i["rule"]: person_alerts.dm_text(i) for i in items}
        self.assertEqual(got, {
            "container-outside-slurm": "`n2` Slurm 잡 밖 Docker 컨테이너 실행 중\n규정: 금지 (종료 필요)",
            "tunnel": "`n1` 터널 프로그램 `ngrok` 실행 중\n규정: 금지 (종료 필요)",
        })  # fmt: skip

    def test_processes_outside_jobs_are_counted_as_the_host_counts_them(self):
        running = alert(
            "process-outside-job", "kim", host="n4", alertname="ProcessOutsideJob", **{"class": "user"}
        )
        counts = {person_alerts.OUTSIDE: [gauge(3, host="n4", user="kim"), gauge(1, host="n4", user="lee")]}
        (item,) = person_alerts.collect(Prom([running], counts))
        self.assertEqual(
            person_alerts.dm_text(item), "`n4` Slurm 잡 밖 프로세스 3개 실행 중\n규정: 금지 (종료 필요)"
        )
        (item,) = person_alerts.collect(Prom([running]))
        self.assertEqual(
            person_alerts.fact(item), "Slurm 잡 밖 프로세스 실행 중", "the bare words without the count"
        )

    def test_every_rule_forbids_a_thing_or_limits_an_amount(self):
        """A rule forbids or allows; none only tells. A forbidden
        thing's DM, level and next step say so; a limit has a level of its own."""
        forbidden = ["container-outside-slurm", "gpu-outside-job", "process-outside-job", "tunnel"]
        self.assertEqual(sorted(filter(person_alerts.forbids, person_alerts.TEXTS)), forbidden)
        items = {i["rule"]: i for i in person_alerts.collect(Prom([TUNNEL, CONTAINER, GPU, SSH]))}
        for rule_id, item in items.items():
            with self.subTest(rule=rule_id):
                barred = rule_id in forbidden
                lines = person_alerts.dm_text(item).splitlines()
                self.assertEqual(
                    lines,
                    [f"`{item['host']}` {person_alerts.fact(item)}"] + ["규정: 금지 (종료 필요)"] * barred,
                )
                self.assertEqual(person_alerts.limit(rule_id) == "금지", barred)
                self.assertEqual(person_alerts.follows(item), "금지 (종료 필요)" if barred else "")
        for rule_id in person_alerts.TEXTS:
            self.assertNotIn("알림", person_alerts.limit(rule_id))
        self.assertEqual(person_alerts.limit("gpu-outside-job"), "금지")

    def test_a_login_leftover_says_its_kind_and_whether_it_is_enforced(self):
        """A leftover is a cleanup, not a forbidden thing: its line names the kind and the
        program, on report that nothing is taken yet, and its DM goes only of an end."""
        watched = alert("login-leftovers", "kim", host="login1", alertname="LoginLeftoverProcess",
                        kind="idle", mode="report", process="python")  # fmt: skip
        ended = alert("login-leftovers", "kim", host="login1", alertname="LoginLeftoverEnded",
                      kind="multiplexer", process="tmux: server", outcome="ended")  # fmt: skip
        items = person_alerts.collect(Prom([watched, ended]))
        self.assertEqual([person_alerts.fact(i) for i in items], [
            "로그아웃 뒤 남은 유휴 프로세스 `python`: 시행 전 (기록만)",
            "장시간 미접속 tmux/screen 세션 `tmux: server` 자동 종료",
        ])  # fmt: skip
        self.assertEqual([person_alerts.told(i) for i in items], [False, True])
        self.assertFalse(person_alerts.forbids("login-leftovers"))
        self.assertEqual(person_alerts.limit("login-leftovers"), "로그인 노드 정리 기준")
        self.assertEqual(
            person_alerts.key(items[1]), "login-leftovers login1 kim tmux: server multiplexer ended"
        )

    def test_what_was_done_is_said_and_nothing_is_left_to_do(self):
        """What a rule forbids is ended at once, and the DM of a program
        that had ended, or of a try the firewall had refused, still said "종료 필요"."""
        done = {"outcome": "ended"}
        items = person_alerts.collect(Prom([
            alert("tunnel", "kim", alertname="EgressTunnelEnded", process="ngrok", **done),
            alert("tunnel", "kim", alertname="EgressTunnelTried", outcome="refused"),
            alert("gpu-outside-job", "kim", host="n3", process="python", device="nvidia2", **done),
            alert("container-outside-slurm", "lee", host="n2", process="web", **done),
            alert("process-outside-job", "kim", host="n4", process="tmux", **done)]))  # fmt: skip
        self.assertEqual([person_alerts.dm_text(i) for i in items], [
            "`n2` Slurm 잡 밖 Docker 컨테이너 `web` 자동 삭제\n규정: 금지",
            "`n3` Slurm 잡 밖 GPU 프로세스 `python` 자동 종료 (`nvidia2`)\n규정: 금지",
            "`n4` Slurm 잡 밖 프로세스 `tmux` 자동 종료\n규정: 금지",
            "`n1` 터널 서비스 접속 차단\n규정: 금지",
            "`n1` 터널 프로그램 `ngrok` 자동 종료\n규정: 금지",
        ])  # fmt: skip
        self.assertEqual({person_alerts.follows(i) for i in items}, {""})
        running = person_alerts.collect(Prom([TUNNEL]))[0]
        ended = items[-1]
        self.assertTrue(all(person_alerts.told(i) for i in items), "what was done is sent")
        self.assertFalse(person_alerts.told(running), "what still runs is not")
        self.assertNotEqual(
            person_alerts.key(running), person_alerts.key(ended), "another fact: told at once"
        )

    def test_a_container_is_told_with_how_many_as_its_host_counts(self):
        """A criterion is said in its figure. The host publishes the
        count (cluster_tools.host_evidence); the bare words only where it publishes none."""
        figures = {f"sum by (host, user) ({person_alerts.CONTAINERS})": [gauge(2, host="n2", user="lee")]}
        other = alert("container-outside-slurm", "lee", host="n3")
        items = {i["host"]: i for i in person_alerts.collect(Prom([CONTAINER, other], figures))}
        self.assertEqual(person_alerts.fact(items["n2"]),
                         "Slurm 잡 밖 Docker 컨테이너 2개 실행 중")  # fmt: skip
        self.assertEqual(person_alerts.fact(items["n3"]),
                         "Slurm 잡 밖 Docker 컨테이너 실행 중", "no count from n3: none said")  # fmt: skip
        self.assertEqual(person_alerts.key(items["n2"]), "container-outside-slurm n2 lee",
                         "the figures are no part of the key")  # fmt: skip

    def test_a_job_off_the_gpus_per_node_counts_is_told_with_its_count(self):
        """The alert judges Slurm's allocation (rules/slurm.yml GpuJobPerNodeCount); the
        line states the job and how many GPUs it holds there, as the alert counts them,
        and each job on each node is told once (notices: an event)."""
        off = alert("gpu-per-node", "kim", host="n4", alertname="GpuJobPerNodeCount", node="n4", job_id="77",
                    **{"class": "user"})  # fmt: skip
        figures = {
            person_alerts.JOB_NODE_GPUS: [gauge(3, job_id="77", node="n4"), gauge(2, job_id="78", node="n4")]
        }
        item = person_alerts.collect(Prom([off], figures))[0]
        self.assertEqual(person_alerts.dm_text(item), "`n4` 잡 `77` GPU 3장 할당")
        mask = Prom([], {person_alerts.COUNTS_MASK: [gauge(2**1 + 2**2 + 2**4 + 2**8)]})
        self.assertEqual(person_alerts.limit("gpu-per-node", mask), "노드당 GPU 1, 2, 4, 8장")
        self.assertEqual(person_alerts.limit("gpu-per-node", Prom([])), "노드당 GPU 수 제한")
        # A partition's own counts name the same ones, and one that allows any names none.
        same = Prom([], {person_alerts.COUNTS_MASK: [gauge(2**4 + 2**8), gauge(2**4 + 2**8, partition="p"),
                                                     gauge(0, partition="open")]})  # fmt: skip
        self.assertEqual(person_alerts.limit("gpu-per-node", same), "노드당 GPU 4, 8장")
        apart = Prom([], {person_alerts.COUNTS_MASK: [gauge(2**8, partition="p"), gauge(2**4, qos="q")]})
        self.assertEqual(person_alerts.limit("gpu-per-node", apart), "노드당 GPU 수 제한", "they differ")
        self.assertEqual(person_alerts.limit("gpu-per-node"), "노드당 GPU 수 제한")
        self.assertEqual(person_alerts.key(item), "gpu-per-node n4 kim 77")
        self.assertEqual(notices.KINDS["gpu-per-node"], notices.ACTION)
        self.assertEqual(person_alerts.fact(person_alerts.collect(Prom([off]))[0]), "잡 `77` GPU 할당")

    def test_only_a_firing_alert_with_a_known_rule_and_a_person_is_told(self):
        series = [alert("tunnel", "kim", state="pending", process="ngrok"), alert("tunnel", "", process="x"),
                  alert("a-rule-of-a-newer-file", "kim"),
                  {"metric": {"alertstate": "firing", "alertname": "HostDown", "host": "n1"}, "value": [0, "1"]}]  # fmt: skip
        self.assertEqual(person_alerts.collect(Prom(series)), [])
        self.assertEqual(
            [i["user"] for i in person_alerts.collect(Prom([TUNNEL, CONTAINER]), "lee")], ["lee"]
        )

    def test_a_gpu_process_in_no_job_and_refused_outbound_ssh_are_told_as_facts(self):
        """The two alerts whose cause is a person and whose metric named
        none. The fact is what runs and where; each card is told by its own key."""
        items = {i["rule"]: i for i in person_alerts.collect(Prom([GPU, SSH]))}
        self.assertEqual(person_alerts.fact(items["gpu-outside-job"]),
                         "Slurm 잡 밖 GPU 프로세스 `python` 실행 중 (`nvidia2`)")  # fmt: skip
        self.assertEqual(
            person_alerts.fact(items["outbound-connections"]), "외부 새 접속 빈도 초과, 새 접속 거부 중"
        )
        self.assertEqual(person_alerts.key(items["gpu-outside-job"]), "gpu-outside-job n3 kim python nvidia2")
        other = alert("gpu-outside-job", "kim", host="n3", process="python", device="nvidia3")
        self.assertNotEqual(person_alerts.key(person_alerts.collect(Prom([other]))[0]),
                            person_alerts.key(items["gpu-outside-job"]))  # fmt: skip
        self.assertTrue(
            person_alerts.dm_text(items["outbound-connections"]).startswith("`n2` 외부 새 접속 빈도 초과")
        )

    def test_a_login_process_the_kernel_killed_is_told_with_the_limit(self):
        """A login process killed at the person's memory limit is told by
        DM after it, with the limit of the host that killed it."""
        killed = alert("login-limits", "lee", host="login1", alertname="LoginProcessKilled", outcome="ended")
        limits = {person_alerts.LOGIN_MAX: [gauge(32 * 2**30, host="login1", user="lee")]}
        item = person_alerts.collect(Prom([killed], limits))[0]
        self.assertTrue(person_alerts.told(item))
        self.assertEqual(person_alerts.fact(item), "메모리 한도 32G 도달로 로그인 프로세스 자동 종료")
        bare = person_alerts.collect(Prom([killed]))[0]
        self.assertEqual(person_alerts.fact(bare), "메모리 한도 도달로 로그인 프로세스 자동 종료")
        # A standalone server limits everyone's logins together alone.
        everyone = {person_alerts.PEOPLE_MAX: [gauge(471 * 2**30, host="login1")]}
        item = person_alerts.collect(Prom([killed], everyone))[0]
        self.assertEqual(
            person_alerts.fact(item), "전체 사용자 메모리 한도 471G 도달로 로그인 프로세스 자동 종료"
        )

    def test_refused_outbound_ssh_states_the_limit_of_the_host_that_refuses(self):
        """ "빈도 초과" told no one how often. The limit is the one the
        host publishes (cluster_tools.egress_metrics); the bare words only without it."""

        class Named:
            def query(self, expr, at=None):
                return {
                    person_alerts.CONNECTION_LIMIT: [
                        {"metric": {"host": "n2", "per": "minute"}, "value": [0, "20"]},
                        {"metric": {"host": "n3", "per": "hour"}, "value": [0, "600"]},
                        {"metric": {"host": "n4", "per": "minute"}, "value": [0, "20"]},
                    ],
                    person_alerts.CONNECTION_BURST: [
                        {"metric": {"host": "n2"}, "value": [0, "30"]},
                        {"metric": {"host": "n3"}, "value": [0, "30"]},
                    ],
                }.get(expr, [SSH, alert("outbound-connections", "kim", host="n9")])

        items = {i["host"]: i for i in person_alerts.collect(Named())}
        self.assertEqual(
            person_alerts.dm_text(items["n2"]),
            "`n2` 외부 새 접속 거부 중 (같은 주소로 분당 20번 초과)",
        )
        self.assertEqual(person_alerts.dm_text(items["n9"]), "`n9` 외부 새 접속 빈도 초과, 새 접속 거부 중")
        self.assertEqual(
            person_alerts.key(items["n2"]),
            "outbound-connections n2 lee",
            "the figures are no part of the key",
        )
        self.assertEqual(person_alerts.limit("outbound-connections", Named()), "같은 주소로의 새 접속 빈도 제한",
                         "hosts that differ: no one figure")  # fmt: skip

        class Same(Named):
            def query(self, expr, at=None):
                return [r for r in super().query(expr) if r["metric"].get("host") == "n2"]

        self.assertEqual(
            person_alerts.limit("outbound-connections", Same()), "새 접속: 같은 주소로 분당 20번까지"
        )
        self.assertEqual(person_alerts.limit("outbound-connections"), "같은 주소로의 새 접속 빈도 제한")
        self.assertEqual(person_alerts.limit("tunnel", Same()), "금지")

    def test_every_rule_here_is_a_rule_with_a_notice_kind_and_this_enforcer(self):
        for rule_id in person_alerts.TEXTS:
            with self.subTest(rule=rule_id):
                self.assertEqual(
                    rules.BY_ID[rule_id].enforcer == "person_alerts", rule_id not in person_alerts.AFTER
                )
                self.assertIn(rule_id, notices.KINDS)
        self.assertEqual(
            sorted(r.id for r in rules.RULES if r.enforcer == "person_alerts"),
            sorted(set(person_alerts.TEXTS) - person_alerts.AFTER),
        )

    def test_the_rule_files_and_the_texts_name_the_same_rules(self):
        """An alert says it is a person's with user_rule (a label, or set in its
        expression): each names a rule with a text here, and each text has its alert, so
        neither a DM without an alert nor an alert whose DM is never sent can stay."""
        import re

        import yaml

        named = set()
        for path in tracked("roles/prometheus/files/rules"):
            for group in yaml.safe_load(path.read_text())["groups"]:
                for rule in group["rules"]:
                    named |= {(rule.get("labels") or {}).get("user_rule")} - {None}
                    named |= set(re.findall(r'"user_rule", "([a-z-]+)"', rule["expr"]))
        self.assertEqual(sorted(named), sorted(person_alerts.TEXTS))

    def test_each_line_reads_only_labels_its_alert_keeps(self):
        """A leftover still there was told as `` (an empty program): its alert summed the
        process label away, and the test of its line gave it one. Each person's alert is
        rendered here with only the labels its expression keeps (its first by clause, the
        labels it sets and its rule's), so a line naming a label the alert drops shows."""
        import re

        import yaml

        for path in tracked("roles/prometheus/files/rules"):
            for group in yaml.safe_load(path.read_text())["groups"]:
                for rule in group["rules"]:
                    static = dict(rule.get("labels") or {})
                    expr = rule.get("expr", "")
                    set_here = dict(re.findall(r'label_replace\([^"]*"([a-z_]+)", "([^"$]*)"', expr))
                    labels = {**static, **set_here}
                    by = re.search(r"\bby\s*\(([^)]*)\)", expr)
                    if "alert" not in rule or labels.get("user_rule") not in person_alerts.TEXTS or not by:
                        continue
                    labels.update({n.strip(): "x" for n in by.group(1).split(",")}, alertname=rule["alert"])
                    line = person_alerts.fact({"rule": labels["user_rule"], "labels": labels})
                    with self.subTest(alert=rule["alert"]):
                        self.assertNotIn("``", line)

    def test_the_administrators_alert_of_a_persons_names_it(self):
        """Asked who hears of a GPU process outside a job, one answer
        said the administrators with the person and the next said never; the rule files
        said a third thing in a comment (their own alert, once the card is in use). The
        pairing is the alert's person_alert annotation: it names a person's alert, is not
        class user itself (it would reach nobody), every alert that reads a person's
        alert firing carries it, and each with a condition of its own has its words."""
        import re

        import yaml

        alerts = [
            rule
            for path in tracked("roles/prometheus/files/rules")
            for group in yaml.safe_load(path.read_text())["groups"]
            for rule in group["rules"]
            if "alert" in rule
        ]
        persons = {
            r["alert"]
            for r in alerts
            if (r.get("labels") or {}).get("user_rule") or re.search(r'"user_rule", "[a-z-]+"', r["expr"])
        }
        paired = {
            r["alert"]: r["annotations"]["person_alert"] for r in alerts if "person_alert" in r["annotations"]
        }
        self.assertEqual(
            sorted(set(paired.values()) - persons), [], "each names an alert that names a person"
        )
        self.assertEqual(
            [
                r["alert"]
                for r in alerts
                if r["alert"] in paired and (r.get("labels") or {}).get("class") == "user"
            ],
            [],
            "an alert of class user reaches no administrator",
        )
        reading = {
            r["alert"]: name
            for r in alerts
            for name in re.findall(r'ALERTS\{[^}]*alertname="(\w+)"', r["expr"])
            if name in persons
        }
        self.assertEqual({a: paired.get(a) for a in reading}, reading, "one that reads it firing says so")
        self.assertEqual(sorted(set(paired) - set(reading)), sorted(person_alerts.ADMINS))
        self.assertEqual(
            paired,
            {
                "GpuBusyWithoutJob": "GpuProcessOutsideJob",
                "EgressConnectionsRejected": "EgressConnectionsUserRejected",
            },
        )


class Run(unittest.TestCase):
    CFG = dict(prometheus_url="", dm_log_channel="", slack_token="t", email_domain="", admin_channel="#admins",
               admin_mention="", user_map={"kim": "UKIM", "lee": "ULEE"},
               gpu_per_node="report", unrunnable="report")  # fmt: skip

    def run_alerts(self, series, state, now=NOW, fail=(), figures=None, records=None, **settings):
        sent = []

        class Slack(FakeDM):
            token = "t"

            def __init__(self, *_, **__):
                pass

            def post(self, channel, text, blocks=None, thread_ts=None, cls=None):
                sent.append((channel, text))
                return "ts"

            def dm(self, member, text, blocks=None, *, kind, login, **_):
                refuse_unlinked(member, kind, login)
                if login in fail:
                    raise RuntimeError("slack down")
                sent.append((member, kind, text.splitlines()[0]))

            def record(self, kind, login, text, blocks=None):
                if records is not None:
                    records.append((login, kind, text.splitlines()[0]))
                return "", ""

        cfg = dict(self.CFG, state_file=f"{state}/state.json", **settings)
        with (
            mock.patch.object(report, "Prometheus", lambda url: Prom(series, figures)),
            mock.patch.object(report, "Slack", Slack),
            mock.patch.object(report.time, "time", lambda: now),
        ):
            report.alerts(cfg, mock.Mock(dry_run=False, to=None))
        return sent

    def test_what_was_done_is_told_once_in_one_dm_per_person(self):
        """What was ended is told once while its alert stands, a run's
        together in one DM per person; an alert gone and back is a new action."""
        with tempfile.TemporaryDirectory() as d:
            first = self.run_alerts([ENDED, STOPPED], d)
            self.assertEqual(
                first,
                [("ULEE", "container-outside-slurm", "`n2` Slurm 잡 밖 Docker 컨테이너 `web` 자동 삭제"),
                 ("UKIM", "tunnel", "`n1` 터널 프로그램 `ngrok` 자동 종료")],
            )  # fmt: skip
            self.assertEqual(self.run_alerts([ENDED, STOPPED], d, NOW + 300), [], "five minutes on")
            self.assertEqual(
                self.run_alerts([ENDED, STOPPED], d, NOW + HOUR), [], "never again while it stands"
            )
            self.run_alerts([], d, NOW + HOUR + 300)
            again = self.run_alerts([ENDED], d, NOW + HOUR + 600)
            self.assertEqual([k for _, k, _ in again], ["tunnel"], "ended again: a new action")
            other = alert("tunnel", "kim", alertname="EgressTunnelEnded", process="frpc", outcome="ended")
            gpu = alert(
                "gpu-outside-job", "kim", host="n3", process="python", device="nvidia2", outcome="ended"
            )
            both = self.run_alerts([other, gpu], d, NOW + HOUR + 900)
            self.assertEqual([(m, k) for m, k, _ in both], [("UKIM", "alerts")], "one DM, two rules")

    def test_what_still_runs_is_the_administrators_record_alone(self):
        """A DM only of what was done. A thing that still runs (on
        report, or an end that failed) is written to the record of notices once while
        it fires, and its person is sent nothing; a refusal while it fires is told."""
        records = []
        with tempfile.TemporaryDirectory() as d:
            sent = self.run_alerts([TUNNEL, CONTAINER, SSH], d, records=records)
            self.assertEqual(
                sent, [("ULEE", "outbound-connections", "`n2` 외부 새 접속 빈도 초과, 새 접속 거부 중")]
            )
            self.assertEqual(records, [("lee", "container-outside-slurm", "`n2` Slurm 잡 밖 Docker 컨테이너 실행 중"),
                                       ("kim", "tunnel", "`n1` 터널 프로그램 `ngrok` 실행 중")])  # fmt: skip
            again = []
            self.run_alerts([TUNNEL, CONTAINER, SSH], d, NOW + 2 * HOUR, records=again)
            self.assertEqual(again, [], "recorded once while it fires")

    def test_a_job_outside_the_gpu_counts_is_cancelled_once_and_its_person_told(self):
        """Told only until then. One job on two nodes is one cancel and
        one DM; its alert stands for minutes after, and is not told again."""
        off = [alert("gpu-per-node", "kim", host=n, node=n, job_id="77") for n in ("n4", "n5")]
        figures = {person_alerts.JOB_NODE_GPUS: [gauge(3, job_id="77", node=n) for n in ("n4", "n5")],
                   person_alerts.COUNTS_MASK: [gauge(2**1 + 2**2)]}  # fmt: skip
        done = []

        def cancel(job, rule, failures, run, label=None, user=None, **_):
            done.append((job, rule, user))
            return True

        with tempfile.TemporaryDirectory() as d, mock.patch.object(report.ladder, "cancel", cancel), \
                self.slurm(Controller()):  # fmt: skip
            self.run_alerts([], d, NOW - 300, gpu_per_node="enforce")  # the first on enforce only says it
            told = self.run_alerts(off, d, figures=figures, gpu_per_node="enforce")
            self.assertEqual(done, [("77", "gpu-per-node", "kim")])
            self.assertEqual(told, [("UKIM", "gpu-per-node", "`n4` 잡 `77` 자동 취소: GPU 3장 할당")])
            self.assertEqual(self.run_alerts(off, d, NOW + 300, figures=figures, gpu_per_node="enforce"), [])
            self.assertEqual(len(done), 1)
            cfg = dict(self.CFG, state_file=f"{d}/state.json")
            self.assertEqual(report.rule_cancelled(cfg, {}), [{"user": "kim", "label": "77", "gpus": []}],
                             "the hour's record names it")  # fmt: skip

    # What Slurm is on a day like any other: slurmctld up for long, one node in diagnosis.
    CTLD = {
        "config": "BOOT_TIME               = 2026-11-01T00:00:00\n",
        "nodes": [{"name": n} for n in ("n1", "n2", "n3")],
        "reservations": [{"name": "diag-n1", "node_list": "n1", "start_time": value(1), "end_time": value(0),
                          "flags": ["MAINT", "SPEC_NODES"]}],
        # As the tools read them: gpu's CPU jobs have a twin of 12 CPUs (slurm._one_pool).
        "partitions": [{"name": n, "qos": {"allowed": q}, "maximums": {"cpu_jobs_per_node": most} if most else {},
                        "nodes": {"total": 2}}
                       for n, q, most in (("cpu", "", 0), ("gpu", "ALL", 12), ("big", "low,normal", 0),
                                          ("other", "high", 0), ("guests", "", 0))],
    }  # fmt: skip
    POLICY = {"cpu_partitions": "cpu,gpu,other,guests", "gpu_partitions": {"a10": ["gpu", "big"]},
              "partition_access": {"guests": {"lee": ""}}, "named_partitions": []}  # fmt: skip
    CHANGED = NOW - 5 * HOUR  # when slurm.conf or the submit policy was last written
    NEVER = {"state_reason": "BadConstraints", "priority": value(0), "user_name": "kim",
             "submit_time": value(int(CHANGED) + 60), "restart_cnt": value(0)}  # fmt: skip

    @contextlib.contextmanager
    def slurm(self, ctld, **state):
        """Slurm as CTLD's jobs and STATE over CTLD; what the runs say in the journal."""
        state, said = {**self.CTLD, **state}, []

        def run(*cmd):
            return state["config"] if cmd == ("scontrol", "show", "config") else ctld(*cmd)

        def load(kind):
            if isinstance(state[kind], Exception):
                raise state[kind]
            return {kind: state[kind]}

        with mock.patch.object(report, "run", run), mock.patch.object(report, "load", load), \
                mock.patch.object(report, "policy_since", lambda: self.CHANGED), \
                mock.patch.object(report, "site_info", lambda: {"submit_policy": self.POLICY}), \
                mock.patch.object(report, "journal", said.append):  # fmt: skip
            yield said

    def test_a_job_slurm_judged_never_to_run_is_judged_anew_then_cancelled_and_nobody_sent_a_dm(self):
        """The administrators' record has the cancel once; its person gets no DM
        (person_alerts.QUIET), the cancel included. On report nothing is done."""
        ctld, records = Controller(record(88, "PENDING", **self.NEVER)), []
        waits = [alert("unrunnable-job", "kim", host="ctl", job_id="88")]

        def run_(minutes, **settings):
            self.assertEqual(self.run_alerts(waits, d, NOW + minutes * 60, records=records, **settings), [])
            return ctld.jobs[0]["job_state"], ctld.jobs[0]["state_reason"], len(records)

        on = {"unrunnable": "enforce"}
        with tempfile.TemporaryDirectory() as d, self.slurm(ctld) as said:
            on["rejudged_textfile"] = f"{d}/r.prom"
            self.assertEqual(run_(0), (["PENDING"], "BadConstraints", 1), "on report: recorded")
            self.assertEqual(ctld.calls, [])
            self.assertEqual(
                run_(5, **on), (["PENDING"], "BadConstraints", 1), "the first on enforce says it"
            )
            self.assertEqual(said.pop(), "would cancel job 88 of kim (unrunnable-job) on ctl: "
                                         "the rule is on enforce since this run, the next one cancels")  # fmt: skip
            self.assertEqual(ctld.calls, [])
            self.assertEqual(run_(10, **on), (["PENDING"], "None", 1), "Slurm judges it anew")
            self.assertEqual(said.pop(), "asked Slurm to judge job 88 of kim anew (unrunnable-job)")
            ctld.jobs[0].update(self.NEVER)
            self.assertEqual(run_(15, **on), (["PENDING"], "BadConstraints", 1), "not before ten minutes")
            self.assertEqual(run_(20, **on), (["CANCELLED"], "BadConstraints", 2), "it judged the same")
            self.assertEqual(ctld.marked(), [88])
            self.assertEqual(records, [("kim", "unrunnable-job", "`ctl` 잡 `88` 대기 중"),
                                       ("kim", "unrunnable-job", "`ctl` 잡 `88` 자동 취소")])  # fmt: skip
            self.assertEqual(
                run_(25, **on), (["CANCELLED"], "BadConstraints", 2), "cancelled and recorded once"
            )
            self.assertIn("slurm_usage_report_jobs_rejudged_total{} 0\n", Path(f"{d}/r.prom").read_text())
            cfg = dict(self.CFG, state_file=f"{d}/state.json")
            self.assertEqual(report.rule_cancelled(cfg, {}), [], "not in the hourly status record")

    def test_a_waiting_job_on_a_renamed_qos_is_moved_and_its_person_not_told(self):
        """2026-12-27: `long` became `low`; a job preempted on it came back to wait there, and a
        loop somebody had to remember moved them. scontrol refuses an array as squeue writes
        it, with the most of it that may run at once (366724_[86-92%9])."""
        array = {"array": 366724, "tasks": "86-92%9"}
        cpu = {"partition": "cpu", "tres_req_str": "cpu=7,mem=1G,node=1", "licenses": "", "cpus": value(7), "cpus_per_task": value(7)}  # fmt: skip
        jobs = [
            record(1, "PENDING", **{**cpu, **array, "qos": "long"}),
            record(2, "PENDING", **{**cpu, "qos": "medium", "licenses": "matlab:1"}),
            record(3, "PENDING", **{**cpu, "qos": "medium", "licenses": "cpu:8"}),
            record(4, "RUNNING", **{**cpu, "qos": "long"}),
            record(5, "PENDING", **{**cpu, "qos": "long", "partition": "gpu"}),
            record(6, "PENDING", **{**cpu, "qos": "long", "partition": "gpu", "tres_req_str": "cpu=7,gres/gpu=1"}),
        ]  # fmt: skip
        policy = {"cpu_partitions": "cpu", "cpu_job_license": "cpu"}
        config = {"SelectTypeParameters": ["CR_CORE_MEMORY", "CR_ONE_TASK_PER_CORE"]}
        replies = {
            "jobs_detail": {"jobs": jobs},
            "config": {"slurm_conf": config},
            "nodes": {"nodes": [{"partitions": ["cpu", "gpu"], "threads": 2}]},
        }
        for renamed, moved in (({"long": "low"}, 4), ({}, 0)):
            calls, said = [], []

            def run(*cmd, calls=calls):
                calls.append(" ".join(cmd[2:]))
                if "JobId=5" in cmd:
                    raise report.slurm.Failed("scontrol: it runs now")

            with self.subTest(renamed=renamed), tempfile.TemporaryDirectory() as d, \
                    mock.patch.object(report.quota, "site_config", lambda r=renamed: {"qos_renamed": r}), \
                    mock.patch.object(report, "site_info", lambda: {"submit_policy": policy}), \
                    mock.patch.object(report, "load", replies.__getitem__), \
                    mock.patch.object(report, "run", run), mock.patch.object(report, "journal", said.append):  # fmt: skip
                self.assertEqual(self.run_alerts([], d), [])
                self.assertEqual(
                    calls,
                    ["JobId=366724_[86-92] QOS=low Licenses=cpu:8", "JobId=2 Licenses=matlab:1,cpu:8",
                     "JobId=5 QOS=low", "JobId=6 QOS=low"][:moved],
                )  # fmt: skip
                self.assertEqual(len(said), moved)
                if moved:
                    self.assertEqual(
                        said[2], "job 5 of user20 was not moved to its QoS's new name: scontrol: it runs now"
                    )

    def test_a_job_a_change_left_behind_is_offered_elsewhere_and_its_person_told(self):
        """2026-12-26: a job that could run until the cluster changed was cancelled without a word
        to its owner. It is offered to its other partitions first, ten minutes each."""
        old = {
            **self.NEVER,
            "submit_time": value(int(self.CHANGED) - 60),
            "qos": "normal",
            "partition": "gpu",
        }
        waits = [alert("unrunnable-job", "kim", host="ctl", job_id="88")]
        cpu = {"tres_req_str": "cpu=20,mem=80G,node=1,billing=20"}
        gpu = {"tres_req_str": "cpu=1,mem=4G,node=1,billing=1,gres/gpu=2,gres/gpu:a10=2"}
        for what, job, offers in (
            # Its twin, the CPU partition that takes its QoS, and last the GPU partition itself.
            ("a CPU job", cpu, ["cpu", "gpu"]),
            ("one its twin would hold", {"tres_req_str": "cpu=12,mem=80G,node=1"}, ["gpu.cpu,cpu", "gpu"]),
            ("a GPU job", gpu, ["gpu,big"]),
            ("one that was requeued since", {**cpu, "submit_time": value(int(NOW)), "restart_cnt": value(1)},
             ["cpu", "gpu"]),
            ("one of a partition named alone", {**cpu, "partition": "guests"}, []),
        ):  # fmt: skip
            ctld, records = Controller(record(88, "PENDING", **{**old, **job})), []
            with self.subTest(what=what), tempfile.TemporaryDirectory() as d, self.slurm(ctld) as said:
                self.on(d)
                told, minutes = [], 0
                for step in range(len(offers) + 1):
                    told += self.run_alerts(
                        waits, d, NOW + minutes * 60, records=records, unrunnable="enforce"
                    )
                    self.assertEqual((told, ctld.cancelled()), ([], []))
                    ctld.jobs[0].update(state_reason="BadConstraints", priority=value(0))
                    minutes += 10
                told += self.run_alerts(waits, d, NOW + minutes * 60, records=records, unrunnable="enforce")
                self.assertEqual(ctld.cancelled(), [88])
                self.assertEqual([c[3] for c in ctld.calls if c[:2] == ("scontrol", "update")][1:],
                                 [f"Partition={to}" for to in offers])  # fmt: skip
                self.assertEqual(told, [("UKIM", "unrunnable-job", "`ctl` 잡 `88` 자동 취소, 제출 후 클러스터 설정이 "
                                         "바뀌어 실행 불가, 다시 제출 필요")])  # fmt: skip
                self.assertEqual(
                    len([s for s in said if s.startswith("offered job 88 of kim to ")]), len(offers)
                )
                self.assertEqual(self.run_alerts(waits, d, NOW + 3 * HOUR, unrunnable="enforce"), [], "once")

    def test_a_job_over_a_limit_that_fell_is_moved_at_once_or_cancelled(self):
        """Slurm does not judge it (measured, both releases): it says PartitionCpuLimit, or on
        26.05 PartitionConfig, and tries it for ever. Asked to judge it anew 26.05 refuses."""
        for reason in ("PartitionCpuLimit", "PartitionConfig"):
            old = {**self.NEVER, "state_reason": reason, "priority": value(10), "qos": "normal", "partition": "gpu",
                   "submit_time": value(int(self.CHANGED) - 60), "tres_req_str": "cpu=20,mem=80G,node=1"}  # fmt: skip
            waits, ctld = (
                [alert("unrunnable-job", "kim", host="ctl", job_id="88")],
                Controller(record(88, "PENDING", **old)),
            )
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as d, self.slurm(ctld):
                self.on(d)
                self.assertEqual(self.run_alerts(waits, d, unrunnable="enforce"), [])
                self.assertEqual(ctld.jobs[0]["partition"], "cpu", "its twin holds 12")
                ctld.jobs[0].update(partition="gpu")  # Slurm would not have it there
                self.assertEqual(self.run_alerts(waits, d, NOW + 600, unrunnable="enforce"), [])
                self.assertEqual(ctld.jobs[0]["partition"], "gpu", "its own nodes hold it")
                told = self.run_alerts(waits, d, NOW + 1200, unrunnable="enforce")
                self.assertEqual((ctld.cancelled(), [k for _, k, _ in told]), ([88], ["unrunnable-job"]))
                self.assertEqual([c[3] for c in ctld.calls if c[:2] == ("scontrol", "update")],
                                 ["Partition=cpu", "Partition=gpu"], "never asked to be judged")  # fmt: skip

    def test_a_job_left_behind_that_runs_elsewhere_is_told_nobody(self):
        old = {**self.NEVER, "submit_time": value(int(self.CHANGED) - 60), "qos": "normal", "partition": "gpu",
               "tres_req_str": "cpu=20,mem=80G,node=1,billing=20"}  # fmt: skip
        waits, ctld = (
            [alert("unrunnable-job", "kim", host="ctl", job_id="88")],
            Controller(record(88, "PENDING", **old)),
        )
        with tempfile.TemporaryDirectory() as d, self.slurm(ctld):
            self.on(d)
            self.assertEqual(self.run_alerts(waits, d, unrunnable="enforce"), [])
            ctld.jobs[0].update(state_reason="BadConstraints", priority=value(0))
            self.assertEqual(self.run_alerts(waits, d, NOW + 600, unrunnable="enforce"), [])
            self.assertEqual(ctld.jobs[0]["partition"], "cpu")
            ctld.jobs[0].update(job_state=["RUNNING"])
            self.assertEqual(self.run_alerts(waits, d, NOW + 1200, unrunnable="enforce"), [])
        self.assertEqual(ctld.cancelled(), [])

    def test_where_nobody_knows_when_the_cluster_changed_the_person_is_told(self):
        waits, ctld = (
            [alert("unrunnable-job", "kim", host="ctl", job_id="88")],
            Controller(record(88, "PENDING", **self.NEVER)),
        )
        with (
            tempfile.TemporaryDirectory() as d,
            self.slurm(ctld),
            mock.patch.object(report, "policy_since", lambda: 0),
        ):
            self.on(d, asked={"88": {"t": NOW - 600, "user": "kim", "host": "ctl", "left": True, "to": []}})
            self.assertEqual(
                [k for _, k, _ in self.run_alerts(waits, d, unrunnable="enforce")], ["unrunnable-job"]
            )

    def asked(self, ctld, after, items=None, minutes=10, cancelled=None, **state):
        """(what is told, STATE's asked, failures, the journal) MINUTES after Slurm was asked to
        judge job 88 anew, which did AFTER to CTLD."""
        items = items or [
            {"rule": "unrunnable-job", "user": "kim", "host": "ctl", "labels": {"job_id": "88"}}
        ]
        kept, failures = {"enforced": {"unrunnable": 1, "gpu_per_node": 1}}, []
        cfg = {
            "unrunnable": "enforce",
            "gpu_per_node": "enforce",
            "prometheus_url": "",
            "rejudged_textfile": self.file,
        }
        with self.slurm(ctld) as said:
            self.assertEqual(report.cancel_jobs(items, cfg, kept, NOW, failures), [])
            self.assertEqual((sorted(kept["asked"]), len(said)), (["88"], 1))
        after(ctld)
        with self.slurm(ctld, **state) as said:
            told = report.cancel_jobs(items, cfg, kept, NOW + minutes * 60, failures)
        return len(told), sorted(kept["asked"]), failures, said

    def test_the_rules_on_enforce_are_kept_in_one_order(self):
        """A set's order is another in every run: the same state gave another file each time."""
        self.assertEqual(set(report.JOB_CANCELS.values()), {"gpu_per_node", "unrunnable"})
        kept = {}
        report.cancel_jobs([], {"unrunnable": "enforce", "gpu_per_node": "enforce"}, kept, NOW, [])
        self.assertEqual(list(kept["enforced"]), ["gpu_per_node", "unrunnable"])

    def test_a_job_slurm_takes_back_goes_on_and_is_counted(self):
        """A slurm.conf wrong for a moment leaves a good job at priority 0 for good."""
        with tempfile.TemporaryDirectory() as d:
            self.file = f"{d}/r.prom"

            def count():
                return Path(self.file).read_text().split()[-1]

            for what, after, counted in (
                ("waiting for its turn", lambda c: None, "1"),
                ("running", lambda c: c.jobs[0].update(job_state=["RUNNING"]), "2"),
                ("held by its owner", lambda c: c.jobs[0].update(state_reason="JobHeldUser", priority=value(0)), "3"),
                ("held by an administrator", lambda c: c.jobs[0].update(state_reason="JobHeldAdmin", priority=value(0)), "4"),
                ("cancelled by its owner", lambda c: c.jobs[0].update(job_state=["CANCELLED"]), "4"),
                ("forgotten", lambda c: c.jobs.clear(), "4"),
            ):  # fmt: skip
                with self.subTest(what=what):
                    ctld = Controller(record(88, "PENDING", **self.NEVER))
                    items = [
                        {"rule": "unrunnable-job", "user": "kim", "host": "ctl", "labels": {"job_id": "88"}}
                    ]
                    told, asked, failures, said = self.asked(ctld, after, items)
                    self.assertEqual((told, asked, failures, said), (0, [], [], []))
                    self.assertNotIn("scancel", [c[0] for c in ctld.calls])
                    self.assertEqual(count(), counted)

    def test_what_holds_a_cancel_back(self):
        """A window's reservation, a slurmctld started within the hour, and what cannot be read."""
        self.file = ""
        booted = report.datetime.fromtimestamp(NOW - 2000).isoformat(timespec="seconds")
        window = {"name": "w", "node_list": "n[2-3]", "start_time": value(1), "end_time": value(int(NOW + 9999)),
                  "flags": ["MAINT", "IGNORE_JOBS"]}  # fmt: skip
        never = lambda c: c.jobs[0].update(self.NEVER)  # noqa: E731
        for state, why in (
            ({"config": f"BOOT_TIME   = {booted}\n"}, "slurmctld started less than an hour ago"),
            ({"config": ""}, "nobody knows when slurmctld started"),
            ({"config": "BOOT_TIME = soon\n"}, "Slurm was not read: Invalid isoformat string: 'soon'"),
            ({"reservations": [window]}, "the reservation w is on"),
            ({"reservations": [dict(window, node_list="n[1-3]", flags=[])]}, "the reservation w is on"),
            ({"reservations": slurm.Failed("no answer")}, "Slurm was not read: no answer"),
        ):
            with self.subTest(why=why, state=state):
                ctld = Controller(record(88, "PENDING", **self.NEVER))
                told, asked, failures, said = self.asked(ctld, never, **state)
                self.assertEqual((told, asked, failures), (0, ["88"], []))
                self.assertEqual(said, [f"no job is cancelled for an alert now: {why}"])
                self.assertNotIn("scancel", [c[0] for c in ctld.calls])
        for state in (
            {"reservations": [dict(window, start_time=value(int(NOW + 9000)))]},
            {"reservations": [dict(window, end_time=value(int(NOW)))]},
            {"reservations": [dict(window, flags=[])]},
            {"reservations": []},
        ):
            with self.subTest(state=state):
                ctld = Controller(record(88, "PENDING", **self.NEVER))
                self.assertEqual(self.asked(ctld, never, **state)[:3], (1, [], []))
                self.assertEqual(ctld.cancelled(), [88])

    def test_asked_too_long_ago_it_is_asked_again(self):
        self.file, ctld = "", Controller(record(88, "PENDING", **self.NEVER))
        told, asked, failures, said = self.asked(ctld, lambda c: c.jobs[0].update(self.NEVER), minutes=121)
        self.assertEqual((told, asked, failures), (0, ["88"], []))
        self.assertEqual(said, ["asked Slurm to judge job 88 of kim anew (unrunnable-job)"])

    def test_the_cancel_reaches_the_job_the_alert_names(self):
        """Through Slurm's own forms, not a stand-in for the cancel: a series names an array's
        task ARRAY_TASK and those not started ARRAY_[TASKS] (slurm.job_label)."""
        self.file = ""
        tasks = record(100, "PENDING", array=100, tasks="1-9%2", **self.NEVER)
        ctld = Controller(tasks, record(101, "RUNNING", array=100, task=0, user_name="kim"),
                          record(103, "RUNNING", array=100, task=3, user_name="kim"),
                          record(88, "PENDING", **self.NEVER))  # fmt: skip
        items = [{"rule": rule, "user": "kim", "host": "n", "labels": {"job_id": job}}
                 for rule, job in (("unrunnable-job", "100_[1-9%2]"), ("gpu-per-node", "100_3"))]  # fmt: skip
        cfg = {"unrunnable": "enforce", "gpu_per_node": "enforce", "prometheus_url": ""}
        kept, failures = {"enforced": {"unrunnable": 1, "gpu_per_node": 1}}, []
        with self.slurm(ctld), mock.patch.object(report.person_alerts, "limit", lambda *_: None):
            told = report.cancel_jobs(items, cfg, kept, NOW, failures)
            self.assertEqual(([i["labels"]["job_id"] for i in told], ctld.cancelled()), (["100_3"], [103]))
            tasks.update(self.NEVER)
            told = report.cancel_jobs(items, cfg, kept, NOW + 600, failures)
            self.assertEqual([i["labels"]["job_id"] for i in told], ["100_[1-9%2]"])
        self.assertEqual((ctld.cancelled(), ctld.marked(), failures), ([100, 103], [100, 103], []))

    HOG = [alert("gpu-per-node", "kim", host="n4", node="n4", job_id="77")]
    NO_JOB = [alert("unrunnable-job", "kim", host="ctl", job_id="88")]

    def stopped(self, d, series, ctld, now=NOW, at=None, limit=lambda *_: None, sacct=()):
        """(DMs, records, whether it ended, failures) of a run against CTLD that is killed AT: "the
        scancel", before it is asked; "the answer", once it is done; "the notice", while Slack
        is told."""
        told, noted = [], []

        def run(*cmd):
            if cmd == ("scontrol", "show", "config"):
                return self.CTLD["config"]
            if cmd[0] == "sacct":
                return json.dumps({"jobs": list(sacct)})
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
                if at == "the notice":
                    raise KeyboardInterrupt

            def record(self, kind, login, text, blocks=None):
                noted.append(text)
                if at == "the notice":
                    raise KeyboardInterrupt

        cfg = dict(self.CFG, state_file=f"{d}/state.json", unrunnable="enforce", gpu_per_node="enforce")
        with mock.patch.object(report, "Prometheus", lambda url: Prom(series, None)), \
                mock.patch.object(report, "Slack", Slack), mock.patch.object(report.time, "time", lambda: now), \
                mock.patch.object(report, "run", run), mock.patch.object(report, "load", lambda kind: {kind: self.CTLD[kind]}), \
                mock.patch.object(report.person_alerts, "limit", limit), mock.patch("sys.stderr"):  # fmt: skip
            try:
                report.alerts(cfg, mock.Mock(dry_run=False, to=None))
            except KeyboardInterrupt:
                return told, noted, False, ""
            except RuntimeError as e:
                return told, noted, True, str(e)
        return told, noted, True, ""

    def on(self, d, **more):
        """A state in which both rules were on enforce before."""
        Path(d, "alerts.json").write_text(
            json.dumps({"enforced": {"unrunnable": 1, "gpu_per_node": 1}, **more})
        )

    def test_a_cancel_whose_run_was_killed_is_told_by_the_next_and_once(self):
        """The mark holds the job's own end notice back: without this nobody ever said it. A job
        that never ran is told to nobody: the administrators' record has it, as ever."""
        asked = {"asked": {"88": {"t": NOW - 600, "user": "kim", "host": "ctl"}}}
        for at in ("the answer", "the scancel", "the notice"):
            for series, job, state in ((self.HOG, 77, {}), (self.NO_JOB, 88, asked)):
                with self.subTest(at=at, job=job), tempfile.TemporaryDirectory() as d:
                    never = self.NEVER if job == 88 else {"user_name": "kim"}
                    ctld = Controller(record(job, "PENDING" if job == 88 else "RUNNING", **never))
                    self.on(d, **state)
                    told, noted, ended, _ = self.stopped(d, series, ctld, at=at)
                    self.assertEqual((ended, len(told) + len(noted)), (False, int(at == "the notice")))
                    self.assertEqual(ctld.cancelled(), [] if at == "the scancel" else [job])
                    ctld.jobs = [
                        j for j in ctld.jobs if at != "the scancel"
                    ]  # one never asked has ended since
                    later = self.stopped(d, [], ctld, NOW + 300)
                    said = (
                        ["`ctl` 잡 `88` 자동 취소" if job == 88 else "`n4` 잡 `77` 자동 취소: GPU 할당"]
                        if at == "the answer"
                        else []
                    )
                    self.assertEqual(later, (*((said, []) if job == 77 else ([], said)), True, ""))
                    saved = json.loads(Path(d, "alerts.json").read_text())
                    self.assertEqual(
                        (saved["begun"], sorted(saved["cancelled"])),
                        ({}, [str(job)] if at != "the scancel" else []),
                    )
                    self.assertEqual(self.stopped(d, [], ctld, NOW + 600)[:3], ([], [], True), "told once")

    def test_a_run_that_is_stopped_tells_nobody_again_and_the_rest_next(self):
        """Everybody left the record of the cancels, and nobody was in that of those told,
        before the first DM: a run stopped after it told some again and others never."""
        begun = {n: {"t": NOW - 60, "user": user, "rule": "gpu-per-node", "label": n, "said": f"to {user}", "key": f"k{n}",
                     "went": True} for n, user in (("1", "kim"), ("2", "lee"), ("3", "park"))}  # fmt: skip
        ended = [alert("tunnel", user, alertname="EgressTunnelEnded", process="ngrok", outcome="ended")
                 for user in ("kim", "lee", "park")]  # fmt: skip
        people = {"user_map": {"kim": "UKIM", "lee": "ULEE", "park": "UPARK"}}
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(self.CFG, people):
            self.on(d, begun=begun)
            with stopped_at("lee"):
                self.stopped(d, ended, Controller())
            saved = json.loads(Path(d, "alerts.json").read_text())
            self.assertEqual((sorted(saved["begun"]), len(saved["told"])), (["2", "3"], 2))
            told, *_ = self.stopped(d, ended, Controller(), NOW + 300)
            self.assertEqual([("to lee" in t, "to park" in t, t.count("ngrok")) for t in told],
                             [(True, False, 1), (False, True, 1)])  # fmt: skip
            self.assertEqual(self.stopped(d, ended, Controller(), NOW + 600)[0], [], "told once")

    def test_a_cancel_nobody_can_tell_the_outcome_of_is_told_once_it_is_known(self):
        """Its alert was written into the administrators' record meanwhile, which took it for told:
        the owner of a job that had gone never heard of it."""
        ctld, silent = Controller(record(77, "RUNNING", user_name="kim")), []

        def slurm_of(*cmd):
            if silent and "jobs" in cmd:
                raise slurm.Failed("timed out")
            if cmd[0] == "scancel":
                silent.append(True)
            return ctld(*cmd)

        with tempfile.TemporaryDirectory() as d:
            self.on(d)
            told, noted, _, why = self.stopped(d, self.HOG, slurm_of)
            self.assertEqual((told, len(noted), "timed out" in why), ([], 1, True))
            self.assertEqual(list(json.loads(Path(d, "alerts.json").read_text())["begun"]), ["77"])
            silent.clear()
            told, *_ = self.stopped(d, [], ctld, NOW + 300)
            self.assertEqual(told, ["`n4` 잡 `77` 자동 취소: GPU 할당"])
            self.assertEqual(self.stopped(d, [], ctld, NOW + 600)[0], [], "told once")

    def test_one_slurm_forgot_is_looked_up_in_its_accounting(self):
        """Also the tasks not started, whose list a cancel empties."""
        for name, label, note, went in (
            ("77", {"job_id": 77}, "gpu-per-node", True), ("77", {"job_id": 77}, "gpu-idle", False), ("100_3", {"job_id": 103, "task": 3}, "gpu-per-node", True),
            ("100_3", {"job_id": 104, "task": 4}, "gpu-per-node", False), ("100_[1-9%2]", {"job_id": 100}, "gpu-per-node", True),
        ):  # fmt: skip
            with self.subTest(name=name, note=note, label=label), tempfile.TemporaryDirectory() as d:
                array = {"job_id": 100 if "task" in label else 0, "task_id": value(label.get("task"))}
                job = {**dict.fromkeys(slurm.FIELDS["accounting"]), "job_id": label["job_id"], "array": array, "time": {},
                       "state": {"current": ["CANCELLED"]}, "comment": {"administrator": f"cluster-rule-cancel {note}"}}  # fmt: skip
                self.on(
                    d,
                    begun={
                        name: {
                            "t": NOW - 60,
                            "user": "kim",
                            "rule": "gpu-per-node",
                            "label": name,
                            "said": "x",
                            "key": "k",
                        }
                    },
                )
                told, *_ = self.stopped(d, [], Controller(), sacct=[job])
                self.assertEqual(told, ["x"] if went else [])

    def test_a_level_prometheus_does_not_give_holds_no_cancel_back_and_ends_no_run_after_one(self):
        """Asked for after the cancel, it ended the run with the job gone, nobody told and
        nothing written."""

        def silent(*_):
            raise RuntimeError("away")

        ctld = Controller(record(77, "RUNNING", user_name="kim"))
        with tempfile.TemporaryDirectory() as d:
            self.on(d)
            told, _, ended, why = self.stopped(d, self.HOG, ctld, limit=silent)
            self.assertEqual(
                (ctld.cancelled(), told, ended), ([77], ["`n4` 잡 `77` 자동 취소: GPU 할당"], True)
            )
            self.assertEqual(why, "the level of gpu-per-node: away")
            self.assertIn("77", json.loads(Path(d, "alerts.json").read_text())["cancelled"])

    def test_a_job_that_had_ended_is_not_told_and_one_that_could_not_be_cancelled_is(self):
        off = [alert("gpu-per-node", "kim", host="n4", node="n4", job_id="77")]

        def fails(job, rule, failures, run, label=None, user=None, **_):
            failures.append("scancel 77: no answer")
            return False

        with tempfile.TemporaryDirectory() as d, self.slurm(Controller()):
            self.run_alerts([], d, NOW - 300, gpu_per_node="enforce")
            with mock.patch.object(report.ladder, "cancel", lambda *_, **__: False):
                self.assertEqual(self.run_alerts(off, d, gpu_per_node="enforce"), [])
            with (
                mock.patch.object(report.ladder, "cancel", fails),
                self.assertRaisesRegex(RuntimeError, "no answer"),
            ):
                self.run_alerts(off, d, gpu_per_node="enforce")
            told = json.loads(Path(d, "alerts.json").read_text())["told"]
            self.assertEqual(
                list(told), ["gpu-per-node n4 kim 77"], "it still runs: recorded, nobody sent a DM"
            )

    def test_a_record_of_a_retired_kind_is_dropped_and_stops_no_one(self):
        """2026-12-07: the rules on open ports and login-node containers went, and their
        notices stay in the record of the run that told them; a kind with no tier must
        not fail the run for everyone."""
        with tempfile.TemporaryDirectory() as d:
            Path(d, "alerts.json").write_text(json.dumps({"users": {}, "told": {
                "exposed-port n1 kim python 0.0.0.0 8888 tcp": NOW - 60, "tunnel n1 kim ngrok ended": NOW - 60}}))  # fmt: skip
            self.assertEqual(
                [k for _, k, _ in self.run_alerts([ENDED, STOPPED], d)], ["container-outside-slurm"]
            )
            told = json.loads(Path(d, "alerts.json").read_text())["told"]
            self.assertEqual(
                sorted(told), ["container-outside-slurm n2 lee web ended", "tunnel n1 kim ngrok ended"]
            )

    def test_a_second_tunnel_program_is_a_notice_of_its_own(self):
        with tempfile.TemporaryDirectory() as d:
            self.run_alerts([ENDED], d)
            other = alert("tunnel", "kim", alertname="EgressTunnelEnded", process="frpc", outcome="ended")
            self.assertEqual([t for _, _, t in self.run_alerts([ENDED, other], d, NOW + 300)],
                             ["`n1` 터널 프로그램 `frpc` 자동 종료"])  # fmt: skip

    def test_a_failed_dm_is_tried_again_and_does_not_stop_the_others(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(RuntimeError, "notifying kim"):
                self.run_alerts([ENDED, STOPPED], d, fail=("kim",))
            again = self.run_alerts([ENDED, STOPPED], d, NOW + 300)
            self.assertEqual([k for _, k, _ in again], ["tunnel"], "lee was told, kim is told now")

    def test_a_person_not_linked_to_slack_is_not_recorded_as_told(self):
        """Told is a DM Slack confirmed. One for a person with no Slack
        member reached no one: not recorded, and the run does not fail for it (the sender
        counts it for SlackDmUnlinked)."""
        zed = alert("tunnel", "zed", alertname="EgressTunnelEnded", process="ngrok", outcome="ended")
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual([m for m, _, _ in self.run_alerts([ENDED, zed], d)], ["UKIM"])
            told = json.loads(Path(d, "alerts.json").read_text())["told"]
            self.assertEqual([k for k in told if "zed" in k], [], "zed was told nothing")

    def test_a_preview_tells_and_records_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = dict(self.CFG, state_file=f"{d}/state.json")
            with (
                mock.patch.object(report, "Prometheus", lambda url: Prom([TUNNEL])),
                mock.patch.object(report, "client", lambda cfg, args: mock.Mock()),
                mock.patch.object(report, "to_channel") as to,
            ):
                report.alerts(cfg, mock.Mock(dry_run=False, to="#x"))
            self.assertEqual(to.call_count, 1)
            self.assertFalse(Path(d, "alerts.json").exists())


if __name__ == "__main__":
    unittest.main()
