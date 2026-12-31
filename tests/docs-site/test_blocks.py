"""scripts/docs/site/blocks.py: generated blocks come from data/site.json, and the check fails
on a page whose block no longer matches."""

import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sitekit  # noqa: E402
import blocks  # noqa: E402

DATA = {
    "commands": {"tool": {"summary": "s", "summary_ko": "도구", "usage": "tool", "options": [
        {"flags": ["-a", "--all"], "metavar": "", "help": "everything"},
        {"flags": ["-u", "--user"], "metavar": "LOGIN", "help": "one person | theirs"}], "subcommands": [
        {"name": "part", "summary_ko": "한 부분", "options": [{"flags": ["--deep"], "metavar": "", "help": "deeper"}]}]}},
    "policy": {"stale_days": 60, "grace_days": 14, "warn_fraction": 0.9, "interactive_team_qos": True,
               "inodes_per_tib": 3000000},
    "terms": [{"id": "idle_job", "use": "GPU 유휴 잡", "not": []}],
    "rules": [
        {"id": "gpu-idle", "title": "GPU 유휴 잡", "action": "cancel", "check": "tool part",
         "anchor": "policy/rules/#gpu-idle", "active": True,
         "values": {"slurm_usage_report_idle_hours": 2, "cluster_cancel_idle_gpus": "enforce"}},
        {"id": "scratch-purge", "title": "/scratch 정리", "action": "purge", "check": "tool", "active": True,
         "anchor": "policy/rules/#scratch", "values": {"scratch_space_stale_days": 60, "scratch_space_grace_days": 14}},
        {"id": "ssh-rate", "title": "SSH 접속 빈도", "action": "notice, refuse", "check": "tool", "active": True,
         "anchor": "policy/rules/#ssh-rate",
         "values": {"ssh_rate_refuse_sessions": 100, "ssh_rate_window_minutes": 10, "ssh_rate_block_minutes": 10,
                    "ssh_rate_block_max_minutes": 60, "ssh_rate_mode": "refuse", "cluster_user_warn_fraction": 0.9,
                    "ssh_rate_warn_sessions": 90}},
        {"id": "queued-jobs", "title": "제출 잡 한도", "action": "refuse", "check": "tool", "active": True,
         "anchor": "policy/rules/#submit", "values": {}},
        {"id": "running-limits", "title": "실행 자원 한도", "action": "limit", "check": "tool", "active": True,
         "anchor": "policy/rules/#running", "values": {}},
        {"id": "io-heavy", "title": "공유 스토리지 I/O 과다 점유", "action": "notice, cancel", "check": "tool", "active": True,
         "anchor": "policy/rules/#io",
         "values": {"slurm_usage_report_io_share": 0.25, "slurm_usage_report_io_minutes": 15,
                    "slurm_usage_report_io_cancel_after_hours": 1,
                    "slurm_usage_report_io_cancel_window_hours": 3, "io_mounts": ["/home"], "io_over_minutes": 15, "io_slow_minutes": 5,
                    "io_slow_seconds": {"/home": 0.1}, "io_cancel_spared_share": 0.05}},
        *({"id": i, "title": i, "action": "notice", "check": "tool", "active": True, "anchor": f"policy/rules/#{i}", "values": {}}
          for i in ("tunnel", "gpu-outside-job", "process-outside-job", "container-outside-slurm")),
        {"id": "outbound-connections", "title": "외부 새 접속 빈도", "action": "notice, refuse", "check": "tool", "active": True,
         "anchor": "policy/rules/#outbound-connections", "values": {"egress_policy_connection_rate": "20/minute", "egress_policy_connection_burst": 30,
                                                              "egress_policy_denied_tcp_ports": [25]}},
    ],
    "slurm": {"kill_wait_seconds": 30, "preempt_grace_seconds": 30, "sigkill_after_seconds": 60},
    "quota": {"/data": {"block_hard_bytes": 2199023255552, "block_warn_bytes": 1979120929996, "inode_hard": 6000000,
                        "inode_warn": 5400000}},
    "reports": {"usage": "hourly", "weekly": "Mon *-*-* 09:00:00", "disk": "*-*-* 08:30:00"},
    "services": {"notify": "slack", "slack": True, "shared_space": True},
}  # fmt: skip


class Blocks(unittest.TestCase):
    def test_a_block_is_filled_from_the_data(self):
        page = "x\n<!-- BEGIN GENERATED: options:tool -->\nold\n<!-- END GENERATED: options:tool -->\ny\n"
        out = blocks.fill(page, DATA)
        self.assertIn("| `-a`, `--all` | everything |", out)
        self.assertIn("`--user` `LOGIN`", out)
        self.assertIn("one person \\| theirs", out)
        self.assertNotIn("old", out)

    def test_a_channel_is_shown_by_name_never_by_id(self):
        """A reader finds a channel by its #name; an ID (C...) is refused, not printed
        (scripts/docs/site_facts.py refuses it in slack_channels first)."""
        page = "<!-- BEGIN GENERATED: chat:help -->\n<!-- END GENERATED: chat:help -->\n"
        named = dict(DATA, chat={"channels": {"help": "#help"}, "admin_group": ""})
        self.assertIn("`#help`", blocks.fill(page, named))
        with self.assertRaises(SystemExit) as e:
            blocks.fill(page, dict(DATA, chat={"channels": {"help": "C0123ABCD"}, "admin_group": ""}))
        self.assertIn("not a #name", str(e.exception))

    def test_slack_is_named_only_where_people_use_it(self):
        """A cluster whose Slack is its administrators' alone (services.slack false: it tells
        people nothing there and runs no bot) has no channel or report a page may name."""
        admins = dict(DATA, chat={}, reports={}, services=dict(DATA["services"], slack=False))
        for block in ("chat:help", "chat:channels", "reports:usage"):
            with self.subTest(block=block), self.assertRaises(SystemExit) as e:
                blocks.body(admins, block)
            self.assertIn("does not run slack", str(e.exception))

    @staticmethod
    def ruled(rule_id, active=True, action=None, **values):
        """DATA with the rule RULE_ID changed: its values, whether it runs, its action."""
        return dict(DATA, rules=[
            dict(r, active=active, action=action or r["action"], values={**r["values"], **values})
            if r["id"] == rule_id else r for r in DATA["rules"]])  # fmt: skip

    def test_the_idle_rule_says_whether_a_cancel_is_active(self):
        """No notice before the cancel; it comes at the idle hours and is
        told after. On report or off the rule says where the person sees the jobs."""
        self.assertEqual(blocks.idle_rule(self.ruled("gpu-idle")), "할당받은 GPU 중 **한 장이라도** 쓰지 않은 채 **2시간**이 지나면 잡을 "
                         "**자동으로 취소**한 뒤 알려 드립니다. "
                         "냉각 불량 등 이상이 감지된 GPU는 제외합니다.\n")  # fmt: skip
        self.assertEqual(blocks.idle_figures(self.ruled("gpu-idle"))["cancel"], "2시간")
        for mode in ("report", "off"):
            said = blocks.idle_rule(dict(self.ruled("gpu-idle", cluster_cancel_idle_gpus=mode),
                                         commands={**DATA["commands"], **NobodyTold.USAGE}))  # fmt: skip
            self.assertIn("**2시간**이 지나면 `usage gpu`에 표시됩니다", said)
            self.assertNotIn("취소", said)
            self.assertNotIn(
                "cancel", blocks.idle_figures(self.ruled("gpu-idle", cluster_cancel_idle_gpus=mode))
            )

    def test_the_idle_rule_claims_no_channel(self):
        """How the owner of a job is told is the cluster's (a DM); the rule never names one,
        and a rule the cluster does not run says so."""
        told = blocks.idle_rule(self.ruled("gpu-idle"))
        self.assertNotIn("DM", told)
        self.assertNotIn("멘션", told)
        self.assertEqual(blocks.idle_rule(self.ruled("gpu-idle", active=False)), "\n")

    def test_a_rule_is_stated_from_the_registers_values(self):
        """The pages typed each rule's numbers apart from the register `usage` and the DMs
        act on (2026-12-04: the docs still named retired commands and how people were told then)."""
        self.assertEqual(blocks.body(DATA, "rule:gpu-idle"), blocks.idle_rule(DATA))
        self.assertEqual(blocks.body(DATA, "rule:gpu-idle:title"), "GPU 유휴 잡\n")
        self.assertEqual(blocks.body(DATA, "rule:gpu-idle:check"), "`tool part`\n")
        self.assertIn("**60일 동안", blocks.body(DATA, "rule:scratch-purge"))
        self.assertIn("**14일 뒤**", blocks.body(DATA, "rule:scratch-purge"))
        self.assertNotIn("사용률", blocks.body(DATA, "rule:scratch-purge"))
        filled = self.ruled("scratch-purge", scratch_space_purge_above_fill=0.8)
        self.assertIn("사용률이 **80%**를 초과하면 **60일 동안", blocks.body(filled, "rule:scratch-purge"))
        self.assertEqual(blocks.body(filled, "rule:scratch-purge:fill"), "80%\n")
        ssh = blocks.body(DATA, "rule:ssh-rate")
        self.assertIn("새 SSH 접속을 **10분에 100번** 넘게 열면", ssh)
        self.assertIn("**10분 동안 새 접속이 차단**", ssh)
        self.assertIn("최대 1시간까지 늘어납니다", ssh)
        grown = blocks.body(self.ruled("ssh-rate", ssh_rate_block_factor=2, ssh_rate_repeat_hours=24,
                                       ssh_rate_block_max_minutes=1440), "rule:ssh-rate")  # fmt: skip
        self.assertIn("24시간 안에 다시 차단되면 차단 시간이 2배씩 늘어나 최대 24시간까지 길어집니다", grown)
        self.assertNotIn("미리", ssh, "no notice at the warning level")
        warn = blocks.body(dict(self.ruled("ssh-rate", ssh_rate_mode="warn"),
                                commands={**DATA["commands"], **NobodyTold.USAGE}), "rule:ssh-rate")  # fmt: skip
        self.assertNotIn("차단", warn, "a rule that only counts refuses nothing")
        self.assertIn("`usage login-node`에 표시됩니다", warn)
        self.assertNotIn("알려", warn)
        self.assertIn("한도가 없습니다", blocks.body(self.ruled("ssh-rate", active=False), "rule:ssh-rate"))
        capped = dict(DATA, policy=dict(DATA["policy"], max_submit_jobs=500))
        self.assertIn("**500개**", blocks.body(capped, "rule:queued-jobs"))
        self.assertIn("한도가 없습니다", blocks.body(DATA, "rule:queued-jobs"))
        unknown = dict(DATA, policy=dict(DATA["policy"], accounting_known=False))
        self.assertIn(
            "`usage submit`으로 확인하세요", blocks.body(unknown, "rule:queued-jobs"), "Slurm's caps alone"
        )
        for bad in ("rule:no-such", "rule:gpu-idle:values", "rule:queued-jobs:nope"):
            with self.assertRaises(SystemExit):
                blocks.body(DATA, bad)

    def test_the_io_rule_counts_added_up_time_and_cancels_only_where_the_cluster_does(self):
        """No DM ahead, the cancel at its time, told after; the figures
        are the register's, so a notice and the rules page cannot state two rules. The notice says the rule in few words (과다 점유, the time added up); so does the rules page, with no list of the cases nothing is
        cancelled."""
        on = blocks.body(DATA, "rule:io-heavy")
        for part in ("`/home` 디스크 사용 시간 중", "최근 15분 평균 점유율이 **25% 이상**이면서",
                     "응답이 **0.1초**보다 느린 컴퓨팅 노드가 **1대 이상** 있으면 **과다 점유**로 봅니다",
                     "최근 **3시간** 동안 과다 점유한 시간을 더해 **1시간**이 되면, 내 잡과 로그인 노드 프로세스 중 점유율이 "
                     "높은 것부터 내 점유율이 25% 미만이 될 때까지",
                     "자동으로 취소하고 알려 드립니다.",
                     "로그인 셸과 `tmux`처럼"):  # fmt: skip
            self.assertIn(part, on)
        self.assertNotIn("**15분**", on, "no DM ahead of the cancel")
        figures = ("share", "nodes", "over", "slow", "mean", "spared", "window", "notice", "cancel")
        self.assertEqual([blocks.body(DATA, f"rule:io-heavy:{f}") for f in figures],
                         ["25%\n", "1대\n", "15분\n", "0.1초\n", "5분\n", "5%\n", "3시간\n", "15분\n", "1시간\n"])  # fmt: skip
        site = self.ruled("io-heavy", io_cancel_spared_share=0.066)
        self.assertEqual(blocks.body(site, "rule:io-heavy:spared"), "6.6%\n", "2026-12-09: never 7% for 6.6%")
        with_usage = {"commands": {**DATA["commands"], **NobodyTold.USAGE}}
        off = dict(self.ruled("io-heavy", slurm_usage_report_io_cancel_after_hours=0), **with_usage)
        self.assertIn("`usage io`로 확인하세요", blocks.body(off, "rule:io-heavy"))
        self.assertNotIn("DM", blocks.body(off, "rule:io-heavy"))
        self.assertNotIn("취소", blocks.body(off, "rule:io-heavy"))
        self.assertNotIn("더해", blocks.body(off, "rule:io-heavy"))
        # The page said login processes were cancelled while their switch
        # was on report; each switch says what is cancelled, none on report names it.
        jobs = self.ruled("io-heavy", slurm_usage_report_io_end_processes="report")
        self.assertIn("**1시간**이 되면, 내 잡 중", blocks.body(jobs, "rule:io-heavy"))
        self.assertNotIn("tmux", blocks.body(jobs, "rule:io-heavy"))
        self.assertEqual(blocks.body(jobs, "rule:io-heavy:targets"), "내 잡\n")
        neither = dict(self.ruled("io-heavy", slurm_usage_report_io_end_processes="report",
                                  slurm_usage_report_io_cancel_jobs="report"), **with_usage)  # fmt: skip
        self.assertNotIn("취소", blocks.body(neither, "rule:io-heavy"))
        with self.assertRaises(SystemExit):
            blocks.body(off, "rule:io-heavy:cancel")
        self.assertIn(
            "알리거나 제한하지 않습니다", blocks.body(self.ruled("io-heavy", active=False), "rule:io-heavy")
        )
        bare = self.ruled(
            "io-heavy",
            io_mounts=[],
            io_slow_seconds={},
            io_cancel_spared_share=0,
            io_over_minutes=0,
            io_slow_minutes=0,
        )
        text = blocks.body(dict(bare, storage={}), "rule:io-heavy")
        self.assertIn("공유 스토리지 디스크 사용 시간", text, "no measured filesystem named")
        self.assertIn("응답이 느린 컴퓨팅 노드", text, "no figure the register does not give")
        self.assertNotIn("평균", text)

    def test_a_forbidden_thing_says_so_and_who_is_told(self):
        """A rule forbids or allows; none only tells."""

        def said(rule_id, values=None, **more):
            rules = [
                dict(r, **more, values=values or r["values"]) if r["id"] == rule_id else r
                for r in DATA["rules"]
            ]
            return blocks.body(dict(DATA, rules=rules), f"rule:{rule_id}")

        own = [
            {"alert": "A", "after_seconds": 900}
        ]  # the administrators' own alert, by its time against the person's
        # On report the person is told nothing (a DM only of what was done).
        self.assertEqual(said("gpu-outside-job", admins_after_seconds=None, admins_alerts=own),
                         "Slurm 잡 밖에서 GPU를 쓰는 것은 **금지**입니다. 이런 일이 생기면 관리자에게 알립니다.\n")  # fmt: skip
        self.assertNotIn("관리자", said("gpu-outside-job"), "unsaid while the register does not say")
        self.assertEqual(said("container-outside-slurm", admins_after_seconds=0),
                         "컨테이너는 Slurm 잡 안에서만 실행하세요. 잡 밖에서 컨테이너를 실행하는 것은 **금지**입니다. "
                         "이런 일이 생기면 관리자에게 알립니다.\n")  # fmt: skip
        listed = {
            "egress_policy_mode": "reject",
            "tunnel_programs": ["cloudflared", "ngrok", "frpc", "code tunnel"],
        }
        self.assertEqual(said("tunnel", {**listed, "tunnel_programs_allowed": ["tailscaled"]}, admins_after_seconds=0),
                         "cloudflared, ngrok, VS Code Tunnel 같은 터널 프로그램은 **금지**입니다. 접속을 차단합니다. 이런 일이 생기면 본인과 관리자에게 "
                         "알립니다. Tailscale은 사용할 수 있습니다.\n")  # fmt: skip
        self.assertNotIn("Tailscale", said("tunnel", listed))
        shares = [*listed["tunnel_programs"], "tailscale funnel", "tailscale routes"]
        text = said(
            "tunnel", {**listed, "tunnel_programs": shares, "tunnel_programs_allowed": ["tailscaled"]}
        )
        self.assertIn(
            "다만 Tailscale을 쓰더라도 포트를 인터넷에 공개하는 기능(Funnel), 클러스터의 네트워크를", text
        )
        self.assertNotIn("다만", said("tunnel", {**listed, "tunnel_programs": shares}))
        self.assertNotIn("차단", said("tunnel", {**listed, "egress_policy_mode": "audit"}))
        # Where the cluster ends what it forbids, the page says so.
        self.assertEqual(said("gpu-outside-job", {"cluster_end_gpu_processes": "enforce"}),
                         "Slurm 잡 밖에서 GPU를 쓰는 것은 **금지**입니다. 발견하는 즉시 프로세스를 자동으로 종료합니다. "
                         "이런 일이 생기면 본인에게 DM으로 알립니다.\n")  # fmt: skip
        self.assertEqual(said("container-outside-slurm", {"cluster_remove_containers": "enforce"}),
                         "컨테이너는 Slurm 잡 안에서만 실행하세요. 잡 밖에서 컨테이너를 실행하는 것은 **금지**입니다. 발견하는 즉시 "
                         "자동으로 삭제하며, 볼륨은 그대로 둡니다. 이런 일이 생기면 본인에게 DM으로 알립니다.\n")  # fmt: skip
        self.assertIn("**금지**입니다. 접속을 차단하고, 실행된 프로그램은 즉시 자동으로 종료합니다.", said("tunnel", {**listed, "cluster_end_tunnels": "enforce"}))  # fmt: skip
        self.assertEqual(said("process-outside-job", {"cluster_end_processes_outside_jobs": "enforce"}),
                         "컴퓨팅 노드에서는 모든 프로세스를 Slurm 잡 안에서만 실행하세요. 잡 밖에서 프로세스(컨테이너 "
                         "포함)를 실행하는 것은 **금지**입니다. 발견하는 즉시 자동으로 종료합니다. 이런 일이 생기면 본인에게 DM으로 알립니다.\n")  # fmt: skip
        for rule_id in blocks.FORBIDDEN:
            self.assertEqual(said(rule_id, active=False), "\n")
            self.assertEqual(blocks.body(DATA, f"rule:{rule_id}:forbids"), "금지\n")
        with self.assertRaises(SystemExit):
            blocks.body(DATA, "rule:ssh-rate:forbids")
        # A GPU outside jobs where the cluster runs jobs and the switch is off: allowed, and where to see it.
        off = [dict(r, active=False, values={"cluster_end_gpu_processes": "off"}) if r["id"] == "gpu-outside-job" else r
               for r in DATA["rules"]]  # fmt: skip
        self.assertEqual(blocks.body(dict(DATA, partitions=[{"name": "p"}], rules=off), "rule:gpu-outside-job"),
                         "Slurm 잡 밖에서도 GPU를 쓸 수 있습니다. GPU마다 누가 쓰고 있는지는 `sq -G`에 보입니다.\n")  # fmt: skip
        self.assertEqual(
            blocks.body(dict(DATA, partitions=[], rules=off), "rule:gpu-outside-job"), "\n", "no Slurm"
        )

    def test_login_leftovers_say_what_is_kept_and_each_kind_by_its_mode(self):
        values = {"login_leftovers_cpu_percent": 1, "login_leftovers_idle_hours": 24, "login_leftovers_ide_hours": 12,
                  "login_leftovers_multiplexer_days": 30, "login_leftovers_stopped_hours": 72,
                  "login_leftovers_zombie_minutes": 60, **{f"login_leftovers_{k}_mode": "report" for k in
                  ("former", "stopped", "ide", "multiplexer", "idle", "zombie")}}  # fmt: skip

        def said(services="slack", **modes):
            entry = {"id": "login-leftovers", "title": "t", "action": "notice, end", "check": "usage", "active": True,
                     "anchor": "policy/rules/#login-leftovers", "values": {**values, **modes}}  # fmt: skip
            data = dict(DATA, rules=[entry], services={"notify": services},
                        commands={**DATA["commands"], "usage": {"options": []}})  # fmt: skip
            return blocks.body(data, "rule:login-leftovers")

        report = said()
        self.assertIn("접속해서 쓰고 있는 tmux, screen 세션과 그 안의 모든 프로세스", report)
        self.assertIn("| 사용 없이 **24시간** 경과 | 기록만 |", report)
        self.assertIn("| 사용 없이 **30일** 경과 |", report)
        self.assertNotIn("알립니다", report)
        enforced = said(login_leftovers_idle_mode="enforce", login_leftovers_zombie_mode="off")
        self.assertIn("| 사용 없이 **24시간** 경과 | 자동 종료 |", enforced)
        self.assertNotIn("좀비", enforced)
        self.assertIn("종료한 뒤 본인에게 DM으로 알립니다.", enforced)
        self.assertIn("\n자동으로 종료합니다.", said("none", login_leftovers_idle_mode="enforce"))

    def test_the_login_load_rule_says_each_threshold_and_what_to_use_instead(self):
        values = {"login_load_ask_seconds": 2, "login_load_polling_minutes": 10, "login_load_tree_size_seconds": 60,
                  "login_load_polling_mode": "enforce", "login_load_tree_size_mode": "report"}  # fmt: skip

        def said(services="none", **modes):
            entry = {"id": "login-load", "title": "t", "action": "notice, end", "check": "usage", "active": True,
                     "anchor": "policy/rules/#login-load", "values": {**values, **modes}}  # fmt: skip
            data = dict(DATA, rules=[entry], services={"notify": services},
                        commands={**DATA["commands"], "usage": {"options": [], "subcommands": [{"name": "storage"}]},
                                  "sq": {"options": []}})  # fmt: skip
            return blocks.body(data, "rule:login-load")

        text = said()
        self.assertIn("같은 조회를 **2초**에 한 번보다 자주, **10분** 동안 계속 | 자동 종료 |", text)
        self.assertIn("**1분** 이상 실행 | 기록만 |", text)
        self.assertIn("usage storage", text)
        self.assertTrue(text.endswith("\n자동으로 종료합니다.\n"))
        self.assertIn("DM으로 알립니다", said("slack"))
        self.assertIn("스케줄러와 파일 서버는", text)
        self.assertNotIn("squeue", said(login_load_polling_mode="off"))
        local = said(login_load_tree_size_mode="off")  # a cluster without a file server
        self.assertTrue(local.startswith("스케줄러는 모든 사용자가 함께 씁니다."))
        self.assertNotIn("파일 서버", local)

    def test_the_ports_are_closed_only_where_the_cluster_closes_them(self):
        closed = dict(DATA, policy=dict(DATA["policy"], ports_closed=True))
        self.assertTrue(
            blocks.body(closed, "policy:ports").startswith(
                "클러스터에서 연 포트에는 외부에서 접속할 수 없습니다."
            )
        )
        self.assertTrue(blocks.body(DATA, "policy:ports").startswith("노트북이나 추론 서버에는"))

    def test_outbound_ssh_says_the_rate_the_register_gives(self):
        text = blocks.body(DATA, "rule:outbound-connections")
        self.assertIn("**1분에 20번** 넘게 열면 초과한 접속은 거부하고 DM으로 알려 드립니다.", text)
        hourly = self.ruled("outbound-connections", egress_policy_connection_rate="100/hour")
        self.assertIn("**1시간에 100번**", blocks.body(hourly, "rule:outbound-connections"))
        self.assertIn("모든 접속에 적용됩니다. 외부의 TCP 25번 포트로는 접속할 수 없습니다.\n", text)
        open_ = self.ruled("outbound-connections", egress_policy_denied_tcp_ports=[])
        self.assertNotIn("포트로는", blocks.body(open_, "rule:outbound-connections"))
        self.assertEqual(
            blocks.body(self.ruled("outbound-connections", active=False), "rule:outbound-connections"), "\n"
        )

    def test_the_schedule_reads_as_the_notices_write_it(self):
        timed = dict(
            DATA,
            times={"a": "2026-12-09T10:00"},
            windows={
                "w": {"start": "2026-12-09T02:00", "end": "2026-12-09T03:00"},
                "n": {"start": "2026-12-09T22:00", "end": "2026-12-10T01:00"},
            },
        )
        self.assertEqual(blocks.body(timed, "time:a"), "2026-12-09(수) 10:00\n")
        self.assertEqual(blocks.body(timed, "window:w"), "2026-12-09(수) 02:00부터 03:00까지\n")
        self.assertEqual(blocks.body(timed, "window:w:start"), "2026-12-09(수) 02:00\n")
        self.assertEqual(
            blocks.body(timed, "window:n"), "2026-12-09(수) 22:00부터 2026-12-10(목) 01:00까지\n"
        )
        with self.assertRaises(SystemExit):
            blocks.body(timed, "window:w:middle")

    def test_each_login_has_its_own_temporary_folders_from_the_window(self):
        own = dict(DATA, login={"private_dirs": ["/tmp", "/var/tmp"]})
        self.assertIn(
            "로그인 노드의 `/tmp`, `/var/tmp`는 사용자마다 따로 쓰므로",
            blocks.body(own, "login:private_dirs"),
        )
        self.assertNotIn("부터", blocks.body(own, "login:private_dirs"))
        span = {"start": "2026-12-09T02:00", "end": "2026-12-09T03:00"}
        other = dict(own, windows={blocks.PRIVATE_DIRS_WINDOW: span})
        self.assertNotIn("부터", blocks.body(other, "login:private_dirs"), "a window of other work")
        ahead = dict(other, login={**own["login"], "private_dirs_window": True})
        self.assertIn("**2026-12-09(수) 02:00부터** 로그인 노드의", blocks.body(ahead, "login:private_dirs"))
        self.assertEqual(blocks.body(dict(DATA, login={}), "login:private_dirs"), "\n")

    def test_no_rule_says_how_to_stay_clear_of_it(self):
        """The text on jobs leaving their GPUs idle said that using a GPU restarts its time, which invites a
        load made for the check. No rule's sentence says what restarts a count or what
        passes as use, on any setting."""
        from checks import EVASION

        data = dict(DATA, commands={**DATA["commands"], "qos": DATA["commands"]["tool"]})
        for name in blocks.RULE_SENTENCES:
            with self.subTest(rule=name):
                if any(r["id"] == name for r in data["rules"]):
                    self.assertIsNone(EVASION.search(blocks.body(data, f"rule:{name}")))
        with self.assertRaises(SystemExit):
            blocks.body(DATA, "rule:gpu-idle:criterion")

    def test_a_notice_lists_a_rule_by_its_figures(self):
        """A notice's lead is noun phrases, so it takes a rule's figures,
        not the rules page's sentence."""
        self.assertEqual(
            [blocks.body(DATA, f"rule:gpu-idle:{f}") for f in ("told", "cancel", "level")],
            ["2시간\n", "2시간\n", "0%\n"],
        )
        limited = dict(DATA, login={"cpus": 8, "memory_gib": 64, "tasks": 4096})
        self.assertEqual(
            blocks.body(limited, "login:limits:parts"), ", ".join(blocks.login_parts(limited)) + "\n"
        )
        self.assertIn("CPU 8개", blocks.body(limited, "login:limits:parts"))

    def test_a_span_of_hours_reads_as_the_pages_say_it(self):
        self.assertEqual(
            [blocks._hours(h) for h in (2, 0.5, 1.5, 0.25)], ["2시간", "30분", "1시간 30분", "15분"]
        )

    def test_a_slurm_time_as_a_span_and_what_a_preempted_job_gets(self):
        slurm = {"max_time_seconds": 604800, "default_time_seconds": 86400, "kill_wait_seconds": 7200}
        data = dict(DATA, slurm={**slurm, "preempt_user_signal": True})
        spans = [blocks.body(data, f"slurm:{f}:span").strip() for f in slurm]
        self.assertEqual(spans, ["7일", "하루", "2시간"])
        self.assertEqual(blocks.body(data, "slurm:max_time_seconds"), "604800\n")
        for form in blocks.PREEMPT_SIGNAL:
            on = blocks.body(data, f"slurm:preempt_signal:{form}")
            off = blocks.body(dict(DATA, slurm=slurm), f"slurm:preempt_signal:{form}")
            self.assertNotEqual(on, off)
        for name in ("slurm:max_time_seconds:days", "slurm:preempt_signal:later"):
            with self.assertRaises(SystemExit):
                blocks.body(data, name)

    def test_the_commands_that_print_json(self):
        flag = {"flags": ["--json"], "help": "x"}
        data = dict(
            DATA, commands={"b": {"options": [flag]}, "a": {"subcommands": [{"options": [flag]}]}, "c": {}}
        )
        self.assertEqual(blocks.body(data, "commands:json"), "`a`, `b`\n")
        with self.assertRaises(SystemExit):
            blocks.body(dict(DATA, commands={"c": {}}), "commands:json")

    def test_a_longer_fence_holds_a_shorter_one(self):
        lines = ["a", "````markdown", "```bash", "x", "```", "y", "````", "b"]
        self.assertEqual(blocks.in_code(lines), [False] + [True] * 6 + [False])

    def test_a_term_is_the_glossarys_word(self):
        self.assertEqual(blocks.body(DATA, "term:idle_job"), "GPU 유휴 잡\n")
        with self.assertRaises(SystemExit):
            blocks.body(DATA, "term:no_such")

    def test_the_services_as_the_cluster_runs_them_and_never_an_address(self):
        def with_(**svc):
            base = {
                "dashboard": True,
                "dashboard_login": ["account", "slack"],
                "notify": "slack",
            }
            return dict(
                DATA,
                commands={
                    **DATA["commands"],
                    "sq": {"summary_ko": "큐"},
                    "usage": {"summary_ko": "현황", "subcommands": [{"name": "gpu", "summary_ko": "GPU"}]},
                },
                services={**base, **svc},
            )

        self.assertIn(
            "클러스터 계정(아이디와 비밀번호) 또는 Slack 계정으로 로그인",
            blocks.service(with_(), "dashboard"),
        )
        self.assertIn("에서 Slack 계정으로", blocks.service(with_(dashboard_login=["slack"]), "dashboard"))
        for login in ([], ["account"]):
            said = blocks.service(with_(dashboard_login=login), "dashboard")
            self.assertIn("배너의 `dashboard` 줄", said, "a person reads the address there, and asks nobody")
            self.assertNotIn("관리자", said)
        self.assertNotIn("대시보드", blocks.service(with_(dashboard=False), "dashboard"))
        self.assertIn("`sq`와 `usage gpu`로", blocks.service(with_(dashboard=False), "dashboard"))
        self.assertIn("홈 탭", blocks.service(with_(job_notices=True, bot=True), "job_notices"))
        self.assertNotIn("홈 탭", blocks.service(with_(job_notices=True, bot=False), "job_notices"))
        self.assertEqual(blocks.service(with_(job_notices=False), "job_notices"), "\n")
        self.assertEqual(blocks.service(with_(job_notices=True, notify="none"), "job_notices"), "\n",
                      "a job notice is a person's notice: none where nobody is told")  # fmt: skip
        self.assertIn(
            "소유자에게 DM으로 알려", blocks.service(with_(job_notices=True, bot=False), "job_notices")
        )
        self.assertNotRegex(blocks.service(with_(), "dashboard"), r"<|https?://|도입")

    def test_every_dashboard_the_cluster_ships_has_its_line(self):
        site = sitekit.data()
        for board in site["services"]["dashboards"]:
            self.assertIn(board["uid"], blocks.DASHBOARDS, f"say what {board['title']} shows")
        # Every form a cluster may get (grafana_dashboard_forms): its own line, by its title.
        for path in sorted((Path(__file__).resolve().parents[2] / "src/dashboards").glob("*.json")):
            if path.name == "log-search.json":
                continue  # the administrators' alone, in no folder a person opens (roles/log_search)
            board = json.loads(path.read_text())
            self.assertTrue(blocks.said_of(board), f"say what {board['title']} ({path.name}) shows")
        local = blocks.dashboards(dict(site, services={"dashboard": True, "dashboards": [
            {"uid": "storage-io", "title": "Disks", "folder": "Storage"}]}))  # fmt: skip
        self.assertNotIn("NFS", local, "a cluster without NFS reads of its own disks")
        svc = {"dashboard": False, "dashboards": site["services"]["dashboards"]}
        self.assertEqual(blocks.dashboards(dict(DATA, services=svc)), "\n")
        shown = blocks.dashboards(site)
        self.assertNotRegex(shown, r"[{}]", "every name a line holds is filled")
        self.assertIn("`usage storage`", shown)
        # Where Grafana files each one, as its header reads; a site.json of before has no folder.
        folder = {**site["services"]["dashboards"][0], "folder": "Nodes", "title": "GPU node"}
        self.assertTrue(
            blocks.dashboards(dict(site, services={**site["services"], "dashboards": [folder]})).startswith(
                "- **Nodes > GPU node**: "
            )
        )
        bare = {k: v for k, v in folder.items() if k != "folder"}
        self.assertTrue(
            blocks.dashboards(dict(site, services={**site["services"], "dashboards": [bare]})).startswith(
                "- **GPU node**: "
            )
        )

    def test_the_sessions_rule_says_whether_submit_checks_it(self):
        on = dict(DATA, policy=dict(DATA["policy"], interactive_team_qos=True))
        off = dict(DATA, policy=dict(DATA["policy"], interactive_team_qos=False))
        self.assertIn("팀 QoS(`--qos=<팀 QoS>`)로만 사용할 수 있습니다", blocks.sessions_rule(on))
        self.assertIn("팀 QoS(`--qos=<팀 QoS>`)를 지정하세요", blocks.sessions_rule(off))
        # A cluster whose QoS are all open to everyone has no team QoS to name.
        tiers = [{"name": "low", "own": False}, {"name": "high", "own": False}]
        self.assertEqual(blocks.sessions_rule(dict(off, qos=tiers)), "")
        self.assertIn("팀 QoS", blocks.sessions_rule(dict(off, qos=[*tiers, {"name": "t", "own": True}])))
        # Named without the table of the QoS too, which a site may keep private.
        named = dict(on, policy=dict(on["policy"], session_qos=["high"]))
        self.assertEqual(
            blocks.sessions_rule(named),
            "`srun`과 `salloc`으로 여는 GPU 세션은 `high` QoS로만 사용할 수 있습니다.\n",
        )

    def test_the_running_limits_are_said_only_where_something_limits(self):
        """2026-12-22: a cluster without one told its people each QoS had its limits."""

        def said(**policy):
            commands = {**DATA["commands"], "qos": DATA["commands"]["tool"]}
            return blocks.running_rule(dict(DATA, commands=commands, policy=dict(DATA["policy"], **policy)))

        self.assertIn("한도가 없습니다", said(running_limits=False))
        for known in ({}, {"running_limits": True}, {"running_limits": None}):
            self.assertIn("QoS마다 한도가 있습니다", said(**known), known)

    def test_the_limits_appear_when_the_cluster_sets_them(self):
        none = dict(DATA, quota={})
        self.assertIn("스토리지 한도는 없습니다", blocks.quota_section(none))
        self.assertIn("스토리지 사용 현황(매일 08:30)", blocks.quota_section(none))
        self.assertEqual(blocks.quota_each(none, "/scratch"), "\n")
        q = {
            "/home": {
                "block_hard_bytes": 10995116277760,
                "block_warn_bytes": 9895604649984,
                "inode_hard": 30000000,
                "inode_warn": 27000000,
            }
        }
        on = dict(DATA, quota=q, policy=dict(DATA["policy"], submit_holds_disk=True))
        text = blocks.quota_section(on)
        self.assertIn("| `/home` | 10 TiB | 3,000만 개 |", text)
        self.assertIn("새 잡도 제출할 수 없습니다", text)
        self.assertNotIn(
            "제출", blocks.quota_section(dict(on, policy=dict(on["policy"], submit_holds_disk=False)))
        )
        self.assertEqual(blocks.quota_each(on, "/home"), "사용자당 10 TiB까지 쓸 수 있고,\n")
        dated = dict(on, dates={"limits_from": "2026-12-09"})
        self.assertIn(
            "**2026-12-09(수)부터** 한도에 도달하면", blocks.quota_section(dated), "told before they hold"
        )
        timed = dict(dated, times={"limits_from": "2026-12-09T10:00"})
        self.assertIn(
            "**2026-12-09(수) 10:00부터** 한도에 도달하면",
            blocks.quota_section(timed),
            "the hour when the schedule gives one",
        )
        self.assertIn("한도 아래로 줄이면 바로 풀립니다", blocks.quota_section(on))
        self.assertNotIn(
            "부터", blocks.quota_section(dict(on, dates={})), "no day in the schedule: they hold"
        )
        small = {
            "/": {
                "block_hard_bytes": 53687091200,
                "block_warn_bytes": 48318382080,
                "inode_hard": 250000,
                "inode_warn": 225000,
            }
        }
        both = blocks.quota_section(dict(on, quota={**small, **q}))
        self.assertIn(
            "| 로그인 노드의 `/` | 50 GiB | 25만 개 |",
            both,
            "a path that does not say whose it is, and a size under 1 TiB",
        )
        self.assertIn("1 TiB당 약 300만 개", both, "the site's ratio, not one read back from a limit")
        self.assertEqual(blocks.body(dict(on, quota={**small, **q}), "quota:ratio"), "300만 개\n")
        self.assertEqual(blocks.body(dict(on, quota=small), "quota:/:block_warn"), "45 GiB\n")

    def test_the_temporary_increase_is_said_where_people_can_ask_for_it(self):
        q = {"/home": {"block_hard_bytes": 10 * 2**40, "block_warn_bytes": 9 * 2**40,
                       "inode_hard": 30000000, "inode_warn": 27000000}}  # fmt: skip
        rule = {"filesystem": "/home", "factor": 1.5, "places": 5, "guaranteed_days": 30,
                "max_days": 90, "notice_days": 3, "fill": 0.8}  # fmt: skip
        on = dict(DATA, quota=q, policy=dict(DATA["policy"], quota_increase=rule),
                  bot={"command": "/cluster", "subcommands": []}, services=dict(DATA["services"], bot=True))  # fmt: skip
        text = blocks.quota_section(on)
        for part in (
            "`/cluster quota`",
            "한도가 1.5배로 늘어납니다",
            "5명까지",
            "30일은 보장되고 최장 90일",
            "80% 이상",
            "3일 전에",
        ):
            self.assertIn(part, text)
        off = dict(on, services=dict(DATA["services"], bot=False))
        self.assertNotIn("임시 증량", blocks.quota_section(off), "no bot to ask")
        self.assertNotIn("임시 증량", blocks.quota_section(dict(on, policy=DATA["policy"])))

    def test_limits_of_size_alone_name_no_file_count(self):
        """A GPFS fileset's user quota limits blocks alone: its inode limit is 0, none, and
        no page may state "0개" as a limit, or a ratio no limit follows."""
        sizes = {"/data": {"block_hard_bytes": 43980465111040, "block_warn_bytes": 39582418599936,
                           "inode_hard": 0, "inode_warn": 0}}  # fmt: skip
        on = dict(DATA, quota=sizes, policy=dict(DATA["policy"], submit_holds_disk=True, inodes_per_tib=0))
        text = blocks.quota_section(on)
        self.assertIn("| 공간 | 용량 한도 |\n|---|---|\n| `/data` | 40 TiB |\n", text)
        self.assertIn("새 잡도 제출할 수 없습니다", text)
        self.assertNotIn("파일 수", text)
        self.assertNotIn("0개", text)
        counted = {"/home": {"block_hard_bytes": 10995116277760, "block_warn_bytes": 9895604649984,
                             "inode_hard": 30000000, "inode_warn": 27000000}}  # fmt: skip
        mixed = blocks.quota_section(dict(on, quota={**counted, **sizes}))
        self.assertIn("| `/data` | 40 TiB | - |", mixed, "a filesystem without a count among those with one")
        self.assertNotIn("1 TiB당", mixed, "no ratio where the site sets none")

    def test_sizes_and_counts_as_the_limits_are_set(self):
        """2026-12-09: 50 GiB went through 0.049 TiB and tens of GiB; a 5 GiB limit read 0 GiB."""
        self.assertEqual(
            [
                blocks.size(n)
                for n in (
                    5 * 1073741824,
                    45 * 1073741824,
                    int(9 * 1099511627776),
                    int(1099511627776 * 4.5),
                    1536,
                )
            ],
            ["5 GiB", "45 GiB", "9 TiB", "4.5 TiB", "1.5 KiB"],
        )
        self.assertEqual(
            [blocks.count(n) for n in (244140, 250000, 9999, 100000000)],
            ["244,140개", "25만 개", "9,999개", "1억 개"],
        )
        self.assertEqual(blocks.count(80, "번"), "80번")

    def test_the_bot_as_the_cluster_runs_it(self):
        bot = {
            "command": "/c",
            "subcommands": [{"name": n, "help": n} for n in ("unban", "leave", "data", "help")],
        }
        on = dict(DATA, bot=bot, services=dict(DATA["services"], bot=True))
        off = dict(DATA, bot={}, services=dict(DATA["services"], bot=False))
        self.assertIn("`/c unban`", blocks.bot(on, "unban"))
        self.assertIn("관리자에게", blocks.bot(off, "unban"))
        self.assertIn("## 봇으로 하는 신청", blocks.bot(on, "section"))
        self.assertEqual(blocks.bot(off, "section"), "\n")
        for name in ("unban", "leave", "data"):
            self.assertNotIn("/c", blocks.bot(off, name))
        none = dict(on, bot={"command": "/c", "subcommands": []})
        self.assertEqual(blocks.bot(none, "unban"), blocks.bot(off, "unban"), "a request it does not take")
        with self.assertRaises(SystemExit):
            blocks.body(off, "bot:command")

    def test_no_shared_space_no_folder_or_data_request(self):
        """Without the shared space (services.shared_space) a page names neither its
        collaboration folders nor its shared data, the bot's requests or whom to ask."""
        bot = {"command": "/c", "subcommands": [{"name": n, "help": n} for n in ("join", "unban", "help")]}
        for on in (True, False):
            data = dict(
                DATA, bot=bot if on else {}, services=dict(DATA["services"], bot=on, shared_space=False)
            )
            for name in ("data", "project"):
                with self.subTest(bot=on, name=name), self.assertRaises(SystemExit) as e:
                    blocks.bot(data, name)
                self.assertIn("does not run shared_space", str(e.exception))
        section = blocks.bot(
            dict(DATA, bot=bot, services=dict(DATA["services"], bot=True, shared_space=False)), "section"
        )
        self.assertNotIn("공동작업", section)
        self.assertNotIn("공유 데이터", section)
        self.assertIn("홈 탭에서 내 신청을 확인할 수 있습니다", section)
        with_folders = dict(bot, subcommands=[*bot["subcommands"], {"name": "project", "help": "p"}])
        self.assertIn(
            "내 신청과 공동작업 폴더를",
            blocks.bot(dict(DATA, bot=with_folders, services=dict(DATA["services"], bot=True)), "section"),
        )

    def test_the_cpu_knobs_as_the_cluster_sets_them(self):
        knobs = [
            {"name": "OMP_NUM_THREADS", "kind": "threads", "value": "{n}"},
            {"name": "MAKEFLAGS", "kind": "build", "value": "-j{n}"},
            {"name": "NVCC_THREADS", "kind": "build", "value": "1"},
        ]
        text = blocks.threads_section(dict(DATA, threads={"variables": knobs}))
        self.assertIn("## CPU 스레드 수와 빌드 병렬 수", text)
        self.assertIn("| `OMP_NUM_THREADS` | 계산 스레드 | CPU 수 |", text)
        self.assertIn("| `MAKEFLAGS` | 빌드 병렬 수 | `-j` + CPU 수 |", text)
        self.assertIn("| `NVCC_THREADS` | 빌드 병렬 수 | `1` |", text)
        self.assertEqual(blocks.threads_section(dict(DATA, threads={"variables": []})), "\n")
        with self.assertRaises(SystemExit):
            blocks.threads_section(dict(DATA, threads={"variables": [dict(knobs[0], kind="io")]}))

    def test_a_date_block_outside_the_notices_is_refused(self):
        """A guide states the rule as it is; when it changes is a notice's."""
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs/news/posts").mkdir(parents=True)
            (root / "docs/guide").mkdir()
            (root / "snippets").mkdir()
            block = "<!-- BEGIN GENERATED: day:x --><!-- END GENERATED: day:x -->부터"
            (root / "docs/news/posts/2030-01-01-a.md").write_text(block)
            (root / "docs/guide/a.md").write_text("상한이 있습니다.")
            self.assertEqual(blocks.dated_outside_news(root), [])
            (root / "docs/guide/a.md").write_text(block.replace("day:", "date:"))
            self.assertEqual(blocks.dated_outside_news(root), [Path("docs/guide/a.md")])
            # A date typed by hand is refused the same way, in a guide or a snippet.
            (root / "docs/guide/a.md").write_text("상한이 있습니다.")
            for page, text in (("snippets/b.md", "2030-01-05부터 적용"), ("docs/guide/c.md", "12월 9일부터")):
                (root / page).write_text(text)
                self.assertEqual(blocks.dated_outside_news(root), [Path(page)])
                (root / page).write_text("상한이 있습니다.")
            # A rule's own block may say the day the schedule gives; the same day typed is refused.
            held = "<!-- BEGIN GENERATED: quota:section -->\n**2026-12-09(수)부터** 한도\n<!-- END GENERATED: quota:section -->\n"
            (root / "docs/guide/a.md").write_text(held)
            self.assertEqual(blocks.dated_outside_news(root), [])
            (root / "docs/guide/a.md").write_text(held + "2026-12-09부터 한도\n")
            self.assertEqual(blocks.dated_outside_news(root), [Path("docs/guide/a.md")])
            (root / "docs/guide/a.md").write_text("상한이 있습니다.")

    def test_a_report_says_when_it_runs_in_the_channels_words(self):
        page = "<!-- BEGIN GENERATED: reports:usage --><!-- END GENERATED: reports:usage -->, " \
               "<!-- BEGIN GENERATED: reports:weekly --><!-- END GENERATED: reports:weekly -->"  # fmt: skip
        self.assertIn("매시간<", blocks.fill(page, DATA))
        self.assertIn("월요일 09:00<", blocks.fill(page, DATA))
        with self.assertRaises(KeyError):
            blocks.body(DATA, "reports:nightly")

    def test_a_day_is_written_with_its_weekday(self):
        self.assertEqual(blocks.day("2026-11-25"), "2026-11-25(수)")
        self.assertEqual(blocks.day("2026-12-06"), "2026-12-06(일)")

    def test_the_temporary_folders_limit_follows_the_others(self):
        data = dict(DATA, login={"cpus": 8, "tmp": {"gib": 50, "files": 1000000}})
        self.assertIn(
            " `/tmp`와 `/var/tmp`에는 합쳐서 50 GiB, 파일 100만 개까지 저장할 수 있습니다.",
            blocks.login_limits(data),
        )
        self.assertNotIn("/var/tmp", blocks.login_limits(dict(DATA, login={"cpus": 8})))

    def test_the_login_limits_as_a_sentence(self):
        data = dict(DATA, login={"cpus": 8, "memory_gib": 64, "tasks": 4096})
        self.assertEqual(
            blocks.login_limits(data),
            "로그인 노드에서는 한 사람이 CPU 8개, 메모리 64 GiB, 프로세스 4,096개까지 쓸 수 있습니다.\n",
        )
        self.assertIn("자원 한도가 없습니다", blocks.login_limits(dict(DATA, login={})))

    def test_the_shared_model_cache_is_read_by_name_never_as_hf_hub_cache(self):
        """The shared cache is writer-owned: a page telling people their HF_HUB_CACHE
        points there sends every download of an uncached file into a refusal."""
        shared = dict(DATA, environment=[{"name": "SHARED_HF_HUB_CACHE", "login": "/srv/hub", "job": ""}])
        text = blocks.models(shared)
        self.assertIn("`/srv/hub`", text)
        self.assertIn("`SHARED_HF_HUB_CACHE`로 쓸 수 있습니다", text)
        self.assertNotIn(" `HF_HUB_CACHE`로 쓸", text)
        wrong = dict(DATA, environment=[{"name": "HF_HUB_CACHE", "login": "/srv/hub", "job": ""}])
        self.assertIn("캐시는 없습니다", blocks.models(wrong))

    def test_an_exceptions_limit_and_its_terms_come_from_the_configuration(self):
        """2026-12-16: the limits rose and the page still promised half as much again of the old."""
        data = {
            "quota": {"/data": {"exception_bytes": 75 * 2**40}},
            "policy": {"quota_exception": {"factor": 1.5, "days": 60, "people": 5, "per_team": 1}},
        }
        self.assertEqual(blocks.quota(data, "/data:exception"), "75 TiB\n")
        self.assertEqual(blocks.quota(data, "exception:factor"), "1.5\n")
        self.assertEqual(blocks.quota(data, "exception:days"), "60\n")

    def test_quota_limits_in_tb_and_korean_counts(self):
        page = "<!-- BEGIN GENERATED: quota:/data:block_hard --><!-- END GENERATED: quota:/data:block_hard -->, " \
               "<!-- BEGIN GENERATED: quota:/data:inode_hard --><!-- END GENERATED: quota:/data:inode_hard -->, " \
               "<!-- BEGIN GENERATED: quota:ratio --><!-- END GENERATED: quota:ratio -->"  # fmt: skip
        out = blocks.fill(page, DATA)
        self.assertIn("-->2 TiB<!--", out)
        self.assertIn("-->600만 개<!--", out)
        self.assertIn("-->300만 개<!--", out)

    def test_policy_values(self):
        page = "<!-- BEGIN GENERATED: policy:warn_percent -->\n<!-- END GENERATED: policy:warn_percent -->"
        self.assertIn("90%", blocks.fill(page, DATA))

    def test_an_inline_value_stays_on_its_line(self):
        page = "- 유예 <!-- BEGIN GENERATED: slurm:preempt_grace_seconds -->9<!-- END GENERATED: slurm:preempt_grace_seconds -->초\n"
        self.assertEqual(
            blocks.fill(page, DATA),
            "- 유예 <!-- BEGIN GENERATED: slurm:preempt_grace_seconds -->30<!-- END GENERATED: slurm:preempt_grace_seconds -->초\n",
        )

    def test_a_block_in_a_list_item_keeps_its_indent(self):
        page = "- item\n  <!-- BEGIN GENERATED: slurm:preempt_grace_seconds -->\n  <!-- END GENERATED: slurm:preempt_grace_seconds -->\n"
        self.assertEqual(
            blocks.fill(page, DATA),
            "- item\n  <!-- BEGIN GENERATED: slurm:preempt_grace_seconds -->\n  30\n  <!-- END GENERATED: slurm:preempt_grace_seconds -->\n",
        )

    def test_stale_pages_names_each_page_until_it_is_filled(self):
        with sitekit.site(fill=False) as root:
            data = sitekit.data()
            stale = blocks.stale_pages(data, root)
            self.assertIn(Path("docs/policy/rules.md"), stale)
            self.assertIn(Path("snippets/job-rules.md"), stale, "the snippets are filled too")
            self.assertEqual(blocks.stale_pages(data, root, write=True), stale)
            self.assertEqual(blocks.stale_pages(data, root), [])


class Documented(unittest.TestCase):
    def test_every_block_body_writes_is_in_the_generators_list(self):
        """2026-12-14: blocks the pages used (section:, service:dashboards) were missing
        from the list the docs send readers to; every name body() answers is there."""
        import inspect

        source = inspect.getsource(blocks.body)
        names = set(re.findall(r'name == "([^"]+)"', source))
        names |= {f"{k}:" for k in re.findall(r'kind == "([^"]+)"', source)}
        names |= set(re.findall(r'name\.startswith\("([^"]+)"\)', source))
        names |= {"section:"}
        missing = sorted(n for n in names if n not in blocks.__doc__)
        self.assertEqual(missing, [])


class EveryCommand(unittest.TestCase):
    """The reference listed options for sq and qos only (2026-11-27 audit); and a command
    with subcommands (usage storage) had its parts named nowhere (2026-12-04)."""

    def test_every_commands_options_under_its_heading(self):
        data = dict(DATA, commands={**DATA["commands"], "other": {"summary_ko": "x", "options": []}})
        out = blocks.body(data, "options:all")
        self.assertIn("#### `other`의 옵션", out)
        self.assertIn("#### `tool`의 옵션", out)
        self.assertIn("| `-a`, `--all` | everything |", out)
        self.assertIn("#### `tool part`의 옵션\n\n| 옵션 | 설명 |\n|---|---|\n| `--deep` | deeper |", out)

    def test_an_option_says_this_clusters_default(self):
        opts = [{"flags": ["--queue"], "metavar": "WHICH", "help": "the list", "default": "all"},
                {"flags": ["--users"], "metavar": "", "help": "who", "default": False}]  # fmt: skip
        data = dict(DATA, commands={"tool": {"summary_ko": "x", "options": opts}})
        out = blocks.body(data, "options:tool")
        self.assertIn("| `--queue` `WHICH` | the list (기본: `all`) |", out)
        self.assertIn("| `--users` | who (기본: 끔) |", out)

    def test_a_subcommand_is_named_and_listed_as_people_type_it(self):
        self.assertEqual(blocks.body(DATA, "command:tool:part"), "`tool part`\n")
        self.assertEqual(blocks.body(DATA, "command:tool:part:what"), "한 부분\n")
        self.assertEqual(blocks.body(DATA, "command:tool:what"), "도구\n")
        self.assertIn("| `--deep` | deeper |", blocks.body(DATA, "options:tool:part"))
        self.assertIn("| `tool part` | 한 부분 |", blocks.commands_table(DATA))
        with self.assertRaises(SystemExit):
            blocks.body(DATA, "command:tool:gone")


class FromTheData(unittest.TestCase):
    """Values a page used to type by hand (2026-11-27 audit): each comes from site.json,
    and a value the page's prose cannot hold is refused."""

    def data(self, **policy):
        return dict(DATA, policy=dict(DATA["policy"], **policy), commands={**DATA["commands"], "usage": {
            "summary_ko": "현황", "options": [], "subcommands": [{"name": "storage", "summary_ko": "내 사용량", "options": []}]}},
            messages={"hold_ended": "Ended on", "hold_disk": "Disk on"},
            storage={"/home": {"read_bps": 1272070703, "write_bps": 894575285, "read_iops": 1587, "write_iops": 483}},
            services=dict(DATA["services"], bot=True), bot={"command": "/c", "subcommands": [{"name": "join"}, {"name": "unban"}]})  # fmt: skip

    def test_the_gpus_per_node_and_a_list_the_rules_cannot_explain(self):
        self.assertEqual(
            blocks.body(self.data(gpus_per_node=[1, 2, 4, 8]), "policy:gpus_per_node"), "1, 2, 4, 8\n"
        )
        for bad in ([], [1, 3, 8]):
            with self.assertRaises(ValueError):
                blocks.body(self.data(gpus_per_node=bad), "policy:gpus_per_node")

    def test_how_many_cpus_the_cpu_jobs_get_on_a_gpu_node(self):
        def said(each):
            return blocks.body(self.data(cpu_jobs_on_gpu_nodes=each), "policy:cpu_jobs_on_gpu_nodes")

        self.assertIn("GPU 노드 한 대에서 CPU를 최대 **16개**까지 쓸 수 있습니다", said([16]))
        self.assertIn("노드에 따라 최대 **12~28개**까지", said([12, 28]))
        # Measured on the servers, not in the config: no number is made up.
        self.assertNotRegex(said(None), "[0-9]")
        self.assertIn("`sq`", said(None))
        with self.assertRaisesRegex(ValueError, "no limit"):
            said([])

    def test_what_becomes_of_a_job_a_change_left_behind(self):
        rule = {"id": "unrunnable-job", "active": True, "after_seconds": 3600,
                "values": {"cluster_cancel_unrunnable_jobs": "enforce"}}  # fmt: skip
        for medium, end in (("slack", "취소한 뒤 DM으로 알려 드립니다."), ("none", "취소합니다.")):
            for each, limit in (([16], True), (None, True), ([], False)):
                data = self.data(cpu_jobs_on_gpu_nodes=each)
                data.update(services=dict(data["services"], notify=medium), rules=[rule])
                with self.subTest(medium=medium, each=each):
                    text = blocks.unrunnable_rule(data)
                    self.assertIn(
                        "먼저 실행할 수 있는 다른 파티션으로 옮기고, 그런 파티션이 없으면 " + end, text
                    )
                    self.assertEqual("적어졌을 때도 같습니다." in text, limit)

    def test_the_partitions_with_gpu_counts_of_their_own(self):
        got = blocks.body(
            self.data(gpus_by_partition={"half": [4], "whole": [8]}), "policy:gpus_by_partition"
        )
        self.assertEqual(got, "- `half`: 4\n- `whole`: 8\n")
        # In the order of the partitions' table, not of their names.
        data = self.data(gpus_by_partition={"half": [4], "whole": [8]})
        data["partitions"] = [{"name": "whole"}, {"name": "half"}]
        self.assertEqual(blocks.body(data, "policy:gpus_by_partition"), "- `whole`: 8\n- `half`: 4\n")
        with self.assertRaises(ValueError):
            blocks.body(self.data(gpus_by_partition={}), "policy:gpus_by_partition")

    def test_the_partitions_table_tells_what_differs(self):
        """2026-12-14: a page typed its partitions' limits by hand; the table comes from
        slurm.conf, a column only where it tells something."""
        rows = [
            {"name": "short", "default": False, "max_time_seconds": 86400, "tier": 3, "nodes": 4, "gpus": 0,
             "preemptible": False},
            {"name": "long", "default": True, "max_time_seconds": 2592000, "tier": 1, "nodes": 4, "gpus": 0,
             "preemptible": True},
            {"name": "big", "default": False, "max_time_seconds": None, "tier": 3, "nodes": 2, "gpus": 8,
             "preemptible": False},
            {"name": "any", "default": False, "max_time_seconds": 7200, "tier": 3, "nodes": 1, "gpus": 4,
             "preemptible": False},
        ]  # fmt: skip
        got = blocks.body(
            dict(self.data(gpus_by_partition={"big": [8]}), partitions=rows), "partitions:table"
        )
        self.assertEqual(
            got.splitlines(),
            [
                "| 파티션 | 최대 실행 시간 | 노드 | 노드당 GPU | 우선순위 단계 | 선점 대상 |",
                "|---|---|---|---|---|---|",
                "| `short` | 하루 | 4대 | - | 3 | 아니요 |",
                "| `long` (기본) | 30일 | 4대 | - | 1 | 예 |",
                "| `big` | 제한 없음 | 2대 | 8개만 | 3 | 아니요 |",
                "| `any` | 2시간 | 1대 | 최대 4개 | 3 | 아니요 |",
            ],
        )
        # One tier, preemption by QoS, no GPUs: those columns say nothing and are left out.
        flat = [dict(r, tier=1, preemptible=None, gpus=0) for r in rows]
        head = blocks.body(dict(self.data(), partitions=flat), "partitions:table").splitlines()[0]
        self.assertEqual(head, "| 파티션 | 최대 실행 시간 | 노드 |")
        # Partitions that name their QoS (AllowQos) show them; one that names none takes any.
        named = [dict(flat[0], qos=["fast", "slow"]), dict(flat[1], qos=[])]
        got = blocks.body(dict(self.data(), partitions=named), "partitions:table").splitlines()
        self.assertEqual(got[0], "| 파티션 | 최대 실행 시간 | 노드 | 사용 가능한 QoS |")
        self.assertEqual(
            got[2:], ["| `short` | 하루 | 4대 | `fast`, `slow` |", "| `long` (기본) | 30일 | 4대 | 모두 |"]
        )
        with self.assertRaises(ValueError):
            blocks.body(dict(self.data(), partitions=[]), "partitions:table")

    def test_the_hardware_table_says_what_a_node_of_each_partition_has(self):
        rows = [
            {"name": "cpu", "nodes": 20, "gpus": 0, "gpu_types": [], "cpus": 112, "memory_mb": 515072},
            {"name": "big", "nodes": 2, "gpus": 8, "gpu_types": ["a100"], "cpus": 256, "memory_mb": 2063360},
        ]
        got = blocks.body(dict(self.data(), partitions=rows), "partitions:hardware").splitlines()
        self.assertEqual(
            got,
            [
                "| 파티션 | 노드 | 노드당 CPU | 노드당 메모리 | 노드당 GPU |",
                "|---|---|---|---|---|",
                "| `cpu` | 20대 | 112개 | 503 GiB | - |",
                "| `big` | 2대 | 256개 | 2,015 GiB | A100 8장 |",
            ],
        )
        cpu_only = blocks.body(dict(self.data(), partitions=rows[:1]), "partitions:hardware").splitlines()[0]
        self.assertEqual(cpu_only, "| 파티션 | 노드 | 노드당 CPU | 노드당 메모리 |")
        with self.assertRaises(ValueError):
            blocks.body(dict(self.data(), partitions=[dict(rows[0], cpus=0)]), "partitions:hardware")

    def test_the_qos_table_tells_how_a_job_gets_each(self):
        """2026-12-14: a page typed its QoS by hand; the table comes from the accounting
        file, how a job gets each from the submit policy."""
        rows = [
            {"name": "fast", "partitions": ["p"], "tier": 2, "preempt": ["slow"], "times": [{"partitions": ["p"], "seconds": 86400}], "shared": False, "cpus_of_cpu_jobs": False,
             "max_cpus_per_person": 1024, "own": False, "shares_license": [], "running_per_person": None,
             "by_time": {"max_seconds": 86400, "first": True}, "gpu_default": False},
            {"name": "slow", "partitions": ["p"], "tier": 1, "preempt": [], "times": [{"partitions": ["p"], "seconds": None}], "shared": False, "cpus_of_cpu_jobs": False,
             "max_cpus_per_person": None, "own": False, "shares_license": [], "running_per_person": None,
             "by_time": {"max_seconds": None, "first": False}, "gpu_default": False},
            {"name": "gpu", "partitions": ["g"], "tier": 1, "preempt": [], "times": [{"partitions": ["p"], "seconds": 86400}], "shared": False, "cpus_of_cpu_jobs": False,
             "max_cpus_per_person": None, "own": False, "shares_license": [], "running_per_person": None,
             "by_time": None, "gpu_default": True},
            {"name": "top", "partitions": ["g"], "tier": 2, "preempt": ["gpu"], "times": [{"partitions": ["p"], "seconds": 86400}], "shared": False, "cpus_of_cpu_jobs": False,
             "max_cpus_per_person": None, "own": False, "shares_license": ["top", "lab"], "running_per_person": 1,
             "by_time": None, "gpu_default": False},
            {"name": "lab", "partitions": ["g"], "tier": 2, "preempt": [], "times": [{"partitions": ["g"], "seconds": 604800}], "shared": False, "cpus_of_cpu_jobs": False,
             "max_cpus_per_person": None, "own": True, "shares_license": ["top", "lab"], "running_per_person": 1,
             "by_time": None, "gpu_default": False},
        ]  # fmt: skip
        got = blocks.body(dict(self.data(), qos=rows), "qos:table")
        self.assertEqual(
            got.splitlines(),
            [
                "| QoS | 파티션 | 단계 | 선점하는 QoS | 최대 실행 시간 | 사용자당 CPU | 사용자당 동시 실행 잡 | 대상 잡 |",
                "|---|---|---|---|---|---|---|---|",
                "| `fast` | `p` | 2 | `slow` | 하루 | 1,024개 | - | `--time`이 하루 이하인 CPU 잡 (`--time`을 지정하지 않은 잡 포함) |",
                "| `slow` | `p` | 1 | 없음 | 제한 없음 | - | - | `--time`이 하루보다 긴 CPU 잡 |",
                "| `gpu` | `g` | 1 | 없음 | 하루 | - | - | GPU 파티션에서 `--qos`를 지정하지 않은 잡 |",
                "| `top` | `g` | 2 | `gpu` | 하루 | - | `top`, `lab` 합산 1개 | `--qos=top` 옵션을 지정한 잡 |",
                "| `lab` | `g` | 2 | 없음 | 7일 | - | `top`, `lab` 합산 1개 | `--qos=lab` 옵션을 지정한 잡 (승인받은 사용자만) |",
            ],
        )
        with self.assertRaises(ValueError):
            blocks.body(dict(self.data(), qos=[]), "qos:table")

    def test_the_qos_table_says_what_a_qos_of_both_kinds_of_jobs_gives_each(self):
        base = {
            "preempt": [],
            "own": False,
            "cpus_of_cpu_jobs": True,
            "partitions": ["p", "g", "h"],
            "shared": True,
        }
        rows = [
            {**base, "name": "low", "tier": 1, "times": [{"partitions": ["p"], "seconds": 30 * 86400}, {"partitions": ["g", "h"], "seconds": 86400}],
             "max_cpus_per_person": 1024, "shares_license": [], "running_per_person": None,
             "by_time": {"max_seconds": None, "first": False}, "gpu_default": True},
            {**base, "name": "high", "tier": 2, "times": [{"partitions": ["p", "g", "h"], "seconds": 86400}],
             "max_cpus_per_person": 256, "shares_license": ["high"], "running_per_person": 1,
             "by_time": {"max_seconds": 86400, "first": True}, "gpu_default": False},
        ]  # fmt: skip
        self.assertEqual(
            blocks.body(dict(self.data(), qos=rows), "qos:table").splitlines()[2:],
            [
                "| `low` | `p`, `g`, `h` | 1 | 없음 | `p`: 30일<br>`g`, `h`: 하루 | 1,024개 (CPU 잡만 집계) | - | "
                "`--time`이 하루보다 긴 CPU 잡, GPU 파티션에서 `--qos`를 지정하지 않은 잡 |",
                "| `high` | `p`, `g`, `h` | 2 | 없음 | 하루 | 256개 (CPU 잡만 집계) | 1개 (GPU 잡만 집계) | "
                "`--time`이 하루 이하인 CPU 잡 (`--time`을 지정하지 않은 잡 포함), `--qos=high` 옵션을 지정한 GPU 잡 |",
            ],
        )

    def test_each_kind_of_job_has_its_table_of_the_qos(self):
        """2026-12-31: one table for both kinds gave a figure of the CPU jobs to the GPU jobs."""

        def tier(name, days, **more):
            return {"name": name, "default": name == "low", "max_seconds": days and days * 86400,
                    "max_cpus_per_person": None, "team_gpus": False, "sessions": name == "high",
                    "preempts": ["low"] if name == "high" else [],
                    "preempted_by": ["high"] if name == "low" else [], **more}  # fmt: skip

        policy = dict(self.data()["policy"], interactive_team_qos=True)
        tiers = {"cpu": [tier("low", 7), tier("high", 1, max_cpus_per_person=1256)],
                 "gpu": [tier("low", 1), tier("high", None, team_gpus=True)]}  # fmt: skip
        got = blocks.body(dict(self.data(), policy=policy, tiers=tiers), "qos:kinds").splitlines()
        self.assertEqual(
            [line for line in got if line and not line.startswith("|--")],
            [
                "**CPU 잡**",
                "| QoS | 최대 실행 시간 | 사용자당 CPU 한도 | 이 잡이 선점하는 잡 | 이 잡을 선점하는 잡 |",
                "| `low` (기본값) | 7일 | 제한 없음 | 없음 | `high` QoS의 CPU 잡 |",
                "| `high` | 하루 | 1,256개 | `low` QoS의 CPU 잡 | 없음 |",
                "**GPU 잡**",
                "| QoS | 최대 실행 시간 | GPU 한도 | GPU 잡 제출 방법 | 이 잡이 선점하는 잡 | 이 잡을 선점하는 잡 |",
                "| `low` (기본값) | 하루 | 제한 없음 | `sbatch` | 없음 | `high` QoS의 GPU 잡 |",
                "| `high` | 제한 없음 | 팀별 한도 | `sbatch`, `srun`, `salloc` | `low` QoS의 GPU 잡 | 없음 |",
            ],
        )
        # One table where both kinds get the same, and a column only where it tells something.
        alike = [tier("low", 7), tier("high", 7)]
        policy = dict(policy, interactive_team_qos=False)
        got = blocks.body(dict(self.data(), policy=policy, tiers={"cpu": alike, "gpu": alike}), "qos:kinds")
        self.assertEqual(
            got.splitlines()[::3],
            [
                "| QoS | 최대 실행 시간 | 이 잡이 선점하는 잡 | 이 잡을 선점하는 잡 |",
                "| `high` | 7일 | `low` QoS의 잡 | 없음 |",
            ],
        )
        with self.assertRaises(ValueError):
            blocks.body(dict(self.data(), tiers={"cpu": [], "gpu": []}), "qos:kinds")

    def test_the_qos_by_time_is_said_in_one_line_shortest_first(self):
        """2026-12-20: two pages typed the time limits that pick a CPU job's QoS."""

        def step(name, top, first=False):
            return {"name": name, "by_time": {"max_seconds": top, "first": first}}

        rows = [step("long", None), step("medium", 604800), step("short", 86400, True),
                {"name": "low", "by_time": None}]  # fmt: skip
        got = blocks.body(dict(self.data(), qos=rows), "qos:by-time")
        self.assertEqual(got, "하루 이하는 `short`, 7일 이하는 `medium`, 7일 초과는 `long`\n")
        self.assertEqual(blocks.qos_spans(dict(self.data(), qos=rows)), {"하루", "7일"})
        with self.assertRaises(ValueError):
            blocks.body(dict(self.data(), qos=rows[3:]), "qos:by-time")

    def test_a_command_is_named_only_when_the_cluster_has_it(self):
        self.assertEqual(blocks.body(self.data(), "command:usage:storage"), "`usage storage`\n")
        self.assertEqual(blocks.body(self.data(), "command:usage:storage:what"), "내 사용량\n")
        with self.assertRaises(SystemExit):
            blocks.body(self.data(), "command:du-me")

    def test_the_measured_speeds_rounded_as_about(self):
        d = self.data()
        self.assertEqual(blocks.storage(d, "/home", "seq"), "읽기 약 1.2 GiB/s, 쓰기 약 0.8 GiB/s")
        self.assertEqual(blocks.storage(d, "/home", "random"), "읽기 초당 약 1,600번, 쓰기 초당 약 480번")

    def test_the_refusals_follow_the_limits_the_cluster_sets(self):
        none = blocks.submit_refusals(self.data())
        self.assertEqual(none, "\n")
        out = blocks.submit_refusals(
            self.data(max_submit_jobs=500, submit_holds=True, submit_holds_disk=True)
        )
        self.assertIn("**500개**", out)
        self.assertIn("### `Ended on`", out)
        self.assertIn("### `Disk on`", out)
        self.assertIn("`usage storage`", out, "the disk refusal points at the command")
        holds = blocks.submit_refusals(self.data(submit_holds=True))
        self.assertNotIn("Disk on", holds, "disk holds off")
        self.assertNotIn("개**", holds, "no cap")

    def test_join_and_unban_follow_the_bot(self):
        d = self.data()
        self.assertIn("`/c join`", blocks.body(d, "bot:join"))
        self.assertIn("`/c unban`", blocks.body(d, "bot:unban_agents"))
        off = dict(d, services=dict(d["services"], bot=False), bot={})
        self.assertIn("관리자", blocks.body(off, "bot:join"))
        self.assertIn("관리자", blocks.body(off, "bot:unban_agents"))

    def test_a_request_the_bot_does_not_take_goes_to_the_administrators(self):
        d = self.data()
        subs = [s for s in d["bot"]["subcommands"] if s["name"] not in ("join", "leave")]
        d = dict(d, bot=dict(d["bot"], subcommands=subs))
        for name in ("bot:join", "bot:leave"):
            self.assertIn("관리자", blocks.body(d, name), name)
            self.assertNotIn("/c", blocks.body(d, name), name)
        self.assertIn("`/c unban`", blocks.body(d, "bot:unban"))


class NobodyTold(unittest.TestCase):
    """A cluster that tells nobody (services.notify none, cluster_notify_medium): the
    policy page is the notice, so every rule says what is done and when, and no sentence
    promises a DM, a warning or a repeat (site_facts drops the notice from each action)."""

    USAGE = {"usage": {"summary": "s", "summary_ko": "현황", "usage": "usage", "options": [], "subcommands": [
        {"name": n, "summary_ko": n, "options": []} for n in ("gpu", "storage", "io", "login-node")]}}  # fmt: skip

    def data(self, **values):
        rules = [
            dict(r, action=", ".join(a for a in r["action"].split(", ") if a != "notice"),
                 values={**r["values"], **values.get(r["id"], {})})
            for r in DATA["rules"]
        ]  # fmt: skip
        return dict(DATA, rules=rules, commands={**DATA["commands"], **self.USAGE},
                    services=dict(DATA["services"], notify="none"))  # fmt: skip

    def test_no_rule_promises_a_notice(self):
        d = self.data()
        for block in ("rule:gpu-idle", "rule:scratch-purge", "rule:ssh-rate", "rule:io-heavy", "rule:outbound-connections",
                      "rule:tunnel", "rule:gpu-outside-job", "rule:process-outside-job", "rule:container-outside-slurm",
                      "quota:section"):  # fmt: skip
            with self.subTest(block=block):
                text = blocks.body(d, block)
                for promise in ("DM", "메일", "알려 드", "미리"):
                    self.assertNotIn(promise, text)
        self.assertEqual(
            blocks.body(d, "rule:gpu-idle"),
            "할당받은 GPU 중 **한 장이라도** 쓰지 않은 채 **2시간**이 지나면 잡이 **자동으로 취소**됩니다. "
            "냉각 불량 등 이상이 감지된 GPU는 제외합니다.\n",
        )
        self.assertIn("**14일 뒤**에 정리합니다", blocks.body(d, "rule:scratch-purge"))
        io = blocks.body(d, "rule:io-heavy")
        self.assertIn("**1시간**이 되면, 내 잡과 로그인 노드 프로세스 중 점유율이 높은 것부터", io)
        self.assertNotIn("**15분**", io, "no notice step")
        self.assertIn("때까지 자동으로 취소합니다", io)
        self.assertEqual(blocks.body(d, "rule:outbound-connections").count("거부됩니다"), 1)

    def test_no_figure_of_a_notice_step(self):
        d = self.data()
        self.assertEqual(blocks.body(d, "rule:gpu-idle:cancel"), "2시간\n")
        for gone in ("rule:gpu-idle:warn", "rule:io-heavy:lead"):
            with self.subTest(block=gone), self.assertRaises(SystemExit):
                blocks.body(d, gone)

    def test_a_cluster_that_tells_nobody_has_no_medium(self):
        with self.assertRaises(ValueError):
            blocks.told(self.data())

    def test_without_a_cancel_the_rule_is_shown_where_one_looks(self):
        d = self.data(**{"gpu-idle": {"cluster_cancel_idle_gpus": "report"}})
        self.assertIn("`usage gpu`에 표시됩니다", blocks.body(d, "rule:gpu-idle"))


if __name__ == "__main__":
    unittest.main()
