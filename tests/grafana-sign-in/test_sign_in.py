"""Who Grafana lets in (roles/grafana: grafana_ldap_enabled, grafana_slack_client_id), run
whole on loopback: the pinned image on the role's own grafana.ini and ldap.toml, against a
throwaway slapd with the roster's people and a Slack played here.

A person signs in with the cluster's password or with Slack and is one Grafana user either
way, a Viewer; a wrong password, a login the directory does not have, a member the roster
does not name and one of another workspace are refused, and nobody is a visitor. Skipped
without docker or slapd."""

import base64
import http.cookiejar
import json
import os
import sys
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import bounds  # noqa: E402
import containers  # noqa: E402
import local_scratch  # noqa: E402
import throwaway_slapd  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402

SUFFIX = "dc=example,dc=internal"
TEAM = "T0HOME"
PEOPLE = {"alice": {"uid": 1001}, "bob": {"uid": 1002}, "carol": {"uid": 1003},
          "dave": {"uid": 1004, "status": "left"}}  # fmt: skip
PASSWORDS = {
    "alice": "alice-Pass-1!",
    "bob": "bob-Pass-2!",
    "grafana": "reader-Pass-3!",
    "admin": "admin-Pass-4!",
}
TEMPLATES = ROOT / "roles/grafana/templates"
TASKS = f"""
    - name: Configure the server
      ldap_tree:
        entries: "{{{{ ldap_server_config }}}}"
    - name: Fill the directory
      ansible.builtin.import_tasks: {ROOT}/roles/ldap_server/tasks/replication.yml
"""


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Slack(BaseHTTPRequestHandler):
    """Slack's sign-in as its documents describe it; `who` is who the browser is there."""

    who = (TEAM, "U0ALICE")
    asked: dict = {}

    def log_message(self, *args):
        pass

    def answer(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def claims(self):
        team, user = Slack.who
        now = int(time.time())
        claims = {"iss": "https://slack.com", "aud": "client", "sub": user, "iat": now, "exp": now + 300,
                  "https://slack.com/user_id": user, "https://slack.com/team_id": team}  # fmt: skip
        # What a person writes of themselves, given only to an app that asks for it.
        scopes = Slack.asked.get("scope", "").split()
        return {
            **claims,
            **({"name": "bob"} if "profile" in scopes else {}),
            **({"email": "bob"} if "email" in scopes else {}),
        }

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        if url.path == "/keys":
            n = self.server.key.public_key().public_numbers().n
            self.answer({"keys": [{"kty": "RSA", "alg": "RS256", "use": "sig", "kid": "k", "e": "AQAB",
                                   "n": b64(n.to_bytes(256, "big"))}]})  # fmt: skip
        elif url.path == "/userinfo":
            self.answer({"ok": True, **self.claims()})
        else:
            Slack.asked = dict(urllib.parse.parse_qsl(url.query))
            back = {"code": "c", "state": Slack.asked["state"]}
            self.send_response(302)
            self.send_header("Location", Slack.asked["redirect_uri"] + "?" + urllib.parse.urlencode(back))
            self.end_headers()

    def do_POST(self):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding

        self.rfile.read(int(self.headers["Content-Length"]))
        head = ".".join(
            b64(json.dumps(part).encode()) for part in ({"alg": "RS256", "kid": "k"}, self.claims())
        )
        signed = self.server.key.sign(head.encode(), padding.PKCS1v15(), hashes.SHA256())
        self.answer(
            {"ok": True, "access_token": "x", "token_type": "Bearer", "id_token": f"{head}.{b64(signed)}"}
        )


@unittest.skipUnless(containers.available(), "docker not available")
@unittest.skipIf(throwaway_slapd.missing(), throwaway_slapd.missing())
class Served(unittest.TestCase):
    """The pinned Grafana on the role's files, its directory and its Slack; no test of its
    own (test_logs.py stands on it too)."""

    # Role variables besides those here, and mounts besides the configuration's.
    more: dict = {}
    mounts: list = []

    @classmethod
    def setUpClass(cls):
        from cryptography.hazmat.primitives.asymmetric import rsa

        slack = ThreadingHTTPServer(("127.0.0.1", 0), Slack)
        slack.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        threading.Thread(target=slack.serve_forever, daemon=True).start()
        cls.addClassCleanup(slack.server_close)
        cls.addClassCleanup(slack.shutdown)
        cls.slapd = throwaway_slapd.Slapd(SUFFIX).__enter__()
        cls.addClassCleanup(cls.slapd.__exit__, None, None, None)
        cls.directory()
        # Bind-mounted into the container: where the Docker daemon sees it too.
        config = local_scratch.directory("grafana-sign-in", docker=True)
        cls.addClassCleanup(local_scratch.remove, config)
        port = throwaway_slapd.free_port()
        cls.url = f"http://127.0.0.1:{port}"
        me = f"http://127.0.0.1:{slack.server_port}"
        v = {**role_variables("grafana"), "ansible_managed": "test", "ldap_suffix": SUFFIX,
             "ldap_server_hosts": ["127.0.0.1"], "ldap_server_names": ["127.0.0.1"], "inventory_hostname": "client", "ldap_reader_passwords": {"grafana": PASSWORDS["grafana"]},
             "grafana_ldap_port": cls.slapd.port, "grafana_cfg_pass": PASSWORDS["admin"], "grafana_port": port, "slack_team_id": TEAM,
             "grafana_root_url": f"{cls.url}/", "grafana_slack_client_id": "client", "grafana_slack_client_secret": "secret",
             "people": PEOPLE,
             "slack_members": {"alice": "U0ALICE", "bob": "U0BOB", "carol": "carol@example.com", "dave": "U0DAVE"},
             "_grafana_slack_authorize_url": f"{me}/authorize", "_grafana_slack_token_url": f"{me}/token",
             "_grafana_slack_userinfo_url": f"{me}/userinfo", "_grafana_slack_keys_url": f"{me}/keys",
             **cls.more}  # fmt: skip
        cls.config, cls.variables = config, v
        (config / "ldap-ca.crt").write_text(cls.slapd.ca.read_text())
        cls.configure()
        # Its data outlives the container, for a test that starts it again.
        cls.data = local_scratch.directory("grafana-sign-in-data", docker=True)
        cls.addClassCleanup(local_scratch.remove, cls.data)
        cls.start()

    @classmethod
    def configure(cls, **changed):
        """The role's files, with variables CHANGED."""
        v = {**cls.variables, **changed}
        for name in ("grafana.ini", "ldap.toml"):
            (cls.config / name).write_text(render((TEMPLATES / f"{name}.j2").read_text(), v))

    @classmethod
    def start(cls):
        image = yaml.safe_load((ROOT / "roles/grafana/defaults/main.yml").read_text())["grafana_container"]
        mounts = [f"type=bind,src={cls.config},dst=/etc/grafana,readonly",
                  f"type=bind,src={cls.data},dst=/var/lib/grafana", *cls.mounts]  # fmt: skip
        cls.id = cls.docker("run", "--rm", "-d", "--network", "host", "-u", f"{os.getuid()}:{os.getgid()}",
                            *(word for mount in mounts for word in ("--mount", mount)), image).strip()  # fmt: skip
        cls.addClassCleanup(cls.stop, cls.id)
        end = time.monotonic() + bounds.CHILD
        while True:
            try:
                urllib.request.urlopen(f"{cls.url}/api/health", timeout=5).close()
                break
            except urllib.error.HTTPError as e:
                e.close()
            except OSError:
                pass
            if time.monotonic() > end:
                raise AssertionError(cls.logs())
            time.sleep(0.5)

    @classmethod
    def stop(cls, container):
        containers.docker("stop", "-t", "5", container, capture_output=True, timeout=300)

    @classmethod
    def docker(cls, *args):
        return containers.docker(*args, capture_output=True, text=True, check=True, timeout=300).stdout

    @classmethod
    def logs(cls):
        done = containers.docker("logs", cls.id, capture_output=True, text=True, timeout=60)
        return (done.stdout + done.stderr)[-6000:]

    @classmethod
    def directory(cls):
        """roles/ldap_server's own directory: its access rules, its reader, its people."""
        cls.slapd.play(TASKS, {
            "people": PEOPLE,
            "directory_groups_all": [], "directory_netgroups": [], "directory_groups_exclusive": True,
            "directory_allow_empty": [], "ldap_reader_passwords": {"grafana": PASSWORDS["grafana"]},
            "people_home_root": "/home", "people_default_shell": "/bin/bash", "people_login_ends": {},
            "ldap_server_password_policy": {}, "break_glass_password": "",
        })  # fmt: skip
        for login in ("alice", "bob"):
            cls.slapd.run("ldappasswd", "-Q", "-Y", "EXTERNAL", "-H", cls.slapd.ldapi, "-s", PASSWORDS[login],
                          f"uid={login},ou=people,{SUFFIX}")  # fmt: skip

    def setUp(self):
        Slack.who = (TEAM, "U0ALICE")
        self.jar = http.cookiejar.CookieJar()
        self.browser = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, path, body=None, basic=None, headers=None):
        request = urllib.request.Request(self.url + path, headers=headers or {})
        if body is not None:
            request.data = json.dumps(body).encode()
            request.add_header("Content-Type", "application/json")
        if basic:
            request.add_header("Authorization", "Basic " + base64.b64encode(basic.encode()).decode())
        try:
            answer = self.browser.open(request, timeout=bounds.CHILD)
        except urllib.error.HTTPError as e:
            answer = e
        with answer:
            text = answer.read().decode()
            return answer.status, text

    def me(self):
        """(login, role) of who is signed in, or the status that says nobody is."""
        status, text = self.call("/api/user")
        if status != 200:
            return status
        status, orgs = self.call("/api/user/orgs")
        return json.loads(text)["login"], json.loads(orgs)[0]["role"], json.loads(text)["id"]

    def password(self, login, password):
        return self.call("/login", {"user": login, "password": password})[0]


class SignIn(Served):
    def test_the_clusters_password_signs_in_as_a_viewer(self):
        self.assertEqual(self.password("alice", PASSWORDS["alice"]), 200, self.logs())
        self.assertEqual(self.me()[:2], ("alice", "Viewer"))

    def test_a_wrong_password_and_an_unknown_login_are_refused(self):
        self.assertEqual(self.password("alice", "wrong"), 401)
        self.assertEqual(self.password("mallory", "wrong"), 401)
        self.assertEqual(self.password("dave", ""), 400, "someone who left, and an empty password")
        self.assertEqual(self.password("dave", "any"), 401)
        self.assertEqual(self.me(), 401)

    def test_nobody_is_a_visitor(self):
        for path in ("/api/search", "/api/datasources/proxy/uid/prometheus/api/v1/query?query=up"):
            self.assertEqual(self.call(path)[0], 401, path)

    def test_slack_signs_in_the_same_person_whichever_came_first(self):
        for member, login in (("U0ALICE", "alice"), ("U0BOB", "bob")):
            ways = [
                lambda: self.password(login, PASSWORDS[login]),
                lambda: self.call("/login/generic_oauth")[0],
            ]
            if login == "bob":
                ways.reverse()
            Slack.who = (TEAM, member)
            found = []
            for way in ways:
                self.setUp()
                Slack.who = (TEAM, member)
                self.assertEqual(way(), 200, self.logs())
                found.append(self.me())
            self.assertEqual(found[0], found[1], self.logs())
            self.assertEqual(found[0][:2], (login, "Viewer"))
        self.assertEqual(Slack.asked["team"], TEAM)
        self.assertEqual(Slack.asked["scope"], "openid")
        self.assertEqual(Slack.asked["redirect_uri"], f"{self.url}/login/generic_oauth")

    def test_a_member_the_roster_does_not_name_or_who_left_is_refused(self):
        for who in ((TEAM, "U0NOBODY"), (TEAM, "U0DAVE"), ("T0OTHER", "U0ALICE")):
            Slack.who = who
            self.call("/login/generic_oauth")
            self.assertEqual(self.me(), 401, f"{who}\n{self.logs()}")

    def test_the_administrator_is_grafanas_own(self):
        status, text = self.call("/api/admin/stats", basic=f"admin:{PASSWORDS['admin']}")
        self.assertEqual(status, 200, text)


if __name__ == "__main__":
    unittest.main()
