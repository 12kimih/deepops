"""Sign in with Slack (open_ondemand_login: slack), run whole on loopback: the role's Dex
connector and Apache hook, with the installed Dex, Apache and mod_auth_openidc, against a
Slack played here. A person on the roster arrives as their account, everywhere behind the
login; a member of the workspace who is not on it, a member ID of another workspace and
everyone while the list is unreadable are refused; someone taken off it is refused at the
next request, their login still open. Who signs out stays out until they sign in again,
although Slack still knows their browser. Skipped where the portal is not installed."""

import base64
import http.cookiejar
import json
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402

MODULES = Path("/usr/lib/apache2/modules")
LOAD = ("mpm_event", "alias", "authn_core", "authz_core", "authz_user", "headers", "lua", "auth_openidc")
APACHE = shutil.which("apache2", path="/usr/sbin:/usr/bin")
DEX = shutil.which("ondemand-dex", path="/usr/sbin:/usr/bin")
TEAM = "T0HOME"
MAP = "# Managed by DeepOps (a comment)\nU0ALICE alice\nalice alice\n"
REFUSED = "\uba85\ubd80\uc5d0 \uc5c6\uc74c"  # not ASCII, as a site may write it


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

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        me = f"http://127.0.0.1:{self.server.server_port}"
        if url.path == "/.well-known/openid-configuration":
            self.answer({"issuer": me, "authorization_endpoint": f"{me}/authorize", "token_endpoint": f"{me}/token",
                         "jwks_uri": f"{me}/keys", "id_token_signing_alg_values_supported": ["RS256"]})  # fmt: skip
        elif url.path == "/keys":
            n = self.server.key.public_key().public_numbers()
            self.answer({"keys": [{"kty": "RSA", "alg": "RS256", "use": "sig", "kid": "k", "e": b64(b"\x01\x00\x01"),
                                   "n": b64(n.n.to_bytes(256, "big"))}]})  # fmt: skip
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
        team, user = Slack.who
        now = int(time.time())
        claims = {"iss": f"http://127.0.0.1:{self.server.server_port}", "aud": "client", "sub": user, "iat": now,
                  "exp": now + 300, "https://slack.com/user_id": user, "https://slack.com/team_id": team,
                  # What a person writes in Slack is never read as who they are.
                  "name": "alice", "preferred_username": "alice"}  # fmt: skip
        head = ".".join(b64(json.dumps(part).encode()) for part in ({"alg": "RS256", "kid": "k"}, claims))
        signed = self.server.key.sign(head.encode(), padding.PKCS1v15(), hashes.SHA256())
        self.answer(
            {"ok": True, "access_token": "x", "token_type": "Bearer", "id_token": f"{head}.{b64(signed)}"}
        )


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(
    APACHE and DEX and all((MODULES / f"mod_{m}.so").exists() for m in LOAD),
    "the portal is not installed here",
)
class SlackLogin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from cryptography.hazmat.primitives.asymmetric import rsa

        cls.tmp = Path(tempfile.mkdtemp(prefix="slack-login-"))
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        slack = ThreadingHTTPServer(("127.0.0.1", 0), Slack)
        slack.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        threading.Thread(target=slack.serve_forever, daemon=True).start()
        cls.addClassCleanup(slack.server_close)
        cls.addClassCleanup(slack.shutdown)
        me, dex, web = f"http://127.0.0.1:{slack.server_port}", free_port(), free_port()
        cls.url, cls.map, cls.log = f"http://127.0.0.1:{web}", cls.tmp / "logins", cls.tmp / "access.log"
        v = {**role_variables("open_ondemand"), "ansible_managed": "test", "open_ondemand_login": "slack",
             "open_ondemand_login_map": str(cls.map), "open_ondemand_login_hook": str(cls.tmp / "login.lua"),
             "open_ondemand_login_refused": REFUSED, "slack_team_id": TEAM, "open_ondemand_url": "https://portal/",
             "open_ondemand_slack_client_id": "client", "open_ondemand_slack_client_secret": "secret"}  # fmt: skip
        connector = render(v["open_ondemand_dex_slack_connector"], v)
        assert connector["config"]["redirectURI"] == "https://portal/dex/callback"
        config = connector["config"]
        config.update(issuer=me, redirectURI=f"http://127.0.0.1:{dex}/dex/callback")
        override = config["providerDiscoveryOverrides"]
        override["authURL"] = override["authURL"].replace("https://slack.com/openid/connect", me)
        (cls.tmp / "dex.json").write_text(json.dumps({
            "issuer": f"http://127.0.0.1:{dex}/dex", "storage": {"type": "memory"}, "web": {"http": f"127.0.0.1:{dex}"},
            "oauth2": {"skipApprovalScreen": True}, "connectors": [connector],
            "staticClients": [{"id": "c", "secret": "s", "name": "c", "redirectURIs": [f"{cls.url}/oidc"]}],
        }))  # fmt: skip
        templates = ROOT / "roles/open_ondemand/templates"
        (cls.tmp / "login.lua").write_text(render((templates / "portal-login.lua.j2").read_text(), v))
        hook = re.search(r"'(LuaHookAuthChecker .*)'", (templates / "ood_portal.yml.j2").read_text())[1]
        logout = re.search(r"'(Redirect \"/logout\" .*)'", (templates / "ood_portal.yml.j2").read_text())[1]
        logout = render(logout, {**v, "open_ondemand_url": f"{cls.url}/"})
        (cls.tmp / "public").mkdir()
        (cls.tmp / "public" / Path(v["open_ondemand_signed_out_page"]).name).write_text(
            render((templates / "signed-out.html.j2").read_text(), {**v, "open_ondemand_cluster_title": "c"})
        )
        (cls.tmp / "www").mkdir()
        (cls.tmp / "www/page").write_text("in")
        (cls.tmp / "apache.conf").write_text(
            f"ServerRoot {cls.tmp}\nServerName 127.0.0.1\nPidFile {cls.tmp}/pid\nErrorLog {cls.tmp}/error.log\n"
            f"DefaultRuntimeDir {cls.tmp}\nMutex file:{cls.tmp}\nListen 127.0.0.1:{web}\nDocumentRoot {cls.tmp}/www\n"
            + "".join(f"LoadModule {m}_module {MODULES}/mod_{m}.so\n" for m in LOAD)
            + f"OIDCProviderMetadataURL http://127.0.0.1:{dex}/dex/.well-known/openid-configuration\n"
            f"OIDCClientID c\nOIDCClientSecret s\nOIDCRedirectURI {cls.url}/oidc\nOIDCScope 'openid profile email'\n"
            f"OIDCCryptoPassphrase {'0' * 32}\nOIDCRemoteUserClaim preferred_username\n{render(hook, v)}\n"
            "<Location />\nAuthType openid-connect\nRequire valid-user\n"
            # As a service behind the portal gets it (open_ondemand_proxied_services).
            'RequestHeader set X-User "expr=%{REMOTE_USER}"\nHeader set X-User "expr=%{req:X-User}"\n</Location>\n'
            f"{logout}\nAlias /public {cls.tmp}/public\n<Location /public>\nAuthType None\nRequire all granted\n</Location>\n"
            f"LogFormat '%u %U' user\nCustomLog {cls.log} user\n"
        )
        cls.start([DEX, "serve", str(cls.tmp / "dex.json")], "dex.log", f"http://127.0.0.1:{dex}/dex/healthz")
        cls.start([APACHE, "-DFOREGROUND", "-f", str(cls.tmp / "apache.conf")], "apache.log", cls.url)

    @classmethod
    def start(cls, argv, log, url):
        with open(cls.tmp / log, "w") as out:
            process = subprocess.Popen(argv, cwd="/usr/share/ondemand-dex", stdout=out, stderr=out)
        cls.addClassCleanup(process.wait, bounds.CHILD)
        cls.addClassCleanup(process.send_signal, signal.SIGTERM)
        end = time.monotonic() + bounds.CHILD
        while process.poll() is None and time.monotonic() < end:
            try:
                urllib.request.urlopen(url, timeout=5).close()
                return
            except urllib.error.HTTPError as e:
                e.close()
                return
            except OSError:
                time.sleep(0.1)
        raise AssertionError((cls.tmp / log).read_text()[-2000:])

    def setUp(self):
        self.map.write_text(MAP)
        Slack.who = (TEAM, "U0ALICE")
        self.browser = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )
        self.browser.addheaders = [("Accept", "text/html"), ("User-Agent", "Mozilla/5.0")]

    def open(self):
        """(status, the user a service behind the portal is told, the page)."""
        try:
            answer = self.browser.open(f"{self.url}/page", timeout=bounds.CHILD)
        except urllib.error.HTTPError as e:
            answer = e
        with answer:
            return answer.status, answer.headers.get("X-User"), answer.read().decode()

    def test_a_person_on_the_roster_arrives_as_their_account(self):
        self.assertEqual(self.open(), (200, "alice", "in"))
        self.assertEqual((Slack.asked["team"], Slack.asked["scope"]), (TEAM, "openid profile"))
        self.assertEqual(self.open(), (200, "alice", "in"))  # the login kept
        self.assertEqual(self.log.read_text().splitlines()[-1], "alice /page")

    def test_who_signs_out_stays_out_until_they_sign_in_again(self):
        """2026-12-08: the generator's /logout went to a page behind the login, and Slack
        signed the person in again before they saw anything."""
        self.assertEqual(self.open()[0], 200)
        Slack.asked = {}
        with self.browser.open(f"{self.url}/logout", timeout=bounds.CHILD) as answer:
            self.assertEqual(answer.url, f"{self.url}/public/signed-out.html")
            self.assertIn("You are signed out.", answer.read().decode())
        self.assertEqual(Slack.asked, {}, "signed in again unasked")
        self.assertEqual(self.open()[0], 200)
        self.assertNotEqual(Slack.asked, {}, "the login was still open")

    def test_a_member_not_on_the_roster_is_refused(self):
        Slack.who = (TEAM, "U0OTHER")
        status, user, page = self.open()
        self.assertEqual((status, user), (403, None))
        self.assertIn("&#47749;&#48512;", page)

    def test_the_same_member_id_of_another_workspace_is_refused(self):
        Slack.who = ("T0AWAY", "U0ALICE")
        status, _, page = self.open()
        self.assertNotEqual(status, 200)
        self.assertNotEqual(page, "in")

    def test_someone_taken_off_the_roster_is_refused_at_once(self):
        self.assertEqual(self.open()[0], 200)
        self.map.write_text("U0BOB bob\nbob bob\n")
        self.assertEqual(self.open()[0], 403)

    def test_no_list_lets_no_one_in(self):
        self.map.unlink()
        self.assertIn(self.open()[0], (403, 500))


if __name__ == "__main__":
    unittest.main()
