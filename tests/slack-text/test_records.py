"""Every path that edits or deletes a Slack message, reviewed: none takes a record away
(owner 2026-11-29). A new edit or delete fails here until it is listed with how what the
message said survives (its thread, the edited text itself, a log, or its source in git)."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CODE = (ROOT / "roles/cluster_tools_lib/files/cluster_tools", ROOT / "roles/cluster_bot/files/cluster_bot")
# A call that changes or removes a posted message: Slack.update, the Bolt client's
# chat_update, cluster_tools.slack.delete, and the Web API methods named outright.
EDIT = re.compile(r"slack_?\.update\(|\.chat_update\(|\bdelete\((?:slack|self)|\"chat\.(?:update|delete)\"")
# Where each is, how many, and why no record goes with it.
REVIEWED = {
    "cluster_tools/slack.py": (
        12,
        "the wire calls; DailyLog's title (its count) and a second day message posted with no "
        "reply yet; keep(): its card (a view whose history is a log or append()'s records) and "
        "its own pages; a second copy or a message reposted goes with its pages only "
        "(records=False), a record (append(), a day log's entry) never",
    ),
    "cluster_tools/job_notice.py": (2, "a coalesced DM and its last reply only grow: every job stays"),
    "cluster_bot/app.py": (
        1,
        "a decided request keeps every block it showed, its buttons gone, the decision below",
    ),
    "cluster_bot/notices.py": (3, "a docs notice follows its page: what it said is in the docs' git history"),
    "cluster_bot/remove.py": (1, "an administrator's delete, logged whole with the replies it took"),
    "cluster_bot/tidy.py": (1, "the owner's tidy of messages no code manages, after its dry run lists each"),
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
        the message turns green once resolved) and posts the first nowhere else: the
        cluster bot copies it into the thread first (cluster_bot.alerts), knowing the
        notices by the footer the receiver gives them, in the channel they go to (its
        rounds against the routes' group_interval: tests/monitoring)."""
        import sys

        sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files"), str(ROOT / "roles/cluster_bot/files")]
        from cluster_bot import alerts

        template = (ROOT / "roles/alertmanager/templates/alertmanager.yml.j2").read_text()
        self.assertIn("update_message: true", template)
        self.assertIn("post_updates_to_thread: true", template)
        self.assertIn(f"footer: '{alerts.FOOTER}'", template)
        self.assertIn("channel: '{{ slack_alert_channel }}'", template)
        bot = (ROOT / "roles/cluster_bot/vars/main.yml").read_text()
        self.assertIn('alerts: {channel: "{{ slack_alert_channel }}"}', bot)


if __name__ == "__main__":
    unittest.main()
