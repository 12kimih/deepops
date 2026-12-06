"""The notices of the alerts that name a person, cluster_tools.usage_report --alerts,
from the alerts Prometheus holds firing (cluster_tools.person_alerts; no cluster
needed)."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
from fake_slack import FakeDM, refuse_unlinked  # noqa: E402
from repo_scan import tracked  # noqa: E402
from cluster_tools import notices, person_alerts, rules  # noqa: E402
from cluster_tools import usage_report as report  # noqa: E402

NOW = 1_800_000_000
HOUR = 3600


def alert(rule, user, host="n1", state="firing", **labels):
    return {"metric": {"__name__": "ALERTS", "alertstate": state, "user_rule": rule, "user": user,
                       "host": host, **labels}, "value": [0, "1"]}  # fmt: skip


TUNNEL = alert("tunnel", "kim", alertname="EgressTunnelRunning", process="ngrok")
PORT = alert("exposed-port", "kim", alertname="EgressListenerExposed", process="python", address="0.0.0.0",
             port="8888", proto="tcp")  # fmt: skip
CONTAINER = alert("container-outside-slurm", "lee", host="n2", alertname="ContainerOutsideSlurm")


GPU = alert("gpu-outside-job", "kim", host="n3", alertname="GpuProcessOutsideJob", process="python",
            device="nvidia2", **{"class": "user"})  # fmt: skip
SSH = alert("outbound-ssh", "lee", host="n2", alertname="EgressSshUserRejected", **{"class": "user"})


LOGIN = alert("container-login-node", "lee", host="l1", alertname="ContainerOutsideSlurm")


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
        """Facts only (owner 2026-11-29): where, what runs, and the command that shows
        the person where they stand; nothing of what follows or what to do."""
        items = person_alerts.collect(Prom([TUNNEL, PORT, CONTAINER]))
        got = {i["rule"]: person_alerts.dm_text(i) for i in items}
        self.assertEqual(got, {
            "container-outside-slurm": f"`n2` Slurm 잡 밖 Docker 컨테이너 실행 중\n{rules.FORBIDDEN}",
            "exposed-port": "`n1` 외부 공개 포트 8888/tcp (`python`, 주소 0.0.0.0)",
            "tunnel": "`n1` 터널 프로그램 `ngrok` 실행 중",
        })  # fmt: skip

    def test_a_rule_that_forbids_says_so_and_one_that_only_tells_states_the_fact(self):
        """Owner 2026-12-05: a process on a GPU in no job and a container outside Slurm
        on a computing node are forbidden; a container on a login node, a tunnel
        program and a port open to the outside are only told of. The stance is the
        rule's (rules.Rule.forbids), read by the DM, the row's level and its next step."""
        self.assertEqual(sorted(r.id for r in rules.RULES if r.forbids),
                         ["container-outside-slurm", "gpu-outside-job"])  # fmt: skip
        items = {i["rule"]: i for i in person_alerts.collect(Prom([TUNNEL, PORT, CONTAINER, LOGIN, GPU]))}
        for rule_id, item in items.items():
            with self.subTest(rule=rule_id):
                forbids = rules.BY_ID[rule_id].forbids
                lines = person_alerts.dm_text(item).splitlines()
                self.assertEqual(lines[1:], [rules.FORBIDDEN] if forbids else [])
                self.assertEqual(lines[0], f"`{item['host']}` {person_alerts.fact(item)}")
                self.assertTrue(person_alerts.limit(rule_id).endswith(" 금지" if forbids else " 알림"))
                self.assertEqual(rules.follows(rule_id), "금지 (종료 필요)" if forbids else "알림")
        self.assertEqual(rules.FORBIDDEN, "규정: 금지 (종료 필요)")
        self.assertEqual(person_alerts.limit("gpu-outside-job"), "Slurm 잡 밖 GPU 프로세스 금지")
        self.assertEqual(person_alerts.limit("exposed-port"), "외부 공개 포트 알림")

    def test_a_container_is_told_with_how_many_and_how_old_as_its_host_counts(self):
        """Owner 2026-12-05: a criterion is said in its figure. The host publishes the
        count and the grace period (cluster_tools.container_gc); the bare words only
        where it publishes none."""
        figures = {
            f"sum by (host, user) ({person_alerts.CONTAINERS})": [gauge(2, host="n2", user="lee")],
            person_alerts.CONTAINER_DAYS: [gauge(14, host="n2"), gauge(14, host="l1")],
        }
        items = {i["rule"]: i for i in person_alerts.collect(Prom([CONTAINER, LOGIN], figures))}
        self.assertEqual(person_alerts.fact(items["container-outside-slurm"]),
                         "Slurm 잡 밖 Docker 컨테이너 2개 실행 중 (생성 14일 넘음)")  # fmt: skip
        self.assertEqual(person_alerts.fact(items["container-login-node"]),
                         "Docker 컨테이너 실행 중 (생성 14일 넘음)", "no count from l1: none said")  # fmt: skip
        self.assertEqual(person_alerts.key(items["container-outside-slurm"]), "container-outside-slurm n2 lee",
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
        self.assertEqual(person_alerts.limit("gpu-per-node"), "노드당 GPU 수 알림")
        self.assertEqual(person_alerts.key(item), "gpu-per-node n4 kim 77")
        self.assertIsNone(notices.repeat_seconds("gpu-per-node"))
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
        """Owner 2026-12-04: the two alerts whose cause is a person and whose metric named
        none. The fact is what runs and where; each card is told by its own key."""
        items = {i["rule"]: i for i in person_alerts.collect(Prom([GPU, SSH]))}
        self.assertEqual(person_alerts.fact(items["gpu-outside-job"]),
                         "Slurm 잡 밖 GPU 프로세스 `python` 실행 중 (`nvidia2`)")  # fmt: skip
        self.assertEqual(
            person_alerts.fact(items["outbound-ssh"]), "외부 SSH 접속 빈도 초과, 새 접속 거부 중"
        )
        self.assertEqual(person_alerts.key(items["gpu-outside-job"]), "gpu-outside-job n3 kim python nvidia2")
        other = alert("gpu-outside-job", "kim", host="n3", process="python", device="nvidia3")
        self.assertNotEqual(person_alerts.key(person_alerts.collect(Prom([other]))[0]),
                            person_alerts.key(items["gpu-outside-job"]))  # fmt: skip
        self.assertTrue(
            person_alerts.dm_text(items["outbound-ssh"]).startswith("`n2` 외부 SSH 접속 빈도 초과")
        )

    def test_refused_outbound_ssh_states_the_limit_of_the_host_that_refuses(self):
        """Owner 2026-12-04: "빈도 초과" told no one how often. The limit is the one the
        host publishes (cluster_tools.egress_metrics); the bare words only without it."""

        class Named:
            def query(self, expr, at=None):
                return {
                    person_alerts.SSH_LIMIT: [
                        {"metric": {"host": "n2", "per": "minute"}, "value": [0, "20"]},
                        {"metric": {"host": "n3", "per": "hour"}, "value": [0, "600"]},
                        {"metric": {"host": "n4", "per": "minute"}, "value": [0, "20"]},
                    ],
                    person_alerts.SSH_BURST: [
                        {"metric": {"host": "n2"}, "value": [0, "30"]},
                        {"metric": {"host": "n3"}, "value": [0, "30"]},
                    ],
                }.get(expr, [SSH, alert("outbound-ssh", "kim", host="n9")])

        items = {i["host"]: i for i in person_alerts.collect(Named())}
        self.assertEqual(
            person_alerts.dm_text(items["n2"]),
            "`n2` 외부 SSH 새 접속 거부 중 (같은 주소로 연속 30번, 그 뒤 분당 20번 초과)",
        )
        self.assertEqual(person_alerts.dm_text(items["n9"]), "`n9` 외부 SSH 접속 빈도 초과, 새 접속 거부 중")
        self.assertEqual(
            person_alerts.key(items["n2"]), "outbound-ssh n2 lee", "the figures are no part of the key"
        )
        self.assertEqual(person_alerts.limit("outbound-ssh", Named()), "같은 주소로의 새 접속 빈도 제한",
                         "hosts that differ: no one figure")  # fmt: skip

        class Same(Named):
            def query(self, expr, at=None):
                return [r for r in super().query(expr) if r["metric"].get("host") == "n2"]

        self.assertEqual(
            person_alerts.limit("outbound-ssh", Same()), "새 접속: 같은 주소로 연속 30번, 그 뒤 분당 20번까지"
        )
        self.assertEqual(person_alerts.limit("outbound-ssh"), "같은 주소로의 새 접속 빈도 제한")
        self.assertEqual(person_alerts.limit("tunnel", Same()), "터널 프로그램 알림")

    def test_every_rule_here_is_a_rule_with_a_notice_tier_and_this_enforcer(self):
        for rule_id in person_alerts.TEXTS:
            with self.subTest(rule=rule_id):
                self.assertEqual(rules.BY_ID[rule_id].enforcer, "person_alerts")
                self.assertIn(rule_id, notices.KINDS)
        self.assertEqual(
            sorted(r.id for r in rules.RULES if r.enforcer == "person_alerts"), sorted(person_alerts.TEXTS)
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

    def test_the_administrators_alert_of_a_persons_names_it(self):
        """Owner 2026-12-05: asked who hears of a GPU process outside a job, one answer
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
            {"ContainerOutsideSlurmUnattended": "ContainerOutsideSlurm", "GpuBusyWithoutJob": "GpuProcessOutsideJob",
             "EgressSshRejected": "EgressSshUserRejected"},
        )  # fmt: skip


class Run(unittest.TestCase):
    CFG = dict(prometheus_url="", dm_log_channel="", slack_token="t", email_domain="", admin_channel="#admins",
               admin_mention="", user_map={"kim": "UKIM", "lee": "ULEE"}, notice_repeat_hours={})  # fmt: skip

    def run_alerts(self, series, state, now=NOW, fail=()):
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

        cfg = dict(self.CFG, state_file=f"{state}/state.json")
        with (
            mock.patch.object(report, "Prometheus", lambda url: Prom(series)),
            mock.patch.object(report, "Slack", Slack),
            mock.patch.object(report.time, "time", lambda: now),
        ):
            report.alerts(cfg, mock.Mock(dry_run=False, to=None))
        return sent

    def test_each_person_is_told_at_once_and_again_by_the_kinds_tier(self):
        """A tunnel and an open port repeat hourly while they last (a resource held now);
        a container outside Slurm daily, as often as it is counted."""
        with tempfile.TemporaryDirectory() as d:
            first = self.run_alerts([TUNNEL, PORT, CONTAINER], d)
            self.assertEqual(
                first,
                [("ULEE", "container-outside-slurm", "`n2` Slurm 잡 밖 Docker 컨테이너 실행 중"),
                 ("UKIM", "exposed-port", "`n1` 외부 공개 포트 8888/tcp (`python`, 주소 0.0.0.0)"),
                 ("UKIM", "tunnel", "`n1` 터널 프로그램 `ngrok` 실행 중")],
            )  # fmt: skip
            self.assertEqual(self.run_alerts([TUNNEL, PORT, CONTAINER], d, NOW + 300), [], "five minutes on")
            hour = self.run_alerts([TUNNEL, CONTAINER], d, NOW + HOUR)
            self.assertEqual([k for _, k, _ in hour], ["tunnel"], "the container's is daily")
            day = self.run_alerts([CONTAINER], d, NOW + 24 * HOUR)
            self.assertEqual([k for _, k, _ in day], ["container-outside-slurm"])

    def test_a_second_tunnel_program_is_a_notice_of_its_own(self):
        with tempfile.TemporaryDirectory() as d:
            self.run_alerts([TUNNEL], d)
            other = alert("tunnel", "kim", alertname="EgressTunnelRunning", process="frpc")
            self.assertEqual([t for _, _, t in self.run_alerts([TUNNEL, other], d, NOW + 300)],
                             ["`n1` 터널 프로그램 `frpc` 실행 중"])  # fmt: skip

    def test_a_failed_dm_is_tried_again_and_does_not_stop_the_others(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(RuntimeError, "notifying kim"):
                self.run_alerts([TUNNEL, CONTAINER], d, fail=("kim",))
            again = self.run_alerts([TUNNEL, CONTAINER], d, NOW + 300)
            self.assertEqual([k for _, k, _ in again], ["tunnel"], "lee was told, kim is told now")

    def test_a_person_not_linked_to_slack_is_not_recorded_as_told(self):
        """Owner 2026-12-06: told is a DM Slack confirmed. One for a person with no Slack
        member reached no one: not recorded, and the run does not fail for it (the sender
        counts it for SlackDmUnlinked)."""
        zed = alert("tunnel", "zed", alertname="EgressTunnelRunning", process="ngrok")
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual([m for m, _, _ in self.run_alerts([TUNNEL, zed], d)], ["UKIM"])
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
