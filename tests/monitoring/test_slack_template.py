"""roles/alertmanager's Slack templates: every label and annotation value reaches Slack
through slack.escape. Alertmanager renders them with Go's text/template, which escapes
nothing, into mrkdwn, where Slack reads &, < and > as its own markup: a process name
(a label a user chooses) such as <!channel> or <http://a.b|x> became an @channel or a
link in the alerts channel. Rendered with the deployed image's amtool, each notice reads
from the top: what is wrong and where, since when, how bad, what to do."""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import containers  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import image_tool  # noqa: E402

SLACK = ROOT / "roles/alertmanager/files/slack.tmpl"
SITE = ROOT / "roles/alertmanager/templates/site.tmpl.j2"
ACTION = re.compile(r"{{-?\s*(.*?)\s*-?}}", re.S)
VALUE = re.compile(
    r"\.(Common)?(Labels|Annotations)\b|\.GroupLabels\b|^\.(title|summary|description|evidence|action)$"
)
# The parts of a notice, each given an alert's annotations whole: their own values are
# looked at where they are defined.
PARTS = re.compile(r'"slack\.(effect|now|todo)" (\$alert\.Annotations|\.CommonAnnotations)$')
ESCAPE = "slack.escape"
# Values that are not Slack text: a link's address (the dashboard path the rules write,
# with its query) and the alert reference's anchor; an escaped & would break them.
IN_ADDRESS = {".CommonLabels.alertname | toLower"}
ADDRESS_SUBJECTS = {".Annotations.dashboard"}


def site_text(**more):
    values = {**role_variables("alertmanager"), "alertmanager_dashboard_url": "https://grafana.example",
              "alertmanager_runbook_url": "https://docs.example/alerts.md",
              "slurm_hosts_shown": ["login01", "n1", "n2", "n10"], **more}  # fmt: skip
    return render(SITE.read_text(), values)


def unescaped(text):
    """The output actions of TEXT (a Go template) that put a label or annotation value
    into the message other than through slack.escape."""
    found, scopes = [], []
    for action in ACTION.findall(text):
        if action.startswith("/*"):
            continue
        word = action.split()[0] if action.split() else ""
        if word in ("if", "with", "range", "define", "block"):
            scopes.append((word, action[len(word) :].strip()))
            continue
        if word == "end":
            scopes.pop()
            continue
        if word == "else" or re.match(r"\$\w+\s*:?=", action):
            continue
        defined = [s for k, s in scopes if k == "define"]
        if defined and defined[-1] == f'"{ESCAPE}"':
            continue
        if word == "template" and PARTS.search(action):
            continue
        if word == "template":
            name, _, arg = action[len("template") :].strip().partition(" ")
            if name != f'"{ESCAPE}"' and (VALUE.search(arg) or arg.strip() == "." and _value_scope(scopes)):
                found.append(action)
            continue
        if VALUE.search(action) and action not in IN_ADDRESS:
            found.append(action)
        elif re.match(r"^\.(\s*\||$)", action) and _value_scope(scopes) not in (None, *ADDRESS_SUBJECTS):
            found.append(action)
    return found


def _value_scope(scopes):
    """The innermost with or range subject that is a label or annotation value, if the
    dot is one there."""
    for kind, subject in reversed(scopes):
        if kind in ("with", "range"):
            return subject if VALUE.search(subject) and kind == "with" else None
    return None


class SlackTemplate(unittest.TestCase):
    def test_every_value_reaches_slack_escaped(self):
        for name, text in (("slack.tmpl", SLACK.read_text()), ("site.tmpl", site_text())):
            with self.subTest(name):
                self.assertEqual(unescaped(text), [])

    def test_the_check_finds_a_value_put_raw(self):
        self.assertEqual(unescaped("{{ .Annotations.summary }}"), [".Annotations.summary"])
        self.assertEqual(unescaped("{{ with .Labels.host }}on {{ . }}{{ end }}"), ["."])
        self.assertEqual(
            unescaped('{{ template "slack.when" .Labels.x }}'), ['template "slack.when" .Labels.x']
        )
        self.assertEqual(unescaped('{{ with .Labels.host }}{{ template "slack.escape" . }}{{ end }}'), [])

    def test_the_escape_turns_slacks_markup_into_text(self):
        # Slack's own rule: & < > are its control characters, sent as &amp; &lt; &gt;.
        define = re.search(r'{{ define "slack.escape" -}}\n(.*?)\n{{- end }}', SLACK.read_text(), re.S).group(
            1
        )
        self.assertEqual(
            define,
            '{{ . | reReplaceAll "(?s)^(.{700}).+$" "${1}..." | '
            r'reReplaceAll "\\b(\\d+d \\d+h)( \\d+m)?( \\d+s)?\\b" "$1" | '
            r'reReplaceAll "\\b(\\d+[hm]( \\d+m)?) \\d+s\\b" "$1" | '
            'reReplaceAll "&" "&amp;" | reReplaceAll "<" "&lt;" | reReplaceAll ">" "&gt;" }}',
            "cut first, or an entity could be cut in two; then &, or those of < and > would be escaped again",
        )


def amtool():
    """The deployed image's amtool (scripts/deepops/image_tool.py), or the case is skipped."""
    image, program = role_variables("alertmanager")["alertmanager_container"], "/bin/amtool"
    if not image_tool.place(image, program).exists() and not containers.available():
        raise unittest.SkipTest("no amtool of the deployed image: install docker")
    return image_tool.kept(image, program, containers.docker)


START, END = "2026-11-29T01:00:00Z", "2026-11-29T01:20:00Z"
SINCE = "<!date^1795914000^{date_num} {time}|2026-11-29 01:00 UTC>"
UNTIL = "<!date^1795915200^{date_num} {time}|2026-11-29 01:20 UTC>"
MORE = "<https://docs.example/alerts.md#hostdown|About this alert>"


def board(host, to="now"):
    return f" (<https://grafana.example/d/hosts?var-nodename={host}&from=1795910400000&to={to}|Dashboard>)"


class Rendered(unittest.TestCase):
    """The notices as Slack gets them. Alertmanager edits a group's first message into each
    later notice, so none may leave out an alert an earlier one named."""

    def alert(self, host, status="firing", severity="critical", **notes):
        return {"status": status, "labels": {"alertname": "HostDown", "severity": severity, "host": host},
                "annotations": {"title": "Host down", "summary": f"{host} is down",
                                "description": "Jobs on it are lost.", "action": "Check its power.",
                                "evidence": f"Last answered: 5m 3s ago ({host}).",
                                "dashboard": f"d/hosts?var-nodename={host}&", **notes},
                "startsAt": START, "endsAt": END if status == "resolved" else "0001-01-01T00:00:00Z"}  # fmt: skip

    def notice(self, *alerts, **site):
        """(title, text) of the notice that carries ALERTS, as Alertmanager builds its data."""

        def common(key):
            first = alerts[0][key]
            return {k: v for k, v in first.items() if all(a[key].get(k) == v for a in alerts)}

        firing = any(a["status"] == "firing" for a in alerts)
        with tempfile.TemporaryDirectory() as d:
            shutil.copy(SLACK, d)
            Path(d, "site.tmpl").write_text(site_text(**site))
            Path(d, "data.json").write_text(json.dumps({
                "receiver": "slack", "status": "firing" if firing else "resolved", "alerts": alerts,
                "groupLabels": {"alertname": "HostDown"}, "commonLabels": common("labels"),
                "commonAnnotations": common("annotations"), "externalURL": "http://am"}))  # fmt: skip
            done = subprocess.run(
                [amtool(), "template", "render", f"--template.glob={d}/*.tmpl", f"--template.data={d}/data.json",
                 '--template.text={{ template "slack.title" . }}||{{ template "slack.text" . }}'],
                capture_output=True, text=True, check=False,
            )  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stderr)
        title, _, text = done.stdout.partition("||")
        return title, text.strip()

    def test_one_alert_reads_from_the_top(self):
        title, text = self.notice(self.alert("n1"))
        self.assertEqual(title, ":red_circle: Critical: n1 is down")
        self.assertEqual(
            text,
            f"Since {SINCE}{board('n1')}\n*Effect:* Jobs on it are lost.\n*Now:* Last answered: 5m ago (n1).\n"
            f"*To do:* Check its power.\n{MORE}",
        )

    def test_several_alerts_say_once_what_they_share(self):
        title, text = self.notice(self.alert("n1"), self.alert("n2"))
        self.assertEqual(title, ":red_circle: Critical: Host down (2)")
        self.assertEqual(
            text,
            "*Effect:* Jobs on it are lost.\n"
            f"*n1 is down*\nSince {SINCE}{board('n1')}\n*Now:* Last answered: 5m ago (n1).\n"
            f"*n2 is down*\nSince {SINCE}{board('n2')}\n*Now:* Last answered: 5m ago (n2).\n"
            f"*To do:* Check its power.\n{MORE}",
        )

    def test_the_alerts_stand_by_the_sites_order_of_its_hosts(self):
        """Alertmanager hands them over by their labels' text, n10 before n2; a host the site
        does not list is last."""
        for state, line in (("firing", r"^\*(\S+) is down\*$"), ("resolved", r"^Resolved: ~(\S+) is down~")):
            _, text = self.notice(*(self.alert(h, state) for h in ("gone", "login01", "n10", "n2")))
            self.assertEqual(re.findall(line, text, re.M), ["login01", "n2", "n10", "gone"])

    def test_a_resolved_alert_is_named_beside_one_that_fires(self):
        title, text = self.notice(self.alert("n1"), self.alert("n2", "resolved"))
        self.assertEqual(title, ":red_circle: Critical: n1 is down")
        self.assertEqual(
            text,
            f"Since {SINCE}{board('n1')}\n*Effect:* Jobs on it are lost.\n*Now:* Last answered: 5m ago (n1).\n"
            f"*To do:* Check its power.\n"
            f"Resolved: ~n2 is down~, from {SINCE} to {UNTIL}{board('n2', 1795915200000)}\n{MORE}",
        )

    def test_a_resolved_notice_says_when_and_asks_nothing(self):
        title, text = self.notice(self.alert("n1", "resolved"))
        self.assertEqual(title, ":white_check_mark: Resolved: n1 is down")
        self.assertEqual(text, f"From {SINCE} to {UNTIL}{board('n1', 1795915200000)}\n{MORE}")
        title, text = self.notice(self.alert("n1", "resolved"), self.alert("n2", "resolved"))
        self.assertEqual(title, ":white_check_mark: Resolved: Host down (2)")
        self.assertEqual(text.count("Resolved: ~"), 2)
        self.assertNotIn("To do", text)

    def test_a_notice_of_many_alerts_fits_a_slack_message(self):
        """276 alerts of one kind were one message, which Slack refused
        (attachment_payload_limit_exceeded), so the channel heard nothing of them."""
        long = "x" * 5000
        many = [self.alert(f"n{i}", s, evidence=f"{i} {long}", description=f"{i} {long}", action=f"{i} {long}")
                for s in ("firing", "resolved") for i in range(276)]  # fmt: skip
        title, text = self.notice(*many)
        self.assertEqual(title, ":red_circle: Critical: Host down (276)")
        self.assertEqual((text.count("Since "), text.count("Resolved: ~")), (10, 10))
        self.assertIn("_10 of 276 are listed._", text)
        self.assertIn("_10 of 276 resolved are listed._", text)
        self.assertLess(len(text), 30000)

    def test_a_duration_is_rounded_to_two_units(self):
        for given, said in (("1d 2h 3m 4s", "1d 2h"), ("3h 12m 5s", "3h 12m"), ("2m 5s", "2m"), ("41s", "41s"),
                            ("1d 0h 0m 0s", "1d 0h")):  # fmt: skip
            self.assertIn(
                f"*Now:* {said} ago",
                self.notice(self.alert("n1", evidence=f"{given} ago"))[1],
            )

    def test_the_state_is_a_word_and_a_mark(self):
        """An alert of severity info stood in the channel as an orange warning."""
        for severity, said in (("critical", ":red_circle: Critical"), ("warning", ":large_orange_circle: Warning"),
                               ("info", ":large_blue_circle: Notice")):  # fmt: skip
            self.assertEqual(self.notice(self.alert("n1", severity=severity))[0], f"{said}: n1 is down")

    def test_what_a_user_chose_arrives_as_text(self):
        """A process name in a label: Slack's markup (& < >) is never an @channel or a link."""
        hostile = self.alert("n1", summary="`<http://a.b|x>` & <!here> listen", dashboard="")
        self.assertEqual(
            self.notice(hostile)[0],
            ":red_circle: Critical: `&lt;http://a.b|x&gt;` &amp; &lt;!here&gt; listen",
        )

    def test_a_shared_channels_title_names_the_cluster(self):
        a = self.alert("n1")
        a["labels"]["cluster"] = "<c1>"
        self.assertEqual(self.notice(a)[0], ":red_circle: Critical: n1 is down")
        self.assertEqual(
            self.notice(a, alertmanager_slack_title_cluster=True)[0],
            "[&lt;c1&gt;] :red_circle: Critical: n1 is down",
        )


class Cluster(unittest.TestCase):
    """Two clusters post into one Slack workspace: every alert carries its cluster, the
    label roles/prometheus puts on it (external_labels, from cluster_info.name), and a
    title names it where the clusters share a channel (Rendered)."""

    def test_the_title_opens_with_what_the_site_says(self):
        title = re.search(r'{{ define "slack.title" -}}\n(.*?)\n{{- end }}', SLACK.read_text(), re.S).group(1)
        self.assertTrue(title.startswith('{{ template "site.title_cluster" . -}}\n'), title)

    def test_the_cluster_is_named_only_where_clusters_share_a_channel(self):
        """Off by default: each cluster's own channel, which Slack names wherever it shows
        a notice, says it; on, a shared channel's titles say whose each is."""
        for on, want in ((True, '{{ with .CommonLabels.cluster }}[{{ template "slack.escape" . }}] {{ end }}'),
                         (False, "")):  # fmt: skip
            with self.subTest(on=on):
                text = site_text(alertmanager_slack_title_cluster=on)
                define = re.search(
                    r'{{ define "site.title_cluster" -}}\n?(.*?)\n?{{- end }}', text, re.S
                ).group(1)
                self.assertEqual(define.strip("\n"), want)
        self.assertIs(role_variables("alertmanager")["alertmanager_slack_title_cluster"], False)

    def test_prometheus_sends_the_cluster_with_every_alert(self):
        template = (ROOT / "roles/prometheus/templates/prometheus.yml.j2").read_text()
        values = {**role_variables("prometheus_paths"), **role_variables("prometheus"), "alertmanager_clustered": False, "ansible_managed": "",
                  "inventory_hostname": "m", "prometheus_slurmctld_targets": []}  # fmt: skip
        cfg = yaml.safe_load(render(template, {**values, "cluster_info": {"name": "c1: east $HOME"}}))
        self.assertEqual(
            cfg["global"]["external_labels"],
            {"cluster": "c1: east $$HOME", "prometheus": "m"},
            "a $ kept, not read as a variable",
        )
        for unnamed in ({"name": ""}, {"title": "A cluster"}):
            with self.subTest(cluster_info=unnamed):
                cfg = yaml.safe_load(render(template, {**values, "cluster_info": unnamed}))
                self.assertEqual(
                    cfg["global"]["external_labels"], {"prometheus": "m"}, "no empty cluster label"
                )

    def test_an_alert_is_the_same_whichever_server_sends_it(self):
        """Each server's own label (prometheus, which Thanos tells their series apart by)
        never reaches Alertmanager: relabelling after the external labels drops it."""
        template = (ROOT / "roles/prometheus/templates/prometheus.yml.j2").read_text()
        values = {**role_variables("prometheus_paths"), **role_variables("prometheus"), "alertmanager_clustered": False, "ansible_managed": "",
                  "inventory_hostname": "m", "prometheus_slurmctld_targets": [], "cluster_info": {"name": "c1"}}  # fmt: skip
        cfg = yaml.safe_load(render(template, values))
        self.assertEqual(
            cfg["alerting"]["alert_relabel_configs"], [{"action": "labeldrop", "regex": "prometheus"}]
        )

    def test_the_cluster_is_the_system_id(self):
        """One name for the cluster: the system ID the deploy locks also take
        (cluster_info.name), a meta dependency of the role, never a second setting."""
        meta = yaml.safe_load((ROOT / "roles/prometheus/meta/main.yml").read_text())
        self.assertIn("cluster_info_defaults", [d["role"] for d in meta["dependencies"]])


if __name__ == "__main__":
    unittest.main()
