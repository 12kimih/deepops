"""roles/alertmanager's Slack templates: every label and annotation value reaches Slack
through slack.escape. Alertmanager renders them with Go's text/template, which escapes
nothing, into mrkdwn, where Slack reads &, < and > as its own markup: a process name
(a label a user chooses) such as <!channel> or <http://a.b|x> became an @channel or a
link in the alerts channel. tests/monitoring-smoke renders them with amtool."""

import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import render, role_variables  # noqa: E402

SLACK = ROOT / "roles/alertmanager/files/slack.tmpl"
SITE = ROOT / "roles/alertmanager/templates/site.tmpl.j2"
ACTION = re.compile(r"{{-?\s*(.*?)\s*-?}}", re.S)
VALUE = re.compile(r"\.(Common)?(Labels|Annotations)\b|\.GroupLabels\b")
ESCAPE = "slack.escape"
# Values that are not Slack text: a link's address (the dashboard path the rules write,
# with its query) and the alert reference's anchor; an escaped & would break them.
IN_ADDRESS = {".CommonLabels.alertname | toLower"}
ADDRESS_SUBJECTS = {".Annotations.dashboard"}


def site_text(**more):
    values = {**role_variables("alertmanager"), "alertmanager_dashboard_url": "https://grafana.example",
              "alertmanager_runbook_url": "https://docs.example/alerts.md",
              "slurm_hosts_shown": ["login01", "n2", "n10"], **more}  # fmt: skip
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
            '{{ . | reReplaceAll "(?s)^(.{700}).+$" "${1}..." | reReplaceAll "&" "&amp;" | reReplaceAll "<" "&lt;" | reReplaceAll ">" "&gt;" }}',
            "cut first, or an entity could be cut in two; then &, or those of < and > would be escaped again",
        )

    def test_a_notice_of_many_alerts_fits_a_slack_message(self):
        """276 alerts of one kind were one message, which Slack refused
        (attachment_payload_limit_exceeded), so the channel heard nothing of them."""
        text = re.search(r'{{ define "slack.text" -}}\n(.*?)\n{{- end }}', SLACK.read_text(), re.S).group(1)
        for state in ("Firing", "Resolved"):
            with self.subTest(state):
                self.assertIn(f'{{{{ template "site.{state.lower()}" . -}}}}', text)
                self.assertNotIn("range", text)
                listed = re.search(
                    rf'{{{{ define "site.{state.lower()}" -}}}}(.*?)\n{{{{- end }}}}\n', site_text(), re.S
                )
                self.assertIn("{{ if lt (len $seen) 10 }}", listed[1])
                self.assertIn(f"10 of {{{{ len .Alerts.{state} }}}}", text, "what is left out is counted")


class Order(unittest.TestCase):
    def test_the_alerts_of_a_notice_stand_by_the_sites_order_of_its_hosts(self):
        """Alertmanager hands them over by their labels' text, n10 before n2.
        tests/monitoring-smoke renders it with amtool."""
        text = site_text()
        for state in ("Firing", "Resolved"):
            places = 'range $place := stringSlice "login01" "n2" "n10" "" }}{{ range $alert := $.Alerts.'
            self.assertIn(places + state, text)
        self.assertEqual(
            text.count('(not (match "^(login01|n2|n10)$" $host))'), 2, "an unlisted host is last"
        )


class Cluster(unittest.TestCase):
    """Two clusters post into one Slack workspace: every alert carries its cluster, the
    label roles/prometheus puts on it (external_labels, from cluster_info.name), and a
    title names it where the clusters share a channel. tests/monitoring-smoke renders it with
    amtool."""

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
