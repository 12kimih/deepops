"""roles/alertmanager's Slack templates: every label and annotation value reaches Slack
through slack.escape. Alertmanager renders them with Go's text/template, which escapes
nothing, into mrkdwn, where Slack reads &, < and > as its own markup: a process name
(a label a user chooses) such as <!channel> or <http://a.b|x> became an @channel or a
link in the alerts channel. tests/monitoring-smoke renders them with amtool."""

import re
import sys
import unittest
from pathlib import Path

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


def site_text():
    values = {**role_variables("alertmanager"), "alertmanager_dashboard_url": "https://grafana.example",
              "alertmanager_runbook_url": "https://docs.example/alerts.md"}  # fmt: skip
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
            '{{ . | reReplaceAll "&" "&amp;" | reReplaceAll "<" "&lt;" | reReplaceAll ">" "&gt;" }}',
            "& first, or the entities of < and > would be escaped again",
        )


if __name__ == "__main__":
    unittest.main()
