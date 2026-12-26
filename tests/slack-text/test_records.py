"""Every path that edits or deletes a Slack message, reviewed: none takes a record away.
A new edit or delete fails here until it is listed with how what the
message said survives (its thread, the edited text itself, a log, or its source in git)."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CODE = (ROOT / "roles/cluster_tools_lib/files/cluster_tools", ROOT / "roles/cluster_bot/files/cluster_bot")
# A call that changes or removes a posted message: Slack.update, a Bolt client's
# chat_update, the Web API methods named outright, and the library's verbs that do it
# (cluster_tools.slack delete and revise, cluster_bot.remove delete_logged).
EDIT = re.compile(
    r"(?:slack_?|dms)\.update\(|\.chat_update\(|\"chat\.(?:update|delete)\"|(?<!def )\b(?:delete|revise|delete_logged)\(\s*(?:slack|self)"
)
# Where each is, how many, and why no record goes with it (a message's
# body the latest, its thread every record before; a delete logged whole).
REVIEWED = {
    "cluster_tools/slack.py": (
        17,
        "the wire calls, and the two names a client that tells nobody judges a call by; DailyLog's title (its count) and a second day message posted with no "
        "reply yet; keep(): its card (a view whose records its owner appends: the GPU day's "
        "hours, the ban list's changes) and its own pages; a second copy or a message "
        "reposted goes with its pages only (records=False), a record never; revise(): what "
        "the message said appended to its thread first; pin_newest(): a report's key put on "
        "it, its text and blocks as they stand",
    ),
    "cluster_tools/alert_notices.py": (
        1,
        "a notice nothing carries any more, closed: its text as it was and why under it",
    ),
    "cluster_tools/job_notice.py": (2, "a coalesced DM and its last reply only grow: every job stays"),
    "cluster_bot/app.py": (
        1,
        "a decided request keeps every block it showed, its buttons gone, the decision below",
    ),
    "cluster_bot/notices.py": (2, "an edit through revise(), a delete through delete_logged()"),
    "cluster_bot/remove.py": (
        2,
        "delete_logged(): logged whole with the replies it takes before it deletes; the shortcut uses it",
    ),
    "cluster_bot/restyle.py": (
        2,
        "the owner's restyle: a look changed in place, every fact kept (a look is no record); "
        "the copies of an earlier look the first restyle posted deleted, the delete logged first",
    ),
    "cluster_bot/tidy.py": (1, "each delete logged whole with its replies first (remove.log_entry)"),
}


class Records(unittest.TestCase):
    def test_every_edit_and_delete_is_reviewed(self):
        found = {}
        for base in CODE:
            for path in sorted(base.glob("*.py")):
                if path.name == "commands.py":  # the scopes table names the methods, calls none
                    continue
                n = len(EDIT.findall(path.read_text()))
                if n:
                    found[f"{base.name}/{path.name}"] = n
        self.assertEqual(found, {k: n for k, (n, _) in REVIEWED.items()},
                         "an edit or delete changed: list it in REVIEWED with how no record goes")  # fmt: skip

    def test_the_first_alert_notice_is_kept_before_alertmanager_edits_it(self):
        """Alertmanager edits an alert group's first notice into the next (update_message:
        the message turns green once resolved) and posts the first nowhere else: the role
        that turns the edits on copies it into the thread first (cluster_tools.alert_notices,
        roles/alertmanager tasks/notices.yml), knowing the notices by the footer the
        receiver gives them, in the channel they go to (its rounds against the routes'
        group_interval: tests/monitoring); `cluster-bot tidy` reads the same channel."""
        import sys

        sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files")]
        from cluster_tools import alert_notices as alerts

        template = (ROOT / "roles/alertmanager/templates/alertmanager.yml.j2").read_text()
        self.assertIn("update_message: true", template)
        self.assertIn("post_updates_to_thread: true", template)
        self.assertIn(f"footer: '{alerts.FOOTER}: {{% raw %}}{{{{", template)
        self.assertIn("channel: '{{ slack_alert_channel }}'", template)
        notices = (ROOT / "roles/alertmanager/vars/main.yml").read_text()
        self.assertIn('  channel: "{{ slack_alert_channel }}"', notices)
        bot = (ROOT / "roles/cluster_bot/vars/main.yml").read_text()
        self.assertIn('alerts: {channel: "{{ slack_alert_channel }}"}', bot)


if __name__ == "__main__":
    unittest.main()
