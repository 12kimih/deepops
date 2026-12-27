"""cluster_tools.slack_apps: each Slack app kept as the manifest the deploy writes for it,
at each deploy and daily (a renamed command went unanswered for two days, 2026-12-15).
Slack is a fake here: no test calls it."""

import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
import ansible_yaml  # noqa: E402
from cluster_tools import prom  # noqa: E402
from cluster_tools import slack_apps as sa  # noqa: E402
from cluster_tools.config import ConfigError  # noqa: E402
from cluster_tools.slack import Error  # noqa: E402

OURS = {
    "display_information": {"name": "c-bot"},
    "features": {"bot_user": {"display_name": "c-bot", "always_online": False}},
    "oauth_config": {"scopes": {"bot": ["chat:write", "commands"]}},
    "settings": {"org_deploy_enabled": False, "socket_mode_enabled": True},
}
MANAGER, BOT = "manager-token-value", "bot-token-value"


class FakeSlack:
    """Slack's app methods as the manager app's token and a bot token meet them: the apps
    by ID ({id: manifest}), those the manager manages, and every call in CALLS."""

    def __init__(self, apps, managed=(), bot_app="A1", fail=None):
        self.apps, self.managed, self.bot_app = apps, set(managed), bot_app
        self.fail = fail or {}  # {method: Error}
        self.calls = []

    def client(self, token):
        fake = self

        class Client:
            def call(self, method, **params):
                fake.calls.append((token, method, params))
                if method in fake.fail:
                    raise fake.fail[method]
                return getattr(fake, method.replace(".", "_"))(token, **params)

        return Client()

    def _app(self, app_id):
        if app_id not in self.apps:
            raise Error("Slack apps.manifest.export failed: app_not_found", code="app_not_found")

    def auth_test(self, token):
        return {"ok": True, "bot_id": "B1" if token == BOT else None}

    def bots_info(self, token, bot):
        return {"ok": True, "bot": {"id": bot, "app_id": self.bot_app}}

    def apps_manifest_export(self, token, app_id):
        self._app(app_id)
        if app_id not in self.managed:
            raise Error(
                "Slack apps.manifest.export failed: app_not_owned_by_manager_app", code=sa.NOT_MANAGED
            )
        return {"ok": True, "manifest": self.apps[app_id]}

    def apps_connectManager(self, token, app_id):
        self._app(app_id)
        self.managed.add(app_id)
        return {"ok": True}

    def apps_manifest_update(self, token, app_id, manifest):
        self._app(app_id)
        self.apps[app_id] = json.loads(manifest)
        return {"ok": True, "permissions_updated": True}  # Slack's, whatever changed (2026-12-16)

    def writes(self):
        return [
            method for _, method, _ in self.calls if method in ("apps.connectManager", "apps.manifest.update")
        ]


class Drift(unittest.TestCase):
    """Where Slack's copy of an app differs from the manifest the deploy writes."""

    def test_slacks_own_additions_and_empty_defaults_are_no_change(self):
        theirs = {
            "_metadata": {"major_version": 1, "minor_version": 1},
            "display_information": {"name": "c-bot"},
            "features": {"bot_user": {"display_name": "c-bot"}, "slash_commands": []},
            "oauth_config": {"scopes": {"bot": ["commands", "chat:write"]}},
            "settings": {"socket_mode_enabled": True, "is_hosted": False, "token_rotation_enabled": False},
        }
        self.assertEqual(sa.drift(OURS, theirs), [])

    def test_a_command_scope_or_setting_of_its_own_is_a_change(self):
        theirs = {
            "display_information": {"name": "c-bot"},
            "features": {"bot_user": {"display_name": "c-bot"}, "slash_commands": [{"command": "/old"}]},
            "oauth_config": {"scopes": {"bot": ["chat:write"]}},
            "settings": {"socket_mode_enabled": False},
        }
        self.assertEqual(
            sa.drift(OURS, theirs),
            ["features.slash_commands", "oauth_config.scopes.bot", "settings.socket_mode_enabled"],
        )

    def test_an_app_slack_gave_nothing_of_differs_everywhere_it_states(self):
        self.assertEqual(sa.drift(OURS, {}), ["display_information", "features", "oauth_config", "settings"])


def edited():
    """OURS as someone changed it by hand in Slack: the command and a scope."""
    out = json.loads(json.dumps(OURS))
    out["oauth_config"]["scopes"]["bot"] = ["chat:write"]
    out["features"]["slash_commands"] = [{"command": "/old"}]
    return out


class Run(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        (self.dir / "apps").mkdir()
        (self.dir / "manager.token").write_text(MANAGER + "\n")
        (self.dir / "bot.token").write_text(BOT + "\n")
        self.cfg = {
            "manager_token_file": str(self.dir / "manager.token"),
            "bot_token_file": str(self.dir / "bot.token"),
            "apps_dir": str(self.dir / "apps"),
            "textfile": str(self.dir / "prom/slack-apps.prom"),
            "kept": str(self.dir / "keep/slack-apps.prom"),
        }

    def declare(self, name, app_id="A1", from_bot=False, manifest=None, label=None):
        entry = {"label": label or name.replace("_", " "), "id": app_id, "from_bot": from_bot,
                 "manifest": OURS if manifest is None else manifest}  # fmt: skip
        (self.dir / "apps" / f"{name}.json").write_text(json.dumps(entry))
        return entry

    def run_it(self, fake, **kw):
        """run() against FAKE: (exit status, stdout, stderr, textfile values or None)."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = sa.run(self.cfg, now=1000, client=fake.client, **kw)
        text = Path(self.cfg["textfile"])
        values = {k: float(v) for k, v in prom.parse(text.read_text()).items()} if text.exists() else None
        return status, out.getvalue(), err.getvalue(), values

    def test_an_app_as_its_manifest_is_left_alone(self):
        self.declare("grafana_sign_in")
        fake = FakeSlack({"A1": OURS}, managed={"A1"})
        status, out, _, values = self.run_it(fake)
        self.assertEqual(status, 0)
        self.assertEqual(fake.writes(), [])
        self.assertIn("The grafana sign in app (A1) is its manifest.", out)
        self.assertEqual(values[prom.key("slack_app_kept", app="grafana_sign_in")], 1)
        self.assertEqual(values[prom.key("slack_app_drift_settings", app="grafana_sign_in")], 0)
        self.assertEqual(values[prom.key("slack_apps_last_success_timestamp_seconds")], 1000)

    def test_an_app_edited_in_slack_gets_its_manifest_back(self):
        self.declare("grafana_sign_in")
        fake = FakeSlack({"A1": edited()}, managed={"A1"})
        status, out, _, values = self.run_it(fake)
        self.assertEqual(status, 0)
        self.assertEqual(fake.writes(), ["apps.manifest.update"])
        self.assertEqual(sa.drift(OURS, fake.apps["A1"]), [])
        self.assertIn("now has its manifest's features.slash_commands, oauth_config.scopes.bot.", out)
        self.assertEqual(values[prom.key("slack_app_kept", app="grafana_sign_in")], 1)
        self.assertEqual(values[prom.key("slack_app_drift_settings", app="grafana_sign_in")], 2)
        self.assertEqual(
            Path(self.cfg["kept"]).read_text(), Path(self.cfg["textfile"]).read_text(), "kept for the boot"
        )
        # The next run finds nothing to do.
        fake.calls.clear()
        _, out, _, _ = self.run_it(fake)
        self.assertEqual(fake.writes(), [])
        self.assertIn("is its manifest.", out)

    def test_the_role_reads_the_tool_s_own_words(self):
        """roles/slack_defaults tells a change, and what to say of it, by a word of the output."""
        play = ansible_yaml.load(ROOT / "roles/slack_defaults/tasks/app_manifest.yml")
        steps = {t["name"]: t for task in play for t in task.get("block", [task])}
        changed = steps["Keep the cluster's apps as their manifests"]["changed_when"]
        told = steps["Say what changed in the apps"]["when"]
        self.declare("grafana_sign_in")
        for apps, check, expected in (({"A1": OURS}, False, (False, False)), ({"A1": edited()}, True, (False, True)),
                                      ({"A1": edited()}, False, (True, True))):  # fmt: skip
            out = self.run_it(FakeSlack(apps, managed={"A1"}), check=check)[1]
            said = {"_slack_app_run": {"stdout": out, "skipped": False}}
            self.assertEqual(tuple(ansible_yaml.condition(w, said) for w in (changed, told)), expected, out)

    def test_an_app_not_managed_yet_is_connected_then_read_and_updated(self):
        self.declare("grafana_sign_in")
        fake = FakeSlack({"A1": edited()})
        status, out, _, _ = self.run_it(fake)
        self.assertEqual(status, 0)
        methods = [method for _, method, _ in fake.calls]
        self.assertEqual(
            methods,
            ["apps.manifest.export", "apps.connectManager", "apps.manifest.export", "apps.manifest.update"],
        )
        self.assertIn("was connected to the manager app and now has its manifest's", out)

    def test_new_scopes_say_the_app_is_to_be_reinstalled(self):
        self.declare("cluster_bot")
        fake = FakeSlack({"A1": edited()}, managed={"A1"})
        _, out, _, _ = self.run_it(fake)
        self.assertIn(sa.REINSTALL, out)

    def test_a_setting_other_than_scopes_asks_no_reinstall(self):
        self.declare("cluster_bot")
        theirs = json.loads(json.dumps(OURS))
        theirs["features"]["bot_user"]["always_online"] = True
        fake = FakeSlack({"A1": theirs}, managed={"A1"})
        _, out, _, _ = self.run_it(fake)
        self.assertIn("now has its manifest's features.bot_user.always_online.", out)
        self.assertNotIn(sa.REINSTALL, out)

    def test_a_bots_app_is_found_from_the_bot_token(self):
        self.declare("cluster_bot", app_id="", from_bot=True)
        fake = FakeSlack({"A7": edited()}, managed={"A7"}, bot_app="A7")
        status, out, _, _ = self.run_it(fake)
        self.assertEqual(status, 0)
        self.assertEqual([(t, m) for t, m, _ in fake.calls[:2]], [(BOT, "auth.test"), (BOT, "bots.info")])
        self.assertEqual(fake.calls[1][2], {"bot": "B1"})
        self.assertTrue(all(t == MANAGER for t, m, _ in fake.calls[2:]), "the manager's token keeps the app")
        self.assertIn("(A7) now has", out)

    def test_a_check_reads_and_changes_nothing(self):
        self.declare("grafana_sign_in")
        fake = FakeSlack({"A1": edited()})
        status, out, _, values = self.run_it(fake, check=True)
        self.assertEqual(status, 0)
        self.assertEqual(fake.writes(), [], "no connect, no update")
        self.assertIsNone(values, "no metrics")
        self.assertIn(
            "would be connected to the manager app and would take its manifest's "
            "display_information, features, oauth_config, settings.",
            out,
        )

    def test_a_pending_app_is_read_from_its_text_instead_of_its_file(self):
        self.declare("grafana_sign_in", manifest={"display_information": {"name": "old"}})
        pending = {"label": "Grafana sign-in", "id": "A1", "from_bot": False, "manifest": OURS}
        fake = FakeSlack({"A1": OURS}, managed={"A1"})
        _, out, _, _ = self.run_it(
            fake, check=True, pending="grafana_sign_in", pending_text=json.dumps(pending)
        )
        self.assertIn("The Grafana sign-in app (A1) is its manifest.", out)

    def test_an_app_slack_refuses_is_a_metric_and_the_others_are_kept(self):
        self.declare("cluster_bot", app_id="A9")
        self.declare("grafana_sign_in")
        fake = FakeSlack({"A1": edited()}, managed={"A1"})
        status, out, err, values = self.run_it(fake)
        self.assertEqual(status, 0, "a metric for the timer, not a failure")
        self.assertIn("The cluster bot app (A9) could not be kept as its manifest: ", err)
        self.assertIn("app_not_found", err)
        self.assertIn("slack_manager_token", err)
        self.assertIn("The grafana sign in app (A1) now has", out)
        self.assertEqual(values[prom.key("slack_app_kept", app="cluster_bot")], 0)
        self.assertEqual(values[prom.key("slack_app_problem", app="cluster_bot", problem="app_not_found")], 1)
        self.assertEqual(values[prom.key("slack_app_kept", app="grafana_sign_in")], 1)
        self.assertEqual(self.run_it(fake, strict=True)[0], sa.CANNOT_RUN, "the deploy fails")

    def test_slack_not_answering_is_no_answer(self):
        self.declare("grafana_sign_in")
        fake = FakeSlack({"A1": OURS}, managed={"A1"},
                         fail={"apps.manifest.update": Error("Slack apps.manifest.update failed: timed out")})  # fmt: skip
        fake.apps["A1"] = edited()
        status, _, _, values = self.run_it(fake)
        self.assertEqual(status, sa.UNKNOWN, "the timer's run is tried again")
        self.assertEqual(values[prom.key("slack_app_problem", app="grafana_sign_in", problem="no_answer")], 1)

    def test_a_failed_connection_names_slacks_reason(self):
        self.declare("grafana_sign_in")
        fake = FakeSlack({"A1": OURS},
                         fail={"apps.connectManager": Error("Slack apps.connectManager failed: not_allowed",
                                                            code="not_allowed")})  # fmt: skip
        _, _, err, values = self.run_it(fake)
        self.assertIn("not_allowed", err)
        self.assertEqual(
            values[prom.key("slack_app_problem", app="grafana_sign_in", problem="not_allowed")], 1
        )

    def test_an_app_without_an_id_and_no_bot_is_unknown(self):
        self.declare("cluster_bot", app_id="", from_bot=True)
        self.cfg["bot_token_file"] = ""
        _, _, err, values = self.run_it(FakeSlack({}))
        self.assertIn("its ID is not known", err)
        self.assertEqual(values[prom.key("slack_app_problem", app="cluster_bot", problem="no_app_id")], 1)

    def test_a_bot_of_no_app_is_unknown(self):
        self.declare("cluster_bot", app_id="", from_bot=True)
        _, _, err, _ = self.run_it(FakeSlack({}, bot_app=""))
        self.assertIn("names no app", err)
        _, _, err, _ = self.run_it(FakeSlack({}, bot_app="A1\n"))
        self.assertIn("names no app", err)

    def test_no_token_is_ever_printed(self):
        self.declare("cluster_bot", app_id="", from_bot=True)
        self.declare("grafana_sign_in", app_id="A2")
        fake = FakeSlack(
            {"A1": edited()}, fail={"apps.connectManager": Error("refused", code="invalid_auth")}
        )
        _, out, err, _ = self.run_it(fake)
        text = out + err + Path(self.cfg["textfile"]).read_text()
        self.assertNotIn(MANAGER, text)
        self.assertNotIn(BOT, text)

    def test_no_app_declared_asks_slack_nothing(self):
        fake = FakeSlack({})
        status, out, err, values = self.run_it(fake, strict=True)
        self.assertEqual((status, out, err, fake.calls), (0, "", "", []))
        self.assertEqual(values, {prom.key("slack_apps_last_success_timestamp_seconds"): 1000})

    def test_a_malformed_app_file_cannot_run(self):
        for name, text in (("Bad-Name", json.dumps({"label": "x", "id": "A1", "from_bot": False, "manifest": {}})),
                           ("no_id", json.dumps({"label": "x", "id": "", "from_bot": False, "manifest": {}})),
                           ("bad_id", json.dumps({"label": "x", "id": "a1", "from_bot": False, "manifest": {}})),
                           ("id_and_a_line", json.dumps({"label": "x", "id": "A1\n", "from_bot": False,
                                                         "manifest": {}})),
                           ("name_and_a_line\n", json.dumps({"label": "x", "id": "A1", "from_bot": False,
                                                             "manifest": {}})),
                           ("extra", json.dumps({"label": "x", "id": "A1", "from_bot": False, "manifest": {},
                                                 "token": "x"})),
                           ("not_json", "{")):  # fmt: skip
            with self.subTest(name=name):
                for p in (self.dir / "apps").glob("*.json"):
                    p.unlink()
                (self.dir / "apps" / f"{name}.json").write_text(text)
                with self.assertRaises(ConfigError):
                    self.run_it(FakeSlack({}))


class ManagerApp(unittest.TestCase):
    def test_the_documented_manager_app_has_every_scope_its_methods_need(self):
        docs = (ROOT / "docs/slurm-cluster/cluster-bot.md").read_text()
        manifest = json.loads(_manager_manifest(docs))
        self.assertLessEqual(set(sa.MANAGER_SCOPES.values()), set(manifest["oauth_config"]["scopes"]["user"]))


def _manager_manifest(docs):
    """The manager app's manifest as the docs give it to paste."""
    block = next(b for b in docs.split("```json")[1:] if "cluster-app-manager" in b)
    return block.split("```", 1)[0]


class Config(unittest.TestCase):
    def check(self, **cfg):
        path = Path(tempfile.mkdtemp()) / "c.json"
        self.addCleanup(shutil.rmtree, path.parent)
        base = {
            "manager_token_file": "/m",
            "bot_token_file": "",
            "apps_dir": "/a",
            "textfile": "/t.prom",
            "kept": "",
        }
        path.write_text(json.dumps({**base, **cfg}))
        return sa.load_config(path)

    def test_paths_are_absolute(self):
        self.assertEqual(self.check()["bot_token_file"], "")
        for name in ("manager_token_file", "apps_dir", "textfile", "bot_token_file", "kept"):
            with self.subTest(name=name), self.assertRaises(ConfigError):
                self.check(**{name: "relative"})

    def test_a_config_that_cannot_be_read_cannot_run(self):
        """Exit 2 (cluster_tools.exits), one line on why."""
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(sa.main(["/nonexistent/config.json", "--check"]), 2)
        self.assertIn("cannot be read", err.getvalue())


if __name__ == "__main__":
    unittest.main()
