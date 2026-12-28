"""A site's own secret_key on a Grafana whose database was made with the published one
(roles/grafana tasks/secret_key.yml), on the pinned image, with the logs' data source of
test_logs.py and a Prometheus that answers one question.

What somebody wrote there by hand is named, by kind. The key changed alone leaves the logs'
data source unreadable, which is why the step is there. After it, everybody signs in once
more, by password and through Slack, and both of the role's data sources answer a real
query. Opt in as test_logs.py."""

import json
import os
import shutil
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import test_logs  # first: it puts tests/lib on the path
from test_sign_in import PASSWORDS, ROOT, TEAM, Slack  # isort: skip

import bounds
import in_tree
import local_scratch
from ansible_yaml import render, role_variables

SCRIPT = ROOT / "roles/grafana/files/grafana_secrets.py"
KEY = "a-sites-own#key;of-32-characters"
named = in_tree.load("plugins/filter/grafana.py").grafana_secrets_named


class Prometheus(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.command == "POST":
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = json.dumps({"status": "success", "data": {"resultType": "vector", "result": [
            {"metric": {}, "value": [1798300000, "42"]}]}}).encode()  # fmt: skip
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET

    def log_message(self, *args):
        pass


@unittest.skipUnless(os.environ.get("DEEPOPS_CONTAINER_TESTS") == "1", "DEEPOPS_CONTAINER_TESTS=1")
class SecretKey(test_logs.Logs):
    @classmethod
    def setUpClass(cls):
        cls.prometheus = ThreadingHTTPServer(("127.0.0.1", 0), Prometheus)
        threading.Thread(target=cls.prometheus.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.prometheus.server_close)
        cls.addClassCleanup(cls.prometheus.shutdown)
        super().setUpClass()

    @classmethod
    def configure(cls, **changed):
        super().configure(**changed)
        v = {**role_variables("prometheus_paths"), **cls.variables, "deepops_components": {},
             "prometheus_url_format": f"http://%s:{cls.prometheus.server_port}"}  # fmt: skip
        place = cls.config / "provisioning/datasources"
        place.mkdir(parents=True, exist_ok=True)
        text = (ROOT / "roles/grafana/templates/prometheus-datasource.yml.j2").read_text()
        (place / "prometheus-datasource.yml").write_text(render(text, v))

    def admin(self, path, body=None, org=1):
        return self.call(
            path, body, basic=f"admin:{PASSWORDS['admin']}", headers={"X-Grafana-Org-Id": str(org)}
        )

    def script(self, do):
        ours = render("{{ _grafana_own_datasources }}", self.variables)
        done = subprocess.run([sys.executable, SCRIPT, do, self.data / "grafana.db", "--ours", *ours],
                              capture_output=True, text=True, timeout=bounds.CHILD)  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stderr)
        return named(json.loads(done.stdout)) if do == "list" else None

    def answers(self):
        """What the role's own questions (_grafana_datasource_questions) get."""
        v = {**role_variables("prometheus_paths"), "deepops_components": {}, **self.variables,
             "grafana_logs_org_found": {"org_id": self.org}}  # fmt: skip
        found = {}
        for q in render("{{ _grafana_datasource_questions }}", v):
            query = {"refId": "A", "datasource": {"uid": q["uid"]}, **q["query"]}
            found[q["uid"]] = self.admin(
                "/api/ds/query", {"from": "now-1h", "to": "now", "queries": [query]}, q["org"]
            )
        return found

    def assert_answers(self):
        found = self.answers()
        self.assertEqual({uid: status for uid, (status, _) in found.items()},
                         {"prometheus": 200, "victorialogs": 200}, f"{found}\n{self.logs()}")  # fmt: skip
        self.assertIn("42", found["prometheus"][1])
        self.assertIn(test_logs.SECRET, found["victorialogs"][1])

    def test_a_sites_own_key(self):
        self.signed_in("alice")
        self.assert_answers()
        lab = {"name": "Lab", "type": "prometheus", "access": "proxy", "url": "http://127.0.0.1:9",
               "basicAuth": True, "basicAuthUser": "u", "secureJsonData": {"basicAuthPassword": "by-hand"}}  # fmt: skip
        status, text = self.admin("/api/datasources", lab)
        self.assertEqual(status, 200, text)
        point = {
            "name": "pager",
            "type": "webhook",
            "settings": {"url": "http://127.0.0.1:9", "password": "by-hand"},
        }
        status, text = self.admin("/api/v1/provisioning/contact-points", point)
        self.assertIn(status, (200, 202), text)
        self.stop(self.id)
        self.assertEqual(
            self.script("list"), ["contact point pager (organisation 1)", "data source Lab (organisation 1)"]
        )

        # The key alone, on a copy: the logs' data source cannot be read.
        made, copy = self.data, local_scratch.directory("grafana-secret-key", docker=True)
        self.addCleanup(local_scratch.remove, copy)
        shutil.copytree(made, copy, dirs_exist_ok=True)
        type(self).data = copy
        there = {"grafana_logs_org_found": {"org_id": self.org}, "grafana_secret_key": KEY}
        self.configure(**there)
        self.start()
        self.assertNotIn(test_logs.SECRET, self.answers()["victorialogs"][1])
        self.stop(self.id)
        type(self).data = made

        # Written down, so on: the step, the role's data source, the sign-in.
        self.script("clear")
        self.assertEqual(self.script("list"), [])
        self.start()
        self.assertEqual(self.me(), 401, "her session was the old key's")
        self.assertEqual(self.keep().actions, ["add the data source"], self.logs())
        self.assertEqual(self.keep().actions, [], "a second run finds nothing to do")
        self.assert_answers()
        for way in (
            lambda: self.password("alice", PASSWORDS["alice"]),
            lambda: self.call("/login/generic_oauth")[0],
        ):
            self.setUp()
            Slack.who = (TEAM, "U0ALICE")
            self.assertEqual(way(), 200, self.logs())
            self.assertEqual(self.me()[0], "alice")
            self.assertEqual(self.orgs(), {"Main Org.": "Viewer", "Logs": "Editor"})
        self.assertIn("Lab", self.admin("/api/datasources")[1], "a hand-made one stays, without its secret")
        self.assertNotIn("Failed to decrypt", self.logs())
        # The same key again, as at every later run.
        self.stop(self.id)
        self.start()
        self.assert_answers()


# Only this case here: test_logs.py runs its own.
for name in [n for n in dir(test_logs.Logs) if n.startswith("test_")]:
    setattr(SecretKey, name, None)


if __name__ == "__main__":
    unittest.main()
