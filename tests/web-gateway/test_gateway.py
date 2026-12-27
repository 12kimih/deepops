"""roles/web_gateway's configuration in nginx.org's nginx on each platform deepops supports
(Ubuntu 24.04 and 26.04, Rocky Linux 9 and 10), in a throwaway container
(no port published, removed after), in front of a server that answers with the request it
got: the address Grafana sees and the log roles/fail2ban reads hold the connection's own
address whatever a client claims, no password header reaches Grafana, password tries are
slowed down, a name that is not the gateway's gets no certificate, and Prometheus's
instant queries reach only a reader with its token (prometheus_readers). Opt in with
DEEPOPS_CONTAINER_TESTS=1 (it needs Docker and downloads nginx.org's nginx). nginx also
reads the gateway by ACME and by address (nginx -t with the ACME module). That Grafana
signs people in is tests/grafana-sign-in."""

import ast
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
import in_tree  # noqa: E402

NAME = "deepops-web-gateway-test"
SITE = "grafana.example.org"
VARS = yaml.safe_load((ROOT / "roles/web_gateway/vars/main.yml").read_text())
REPO = yaml.safe_load((ROOT / "roles/nginx/vars/main.yml").read_text())["nginx_repo"]
BRANCH = yaml.safe_load((ROOT / "roles/nginx/defaults/main.yml").read_text())["nginx_branch"]
# What roles/nginx loads a module with, and roles/slurm's way to slurmdbd, read by the same nginx.
MODULE = "load_module modules/ngx_http_acme_module.so;\n"
SLURMDBD = {"slurm_db_hosts": ["ctl01", "ctl02", "ctl03"], "slurm_slurmdbd_port": 6819, "slurm_slurmdbd_proxy_port": 6820,
            "hostvars": {f"ctl0{n}": {"ansible_host": f"192.0.2.{n}"} for n in (1, 2, 3)}}  # fmt: skip
CHECKSUM = REPO["key_checksum"].removeprefix("sha256:")
# Each platform deepops supports, in its scenarios' image (roles/platforms), with nginx.org's
# repository set up as its "Linux packages" page says (the role does it with
# roles/package_repos) and nginx of the pinned branch with the ACME module.
PLATFORMS = yaml.safe_load((ROOT / "roles/platforms/vars/main.yml").read_text())["deepops_platforms"]
SETUP = {
    "Debian": f"""RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \\
    ca-certificates curl openssl python3 >/dev/null
RUN curl -fsSL {REPO["key_url"]} -o /etc/apt/keyrings/nginx.asc && echo "{CHECKSUM}  /etc/apt/keyrings/nginx.asc" | sha256sum -c - \\
    && echo "deb [signed-by=/etc/apt/keyrings/nginx.asc] https://nginx.org/packages/ubuntu $(. /etc/os-release && echo $VERSION_CODENAME) nginx" \\
       > /etc/apt/sources.list.d/nginx.list \\
    && printf 'Package: *\\nPin: release o=nginx\\nPin-Priority: 900\\n' > /etc/apt/preferences.d/nginx.pref \\
    && apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq 'nginx={BRANCH}.*' 'nginx-module-acme={BRANCH}.*' >/dev/null""",
    "RedHat": f"""RUN dnf -y -q install openssl python3 >/dev/null
RUN curl -fsSL {REPO["key_url"]} -o /etc/pki/rpm-gpg/RPM-GPG-KEY-nginx && echo "{CHECKSUM}  /etc/pki/rpm-gpg/RPM-GPG-KEY-nginx" | sha256sum -c - \\
    && printf '[nginx]\\nname=nginx\\nbaseurl=https://nginx.org/packages/centos/$releasever/$basearch/\\ngpgcheck=1\\ngpgkey=file:///etc/pki/rpm-gpg/RPM-GPG-KEY-nginx\\nmodule_hotfixes=1\\n' \\
       > /etc/yum.repos.d/nginx.repo && dnf -y -q install 'nginx-{BRANCH}.*' 'nginx-module-acme-{BRANCH}.*' >/dev/null""",
}
TAIL = f"""COPY nginx.conf /etc/nginx/nginx.conf
COPY acme-module.conf /etc/nginx/modules.d/acme.conf
COPY slurmdbd.conf /etc/nginx/stream.d/slurmdbd.conf
COPY gateway.conf /etc/nginx/conf.d/deepops-web-gateway.conf
COPY reader.conf /etc/nginx/deepops-web-gateway-reader.conf
COPY echo.py /opt/
COPY acme /etc/nginx/acme
RUN rm -f /etc/nginx/conf.d/default.conf && mkdir /etc/ssl/web-gateway && cd /etc/ssl/web-gateway \\
    && openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN={SITE} -addext subjectAltName=DNS:{SITE} \\
       -keyout privkey.pem -out fullchain.pem 2>/dev/null && nginx -t -q \\
    && for c in /etc/nginx/acme/*.main; do nginx -t -q -c "$c" || exit 1; done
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


# The container's gateway: a reader of Prometheus at the container's own address, with its
# token, Prometheus being the echo server.
TOKEN = "t0ken-of-32-url-safe-characters_"
READERS = {"prometheus_readers": ["127.0.0.1"], "prometheus_url": "http://127.0.0.1:3000",
           "prometheus_reader_token": TOKEN}  # fmt: skip


def rendered(template="deepops-web-gateway.conf.j2", **extra):
    values = {}
    for role, kind in (
        ("nginx", "defaults"),
        ("nginx", "vars"),
        ("web_gateway_defaults", "defaults"),
        ("web_gateway", "defaults"),
        ("web_gateway", "vars"),
    ):
        values.update(yaml.safe_load((ROOT / f"roles/{role}/{kind}/main.yml").read_text()))
    values.update(ansible_managed="managed", grafana_upstream="127.0.0.1:3000", ansible_facts={"dns": {}, "os_family": "Debian", "distribution": "Ubuntu"},
                  web_gateway_server_name=SITE, web_gateway_upstream="127.0.0.1:3000", tls_expiry_dir="/x",
                  prometheus_readers=[], prometheus_url="http://127.0.0.1:9090", prometheus_reader_token="")  # fmt: skip
    values.update(extra)
    env = jinja2.Environment(loader=jinja2.FileSystemLoader([ROOT / f"roles/{r}/templates" for r in ("web_gateway", "nginx", "slurm")]),
                             trim_blocks=True, undefined=jinja2.StrictUndefined)  # fmt: skip
    env.filters["regex_replace"] = lambda v, pattern, repl="": __import__("re").sub(pattern, repl, v)
    env.tests["match"] = lambda v, pattern: __import__("re").match(pattern, v) is not None
    env.filters["comment"] = lambda v: f"# {v}"
    env.filters["bool"] = lambda v: v in (True, "True", "true", "yes", "1", 1)
    env.filters["web_url"] = in_tree.load("plugins/filter/web_gateway.py").web_url

    def value(v, known):  # one of the role's templated values, rendered as Ansible would
        if not (isinstance(v, str) and "{{" in v):
            return v
        out = env.from_string(v).render(**known).strip()
        if out[:1] in "[{":  # a list or a mapping, as Ansible makes one of the text
            try:
                return ast.literal_eval(out)
            except (ValueError, SyntaxError):
                return out
        return {"True": True, "False": False}.get(out, out)

    raw = dict(values)
    for _ in range(4):  # each from its template again, over the last pass's values
        values = {k: value(v, values) for k, v in raw.items()}
    return env.get_template(template).render(**values)


def variants():
    """{file: text} of the configurations nginx must read: the gateway by ACME, by name and
    by address, each under a main configuration of its own (nginx -t -c)."""
    out = {}
    for name, extra in (("acme-name", {"web_gateway_tls": "acme", "web_gateway_resolvers": ["127.0.0.53", "2001:db8::1"]}),
                        ("acme-address", {"web_gateway_tls": "acme", "web_gateway_server_name": "192.0.2.10",
                                          "web_gateway_resolvers": ["127.0.0.53"]}),
                        ("files-address", {"web_gateway_server_name": "192.0.2.10"})):  # fmt: skip
        main = rendered("nginx.conf.j2", **extra).replace(
            "/etc/nginx/conf.d/*.conf", f"/etc/nginx/acme/{name}.conf"
        )
        out[f"{name}.main"], out[f"{name}.conf"] = main, rendered(**extra)
    return out


class Renders(unittest.TestCase):
    def test_prometheus_is_read_from_the_readers_addresses_alone(self):
        conf = rendered(prometheus_readers=["192.0.2.0/29", "198.51.100.7"], prometheus_reader_token="x" * 32)
        block = conf[conf.index("location = /prometheus/api/v1/query") :]
        block = block[: block.index("\n    }\n") + 6]
        self.assertIn("allow 192.0.2.0/29;\n        allow 198.51.100.7;\n        deny all;", block)
        self.assertNotIn("x" * 32, conf, "the token is in the root-only file alone")
        self.assertIn("include /etc/nginx/deepops-web-gateway-reader.conf;", conf)
        self.assertNotIn("prometheus", rendered(), "nothing of it without readers")

    def test_by_address_the_gateway_is_the_default_server(self):
        """A browser sends no name for an address (RFC 6066), so the server that refuses
        other names would refuse everyone: by address it is not there."""
        by_name, by_address = rendered(), rendered(web_gateway_server_name="192.0.2.10")
        self.assertIn("ssl_reject_handshake on;", by_name)
        self.assertNotIn("ssl_reject_handshake", by_address)
        self.assertIn("listen 443 ssl default_server;\n    listen [::]:443 ssl default_server;\n    http2 on;\n"
                      "    server_name 192.0.2.10;", by_address)  # fmt: skip

    def test_acme_asks_for_a_short_lived_certificate_for_an_address(self):
        conf = rendered(
            web_gateway_tls="acme",
            web_gateway_server_name="192.0.2.10",
            web_gateway_resolvers=["2001:db8::1"],
        )
        self.assertIn("profile shortlived require;", conf)
        self.assertIn("resolver [2001:db8::1];", conf)
        self.assertIn("ssl_certificate $acme_certificate;", conf)
        self.assertIn("listen 80;", conf)
        self.assertNotIn("profile", rendered(web_gateway_tls="acme", web_gateway_resolvers=["127.0.0.53"]))
        self.assertNotIn("listen 80;", rendered(web_gateway_tls="acme", web_gateway_acme_challenge="tls-alpn-01",
                                                web_gateway_resolvers=["127.0.0.53"]))  # fmt: skip

    def test_the_modules_load_in_the_main_context(self):
        main = rendered("nginx.conf.j2")
        self.assertLess(main.index("include /etc/nginx/modules.d/*.conf;"), main.index("events {"))
        tasks = (ROOT / "roles/nginx/tasks/main.yml").read_text()
        self.assertIn(MODULE.strip().replace("acme", "{{ item }}"), tasks)


@unittest.skipUnless(os.environ.get("DEEPOPS_CONTAINER_TESTS") == "1" and containers.available(),
                     "DEEPOPS_CONTAINER_TESTS=1 and Docker")  # fmt: skip
class Gateway:
    """The tests, run on each platform (PLATFORM, a key of deepops_platforms) below."""

    PLATFORM = ""

    @classmethod
    def setUpClass(cls):
        cls.name = f"{NAME}-{cls.PLATFORM}"
        platform = PLATFORMS[cls.PLATFORM]
        family = "Debian" if platform["facts"]["distribution"] == "Ubuntu" else "RedHat"
        ctx = Path(tempfile.mkdtemp(prefix="web-gateway-"))
        cls.addClassCleanup(shutil.rmtree, ctx, ignore_errors=True)
        (ctx / "acme").mkdir()
        files = {"gateway.conf": rendered(**READERS), "reader.conf": rendered("deepops-web-gateway-reader.conf.j2", **READERS),
                 "nginx.conf": rendered("nginx.conf.j2"), "acme-module.conf": MODULE,
                 "slurmdbd.conf": rendered("slurmdbd-proxy.conf.j2", **SLURMDBD), "echo.py": ECHO,
                 "Dockerfile": f"FROM {platform['image']}\n{SETUP[family]}\n{TAIL}"}  # fmt: skip
        files.update({f"acme/{name}": text for name, text in variants().items()})
        for name, text in files.items():
            (ctx / name).write_text(text)
        built = containers.docker("build", "-q", "-t", cls.name, str(ctx), capture_output=True, text=True)
        if built.returncode:
            raise AssertionError(built.stderr)
        cls.addClassCleanup(containers.docker, "rmi", "-f", cls.name, capture_output=True)
        containers.docker("run", "-d", "--rm", "--name", cls.name, cls.name, check=True, capture_output=True)
        cls.addClassCleanup(containers.docker, "stop", "-t", "2", cls.name, capture_output=True)
        for _ in range(50):
            if cls.curl("/")[0] == "200":
                return
            time.sleep(0.2)
        raise AssertionError("the gateway did not answer")

    @classmethod
    def curl(cls, path, *options, name=SITE):
        """(status, body) of a request from inside the container; "000" for no answer."""
        result = containers.docker("exec", cls.name, "curl", "-sk", "--resolve", f"{name}:443:127.0.0.1", "-w", "\n%{http_code}",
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
            "exec", self.name, "grep", "/claimed", "/var/log/nginx/access.log", capture_output=True, text=True
        )
        self.assertRegex(log.stdout, r'^127\.0\.0\.1 - - \[[^]]+\] "GET /claimed HTTP/2\.0" 200 ')

    def test_plain_http_on_the_port_is_sent_to_https(self):
        # 2026-12-17: a browser told the address without https:// got 400 Bad Request
        for name in (SITE, "192-0-2-1.example.net"):
            with self.subTest(name=name):
                result = containers.docker("exec", self.name, "curl", "-s", "-o", "/dev/null", "-w", "%{http_code} %{redirect_url}",
                                           "-H", f"Host: {name}", "http://127.0.0.1:443/a?b=1", capture_output=True, text=True)  # fmt: skip
                self.assertEqual(result.stdout, f"301 https://{name}:443/a?b=1")

    def test_another_name_gets_no_certificate(self):
        self.assertEqual(self.curl("/", name="192-0-2-1.example.net")[0], "000")

    def test_grafanas_metrics_stay_inside(self):
        for path in ("/metrics", "/metrics/", "/metrics/plugins/some-datasource", "//metrics/plugins/x"):
            with self.subTest(path=path):
                self.assertEqual(self.curl(path)[0], "404")

    def test_a_web_socket_is_passed_on(self):
        _, body = self.curl(
            "/api/live/ws", "--http1.1", "-H", "Connection: Upgrade", "-H", "Upgrade: websocket"
        )
        headers = json.loads(body)["headers"]
        self.assertEqual((headers["upgrade"], headers["connection"]), ("websocket", "upgrade"))

    def test_a_reader_with_its_token_queries_prometheus_and_no_one_else(self):
        query = "/prometheus/api/v1/query?query=up"
        status, body = self.curl(query, "-H", f"Authorization: Bearer {TOKEN}")
        self.assertEqual(status, "200")
        sent = json.loads(body)
        self.assertEqual(sent["path"], "/api/v1/query?query=up")
        self.assertNotIn("authorization", sent["headers"], "the token stays at the gateway")
        self.assertEqual(self.curl(query, "-H", "Authorization: Bearer wrong")[0], "401")
        self.assertEqual(self.curl(query)[0], "401")
        self.assertEqual(self.curl(query, "-X", "POST", "-H", f"Authorization: Bearer {TOKEN}")[0], "403")

    def test_password_tries_are_slowed_down_and_the_page_is_not(self):
        tries = [self.curl("/login", "-X", "POST")[0] for _ in range(10)]
        self.assertEqual(tries[:6], ["200"] * 6, "one at once and the burst of five")
        self.assertIn("429", tries[6:])
        self.assertEqual({self.curl("/login")[0] for _ in range(10)}, {"200"})


for _platform in PLATFORMS:
    _name = "Gateway_" + _platform.replace("-", "_").replace(".", "_")
    globals()[_name] = type(_name, (Gateway, unittest.TestCase), {"PLATFORM": _platform})


if __name__ == "__main__":
    unittest.main()
