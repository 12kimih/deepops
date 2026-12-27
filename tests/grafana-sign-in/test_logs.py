"""Who can read the logs through Grafana (roles/grafana grafana_logs_org, roles/log_search),
run whole on loopback: the pinned Grafana, VictoriaLogs and its data source plugin as the
roles set them up, on test_sign_in.py's directory and Slack. alice administers; bob is a
person of the cluster like any other.

A line is in VictoriaLogs. alice finds it, whichever way she signs in; bob, a visitor and
VictoriaLogs' own port without the password give it to nobody: not the query API, the data
source's proxy and resources, the dashboard, another organisation named in a header, an
address or as his own, the live stream, nor a snapshot or a shared dashboard alice could
have made. Someone who stops administering is out at once. Opt in with
DEEPOPS_CONTAINER_TESTS=1 (it needs Docker and slapd, and downloads the plugin, unless
DEEPOPS_TEST_DOWNLOADS names a directory that holds it)."""

import base64
import hashlib
import json
import os
import secrets
import shutil
import socket
import struct
import tarfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import test_sign_in  # first: it puts tests/lib on the path
from test_sign_in import PASSWORDS, PEOPLE, ROOT, TEAM, Slack  # isort: skip

import bounds
import in_tree
import local_scratch
import throwaway_slapd
from ansible_yaml import load, render, role_variables

logs_org = in_tree.load("roles/grafana/library/grafana_logs_org.py")
PASSWORD = "logs-Pass-5!"
SECRET = "the-line-only-administrators-read"
UID = "victorialogs"
QUERY = {"queries": [{"refId": "A", "datasource": {"uid": UID, "type": "victoriametrics-logs-datasource"},
                      "queryType": "instant", "expr": "*", "maxLines": 10, "intervalMs": 1000, "maxDataPoints": 100}],
         "from": "now-1h", "to": "now"}  # fmt: skip


def plugin(directory):
    """The pinned plugin, checked and unpacked into DIRECTORY as roles/verified_download does."""
    v = role_variables("grafana")
    name = render("{{ _grafana_logs_plugin_archive }}", v)
    kept = Path(os.environ.get("DEEPOPS_TEST_DOWNLOADS", "/nonexistent")) / name
    archive = directory / name
    if kept.is_file():
        shutil.copy(kept, archive)
    else:
        release = f"https://github.com/VictoriaMetrics/victorialogs-datasource/releases/download/v{v['grafana_logs_plugin_version']}"
        with urllib.request.urlopen(f"{release}/{name}", timeout=600) as got:
            archive.write_bytes(got.read())
    want = v["grafana_logs_plugin_checksums"][v["grafana_logs_plugin_version"]]
    if "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest() != want:
        raise AssertionError(f"{name} is not the pinned file")
    with tarfile.open(archive) as tar:
        tar.extractall(directory, filter="data")
    archive.unlink()
    return directory / v["_grafana_logs_plugin"]


@unittest.skipUnless(os.environ.get("DEEPOPS_CONTAINER_TESTS") == "1", "DEEPOPS_CONTAINER_TESTS=1")
class Logs(test_sign_in.Served):
    @classmethod
    def setUpClass(cls):
        cls.logs_port = throwaway_slapd.free_port()
        unpacked = local_scratch.directory("logs-plugin", docker=True)
        cls.addClassCleanup(local_scratch.remove, unpacked)
        cls.victoria_logs()
        cls.mounts = [
            f"type=bind,src={plugin(unpacked)},dst=/var/lib/grafana/plugins/victoriametrics-logs-datasource,readonly"
        ]
        cls.more = {
            "deepops_components": {"log_search": "present", "grafana": "present"},
            "people": {**PEOPLE, "alice": {**PEOPLE["alice"], "roles": ["admin"]}},
            "log_search_port": cls.logs_port, "log_search_password": PASSWORD,
        }  # fmt: skip
        super().setUpClass()
        cls.org = cls.keep().number
        # The organisation's number is known now: the files again, as the role's second pass.
        cls.configure(grafana_logs_org_found={"org_id": cls.org})
        cls.stop(cls.id)
        cls.start()

    @classmethod
    def victoria_logs(cls):
        """VictoriaLogs with the role's own arguments, one line in it."""
        etc = local_scratch.directory("victoria-logs", docker=True)
        cls.addClassCleanup(local_scratch.remove, etc)
        (etc / "password").write_text(PASSWORD)
        (etc / "data").mkdir()
        v = {**role_variables("log_search"), "ansible_facts": {"os_family": "Debian"}, "log_search_port": cls.logs_port,
             "log_search_config_dir": str(etc), "log_search_data_dir": f"{etc}/data", "log_search_min_free_disk": "1MiB",
             "slurm_log_files": {}}  # fmt: skip
        cls.logs_args = render("{{ _log_search_args }}", v)
        started = cls.docker("run", "--rm", "-d", "--network", "host", "-u", f"{os.getuid()}:{os.getgid()}",
                             "--mount", f"type=bind,src={etc},dst={etc}", v["log_search_container"], *cls.logs_args)  # fmt: skip
        cls.addClassCleanup(cls.stop, started.strip())
        cls.logs_url = f"http://127.0.0.1:{cls.logs_port}"
        end = time.monotonic() + bounds.CHILD
        line = json.dumps(
            {"_time": "0", "_msg": SECRET, "host": "node1", "app_name": "sshd", "level": "info"}
        )
        while True:
            try:
                cls.victoria("/insert/jsonline?_stream_fields=host,app_name", line.encode(), PASSWORD)
                break
            except OSError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.5)
        # With the very query roles/log_search looks for its own line with.
        check = next(t for t in load("roles/log_search/tasks/feed_check.yml") if "uri" in t)["uri"]["body"]
        query = urllib.parse.urlencode(render(check, {"_log_search_probe": SECRET})).encode()
        while SECRET not in cls.victoria("/select/logsql/query", query, PASSWORD):
            time.sleep(0.5)

    @classmethod
    def victoria(cls, path, data, password=None):
        request = urllib.request.Request(cls.logs_url + path, data=data)
        if password is not None:
            request.add_header(
                "Authorization", "Basic " + base64.b64encode(f"deepops:{password}".encode()).decode()
            )
        with urllib.request.urlopen(request, timeout=bounds.CHILD) as answer:
            return answer.read().decode()

    @classmethod
    def keep(cls, **changed):
        """The role's module on the running Grafana, with its own parameters."""
        v = {**cls.variables, **changed}
        api = logs_org.Api(cls.url, "admin", PASSWORDS["admin"])
        params = {
            "user": "admin", "org": v["grafana_logs_org"], "role": v["_grafana_logs_role"],
            "members": render("{{ grafana_logs_admins }}", v), "datasource": render("{{ _grafana_logs_datasource }}", v),
            "datasource_password": PASSWORD,
            "dashboard": json.loads((ROOT / "src/dashboards/log-search.json").read_text()),
        }  # fmt: skip
        kept = logs_org.Org(api, params, check=False)
        kept.number = kept.present()
        return kept

    def signed_in(self, login):
        self.setUp()
        self.assertEqual(self.password(login, PASSWORDS[login]), 200, self.logs())

    def orgs(self):
        return {o["name"]: o["role"] for o in json.loads(self.call("/api/user/orgs")[1])}

    def there(self):
        return {"X-Grafana-Org-Id": str(self.org)}

    def test_an_administrator_finds_the_line_however_she_signs_in(self):
        for way in (
            lambda: self.password("alice", PASSWORDS["alice"]),
            lambda: self.call("/login/generic_oauth")[0],
        ):
            self.setUp()
            Slack.who = (TEAM, "U0ALICE")
            self.assertEqual(way(), 200, self.logs())
            self.assertEqual(self.orgs(), {"Main Org.": "Viewer", "Logs": "Editor"}, self.logs())
            status, text = self.call("/api/ds/query", QUERY, headers=self.there())
            self.assertEqual(status, 200, text + self.logs())
            self.assertIn(SECRET, text)

    def test_the_dashboard_and_explore_are_hers(self):
        self.signed_in("alice")
        self.assertEqual(self.call("/api/dashboards/uid/log-search", headers=self.there())[0], 200)
        status, text = self.call("/api/access-control/user/actions", headers=self.there())
        self.assertEqual(status, 200)
        self.assertIn("datasources:explore", json.loads(text), "Explore opens for her role")

    def roads(self):
        """Every address that could hand out the line or what holds it."""
        ds, n = f"/api/datasources/uid/{UID}", self.org
        select = "select/logsql/query?query=*"
        return [
            ("/api/ds/query", QUERY), (f"/api/ds/query?orgId={n}", QUERY),
            (f"/api/datasources/proxy/uid/{UID}/{select}", None), (f"/api/datasources/proxy/uid/{UID}/{select}&orgId={n}", None),
            (f"/api/datasources/proxy/1/{select}", None), (f"/api/datasources/proxy/2/{select}", None),
            (ds, None), (f"{ds}/health", None), (f"{ds}/resources/{select}", None),
            (f"{ds}/resources/select/logsql/field_values?query=*&field=_msg", None),
            ("/api/dashboards/uid/log-search", None), (f"/api/search?orgId={n}", None),
            (f"/api/orgs/{n}/users", None), ("/api/datasources", None),
            (f"/apis/dashboard.grafana.app/v1/namespaces/org-{n}/dashboards/log-search", None),
            (f"/apis/query.grafana.app/v0alpha1/namespaces/org-{n}/query", QUERY),
        ]  # fmt: skip

    def closed(self, who):
        for path, body in self.roads():
            for headers in ({}, self.there()):
                with self.subTest(who=who, path=path, headers=headers):
                    _, text = self.call(path, body, headers=headers)
                    self.assertNotIn(SECRET, text)
                    self.assertNotIn(self.logs_url, text, "nor the data source's settings")

    def test_a_person_reads_nothing_by_any_road(self):
        self.signed_in("bob")
        self.assertEqual(self.orgs(), {"Main Org.": "Viewer"})
        self.assertNotEqual(
            self.call(f"/api/user/using/{self.org}", {})[0], 200, "her organisation is not his"
        )
        self.closed("bob")
        self.assertEqual(self.call("/api/ds/query", QUERY)[0] // 100, 4)
        self.assertIn(self.call("/api/ds/query", QUERY, headers=self.there())[0], (401, 403))

    def test_a_visitor_reads_nothing_by_any_road(self):
        self.closed("nobody")

    def live(self, channel):
        """What Grafana Live answers to a subscription to CHANNEL by who is signed in."""
        host, port = urllib.parse.urlsplit(self.url).netloc.split(":")
        cookies = "; ".join(f"{c.name}={c.value}" for c in self.jar)
        with socket.create_connection((host, int(port)), timeout=20) as s:
            s.sendall((f"GET /api/live/ws HTTP/1.1\r\nHost: {host}:{port}\r\nOrigin: {self.url}\r\nCookie: {cookies}\r\n"
                       f"Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
                       f"Sec-WebSocket-Key: {base64.b64encode(secrets.token_bytes(16)).decode()}\r\n\r\n").encode())  # fmt: skip
            stream = s.makefile("rb")
            if b" 101 " not in stream.readline():
                return "refused"
            while stream.readline().strip():
                pass
            said = ""
            for message in ({"id": 1, "connect": {}}, {"id": 2, "subscribe": {"channel": channel, "data": QUERY["queries"][0]}}):  # fmt: skip
                data, mask = json.dumps(message).encode(), secrets.token_bytes(4)
                s.sendall(struct.pack("!BBH", 0x81, 0x80 | 126, len(data)) + mask
                          + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))  # fmt: skip
                want = f'"id":{message["id"]}'
                while want not in said:
                    head = stream.read(2)
                    size = head[1] & 127
                    if size > 125:
                        size = int.from_bytes(stream.read(2 if size == 126 else 8), "big")
                    said += stream.read(size).decode(errors="replace")
            return said.rsplit('"id":2', 1)[1]

    def test_the_live_stream_is_hers_alone(self):
        channel = f"ds/{UID}/tail"
        self.signed_in("alice")
        self.call(f"/api/user/using/{self.org}", {})
        self.assertNotIn('"error"', self.live(f"{self.org}/{channel}"), "the control: hers opens")
        self.call("/api/user/using/1", {})
        self.signed_in("bob")
        for mine in (self.org, 1):
            self.assertIn('"error"', self.live(f"{mine}/{channel}"))

    def test_no_link_carries_a_line_out(self):
        """What signs nobody in: a snapshot, a shared dashboard."""
        self.signed_in("alice")
        dashboard = {
            "dashboard": {"title": "x", "panels": [{"snapshotData": [SECRET]}]},
            "name": "x",
            "expires": 60,
        }
        status, text = self.call("/api/snapshots", dashboard, headers=self.there())
        self.assertNotEqual(status, 200, text)
        path = "/api/dashboards/uid/log-search/public-dashboards"
        share = {"isEnabled": True, "accessToken": secrets.token_hex(16), "uid": "shared"}
        for who in ({}, {"basic": f"admin:{PASSWORDS['admin']}"}):
            status, text = self.call(path, share, headers=self.there(), **who)
            self.assertNotEqual(status, 200, text)

    def test_victorialogs_itself_asks_for_the_password(self):
        for password in (None, "", "wrong"):
            for path in (
                "/select/logsql/query?query=*",
                "/insert/jsonline",
                "/flags",
                "/select/vmui/",
                "/metrics",
            ):
                with (
                    self.subTest(password=password, path=path),
                    self.assertRaises(urllib.error.HTTPError) as refused,
                ):
                    self.victoria(path, b"", password)
                self.assertEqual(refused.exception.code, 401)
                refused.exception.close()
        self.assertNotIn(SECRET, self.victoria("/metrics?authKey=metrics", b""), "counts, never a line")
        self.assertNotIn(PASSWORD, " ".join(self.logs_args), "any account reads a process's arguments")

    def test_who_does_not_administer_is_out_at_the_next_run(self):
        self.signed_in("bob")
        self.call(
            f"/api/orgs/{self.org}/users",
            {"loginOrEmail": "bob", "role": "Viewer"},
            basic=f"admin:{PASSWORDS['admin']}",
        )
        self.assertIn(
            SECRET, self.call("/api/ds/query", QUERY, headers=self.there())[1], "the control: let in by hand"
        )
        kept = self.keep()
        self.assertEqual((kept.actions, kept.removed), (["remove bob"], ["bob"]))
        # The role restarts Grafana then, which else lets him on for a minute.
        self.stop(self.id)
        self.start()
        self.assertNotIn(SECRET, self.call("/api/ds/query", QUERY, headers=self.there())[1])
        self.assertEqual(self.orgs(), {"Main Org.": "Viewer"})
        self.assertEqual(self.keep().actions, [], "a second run finds nothing to do")


if __name__ == "__main__":
    unittest.main()
