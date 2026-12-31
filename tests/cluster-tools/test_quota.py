"""Teams and their quotas of GPUs (cluster_tools.quota): an account is a team, a QoS a tier."""

import re
import sys
import unittest
from unittest import mock

from common import ROLES
from cluster_tools import cards, i18n, metrics, order, qos, quota, render, rules, slurm

sys.path.insert(0, str(ROLES.parent / "plugins/module_utils"))
import slurm_accounting_spec as accounting  # noqa: E402

ANSI = re.compile(r"\033\[[0-9;]*m")
ORDER = {"account_order": ["root", "staff", "lab", "red", "red1", "red2", "blue", "proj"],
         "qos_order": ["low", "medium", "high", "urgent"]}  # fmt: skip


def account(name, parent, tiers=("low", "high"), **limits):
    total = [{"type": "license", "name": k, "count": n} for k, n in limits.items()]
    return {"account": name, "parent_account": parent, "qos": list(tiers), "max": {"tres": {"total": total}}}


def person(name, of):
    return {"user": name, "account": of, "qos": ["low", "high"], "default": {"qos": "low"}}


ASSOC = {"associations": [
    account("root", "", ()), account("staff", "root"), account("lab", "root"),
    account("red", "lab", high_a10=8, high_a30=0), account("red1", "red"), account("red2", "red"),
    account("blue", "lab", high_a10=2), account("proj", "lab", ("high",), high_a10=1),
    person("ann", "red1"), person("ann", "proj"), person("bob", "red2"), person("cy", "blue"), person("op", "staff"),
]}  # fmt: skip
QOS = {"qos": [{"name": n, "priority": {"set": True, "number": p}}
               for n, p in (("low", 1), ("medium", 2), ("high", 3), ("urgent", 4))]}  # fmt: skip


def job(user, of, tier, state="RUNNING", **gpus):
    held = ",".join(f"gres/gpu:{t}={n}" for t, n in gpus.items())
    return {"user_name": user, "account": of, "qos": tier, "job_state": [state], "partition": "a10",
            "tres_alloc_str": f"cpu=4,gres/gpu={sum(gpus.values())},{held}"}  # fmt: skip


JOBS = {"jobs": [
    job("ann", "red1", "high", a10=2), job("bob", "red2", "high", a10=3), job("bob", "red2", "low", a10=4),
    job("bob", "red2", "high", "PENDING", a10=1), job("ann", "proj", "high", a10=1), job("op", "staff", "urgent", a10=1),
]}  # fmt: skip


class TeamTests(unittest.TestCase):
    def setUp(self):
        given = mock.patch.object(order, "_rules", lambda path: ORDER)
        given.start()
        self.addCleanup(given.stop)
        self.teams = quota.Teams(ASSOC, QOS, JOBS)

    def test_the_team_is_the_account_with_the_quota_not_the_group_below_it(self):
        self.assertEqual(self.teams.names, ["red", "blue", "proj"])
        self.assertEqual([self.teams.of(u) for u in ("ann", "bob", "cy", "op", "nobody")],
                         [["red", "proj"], ["red"], ["blue"], [], []])  # fmt: skip
        jobs = (("red1", "ann"), ("proj", "ann"), ("staff", "bob"), ("staff", "op"), ("lab", "nobody"))
        self.assertEqual([self.teams.of_job(*j) for j in jobs], [["red"], ["proj"], ["red"], [], []])

    def test_what_a_team_holds_is_its_running_jobs_of_that_tier_alone(self):
        rows = {r["team"]: r["gpu"] for r in self.teams.rows}
        self.assertEqual(rows["red"], {"a10": {"used": 5, "limit": 8}, "a30": {"used": 0, "limit": 0}})
        self.assertEqual(rows["blue"], {"a10": {"used": 0, "limit": 2}, "a30": {"used": 0, "limit": None}})
        self.assertEqual(rows["proj"]["a10"], {"used": 1, "limit": 1})
        self.assertIsNone(quota.Teams(ASSOC, QOS, None).rows[0]["gpu"]["a10"]["used"], "not read is not 0")

    def test_the_qos_is_a_column_only_where_the_quotas_are_of_several(self):
        plain = render.Theme(color=False, cols=100)
        text = quota.show(plain, self.teams.names, self.teams.rows, self.teams.columns)
        self.assertRegex(text, r"Teams +GPU quota in use on high\n +TEAM +A10")
        rows = [*self.teams.rows, {**self.teams.rows[0], "qos": "top"}]
        text = quota.show(plain, self.teams.names, rows, self.teams.columns)
        self.assertRegex(text, r"Teams +GPU quota in use\n +TEAM +QOS +A10")
        self.assertRegex(text, r"(?m)^  red +top +5/8 ")
        self.assertRegex(text, r"(?m)^  total +1[01]/")

    def test_the_total_is_the_teams_alone(self):
        """An account below a team has a part of its quota: added to it, eight GPUs were twelve."""
        assoc = {"associations": [*ASSOC["associations"], account("red3", "red", high_a10=4)]}
        teams = quota.Teams(assoc, QOS, JOBS)
        self.assertIn("red3", [r["team"] for r in teams.rows])
        text = quota.show(render.Theme(color=False, cols=100), teams.names, teams.rows, teams.columns)
        self.assertRegex(text, r"(?m)^  total +6/11 ")

    def test_the_license_is_the_one_the_accounting_file_writes(self):
        self.assertEqual(
            quota._license(accounting.gpu_license("high", "a10"), ["low", "high"]), ("high", "a10")
        )
        self.assertEqual(quota._license("very_high_a10", ["high", "very", "very_high"]), ("very_high", "a10"))
        for name in ("high", "cpu", "matlab_a10", "high_"):
            self.assertIsNone(quota._license(name, ["low", "high"]), name)

    def test_a_cluster_without_teams_shows_none(self):
        plain = {"associations": [account("root", ""), account("lab", "root"), person("ann", "lab")]}
        for teams in (
            quota.Teams(plain, QOS, JOBS),
            quota.Teams(None, QOS, JOBS),
            quota.Teams(ASSOC, None, JOBS),
        ):
            self.assertEqual((teams.names, teams.rows, teams.of("ann")), ([], [], []))

    def test_each_team_has_its_colour_and_always_its_name(self):
        t = render.Theme(color=True, cols=100)
        text = quota.show(t, self.teams.names, self.teams.rows, self.teams.columns, ["red"])
        places = [i for i, _ in enumerate(self.teams.names)]
        for i, name in zip(places, self.teams.names):
            self.assertIn(f"{t.team(i)}{name}\033[0m", text)
        self.assertNotRegex(text, r"\033\[(4\d|10\d)[;m]", "nothing is drawn on a colour")
        self.assertEqual(len({t.team(i) for i in range(len(render.TEAM_ACCENTS))}), len(render.TEAM_ACCENTS))
        self.assertEqual(t.team(99), "sub", "past the last: no other team's colour")
        plain = quota.show(
            render.Theme(color=False, cols=100), self.teams.names, self.teams.rows, self.teams.columns
        )
        self.assertRegex(plain, r"(?m)^  red +5/8 ")
        self.assertRegex(ANSI.sub("", text), r"(?m)^▌ red +5/8 ")


class CommandTests(unittest.TestCase):
    RULES = {**ORDER, "job_accounts": [], "cpu_job_license": "cpu", "job_rules": {
        "low": {"cpu": {"max_wall": 43200}, "gpu": {"max_wall": 1440}},
        "medium": {"cpu": {"max_wall": 10080}}, "high": {"cpu": {"max_wall": 1440}, "gpu": {"max_wall": None}}}}  # fmt: skip
    PARTS = {"partitions": [{"name": n, "maximums": {"time": {"set": True, "number": m}}} for n, m in
                            (("a10", 10080), ("cpu", 43200))]}  # fmt: skip

    def setUp(self):
        for where, name, value in (
            (order, "_rules", lambda path: ORDER),
            (qos.pools, "without_gpus", lambda: {"cpu"}),
        ):
            given = mock.patch.object(where, name, value)
            given.start()
            self.addCleanup(given.stop)

    def test_qos_shows_the_teams_and_marks_your_own(self):
        model = qos.build(QOS, ASSOC, JOBS, "ann", show_all=True, cfg=self.RULES)
        self.assertEqual((model["teams_mine"], len(model["teams"])), (["red", "proj"], 3))
        text = ANSI.sub("", qos.show(render.Theme(color=False, cols=120), model))
        self.assertRegex(text, r"(?m)^▌ red +5/8 ")
        self.assertRegex(text, r"(?m)^  blue +0/2 ")
        mine = qos.build(QOS, ASSOC, JOBS, "ann", mine_only=True, cfg=self.RULES)
        self.assertEqual([r["team"] for r in mine["teams"]], ["red", "proj"])

    def test_a_qos_says_how_long_each_kind_of_job_may_run(self):
        model = qos.build(QOS, ASSOC, JOBS, "ann", show_all=True, parts_data=self.PARTS, cfg=self.RULES)
        times = {
            r["name"]: {p: t["seconds"] for t in r["times"] for p in t["partitions"]} for r in model["qos"]
        }
        day = 86400
        self.assertEqual(times["low"], {"cpu": 30 * day, "a10": day})
        self.assertEqual(times["medium"], {"cpu": 7 * day}, "no job with GPUs runs on it")
        self.assertEqual(times["high"], {"cpu": day, "a10": 7 * day})

    def test_usage_says_the_teams_quota_beside_what_you_hold_of_it(self):
        data = {"qos": QOS, "associations": ASSOC, "partitions": self.PARTS}
        rows = [r for r in qos.person_limits("ann", JOBS, data.get, self.RULES) if r["team"]]
        self.assertEqual([(r["where"], r["what"], r["used"], r["everyone"], r["limit"]) for r in rows],
                         [("Team red high", "a10", 2, 5, 8), ("Team proj high", "a10", 1, 1, 1)])  # fmt: skip
        with i18n.language(i18n.EN_LANG):
            part = rules.running("ann", self.RULES, JOBS, data.get).parts[1]
        self.assertEqual((part.limit, part.when), ("1 for the whole team, 1 in use", "full: jobs wait"))

    def test_an_account_below_a_team_with_a_quota_of_its_own_has_no_colour(self):
        theme = mock.Mock(color=True, team=lambda place: "x")
        self.assertEqual(
            quota.team_cell(theme, ["red"], "red", "red-sub"),
            [("red", "x"), (",", "faint"), ("red-sub", "text")],
        )
        self.assertEqual(quota.team_cell(theme, ["red"]), [("-", "faint")])


class MessageTests(unittest.TestCase):
    def test_the_metric_names_each_persons_teams(self):
        with mock.patch.object(order, "_rules", lambda path: ORDER):
            text = metrics.user_teams({"associations": ASSOC, "qos": QOS}.get)
        self.assertEqual([line for line in text.splitlines() if line[0] != "#"],
                         ['slurm_user_teams{user="ann",teams="red, proj"} 1', 'slurm_user_teams{user="bob",teams="red"} 1',
                          'slurm_user_teams{user="cy",teams="blue"} 1'])  # fmt: skip

        def down(kind):
            raise slurm.Failed("no answer")

        self.assertEqual(metrics.user_teams(down), "")
        self.assertEqual(metrics.user_teams({"associations": {"associations": []}, "qos": QOS}.get), "")

    def test_a_message_names_a_person_with_their_team(self):
        self.addCleanup(cards.set_teams, None)
        cards.set_teams({"ann": "red, proj"})
        table = cards.grid(("user", "used"), [("ann", "1G"), ("op", "2G"), ("", "3G")])
        self.assertIn("ann (red, proj)", table)
        self.assertNotIn("op (", table)
        cards.set_teams({})
        self.assertNotIn("(", cards.grid(("user", "used"), [("ann", "1G")]))


if __name__ == "__main__":
    unittest.main()
