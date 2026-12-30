"""usage, end to end against the fake Slurm: the exit status an agent reads (2 you called
it wrong, 3 retry later), the help naming the JSON keys, one completion of every
subcommand (the owner's single command, 2026-11-27)."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from common import run_tool
from tool_config import rules_file

from cluster_tools import i18n, order, qos, render, rules, usage


class Usage(unittest.TestCase):
    def run_with(self, cfg, *args, path=True):
        with tempfile.TemporaryDirectory() as d:
            file = Path(d) / "usage.json"
            if cfg is not None:
                file.write_text(json.dumps(rules_file(cfg)))
            return run_tool("usage", *args, env={"CLUSTER_TOOLS_USAGE_CONFIG": str(file)}, path=path)

    def test_a_wrong_call_is_2_and_a_silent_source_3(self):
        self.assertEqual(self.run_with({"prometheus_url": ""}, "--bogus").returncode, 2)
        self.assertEqual(self.run_with(None).returncode, 2, "no rules file: could not run")
        done = self.run_with({"prometheus_url": ""}, "--json", path=False)  # no Slurm on this host
        self.assertEqual(done.returncode, 3, done.stderr)
        doc = json.loads(done.stdout)
        self.assertEqual((doc["schema"], doc["status"]), (1, 3))
        self.assertEqual({r["rule"]: r["state"] for r in doc["rules"]}["queued-jobs"], "?")

    def test_someone_else_is_shown_only_by_a_name_that_resolves(self):
        """usage -u NAME showed the caller's own figures under NAME when NAME did not
        resolve: the caller's uid stood in for it."""
        done = self.run_with({"prometheus_url": ""}, "-u", "no-such-login-x9", "--json")
        self.assertEqual((done.returncode, done.stdout), (2, ""), done.stderr)
        self.assertIn("no account no-such-login-x9", done.stderr)
        # The caller under their own name keeps the stand-in (a directory that does not
        # answer): the same as without -u, here a host without Slurm.
        done = self.run_with({"prometheus_url": ""}, "-u", "user1", "--json", path=False)
        self.assertEqual(done.returncode, 3, done.stderr)

    def test_one_source_down_hides_no_other_rule(self):
        """A Prometheus that did not answer, or an end nobody could read, ended `usage submit`
        before it said a word of the caps on jobs."""
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "user1").write_text("{")
            cfg = {"prometheus_url": "http://127.0.0.1:9", "disk": {"holds_on": True}, "ends_dir": d}
            done = self.run_with(cfg, "submit", "--json")
        self.assertEqual((done.returncode, done.stderr), (3, ""))
        states = {r["rule"]: r["state"] for r in json.loads(done.stdout)["rules"]}
        self.assertEqual((states["disk"], states["membership-end"]), ("?", "?"))
        self.assertNotEqual(states["queued-jobs"], "?")

    def test_a_cluster_without_disk_limits_is_not_unknown_for_want_of_a_prometheus(self):
        """`usage submit` showed a rule the cluster does not run as one whose source is gone,
        and ended with 3."""
        done = self.run_with({"prometheus_url": "", "queued": {}}, "submit", "--json")
        states = {r["rule"]: r["state"] for r in json.loads(done.stdout)["rules"]}
        self.assertEqual((done.returncode, states["disk"]), (0, "off"))

    def test_login_limits_nobody_can_read_hide_no_other_rule(self):
        cfg = rules_file({"login": {"TasksMax": 10}, "queued": {}})
        for broken in ("login_sample", "login"):
            with (
                self.subTest(broken=broken),
                mock.patch.object(rules, broken, side_effect=PermissionError(13, "no")),
            ):
                rows = {r.rule: r for r in rules.overview("kim", cfg, uid=1 << 30, prom=None)}
                self.assertEqual(len(rows), len(rules.RULES))
        self.assertEqual(
            (rows["login-limits"].state, rows["login-limits"].when), ("?", "이 계정으로 읽기 불가")
        )

    def test_the_help_lists_the_subcommands_and_the_json_keys(self):
        text = run_tool("usage", "--help").stdout
        for sub in usage.GROUP.subs:
            self.assertIn(f"  {sub} ", text)
        for key in rules.JSON_KEYS:
            self.assertIn(key, text)
        for sub in usage.GROUP.subs:
            self.assertEqual(run_tool("usage", sub, "-h").returncode, 0, sub)

    def test_one_completion_names_every_subcommand(self):
        text = run_tool("usage", "--completion", "bash").stdout
        self.assertIn("complete -F _usage usage", text)
        for sub in usage.GROUP.subs:
            self.assertIn(f"        {sub})", text)


class ScreenTests(unittest.TestCase):
    """What a person reads: four columns, a line where something of theirs is, the figures
    first (2026-12-26: a column of commands and one mostly empty took the room)."""

    def screen(self, rows, cols=120, **kw):
        with i18n.language(i18n.EN_LANG):
            return usage.table(rows(), render.Theme(color=False, cols=cols), "Usage of kim", **kw)

    @staticmethod
    def rows():
        return [
            rules.row("disk", "1T", "10T", "ok"),
            rules.row("tunnel", i18n.tr("해당 없음"), i18n.tr("금지"), "ok"),
            rules.places("ssh-rate", [rules.Part("n1", "2", "100", "ok")]),
            rules.places("running-limits", [rules.Part("QoS a x", "0", "8", "ok", "full: jobs wait"),
                                            rules.Part("QoS b x", "0", "8", "ok")]),
            rules.row("membership-end", "x", "", "off"),
        ]  # fmt: skip

    def test_the_jobs_first_a_group_a_heading_and_no_column_of_commands(self):
        text = self.screen(self.rows)
        self.assertRegex(text, r"RULE +NOW +LIMIT +STATE\n")
        self.assertRegex(text, r"(?s)Jobs ─.*Storage ─.*Login nodes ─.*Network ─")
        self.assertNotIn("usage", text.replace("Usage of kim", ""))
        self.assertIn("SSH session rate (n1)", text, "one place: one line")
        self.assertRegex(text, r"QoS a x +0 +8 +full: jobs wait")
        self.assertRegex(text.splitlines()[0], r"Usage of kim +all ok$")
        self.assertNotIn("Account", text, "a rule not run here")

    def test_a_rule_with_nothing_of_theirs_is_named_once_under_the_table(self):
        text = self.screen(self.rows, every=False)
        self.assertNotIn("Network", text)
        self.assertRegex(text, r"Nothing of yours under the other rules: Tunnel programs")

    def test_what_presses_is_counted_first_and_says_what_follows(self):
        rows = lambda: [rules.row("disk", "11T", "10T", "act", "held"), rules.row("io-heavy", "?", "", "?")]  # noqa: E731
        text = self.screen(rows)
        self.assertRegex(text.splitlines()[0], r"1 acting on you now +1 unknown$")
        self.assertIn("act: held", text)
        with i18n.language(i18n.EN_LANG):
            below = usage.more(rows(), render.Theme(color=False, cols=120))
        self.assertIn("usage storage: more on Storage limit", below)
        self.assertIn("usage io: more on", below)
        self.assertIn("Details: usage gpu, storage, io, submit, login-node, actions", below)

    def test_every_width_keeps_a_place_under_its_rule(self):
        for cols in (60, 80, 100, 170):
            for line in self.screen(self.rows, cols=cols).splitlines():
                self.assertLessEqual(render.width(line), cols)
                if "QoS a" in line:
                    self.assertTrue(line.startswith("    "), (cols, line))


class OrderTests(unittest.TestCase):
    def test_every_list_of_accounts_and_qos_has_the_sites_order(self):
        """The caps on queued jobs were listed by name, l before d nowhere else."""
        cap = {"set": True, "infinite": False, "number": 10}
        assoc = {"associations": [{"user": "kim", "account": a, "qos": ["hi_d", "hi_l"],
                                   "max": {"jobs": {"total": cap, "active": cap}}} for a in ("d", "l", "z")]}  # fmt: skip
        qos_data = {
            "qos": [
                {"name": q, "limits": {"max": {"jobs": {"per": {"user": cap}}}}} for q in ("hi_d", "hi_l")
            ]
        }
        site = {"account_order": ["l", "d"], "qos_order": ["hi_l", "hi_d"]}
        with mock.patch.object(order, "_rules", lambda path: site):
            found = rules.queued(
                "kim", {"jobs": []}, assoc, qos_data, {"warn_fraction": 0.9, "job_accounts": []}
            )
            limits = qos.account_limits(assoc, None, "kim")
        self.assertEqual([p.name for p in found.parts], ["l", "d", "z", "QoS hi_l", "QoS hi_d"])
        self.assertEqual([a["account"] for a in limits], ["l", "d", "z"])

    def test_what_preempts_is_listed_as_the_table_is(self):
        def one(name, *victims):
            return {"name": name, "preempt": {"list": list(victims)}}

        data = {"qos": [one("a"), one("b", "a"), one("top", "a", "b")]}
        with mock.patch.object(order, "_rules", lambda path: {"qos_order": ["top", "b", "a"]}):
            model = qos.build(data, {"associations": []}, None, "kim", False)
        rows = {r["name"]: r for r in model["qos"]}
        self.assertEqual((rows["top"]["preempts"], rows["a"]["preempted_by"]), (["b", "a"], ["top", "b"]))

    def test_a_quota_shared_by_a_qos_says_whose_figures_it_is(self):
        with mock.patch.object(qos, "person_limits", return_value=[
            {"where": "QoS a", "what": "x", "used": 1, "everyone": 8, "limit": 8, "team": ""}
        ]), i18n.language(i18n.EN_LANG):  # fmt: skip
            part = rules.running("kim", {}, {}, None).parts[0]
        self.assertEqual((part.mine, part.limit, part.when),
                         ("1", "8 for the whole QoS, 8 in use", "full: jobs wait"))  # fmt: skip


if __name__ == "__main__":
    unittest.main()
