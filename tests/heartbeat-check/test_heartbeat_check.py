"""The Alertmanager's heartbeat check made through the Healthchecks API (roles/alertmanager):
the role's own tasks run against an API in this process. 2026-12-24: nothing had ever run
them, and the check's name failed to render at the first deploy that made one, on servers
whose Prometheus already sent its alerts to the new Alertmanagers."""

import json
import re
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402

PRESENT = "roles/alertmanager/tasks/present.yml"
TASKS = [
    "Read this Alertmanager's heartbeat check",
    "Read the integrations the heartbeat check may tell",
    "Make or set this Alertmanager's heartbeat check",
    "Look for the check of this host alone",
    "Remove the check of this host alone",
    "Ping the check this deploy made or found",
]


class API(BaseHTTPRequestHandler):
    """Healthchecks' management API: checks by slug, made or set with unique, removed."""

    def answer(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/channels/":
            return self.answer(200, {"channels": self.server.channels})
        slug = parse_qs(url.query)["slug"][0]
        return self.answer(200, {"checks": [c for c in self.server.checks if c["slug"] == slug]})

    def do_POST(self):
        sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.posts.append(dict(sent))
        assert sent.pop("unique") == ["slug"]
        if sent.get("channels") == "*":
            sent["channels"] = ",".join(c["id"] for c in self.server.channels)
        found = next((c for c in self.server.checks if c["slug"] == sent["slug"]), None)
        if found is None:
            found = {"uuid": f"u{len(self.server.checks)}", "ping_url": f"http://ping/{sent['slug']}"}
            self.server.checks.append(found)
        found.update(sent)
        return self.answer(201, found)

    def do_DELETE(self):
        uuid = self.path.rsplit("/", 1)[-1]
        self.server.checks[:] = [c for c in self.server.checks if c["uuid"] != uuid]
        self.answer(200, {})

    def log_message(self, *args):
        pass


class HeartbeatCheck(unittest.TestCase):
    def setUp(self):
        self.api = HTTPServer(("127.0.0.1", 0), API)
        self.api.channels, self.api.checks, self.api.posts = [], [], []
        thread = threading.Thread(target=self.api.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.api.server_close)
        self.addCleanup(self.api.shutdown)

    def deploy(self, clustered):
        of_role = yaml.safe_load((ROOT / "roles/alertmanager/vars/main.yml").read_text())
        variables = {k: v for k, v in of_role.items() if k.startswith("_alertmanager_heartbeat")}
        slug = "cluster" if clustered else "host"
        variables |= {
            "cluster_info": {"name": "c-one"},
            "alertmanager_clustered": clustered,
            "alertmanager_heartbeat_api": f"http://127.0.0.1:{self.api.server_port}",
            "alertmanager_heartbeat_api_key": "k",
            "alertmanager_heartbeat_url": "",
            "alertmanager_heartbeat_slug": f"{{{{ _alertmanager_heartbeat_slug_of_{slug} }}}}",
            "alertmanager_heartbeat_integration": "c-one",
            "alertmanager_heartbeat_period": 60,
            "alertmanager_heartbeat_grace": 600,
        }
        code, out = role_tasks.run(PRESENT, TASKS, variables)
        self.assertEqual(code, 0, out)
        return int(re.search(r"changed=(\d+)", out)[1])

    def test_a_check_is_made_once_and_names_the_cluster(self):
        self.api.channels = [{"id": "a1", "name": "c-one"}, {"id": "b2", "name": "other"}]
        self.assertEqual(self.deploy(clustered=True), 1)
        (check,) = self.api.checks
        self.assertEqual((check["name"], check["channels"]), ("c-one Alertmanager", "a1"))
        self.assertEqual(self.deploy(clustered=True), 0, "nothing to set again")
        self.assertEqual(len(self.api.posts), 1)

    def test_without_its_integration_a_made_check_is_left(self):
        self.api.channels = [{"id": "b2", "name": "other"}]
        self.deploy(clustered=True)
        self.assertEqual(self.api.posts[0]["channels"], "*", "a new one tells somebody")
        self.assertEqual(self.deploy(clustered=True), 0)
        self.api.channels.append({"id": "a1", "name": "c-one"})
        self.assertEqual(self.deploy(clustered=True), 1)
        self.assertEqual(self.api.checks[0]["channels"], "a1", "its own once there is one")

    def test_the_hosts_own_check_goes_when_its_alertmanager_joins_the_cluster(self):
        self.api.channels = [{"id": "a1", "name": "c-one"}]
        self.deploy(clustered=False)
        self.assertEqual(self.api.checks[0]["name"], "c-one localhost Alertmanager")
        self.api.checks.append({"uuid": "x", "slug": "c-one-localhost", "tags": "by hand"})
        self.deploy(clustered=True)
        self.assertEqual(
            sorted((c["slug"], c["tags"]) for c in self.api.checks),
            [("c-one-alertmanager", "deepops alertmanager"), ("c-one-localhost", "by hand")],
        )


if __name__ == "__main__":
    unittest.main()
