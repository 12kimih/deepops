"""roles/grafana's grafana_secrets.py and tasks/secret_key.yml: a changed secret_key starts
the secrets in Grafana's database afresh, and never somebody's own without being told.
tests/grafana-sign-in/test_secret_key.py runs it on the pinned Grafana."""

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
import in_tree  # noqa: E402
from ansible_yaml import load, render, role_variables  # noqa: E402

SCRIPT = ROOT / "roles/grafana/files/grafana_secrets.py"
filters = in_tree.load("plugins/filter/grafana.py")
# The columns the script reads and writes, as Grafana 13.4.1 has them (its database, 2026-12-28).
SCHEMA = """
CREATE TABLE data_source (org_id, name, uid, json_data, secure_json_data);
CREATE TABLE plugin_setting (org_id, plugin_id, secure_json_data);
CREATE TABLE alert_configuration (id, org_id, alertmanager_configuration, configuration_hash);
CREATE TABLE secrets (org_id, namespace, type, value);
CREATE TABLE data_keys (name); CREATE TABLE signing_key (key_id);
CREATE TABLE user_auth (user_id, o_auth_access_token, o_auth_refresh_token, o_auth_token_type, o_auth_id_token);
CREATE TABLE user_auth_token (user_id); CREATE TABLE sso_setting (provider);
INSERT INTO data_source VALUES (1, 'Prometheus', 'prometheus', '{}', '{}'),
    (2, 'VictoriaLogs', 'victorialogs', '{"deepopsPasswordDigest": "d"}', '{"basicAuthPassword": "x"}');
INSERT INTO secrets VALUES (1, 'Prometheus', 'datasource', 'x'), (2, 'VictoriaLogs', 'datasource', 'x');
INSERT INTO data_keys VALUES ('k'); INSERT INTO signing_key VALUES ('id-1');
INSERT INTO user_auth VALUES (7, 'a', 'b', 'c', 'd'); INSERT INTO user_auth_token VALUES (7);
INSERT INTO alert_configuration VALUES (1, 1, '{"alertmanager_config": {"receivers": [{"name": "empty"}]}}', 'h');
"""
OURS = ["prometheus", "victorialogs"]


class Script(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name, "grafana.db")
        self.sql(SCHEMA)

    def sql(self, script):
        db = sqlite3.connect(self.path)
        db.executescript(script)
        db.close()

    def ask(self, query):
        db = sqlite3.connect(self.path)
        rows = db.execute(query).fetchall()
        db.close()
        return rows

    def run_it(self, do, rc=0):
        done = subprocess.run([sys.executable, SCRIPT, do, self.path, "--ours", *OURS], capture_output=True, text=True,
                              timeout=bounds.CHILD)  # fmt: skip
        self.assertEqual(done.returncode, rc, done.stderr)
        return done

    def foreign(self):
        return filters.grafana_secrets_named(json.loads(self.run_it("list").stdout))

    def test_what_the_role_and_grafana_write_is_nobodys(self):
        self.assertEqual(self.foreign(), [])

    def test_each_secret_somebody_wrote_is_named(self):
        point = {"name": "pager", "secureSettings": {"url": "x"}}
        config = {"alertmanager_config": {"receivers": [{"name": "r", "grafana_managed_receiver_configs": [
            point, {"name": "mail", "secureSettings": {}}]}]}}  # fmt: skip
        self.sql(f"""
            INSERT INTO data_source VALUES (1, 'Lab', 'abc', '{{}}', '{{"password": "x"}}'), (1, 'Open', 'def', '{{}}', NULL);
            INSERT INTO plugin_setting VALUES (1, 'some-app', '{{"token": "x"}}'), (1, 'other-app', '{{}}');
            INSERT INTO secrets VALUES (1, 'thing', 'plugin', 'x');
            INSERT INTO sso_setting VALUES ('github');
            UPDATE alert_configuration SET alertmanager_configuration = '{json.dumps(config)}';""")
        self.assertEqual(self.foreign(), [f"{what} (organisation 1)" for what in (
            "contact point pager", "data source Lab", "plugin's settings some-app", "sign-in provider github",
            "stored secret of plugin thing")])  # fmt: skip
        self.run_it("clear")
        self.assertEqual(self.foreign(), [], "written down and gone")
        text, digest = self.ask(
            "SELECT alertmanager_configuration, configuration_hash FROM alert_configuration"
        )[0]
        self.assertEqual([c["name"] for r in json.loads(text)["alertmanager_config"]["receivers"]
                          for c in r["grafana_managed_receiver_configs"]], ["pager", "mail"])  # fmt: skip
        self.assertNotEqual(digest, "h", "Grafana tells a configuration by the hash of its text")
        self.assertEqual(self.ask("SELECT name FROM data_source ORDER BY name"), [("Lab",), ("Open",)])

    def test_nothing_the_old_key_wrote_stays(self):
        self.run_it("clear")
        for table in ("data_keys", "signing_key", "secrets", "user_auth_token"):
            self.assertEqual(self.ask(f"SELECT count(*) FROM {table}"), [(0,)], table)
        # The role adds its data source only where there is none; its digest would say all is well.
        self.assertEqual(self.ask("SELECT uid FROM data_source"), [])
        self.assertEqual(self.ask("SELECT * FROM user_auth"), [(7, "", "", "", "")], "the person stays")
        self.assertNotIn(b"basicAuthPassword", self.path.read_bytes(), "nor in the file's free pages")

    def test_a_database_of_another_shape_is_refused(self):
        self.sql("DROP TABLE signing_key")
        self.assertIn("no table signing_key", self.run_it("clear", rc=1).stderr)
        self.assertEqual(self.ask("SELECT count(*) FROM data_keys"), [(1,)])


class Step(unittest.TestCase):
    def values(self, before, key, exists=True):
        import base64

        installed = {} if before is None else {"content": base64.b64encode(before.encode()).decode()}
        return {**role_variables("prometheus_paths"), **role_variables("grafana"), "grafana_secret_key": key,
                "grafana_db": {"stat": {"exists": exists}}, "grafana_ini_before": installed}  # fmt: skip

    def test_when_the_secrets_start_afresh(self):
        step = next(
            t
            for t in load("roles/grafana/tasks/secret_key.yml")
            if t["name"] == "Note whether the database is of another key"
        )
        ours, old = '[security]\nsecret_key = """site"""\n', "[security]\nadmin_user = admin\n"
        for before, key, exists, afresh in (
            (old, "site", True, True),  # the published key until now
            (ours, "site", True, False),
            (ours, "other", True, True),
            (ours, "", True, True),  # the site's key taken away again
            (old, "", True, False),
            (old, "site", False, False),  # a new database has it from its first start
            (None, "site", True, True),
        ):
            with self.subTest(before=before, key=key, exists=exists):
                values = self.values(before, key, exists)
                values["_before"] = render(step["vars"]["_before"], values)
                noted = render(step["set_fact"]["grafana_secrets_of_another_key"], values)
                self.assertEqual(noted, afresh)

    def test_the_template_gives_both_keys_and_they_are_read_back(self):
        template = (ROOT / "roles/grafana/templates/grafana.ini.j2").read_text()
        for key, times in (("s#ite", 2), ("", 0)):
            values = {**self.values(None, key), "ansible_managed": "x", "grafana_cfg_pass": "p", "deepops_components": {},
                      "grafana_root_url": "", "ldap_suffix": "dc=x", "ldap_server_hosts": ["h"], "ldap_server_names": ["h"]}  # fmt: skip
            text = render(template, values)
            self.assertEqual(text.count("secret_key = "), times)
            self.assertEqual(filters.grafana_ini_secret_key(text), key)

    def test_it_comes_before_the_file_whatever_tags_write_that(self):
        tasks = load("roles/grafana/tasks/present.yml")
        names = [t["name"] for t in tasks]
        step, file = (
            names.index(n)
            for n in ("Start the database's secrets afresh for a changed key", "Install config file")
        )
        self.assertLess(step, file)
        self.assertEqual(tasks[step]["tags"], tasks[file]["tags"])


class Questions(unittest.TestCase):
    """2026-12-28: a cluster's first Grafana was asked for a Prometheus that was not there, and
    the run failed; the log server too comes after it."""

    TASKS = {t.get("name"): t for t in load("roles/grafana/tasks/present.yml")}

    def test_only_a_source_that_is_ready_is_asked(self):
        ask = self.TASKS["Ask each data source of ours a question"]
        seen = [{"item": {"uid": "a"}, "status": 200}, {"item": {"uid": "b"}, "status": 401},
                {"item": {"uid": "c"}, "status": 503}, {"item": {"uid": "d"}, "status": -1}]  # fmt: skip
        for results, want in ((seen, ["a", "b"]), ([], [])):
            asked = render(ask["loop"], {"grafana_datasources_up": {"results": results}})
            self.assertEqual([q["uid"] for q in asked], want)
        self.assertEqual(render(ask["loop"], {"grafana_datasources_up": {"skipped": True}}), [])

    def test_each_is_looked_for_where_its_data_source_points(self):
        v = {**role_variables("prometheus_paths"), **role_variables("grafana"), "log_search_port": 9428,
             "_grafana_logs_enabled": True, "_grafana_logs_org_id": 2,
             "thanos_query_url_format": "http://%s:10904", "prometheus_url_format": "http://%s:9090"}  # fmt: skip
        for thanos, first in (
            ("absent", "http://localhost:9090/-/ready"),
            ("present", "http://localhost:10904/-/ready"),
        ):
            found = render(
                "{{ _grafana_datasource_questions }}", {**v, "deepops_components": {"thanos": thanos}}
            )
            self.assertEqual([q["url"] for q in found], [first, "http://127.0.0.1:9428/health"])


if __name__ == "__main__":
    unittest.main()
