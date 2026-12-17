"""roles/slack_defaults: the administrators' user group's ID, looked up by its handle
when the site gives none (a configured ID wins), read by every role that mentions the
administrators through slack_admin_mention, which run this role first."""

import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/lib"))
import in_tree  # noqa: E402
from repo_scan import role_var_files, tracked  # noqa: E402
from ansible_yaml import condition, load, render, role_variables  # noqa: E402

slack = in_tree.load("plugins/filter/slack.py")
TASKS = load("roles/slack_defaults/tasks/main.yml")
LOOKUP = next(t for t in TASKS if "block" in t)
ID_CHECK = next(t for t in TASKS if "assert" in t)
# A Slack mention of everyone in a channel.
BROADCAST = re.compile(r"<!(?:channel|here|everyone)\b")
# The one other mention a site sets: who an announcement notifies (<!here>), its default in slack_defaults and its commented copy in config.example.
ANNOUNCE = re.compile(r"#?slack_announce_mention: ")
GROUPS = {"ok": True, "usergroups": [{"id": "S1", "handle": "gpu"}, {"id": "S2", "handle": "sysadmin"}]}


class Filter(unittest.TestCase):
    def test_the_handle_with_or_without_its_at(self):
        self.assertEqual(slack.slack_usergroup_id(GROUPS, "@sysadmin"), "S2")
        self.assertEqual(slack.slack_usergroup_id(GROUPS, "sysadmin"), "S2")

    def test_not_found_or_slack_refusing_is_empty(self):
        self.assertEqual(slack.slack_usergroup_id(GROUPS, "@nobody"), "")
        self.assertEqual(slack.slack_usergroup_id({"ok": False, "error": "missing_scope"}, "@sysadmin"), "")
        self.assertEqual(slack.slack_usergroup_id({}, "@sysadmin"), "")
        self.assertEqual(slack.slack_usergroup_id(GROUPS, ""), "")


BASE = {"slack_admin_group_id": "", "slack_admin_group": "@sysadmin", "slack_bot_token": "xoxb-x"}


def facts(values):
    """VALUES with the facts the role's tasks before the lookup set."""
    out = dict(values)
    for task in TASKS[: TASKS.index(LOOKUP)]:
        for name, value in (task.get("set_fact") or {}).items():
            out[name] = render(value, out)
    return out


class Lookup(unittest.TestCase):
    def runs(self, **values):
        return condition(LOOKUP["when"], facts({**BASE, **values}))

    def reported(self, found):
        """The names of the block's tasks that run once the lookup found FOUND: each
        under the block's condition as well as its own, with the facts the block set."""
        values = facts(BASE)
        use = next(t for t in LOOKUP["block"] if "set_fact" in t)
        values.update({k: v for k, v in use["set_fact"].items() if k != "slack_admin_group_id"})
        values.update(slack_admin_group_id=found, _slack_usergroups={"json": GROUPS})
        return [
            t["name"] for t in LOOKUP["block"][LOOKUP["block"].index(use) + 1 :]
            if condition(LOOKUP["when"], values) and condition(t.get("when", []), values)
        ]  # fmt: skip

    def test_the_found_id_is_said_and_a_miss_warned(self):
        """2026-11-25 (ARA 315): the block's condition named the ID and the flag its own
        set_fact sets, so both reports were always skipped and the ID never shown."""
        self.assertEqual(self.reported("S2"), ["Say the group's ID, to pin as slack_admin_group_id"])
        self.assertEqual(self.reported(""), ["Warn that the group was not found"])

    def test_only_without_a_configured_id(self):
        self.assertTrue(self.runs())
        self.assertFalse(self.runs(slack_admin_group_id="S9"), "a configured ID wins")
        self.assertFalse(self.runs(slack_admin_group=""))
        self.assertFalse(self.runs(slack_bot_token=""))
        self.assertFalse(self.runs(_slack_admin_group_looked=True), "once a run")

    def test_the_mention_follows_the_found_id(self):
        use = next(t for t in LOOKUP["block"] if "set_fact" in t)
        values = {"_slack_usergroups": {"json": GROUPS}, "slack_admin_group": "@sysadmin"}
        found = render(use["set_fact"]["slack_admin_group_id"], values)
        self.assertEqual(found, "S2")
        defaults = role_variables("slack_defaults")
        mention = render(defaults["slack_admin_mention"], {"slack_admin_group_id": found})
        self.assertEqual(mention, "<!subteam^S2>")
        self.assertEqual(
            render(defaults["slack_admin_mention"], {"slack_admin_group_id": ""}),
            "",
            "none found: no mention",
        )


class TokenForms(unittest.TestCase):
    """2026-12-17: a Slack token stored as Grafana's client secret failed only at each
    person's sign-in (Slack: bad_client_secret); a token of the wrong kind fails as late.
    The deploy now refuses both, by the forms Slack documents for each kind."""

    VARS = role_variables("slack_defaults")
    CHECK = next(t for t in TASKS if "assert" in t and "_slack_tokens_misplaced" in t["assert"]["that"])

    def misplaced(self, **tokens):
        values = {"slack_bot_token": "", "slack_app_token": "", "slack_manager_token": "", **tokens}
        for name in ("slack_token_forms", "_slack_tokens", "_slack_tokens_misplaced"):
            values[name] = render(self.VARS[name], values)
        return values["_slack_tokens_misplaced"]

    def test_each_token_of_its_kind_passes_and_none_set_is_none_misplaced(self):
        self.assertEqual(self.misplaced(), [])
        self.assertEqual(
            self.misplaced(slack_bot_token="xoxb-1-2-a", slack_app_token="xapp-1-A-1-f",
                           slack_manager_token="xoxe.xoxp-1-z"),  # a rotating one too
            [],
        )  # fmt: skip

    def test_another_kind_or_no_token_is_named_never_shown(self):
        found = self.misplaced(slack_bot_token="xoxp-1-sec", slack_manager_token="0123abcd")
        self.assertEqual(found, ["slack_bot_token (a bot token)", "slack_manager_token (a user token)"])
        self.assertNotIn("sec", " ".join(found))

    def test_the_refusal_comes_before_slack_is_asked(self):
        self.assertLess(TASKS.index(self.CHECK), TASKS.index(LOOKUP))

    def test_a_client_secret_that_is_a_token_is_refused(self):
        any_token = self.VARS["slack_token_form_any"]
        tasks = load("roles/grafana/tasks/present.yml")
        check = next(t for t in tasks if t.get("name") == "Check the sign-in with Slack has what it needs")
        that = check["assert"]["that"]
        base = {"slack_token_form_any": any_token}
        rule = "grafana_slack_client_secret is not match(slack_token_form_any)"
        self.assertIn(rule, that)
        self.assertTrue(condition(rule, {**base, "grafana_slack_client_secret": "0123456789abcdef" * 2}))
        for token in ("xoxb-1-2", "xoxp-1-2", "xapp-1-2", "xoxe.xoxp-1", "xwfp-1"):
            self.assertFalse(condition(rule, {**base, "grafana_slack_client_secret": token}), token)


class Order(unittest.TestCase):
    def test_every_role_that_mentions_the_administrators_runs_this_role_first(self):
        for role in ("alertmanager", "slurm_usage_report", "cluster_bot"):
            deps = yaml.safe_load((ROOT / "roles" / role / "meta/main.yml").read_text())["dependencies"]
            names = [d["role"] if isinstance(d, dict) else d for d in deps]
            self.assertIn("slack_defaults", names, role)
        for path in ("roles/alertmanager/templates/alertmanager.yml.j2",
                     "roles/slurm_usage_report/templates/config.json.j2", "roles/cluster_bot/vars/main.yml"):  # fmt: skip
            self.assertIn("slack_admin_mention", (ROOT / path).read_text(), path)


class OneMention(unittest.TestCase):
    """2026-11-26: critical alerts still said @channel after the group was found, from a
    site value of alertmanager_slack_critical_mention, one of two per-role copies of the
    mention. Now there is one, derived from the ID, and a site cannot set it."""

    def test_the_mention_is_derived_in_role_vars_and_set_nowhere_else(self):
        self.assertIn("slack_admin_mention", load("roles/slack_defaults/vars/main.yml"))
        files = [p for p in role_var_files() if p.parts[-2] == "defaults"] + tracked("config.example")
        self.assertTrue(files)
        for path in files:
            for line in path.read_text().splitlines():
                if not ANNOUNCE.match(line):
                    self.assertFalse(re.match(r"#?\w*_mention:", line), f"{path.relative_to(ROOT)}: {line}")

    def test_no_role_play_or_example_mentions_a_whole_channel(self):
        files = [
            p
            for p in tracked("roles", "playbooks", "config.example")
            if p.suffix in (".yml", ".yaml", ".j2", ".json")
        ]
        self.assertTrue(files)
        for path in files:
            for line in path.read_text().splitlines():
                if not ANNOUNCE.match(line):
                    self.assertIsNone(BROADCAST.search(line), f"{path.relative_to(ROOT)}: {line}")

    def test_the_announcements_mention_is_set_once_and_read_by_each_poster(self):
        self.assertEqual(load("roles/slack_defaults/defaults/main.yml")["slack_announce_mention"], "<!here>")
        self.assertIn("slack_announce_mention", (ROOT / "roles/cluster_bot/vars/main.yml").read_text())

    def test_the_id_is_an_id_or_empty(self):
        that = ID_CHECK["assert"]["that"]
        for good in ("", "S0ABC123"):
            self.assertTrue(condition(that, {"slack_admin_group_id": good}), good)
        for bad in ("@sysadmin", "<!channel>", "<!subteam^S1>", "s0abc"):
            self.assertFalse(condition(that, {"slack_admin_group_id": bad}), bad)


if __name__ == "__main__":
    unittest.main()
