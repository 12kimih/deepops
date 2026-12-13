"""roles/web_gateway's configuration in Ubuntu 24.04's own nginx, in a throwaway container
(no port published, removed after), in front of a server that answers with the request it
got: the address Grafana sees and the log roles/fail2ban reads hold the connection's own
address whatever a client claims, no password header reaches Grafana, password tries are
slowed down, and a name that is not the gateway's gets no certificate. Opt in with
DEEPOPS_CONTAINER_TESTS=1 (it needs Docker and downloads Ubuntu's nginx); that Grafana
signs people in is tests/grafana-sign-in."""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/lib"))
import containers  # noqa: E402

NAME = "deepops-web-gateway-test"
SITE = "grafana.example.org"
DOCKERFILE = f"""FROM ubuntu:24.04
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \\
    nginx python3 curl openssl >/dev/null && rm -rf /var/lib/apt/lists/*
COPY gateway.conf /etc/nginx/conf.d/deepops-web-gateway.conf
COPY echo.py /opt/
RUN rm /etc/nginx/sites-enabled/default && mkdir /etc/ssl/web-gateway && cd /etc/ssl/web-gateway \\
    && openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN={SITE} -addext subjectAltName=DNS:{SITE} \\
       -keyout privkey.pem -out fullchain.pem 2>/dev/null && nginx -t
CMD ["sh", "-c", "python3 /opt/echo.py & exec nginx -g 'daemon off;'"]
"""
ECHO = """import http.server, json
class Echo(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    do_POST = do_GET
    def log_message(self, *a): pass
http.server.ThreadingHTTPServer(("127.0.0.1", 3000), Echo).serve_forever()
"""


def rendered():
    values = {}
    for role, kind in (
        ("web_gateway_defaults", "defaults"),
        ("web_gateway", "defaults"),
        ("web_gateway", "vars"),
    ):
        values.update(yaml.safe_load((ROOT / f"roles/{role}/{kind}/main.yml").read_text()))
    values.update(ansible_managed="managed", grafana_upstream="127.0.0.1:3000",
                  web_gateway_server_name=SITE, web_gateway_upstream="127.0.0.1:3000")  # fmt: skip
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(ROOT / "roles/web_gateway/templates"),
                             trim_blocks=True, undefined=jinja2.StrictUndefined)  # fmt: skip
    return env.get_template("deepops-web-gateway.conf.j2").render(**values)


@unittest.skipUnless(os.environ.get("DEEPOPS_CONTAINER_TESTS") == "1" and containers.available(),
                     "DEEPOPS_CONTAINER_TESTS=1 and Docker")  # fmt: skip
class Gateway(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ctx = Path(tempfile.mkdtemp(prefix="web-gateway-"))
        cls.addClassCleanup(shutil.rmtree, ctx, ignore_errors=True)
        for name, text in (("gateway.conf", rendered()), ("echo.py", ECHO), ("Dockerfile", DOCKERFILE)):
            (ctx / name).write_text(text)
        built = containers.docker("build", "-q", "-t", NAME, str(ctx), capture_output=True, text=True)
        if built.returncode:
            raise AssertionError(built.stderr)
        cls.addClassCleanup(containers.docker, "rmi", "-f", NAME, capture_output=True)
        containers.docker("run", "-d", "--rm", "--name", NAME, NAME, check=True, capture_output=True)
        cls.addClassCleanup(containers.docker, "stop", "-t", "2", NAME, capture_output=True)
        for _ in range(50):
            if cls.curl("/")[0] == "200":
                return
            time.sleep(0.2)
        raise AssertionError("the gateway did not answer")

    @classmethod
    def curl(cls, path, *options, name=SITE):
        """(status, body) of a request from inside the container; "000" for no answer."""
        result = containers.docker("exec", NAME, "curl", "-sk", "--resolve", f"{name}:443:127.0.0.1", "-w", "\n%{http_code}",
                                   *options, f"https://{name}{path}", capture_output=True, text=True)  # fmt: skip
        body, _, status = result.stdout.rpartition("\n")
        return status, body

    def test_a_clients_claims_do_not_reach_grafana_or_the_log(self):
        claims = (
            "X-Forwarded-For: 198.51.100.7",
            "X-Real-IP: 198.51.100.7",
            "Authorization: Basic YSBiOng=",
        )
        # The last names itself "a b": a space in the log would hide a refused password.
        status, body = self.curl("/claimed", *(w for c in claims for w in ("-H", c)))
        headers = json.loads(body)["headers"]
        self.assertEqual(status, "200")
        self.assertEqual((headers["x-forwarded-for"], headers["x-real-ip"]), ("127.0.0.1", "127.0.0.1"))
        self.assertEqual((headers["host"], headers["x-forwarded-proto"]), (SITE, "https"))
        self.assertNotIn("authorization", headers)
        log = containers.docker(
            "exec", NAME, "grep", "/claimed", "/var/log/nginx/access.log", capture_output=True, text=True
        )
        self.assertRegex(log.stdout, r'^127\.0\.0\.1 - - \[[^]]+\] "GET /claimed HTTP/2\.0" 200 ')

    def test_another_name_gets_no_certificate(self):
        self.assertEqual(self.curl("/", name="192-0-2-1.example.net")[0], "000")

    def test_grafanas_metrics_stay_inside(self):
        self.assertEqual(self.curl("/metrics")[0], "404")

    def test_a_web_socket_is_passed_on(self):
        _, body = self.curl(
            "/api/live/ws", "--http1.1", "-H", "Connection: Upgrade", "-H", "Upgrade: websocket"
        )
        headers = json.loads(body)["headers"]
        self.assertEqual((headers["upgrade"], headers["connection"]), ("websocket", "upgrade"))

    def test_password_tries_are_slowed_down_and_the_page_is_not(self):
        tries = [self.curl("/login", "-X", "POST")[0] for _ in range(10)]
        self.assertEqual(tries[:6], ["200"] * 6, "one at once and the burst of five")
        self.assertIn("429", tries[6:])
        self.assertEqual({self.curl("/login")[0] for _ in range(10)}, {"200"})


if __name__ == "__main__":
    unittest.main()
