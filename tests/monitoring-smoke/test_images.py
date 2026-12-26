"""Boot the monitoring images the roles pin on the configuration the roles render.

A version bump is proven here before it reaches a host: each image is the one its role
default pins (the same line a bump edits), and each runs on files the role's own
templates render through Ansible, so a renamed setting, a removed flag or a dashboard
the new Grafana cannot load fails this suite, not a deploy.

  prometheus    promtool checks the rendered prometheus.yml; Prometheus boots on it
                with the alert rules and loads every rule group without error.
  alertmanager  amtool checks the rendered alertmanager.yml (Slack and heartbeat on);
                Alertmanager boots on it. Two of one cluster, started as the role starts
                them, hold each other over mutual TLS and post an alert both were sent once.
  grafana       Grafana boots on the rendered grafana.ini and provisioning, listening on
                its unix socket only (behind the proxy), signs in the header's user
                there and provisions every dashboard deepops ships, in the managed folder.
  dcgm-exporter `config validate` accepts the counters file with the flags the unit
                passes (no GPU needed): a release that renames or refuses a field fails
                here, as 4.9.0 refused the clock-event bitmap 4.8 exported.

Containers publish on 127.0.0.1 only, run with --rm and are stopped when a test ends.
Slow (a few image pulls and boots): it runs in the full check, not the commit hook.
Skips when docker is not available.
"""

import http.server
import json
import os
import sys
import shutil
import ssl
import subprocess
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import containers  # noqa: E402
import unrecorded  # noqa: E402
import local_scratch  # noqa: E402
import throwaway_slapd  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402

ANSIBLE = Path(sys.executable).with_name("ansible-playbook")
TEST_PASSWORD = "smoke-test-only"
# What a site sets for the optional parts, so those parts render (and are checked) too.
SITE = {
    "grafana_cfg_pass": TEST_PASSWORD,
    "grafana_root_url": "https://grafana.example.com/",
    "grafana_port": throwaway_slapd.free_port(),  # it listens on loopback alone
    "ldap_suffix": "dc=example,dc=internal",
    "ldap_server_names": ["ldap.example.internal"],
    "ldap_reader_passwords": {"grafana": TEST_PASSWORD},
    "alertmanager_slack_api_url": "https://hooks.slack.example/services/T/B/X",
    "alertmanager_heartbeat_url": "https://hc.example/ping/x",
    "alertmanager_runbook_url": "https://git.example/deepops/docs/alerts.md",
    # The cluster label on every alert (roles/prometheus external_labels).
    "cluster_info": {"name": "smoke-cluster"},
    # The site's order of its hosts, which a notice lists its alerts by.
    "slurm_hosts_shown": ["n1", "n2", "n10"],
}
# The same site with the Slack app's bot token: people are told by DM
# (cluster_person_notices) and Alertmanager posts as the app, not through the webhook.
BOT = {"slack_bot_token": "xoxb-" + TEST_PASSWORD}


def default(role, name):
    return yaml.safe_load((ROOT / "roles" / role / "defaults" / "main.yml").read_text())[name]


def docker(*args, check=True, timeout=300):
    return containers.docker(*args, capture_output=True, text=True, check=check, timeout=timeout)


def wait_http(url, timeout=120, auth=None):
    request = urllib.request.Request(url)
    if auth:
        import base64

        request.add_header("Authorization", "Basic " + base64.b64encode(auth.encode()).decode())
    deadline = time.time() + timeout
    while True:
        try:
            with urllib.request.urlopen(request, timeout=5) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:  # a server still starting (503): closed
            with e:
                if time.time() > deadline:
                    raise
        except (urllib.error.URLError, ConnectionError, OSError):
            if time.time() > deadline:
                raise
        time.sleep(1)


class Container:
    """docker run --rm -d, published on 127.0.0.1 at a free port; stopped on exit."""

    def __init__(self, image, port, *args, mounts=()):
        self.image, self.port, self.args, self.mounts = image, port, args, mounts

    def __enter__(self):
        mounts = [a for m in self.mounts for a in ("--mount", m)]
        self.id = docker(
            "run", "--rm", "-d", "-u", f"{os.getuid()}:{os.getgid()}", "-p", f"127.0.0.1::{self.port}",
            *mounts, self.image, *self.args,
        ).stdout.strip()  # fmt: skip
        mapping = docker("port", self.id, str(self.port)).stdout.split()[0]
        self.url = "http://" + mapping
        return self

    def logs(self):
        return docker("logs", self.id, check=False).stderr[-3000:]

    def all_logs(self):
        """Everything the container wrote, both streams."""
        done = docker("logs", self.id, check=False)
        return done.stdout + done.stderr

    def __exit__(self, *exc):
        docker("stop", "-t", "5", self.id, check=False)


@unittest.skipUnless(containers.available(), "docker not available")
class MonitoringImages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Bind-mounted into the containers: where the Docker daemon sees it too.
        cls.tmp = local_scratch.directory("monitoring-smoke", docker=True)
        cls.rendered = cls.render("webhook")

    @classmethod
    def tearDownClass(cls):
        local_scratch.remove(cls.tmp)

    @classmethod
    def render(cls, name, more=None):
        """The directory of the roles' templates, rendered by Ansible as NAME with their
        variables, SITE and MORE: each role's defaults and vars as a play sees them, its
        meta dependencies' included (tests/lib role_variables): a hand-kept list of files
        missed a shared-defaults role a role came to depend on, and defaults alone missed
        a dependency's vars."""
        out = cls.tmp / f"rendered-{name}"
        values = {}
        for role in ("prometheus", "alertmanager", "grafana"):
            values.update(role_variables(role))
        defaults = cls.tmp / "defaults.yml"
        defaults.write_text(yaml.safe_dump(values))
        templates = {
            "prometheus/prometheus.yml": "roles/prometheus/templates/prometheus.yml.j2",
            "alertmanager/alertmanager.yml": "roles/alertmanager/templates/alertmanager.yml.j2",
            "alertmanager/templates/site.tmpl": "roles/alertmanager/templates/site.tmpl.j2",
            "grafana/grafana.ini": "roles/grafana/templates/grafana.ini.j2",
            "grafana/provisioning/datasources/prometheus.yml": "roles/grafana/templates/prometheus-datasource.yml.j2",
            "grafana/provisioning/dashboards/prometheus.yml": "roles/grafana/templates/prometheus-dashboard.yml.j2",
        }
        play = [
            {
                "hosts": "localhost",
                "gather_facts": False,
                "vars_files": [str(defaults)],
                "tasks": [
                    {
                        "ansible.builtin.file": {
                            "path": str((out / dest).parent),
                            "state": "directory",
                            "mode": "0700",
                        }
                    }
                    for dest in templates
                ]
                + [
                    {
                        "ansible.builtin.template": {
                            "src": str(ROOT / src),
                            "dest": str(out / dest),
                            "mode": "0644",
                        }
                    }
                    for dest, src in templates.items()
                ],
            }
        ]
        playbook = cls.tmp / f"render-{name}.yml"
        playbook.write_text(yaml.safe_dump(play))
        # Extra vars: above the role defaults loaded as vars_files.
        (cls.tmp / "site.json").write_text(json.dumps({**SITE, **(more or {})}))
        # Run from the scratch directory: Ansible's defaults, plus the repository's filters.
        env = unrecorded.env(ANSIBLE_FILTER_PLUGINS=str(ROOT / "plugins/filter"))
        env.pop("ANSIBLE_CONFIG", None)
        result = subprocess.run(
            [str(ANSIBLE), "-i", "localhost,", "-c", "local", "-e", "@site.json", str(playbook)],
            capture_output=True, text=True, env=env, cwd=cls.tmp, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        if result.returncode:
            raise AssertionError("rendering the role templates failed:\n" + result.stdout[-3000:])
        return out

    def test_prometheus_loads_its_config_and_every_rule_group(self):
        image = default("prometheus", "prometheus_container")
        config = self.tmp / "prometheus"
        shutil.copytree(self.rendered / "prometheus", config)
        shutil.copytree(ROOT / "roles/prometheus/files/rules", config / "rules")
        (config / "endpoints").mkdir()
        check = docker("run", "--rm", "-u", f"{os.getuid()}", "--mount", f"type=bind,src={config},dst=/etc/prometheus,readonly",
                       "--entrypoint", "promtool", image, "check", "config", "/etc/prometheus/prometheus.yml",
                       check=False)  # fmt: skip
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        with Container(
            image, 9090, "--config.file=/etc/prometheus/prometheus.yml", "--storage.tsdb.path=/tmp/data",
            mounts=[f"type=bind,src={config},dst=/etc/prometheus,readonly"],
        ) as prom:  # fmt: skip
            wait_http(prom.url + "/-/ready")
            groups = json.loads(wait_http(prom.url + "/api/v1/rules"))["data"]["groups"]
            errors = [r for g in groups for r in g["rules"] if r.get("health") == "err"]
            self.assertTrue(groups, prom.logs())
            self.assertEqual(errors, [])

    def test_alertmanager_accepts_its_config_and_boots(self):
        # A person's own state goes to the administrators where the cluster tells nobody
        # (no bot token), and to no channel where the person is told by DM.
        self.alertmanager(self.rendered, personal="slack")

    def test_alertmanager_accepts_the_bots_config_and_boots(self):
        self.alertmanager(self.render("bot", BOT), personal="none")

    def alertmanager(self, rendered, personal):
        image = default("alertmanager", "alertmanager_container")
        config = self.tmp / f"alertmanager-{personal}"
        shutil.copytree(rendered / "alertmanager", config)
        shutil.copy(ROOT / "roles/alertmanager/files/slack.tmpl", config / "templates")
        check = docker("run", "--rm", "-u", f"{os.getuid()}", "--mount", f"type=bind,src={config},dst=/etc/alertmanager,readonly", "--entrypoint", "amtool", image,
                       "check-config", "/etc/alertmanager/alertmanager.yml", check=False)  # fmt: skip
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        # Warnings (a tunnel, an exposed listener) reach Slack without the mention that
        # pages; only critical alerts carry it.
        for labels, receiver in (
            (["alertname=EgressTunnelRunning", "severity=warning", "host=n1"], "slack"),
            (["alertname=HostDown", "severity=critical", "host=n1"], "slack-critical"),
            # who can act decides: a person's own state goes by PERSONAL,
            # a deadline's stage once (critical stages page), an expired one daily
            (["alertname=DiskQuotaOverWarnLevel", "severity=info", "class=user", "user=u1"], personal),
            (["alertname=SshLoginRefused", "severity=warning", "class=user", "user=u1"], personal),
            (["alertname=TlsCertificateExpiring", "severity=info", "class=deadline", "stage=30d"], "slack"),
            # work waiting for a run: Slack, without the pager
            (["alertname=ComponentNotDeployed", "severity=warning", "class=backlog"], "slack"),
            (
                ["alertname=TlsCertificateExpiring", "severity=critical", "class=deadline", "stage=7d"],
                "slack-critical",
            ),
            (
                ["alertname=TlsCertificateExpired", "severity=critical", "class=deadline", "stage=expired"],
                "slack-critical",
            ),
        ):
            route = docker("run", "--rm", "-u", f"{os.getuid()}", "--mount", f"type=bind,src={config},dst=/etc/alertmanager,readonly", "--entrypoint", "amtool",
                           image, "config", "routes", "test", "--config.file=/etc/alertmanager/alertmanager.yml", *labels,
                           check=False)  # fmt: skip
            self.assertEqual(route.stdout.strip(), receiver, route.stdout + route.stderr)
        with Container(
            image, 9093, "--config.file=/etc/alertmanager/alertmanager.yml", "--storage.path=/tmp/data",
            mounts=[f"type=bind,src={config},dst=/etc/alertmanager,readonly"],
        ) as am:  # fmt: skip
            wait_http(am.url + "/-/ready")

    def test_the_alertmanagers_of_a_cluster_post_an_alert_once(self):
        """Two of alertmanager_hosts on loopback addresses, with the arguments and the TLS
        files roles/alertmanager gives them, each sent the same alert as every Prometheus
        sends it: one post, the second Alertmanager having read the first's record."""
        image = default("alertmanager", "alertmanager_container")
        posts, received = [], threading.Event()

        class Receiver(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                posts.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.end_headers()
                received.set()

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        hosts = {"a": "127.0.0.1", "b": "127.0.0.2"}
        port, gossip = throwaway_slapd.free_port(), throwaway_slapd.free_port()
        base = self.tmp / "am-cluster"
        base.mkdir()

        def openssl(*args):
            subprocess.run(["openssl", *args], check=True, capture_output=True, cwd=base)

        ec = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes"]
        openssl(
            "req",
            "-x509",
            *ec,
            "-keyout",
            "ca.key",
            "-out",
            "ca.crt",
            "-subj",
            "/CN=test CA",
            "-days",
            "2",
            "-addext",
            "keyUsage=critical,keyCertSign",
        )
        ids = []
        self.addCleanup(lambda: [docker("stop", "-t", "2", i, check=False) for i in ids])
        for host, address in hosts.items():
            values = {
                **role_variables("prometheus_paths"), **role_variables("alertmanager"), **SITE,
                "inventory_hostname": host, "alertmanager_hosts": list(hosts), "alertmanager_clustered": True,
                "alertmanager_addresses": hosts, "alertmanager_port": port, "alertmanager_cluster_port": gossip,
            }  # fmt: skip
            etc = base / host
            (etc / "tls").mkdir(parents=True)
            names = f"subjectAltName=DNS:{host},DNS:localhost,IP:127.0.0.1,IP:{address}"
            openssl(
                "req", *ec, "-keyout", f"{host}/tls/server.key", "-out", f"{host}.csr", "-subj", f"/CN={host}"
            )
            (base / f"{host}.ext").write_text(
                names + "\nextendedKeyUsage=serverAuth,clientAuth\nauthorityKeyIdentifier=keyid\n"
            )
            openssl("x509", "-req", "-in", f"{host}.csr", "-CA", "ca.crt", "-CAkey", "ca.key", "-days", "2",
                    "-CAcreateserial", "-extfile", f"{host}.ext", "-out", f"{host}/tls/server.crt")  # fmt: skip
            shutil.copy(base / "ca.crt", etc / "tls")
            (etc / "cluster-tls.yml").write_text(
                yaml.safe_dump(render("{{ _alertmanager_cluster_tls }}", values))
            )
            tls = render("{{ _alertmanager_tls_server }}", values)
            (etc / "web.yml").write_text(yaml.safe_dump({"tls_server_config": tls}))
            (etc / "alertmanager.yml").write_text(yaml.safe_dump({
                "route": {"receiver": "hook", "group_by": ["alertname"], "group_wait": "2s", "group_interval": "10s"},
                "receivers": [{"name": "hook", "webhook_configs": [
                    {"url": f"http://127.0.0.1:{server.server_port}/", "send_resolved": False}]}],
            }))  # fmt: skip
            args = [
                a.replace("0.0.0.0:", f"{address}:")
                for a in render("{{ _alertmanager_cluster_args }}", values)
            ]
            ids.append(docker(
                "run", "--rm", "-d", "--network=host", "-u", f"{os.getuid()}:{os.getgid()}",
                "--mount", f"type=bind,src={etc},dst=/etc/alertmanager,readonly", image,
                "--config.file=/etc/alertmanager/alertmanager.yml", "--storage.path=/tmp/data",
                "--web.config.file=/etc/alertmanager/web.yml", f"--web.listen-address={address}:{port}",
                "--cluster.settle-timeout=10s", *args,
            ).stdout.strip())  # fmt: skip
        context = ssl.create_default_context(cafile=base / "ca.crt")

        def call(address, path, body=None):
            request = urllib.request.Request(f"https://{address}:{port}{path}", data=body and json.dumps(body).encode(),
                                             headers={"Content-Type": "application/json"})  # fmt: skip
            with urllib.request.urlopen(request, timeout=5, context=context) as resp:
                return resp.read()

        def peers(address):
            try:
                return len(json.loads(call(address, "/api/v2/status"))["cluster"].get("peers") or [])
            except (OSError, KeyError):
                return 0

        deadline = time.time() + 60
        while [peers(a) for a in hosts.values()] != [2, 2]:
            logs = "\n".join(docker("logs", i, check=False).stderr[-2000:] for i in ids)
            self.assertLess(time.time(), deadline, f"they never held each other: {logs}")
            time.sleep(1)
        for address in hosts.values():
            call(address, "/api/v2/alerts", [{"labels": {"alertname": "PeerDown", "peer": "c"}}])
        self.assertTrue(received.wait(60), "no post")
        time.sleep(25)  # the second waits 15 s (cluster.peer-timeout) before it would post
        self.assertEqual(len(posts), 1, posts)

    def test_a_slack_message_says_every_alert_it_carries_and_when(self):
        """roles/alertmanager/files/slack.tmpl rendered by this amtool on alert data: one
        message per kind of alert (group_by alertname), a description they share once, and
        every alert the notice carries, firing with when it started and its evidence (the
        facts of that moment; a resolved one's are of the past, left out), resolved with when
        it fired and ended: Alertmanager edits the first message into each later notice, so
        no notice may leave out what an earlier one said."""
        image = default("alertmanager", "alertmanager_container")
        data = self.tmp / "slack-cases"
        data.mkdir()
        shutil.copy(ROOT / "roles/alertmanager/files/slack.tmpl", data)
        titled = self.render("titled", {"alertmanager_slack_title_cluster": True})
        sites = {False: self.rendered, True: titled}
        start, end = "2026-11-29T01:00:00Z", "2026-11-29T01:20:00Z"
        since = "<!date^1795914000^{date_short_pretty} {time}|2026-11-29 01:00 UTC>"
        until = "<!date^1795915200^{date_short_pretty} {time}|2026-11-29 01:20 UTC>"
        # The site's links (site.tmpl, rendered with SITE): the alert's dashboard under
        # Grafana's root from an hour before it began, until now or until it ended, and
        # the alert's entry in the alert reference.
        board = (
            " <https://grafana.example.com/d/hosts?var-nodename={host}&from=1795910400000&to={to}|dashboard>"
        )
        reference = "\n<https://git.example/deepops/docs/alerts.md#hostdown|HostDown in the alert reference>"

        def alert(host, status):
            return {"status": status, "labels": {"alertname": "HostDown", "severity": "critical", "host": host},
                    "annotations": {"summary": f"{host} is down", "description": "No scrape for 5 minutes.",
                                    "evidence": f"Last answered: 5m ago ({host}).",
                                    "dashboard": f"d/hosts?var-nodename={host}&"},
                    "startsAt": start, "endsAt": end if status == "resolved" else "0001-01-01T00:00:00Z"}  # fmt: skip

        now, ended = {"to": "now"}, {"to": "1795915200000"}
        cases = {
            # Handed over as Alertmanager does, by the labels' text: listed as SITE has its hosts,
            # one it does not name last.
            "ordered": ("firing", [alert(h, "firing") for h in ("gone", "n1", "n10", "n2")],
                        ":red_circle: Critical: HostDown (4) || " + "".join(
                            f"*{h} is down* (since {since}){board.format(host=h, **now)}\n> Last answered: 5m ago ({h}).\n"
                            for h in ("n1", "n2", "n10", "gone")) + f"No scrape for 5 minutes.{reference}"),
            "firing": ("firing", [alert(h, "firing") for h in ("n1", "n2")],
                       f":red_circle: Critical: HostDown (2) || *n1 is down* (since {since}){board.format(host='n1', **now)}\n"
                       f"> Last answered: 5m ago (n1).\n*n2 is down* (since {since}){board.format(host='n2', **now)}\n"
                       f"> Last answered: 5m ago (n2).\nNo scrape for 5 minutes.{reference}"),
            "mixed": ("firing", [alert("n1", "firing"), alert("n2", "resolved")],
                      f":red_circle: Critical: HostDown on n1 || *n1 is down* (since {since}){board.format(host='n1', **now)}\n"
                      f"> Last answered: 5m ago (n1).\n~n2 is down~ ({since} to {until}){board.format(host='n2', **ended)}\n"
                      f"No scrape for 5 minutes.{reference}"),
            "resolved": ("resolved", [alert(h, "resolved") for h in ("n1", "n2")],
                         f":white_check_mark: Resolved: HostDown (2) || ~n1 is down~ ({since} to {until}){board.format(host='n1', **ended)}\n"
                         f"~n2 is down~ ({since} to {until}){board.format(host='n2', **ended)}\nNo scrape for 5 minutes.{reference}"),
        }  # fmt: skip
        # A label a user chooses (a process name) in the summary and the evidence: Slack's
        # markup (& < >) arrives as text, never an @channel or a link (slack.escape).
        hostile = alert("<!channel>", "firing")
        hostile["annotations"].update(summary="`<http://a.b|x>` & <!here> listen", dashboard="")
        cases["escaped"] = ("firing", [hostile],
                            ":red_circle: Critical: HostDown on &lt;!channel&gt; || *`&lt;http://a.b|x&gt;` &amp; "
                            f"&lt;!here&gt; listen* (since {since})\n> Last answered: 5m ago (&lt;!channel&gt;).\n"
                            f"No scrape for 5 minutes.{reference}")  # fmt: skip
        # The cluster the alerts came from (roles/prometheus's external label, every alert
        # of one server alike) leads the title where the site asks for it (clusters that
        # share a channel), and is left out otherwise.
        clustered = alert("n1", "firing")
        clustered["labels"]["cluster"] = "<c1>"
        cases["cluster"] = ("firing", [clustered],
                            f"[&lt;c1&gt;] :red_circle: Critical: HostDown on n1 || *n1 is down* (since {since})"
                            f"{board.format(host='n1', **now)}\n> Last answered: 5m ago (n1).\n"
                            f"No scrape for 5 minutes.{reference}")  # fmt: skip
        cases["cluster-untitled"] = (*cases["cluster"][:2], cases["cluster"][2].removeprefix("[&lt;c1&gt;] "))
        for name, (status, alerts, expected) in cases.items():
            shutil.copy(sites[name == "cluster"] / "alertmanager/templates/site.tmpl", data)
            common = {"alertname": "HostDown", "severity": "critical"}
            common.update({"cluster": a["labels"]["cluster"] for a in alerts if "cluster" in a["labels"]})
            (data / f"{name}.json").write_text(json.dumps({
                "receiver": "slack", "status": status, "alerts": alerts, "groupLabels": {"alertname": "HostDown"},
                "commonLabels": common,
                "commonAnnotations": {"description": "No scrape for 5 minutes."}, "externalURL": "http://am",
            }))  # fmt: skip
            with self.subTest(case=name):
                out = docker("run", "--rm", "-u", f"{os.getuid()}", "--network", "none",
                             "--mount", f"type=bind,src={data},dst=/t,readonly", "--entrypoint", "amtool", image,
                             "template", "render", "--template.glob=/t/*.tmpl", f"--template.data=/t/{name}.json",
                             '--template.text={{ template "slack.title" . }} || {{ template "slack.text" . }}',
                             check=False)  # fmt: skip
                self.assertEqual(out.stdout.strip(), expected, out.stderr)

    def test_grafana_provisions_every_dashboard(self):
        image = default("grafana", "grafana_container")
        etc = self.tmp / "grafana-etc"
        shutil.copytree(self.rendered / "grafana", etc)
        expected = {}  # uid -> folder
        # Each role's dashboards in its own directory under grafana_dashboards_dir, which
        # lies in the configuration the container mounts at /etc/grafana.
        dashboards = etc / default("prometheus_paths", "grafana_dashboards_dir").split("}}/", 1)[-1]
        folders = default("prometheus_paths", "grafana_dashboard_folders")
        for folder in folders:
            (dashboards / folder).mkdir(parents=True)  # the grafana role makes each
        for name, by_folder in default("prometheus_paths", "grafana_dashboard_sets").items():
            if name == "slurm_metrics":
                continue  # a cluster without Slurm: its folder's directory stays empty
            for folder, names in by_folder.items():
                (dashboards / folder / name).mkdir()
                for path in (ROOT / "src/dashboards" / file for file in names):
                    shutil.copy(path, dashboards / folder / name)
                    expected[json.loads(path.read_text())["uid"]] = folder
        (etc / "ldap-ca.crt").write_text("")  # asked of the directory only at a sign-in
        name = f"deepops-smoke-grafana-{os.getpid()}"
        docker(
            "run", "--rm", "-d", "--name", name, "-u", f"{os.getuid()}:{os.getgid()}", "--network", "host",
            "--mount", f"type=bind,src={etc},dst=/etc/grafana,readonly",
            # Its database in memory, as on a host's local disk: on the shared home
            # the first start's migrations (small synced writes) took 35 s alone and
            # past two minutes beside a full check, at any CPU count; 6 s here at 1.
            "--mount", "type=tmpfs,dst=/var/lib/grafana,tmpfs-mode=1777",
            image,
        )  # fmt: skip
        self.addCleanup(docker, "stop", "-t", "5", name, check=False)
        here = f"http://127.0.0.1:{SITE['grafana_port']}"
        try:
            wait_http(f"{here}/api/health", timeout=90)
        except OSError:
            self.fail(docker("logs", name, check=False).stderr[-3000:])
        with self.assertRaises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(f"{here}/api/search", timeout=5)
        refused.exception.close()
        self.assertEqual(refused.exception.code, 401, "nobody sees a dashboard without signing in")
        auth = f"{default('grafana', 'grafana_cfg_user')}:{TEST_PASSWORD}"
        for _ in range(60):  # provisioning finishes shortly after the health check
            found = json.loads(wait_http(f"{here}/api/search?type=dash-db", timeout=5, auth=auth))
            if set(expected) <= {d["uid"] for d in found}:
                break
            time.sleep(1)
        logs = docker("logs", name, check=False)
        self.assertEqual(set(expected) - {d["uid"] for d in found}, set(), logs.stderr[-3000:])
        # 2026-12-06: the search manifest watcher warned at every poll (the first a
        # few seconds after the start) until [log] filters held it to its errors.
        noisy = [
            line
            for line in (logs.stdout + logs.stderr).splitlines()
            if "logger=search-manifest-watcher" in line
        ]
        self.assertEqual(noisy, [], "grafana_log_filters keeps the manifest watcher to its errors")
        self.assertEqual({d["uid"]: d["folderUid"] for d in found if d["uid"] in expected}, expected)
        made = {
            f["uid"]: f["title"] for f in json.loads(wait_http(f"{here}/api/folders", timeout=5, auth=auth))
        }
        self.assertEqual(made, {uid: folders[uid] for uid in set(expected.values())},
                         "a folder with its title where a dashboard fills it, none on an empty directory")  # fmt: skip

    def test_dcgm_exporter_accepts_its_counters(self):
        image = default("nvidia-dcgm-exporter", "dcgm_exporter_container")
        counters = (
            ROOT
            / "roles/nvidia-dcgm-exporter/files"
            / default("nvidia-dcgm-exporter", "dcgm_exporter_counters_file")
        )
        copy = self.tmp / "dcgm-counters.csv"
        shutil.copy(counters, copy)
        copy.chmod(0o644)
        # The unit's own mount and arguments (tasks/present.yml, Run dcgm-exporter), then the check.
        check = docker("run", "--rm", "--mount", f"type=bind,src={copy},dst=/etc/dcgm-exporter/custom-counters.csv,readonly", image,
                       "--collectors", "/etc/dcgm-exporter/custom-counters.csv",
                       "--address", f":{default('prometheus_paths', 'dcgm_exporter_port')}",
                       "config", "validate", check=False)  # fmt: skip
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertIn("0 errors, 0 warnings", check.stdout + check.stderr)


if __name__ == "__main__":
    unittest.main()
