"""grafana_reconcile against an in-process fake of the Grafana API it uses.

The fake mimics file provisioning: a provisioned dashboard cannot be deleted through the
API, reload deletes dashboards whose file is gone and provisions files into the folder
of the provider whose directory holds them. (Behaviour checked against Grafana 13.)
"""

import importlib.util
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import render, role_variables  # noqa: E402

spec = importlib.util.spec_from_file_location("reconcile", ROOT / "roles/grafana/files/grafana_reconcile.py")
reconcile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reconcile)


class FakeGrafana:
    def __init__(self, path, providers):
        self.path = path
        self.providers = providers  # folder uid (its directory) -> title
        self.folders = {}  # uid -> title
        self.dashboards = {}  # uid -> {folder, provisioned: relpath or None}
        self.users = []  # as /api/users lists them

    def provision(self):
        for uid, d in list(self.dashboards.items()):
            if d["provisioned"] and not os.path.exists(os.path.join(self.path, d["provisioned"])):
                del self.dashboards[uid]
        for dirpath, _, files in os.walk(self.path):
            for name in files:
                if not name.endswith(".json"):
                    continue
                rel = os.path.relpath(os.path.join(dirpath, name), self.path)
                with open(os.path.join(dirpath, name)) as f:
                    uid = json.load(f)["uid"]
                folder = rel.split(os.sep)[0]
                if uid not in self.dashboards and folder in self.providers:
                    self.folders.setdefault(folder, self.providers[folder])
                    self.dashboards[uid] = {"folder": folder, "provisioned": rel}

    def handle(self, method, url, body):
        u = urllib.parse.urlparse(url)
        q = urllib.parse.parse_qs(u.query)
        parts = u.path.strip("/").split("/")
        if parts[:2] == ["api", "folders"]:
            if method == "POST":
                self.folders[body["uid"]] = body["title"]
                return 200, {}
            uid = parts[2]
            if uid not in self.folders:
                return 404, {"message": "not found"}
            if method == "GET":
                return 200, {"uid": uid, "title": self.folders[uid]}
            if method == "PUT":
                self.folders[uid] = body["title"]
                return 200, {}
            if method == "DELETE":
                del self.folders[uid]
                return 200, {}
        if parts[:3] == ["api", "dashboards", "uid"]:
            d = self.dashboards.get(parts[3])
            if d is None:
                return 404, {"message": "not found"}
            if method == "DELETE":
                if d["provisioned"]:
                    return 400, {"message": "provisioned dashboard cannot be deleted"}
                del self.dashboards[parts[3]]
                return 200, {}
            meta = {
                "provisioned": bool(d["provisioned"]),
                "provisionedExternalId": d["provisioned"] or "",
                "folderUid": d["folder"],
                "folderTitle": self.folders.get(d["folder"], "General"),
            }
            return 200, {"meta": meta}
        if u.path == "/api/search":
            if q.get("type") == ["dash-folder"]:
                return 200, [{"uid": k, "title": t} for k, t in self.folders.items() if q["query"][0] in t]
            if "folderUIDs" in q:
                return 200, [
                    {"uid": k} for k, d in self.dashboards.items() if d["folder"] == q["folderUIDs"][0]
                ]
            return 200, [{"uid": k} for k in self.dashboards]
        if u.path == "/api/users":
            size, page = int(q["perpage"][0]), int(q["page"][0])
            return 200, self.users[(page - 1) * size : page * size]
        if parts[:3] == ["api", "admin", "users"] and method == "DELETE":
            self.users = [user for user in self.users if user["id"] != int(parts[3])]
            return 200, {}
        if u.path == "/api/admin/provisioning/dashboards/reload":
            self.provision()
            return 200, {}
        return 500, {"message": f"unexpected {method} {url}"}


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.makedirs(os.path.join(self.tmp.name, "nodes/grafana"))
        os.makedirs(os.path.join(self.tmp.name, "storage"))  # a folder no component fills
        with open(os.path.join(self.tmp.name, "nodes/grafana/gpu-nodes.json"), "w") as f:
            json.dump({"uid": "gpu-nodes"}, f)
        # The live state that motivated the script: an old folder holds an orphaned
        # dashboard, the retired folder of one provider a provisioned one, and the
        # dashboard's file now lies in the directory of its subject's folder.
        self.folders = {"nodes": "Nodes", "storage": "Storage"}
        self.g = FakeGrafana(self.tmp.name, self.folders)
        self.g.folders = {"old": "Cluster", "deepops": "cluster-a"}
        self.g.dashboards = {
            "syl6zhqkz": {"folder": "old", "provisioned": None},
            "gpu-nodes": {"folder": "deepops", "provisioned": "nodes/grafana/gpu-nodes.json"},
            "mine": {"folder": "", "provisioned": None},
        }
        fake = self.g

        class Handler(BaseHTTPRequestHandler):
            def _do(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                ok = self.headers.get("Authorization") == reconcile.Grafana("", "admin", "pw").auth
                status, out = fake.handle(self.command, self.path, body) if ok else (401, {"message": "auth"})
                raw = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = do_PUT = do_DELETE = _do

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)  # cleanups run last first: after shutdown
        self.addCleanup(self.server.shutdown)
        self.api = reconcile.Grafana(f"http://127.0.0.1:{self.server.server_port}", "admin", "pw")
        self.handler = Handler

    def run_once(self, folders=None, check=False, retired=("syl6zhqkz", "rYdddlPWk")):
        folders = folders or self.folders
        return reconcile.reconcile(self.api, folders, self.tmp.name, list(retired), ["deepops"], check)

    def test_drops_everyone_a_sign_in_made_who_is_no_longer_of_the_roster(self):
        def user(number, login, email, labels):
            return {"id": number, "login": login, "email": email, "authLabels": labels}

        self.g.users = [
            user(1, "admin", "admin@localhost", []),  # Grafana's own
            user(2, "alice", "alice", ["LDAP"]),
            user(3, "gone", "gone", ["Generic OAuth"]),
            user(4, "bob", "", ["Auth Proxy"]),  # not found by the sign-in with Slack
        ]
        roster = {"alice", "bob"}
        self.assertEqual(len(reconcile.drop_users(self.api, roster, check=True)), 2)
        self.assertEqual([u["id"] for u in self.g.users], [1, 2, 3, 4], "--check drops nobody")
        self.assertEqual(reconcile.drop_users(self.api, roster, check=False),
                         ["delete user gone: not in the roster", "delete user bob: made by an earlier sign-in"])  # fmt: skip
        self.assertEqual([u["id"] for u in self.g.users], [1, 2])
        self.assertEqual(reconcile.drop_users(self.api, roster, check=False), [])

    def test_converges_then_is_idempotent(self):
        actions = self.run_once()
        self.assertEqual(
            actions,
            [
                "create folder 'Nodes' (nodes)",
                "delete retired dashboard syl6zhqkz (Cluster)",
                "move dashboard gpu-nodes from 'cluster-a' to 'Nodes'",
                "delete emptied folder 'cluster-a' (deepops)",
                "delete emptied folder 'Cluster' (old)",
            ],
        )
        self.assertEqual(self.g.folders, {"nodes": "Nodes"}, "no folder for a subject nothing fills")
        self.assertEqual(set(self.g.dashboards), {"gpu-nodes", "mine"})
        self.assertEqual(self.g.dashboards["gpu-nodes"]["folder"], "nodes")
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "nodes/grafana/gpu-nodes.json")))
        self.assertEqual(self.run_once(), [])

    def test_check_changes_nothing(self):
        before = (dict(self.g.folders), json.dumps(self.g.dashboards, sort_keys=True))
        self.assertTrue(self.run_once(check=True))
        self.assertEqual(before, (dict(self.g.folders), json.dumps(self.g.dashboards, sort_keys=True)))

    def test_renames_folder_in_place(self):
        self.run_once()
        renamed = dict(self.folders, nodes="Hosts")
        self.assertEqual(self.run_once(renamed), ["rename folder 'Nodes' to 'Hosts' (nodes)"])
        self.assertEqual(self.g.folders, {"nodes": "Hosts"})

    def test_dashboards_that_cannot_be_read_are_not_none(self):
        """os.walk leaves out such a directory in silence: its folder was one to remove."""
        denied = PermissionError(13, "Permission denied", self.tmp.name)
        with mock.patch("os.scandir", side_effect=denied), self.assertRaises(PermissionError):
            reconcile.shipped(self.tmp.name, self.folders)
        self.assertEqual(reconcile.shipped(self.tmp.name, {"absent": "Absent"}), {})

    def test_removes_a_managed_folder_nothing_fills(self):
        self.g.folders["storage"] = "Storage"
        self.run_once()
        self.assertNotIn("storage", self.g.folders)

    def test_removes_an_empty_folder_of_the_same_title(self):
        self.g.folders["dup"] = "Nodes"
        self.run_once()
        self.assertNotIn("dup", self.g.folders)

    def test_keeps_a_folder_with_other_dashboards(self):
        self.g.dashboards["users-own"] = {"folder": "deepops", "provisioned": None}
        self.run_once()
        self.assertIn("deepops", self.g.folders)
        self.assertIn("users-own", self.g.dashboards)

    def test_never_deletes_a_provisioned_retired_uid(self):
        actions = self.run_once(retired=("gpu-nodes",))
        self.assertIn("gpu-nodes", self.g.dashboards)
        self.assertTrue(any(a.startswith("keep retired dashboard gpu-nodes") for a in actions))

    def test_main_reports_auth_failure(self):
        import io
        import sys

        argv = [
            "--url",
            self.api.url,
            "--folders",
            '{"nodes": "Nodes"}',
            "--dashboards-path",
            self.tmp.name,
            "--password-stdin",
        ]
        stdin, stderr = sys.stdin, sys.stderr
        sys.stdin, sys.stderr = io.StringIO("wrong\n"), io.StringIO()
        try:
            self.assertEqual(reconcile.main(argv), 1)
            self.assertIn("HTTP 401", sys.stderr.getvalue())
            sys.stdin = io.StringIO("wrong\n")
            self.assertEqual(reconcile.main(argv + ["--check"]), 1, "a wrong answer fails a preview too")
        finally:
            sys.stdin, sys.stderr = stdin, stderr

    def test_a_first_preview_without_grafana_reconciles_later(self):
        import contextlib
        import io

        base = ["--folders", '{"nodes": "Nodes"}', "--dashboards-path", self.tmp.name]
        missing_ini = ["--url", self.api.url, "--ini", os.path.join(self.tmp.name, "absent.ini")]
        with tempfile.NamedTemporaryFile("w", suffix=".ini") as ini:
            ini.write("[security]\nadmin_password = x\n")
            ini.flush()
            closed = ["--url", "http://127.0.0.1:9", "--ini", ini.name]  # discard port: refused
            for argv in (missing_ini, closed):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertEqual(reconcile.main(argv + base + ["--check"]), 0)
                    self.assertFalse(json.loads(out.getvalue())["changed"])
                    self.assertEqual(reconcile.main(argv + base), 1, "the run itself fails")


class Admin(unittest.TestCase):
    """The script reads the file Grafana reads: what the role writes there is the password."""

    def read(self, text):
        with tempfile.NamedTemporaryFile("w", suffix=".ini") as ini:
            ini.write(text)
            ini.flush()
            return reconcile.admin_of(ini.name, "admin")

    def test_the_password_the_role_writes(self):
        template = (ROOT / "roles/grafana/templates/grafana.ini.j2").read_text()
        for password in ("plain", "a#b;c", "50%", 'quote"d'):
            values = {**role_variables("prometheus_paths"), **role_variables("grafana"), "ansible_managed": "x",
                      "grafana_cfg_user": "boss", "grafana_cfg_pass": password, "deepops_components": {},
                      "grafana_root_url": "", "ldap_suffix": "dc=x", "ldap_server_hosts": ["h"], "ldap_server_names": ["h"]}  # fmt: skip
            self.assertEqual(self.read(render(template, values)), ("boss", password))

    def test_a_file_from_before_the_quotes(self):
        self.assertEqual(self.read("[security]\nadmin_password = plain\n"), ("admin", "plain"))


if __name__ == "__main__":
    unittest.main()
