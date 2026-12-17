"""roles/cluster_bot/vars: the bot's configuration renders from a real roster's shape.
An administrator without a Slack member (a shared admin login) is left out of the
approvers; looking that login up in the members failed the whole configuration on
ansible-core 2.19 and newer, where a missing key is an error, not a value to drop
(ARA 308, 2026-11-25)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, render  # noqa: E402

VARS = load("roles/cluster_bot/vars/main.yml")


class Admins(unittest.TestCase):
    def admins(self, admins, members):
        return render(
            VARS["_cluster_bot_cfg"]["admins"], {"cluster_bot_admins": admins, "cluster_bot_members": members}
        )

    def test_an_admin_without_a_slack_member_is_left_out(self):
        self.assertEqual(self.admins(["alice", "shared"], {"alice": "U1", "bob": "U2"}), ["U1"])

    def test_no_admin_reachable_is_an_empty_list(self):
        self.assertEqual(self.admins(["shared"], {}), [])


class Reserved(unittest.TestCase):
    def test_a_new_person_avoids_every_service_id_uid_and_gid(self):
        """A new UID is also the new person's group's GID: it avoids the service
        accounts' UIDs and GIDs, their shared groups' GIDs and the cluster groups'
        (people_reserved_ids)."""
        got = render(
            VARS["_cluster_bot_cfg"]["roster"]["reserved"],
            {"system_accounts": {"svc": {"uid": 22078}, "other": {"uid": 22079, "gid": 22090}},
             "system_groups": {"metrics": {"gid": 22083}}, "directory_groups": [{"name": "lab", "gid": 2005}]},
        )  # fmt: skip
        self.assertEqual(got, [2005, 22078, 22079, 22083, 22090])


class Projects(unittest.TestCase):
    def test_no_shared_space_no_collaboration_folders(self):
        """A collaboration folder lives in the shared space: where no host has it the bot
        is given no projects, and so offers no project request (cluster_bot.app)."""
        cfg = VARS["_cluster_bot_cfg"]["projects"]
        folders = {"root": "/home/shared/projects"}
        values = {"_cluster_bot_projects": folders}
        self.assertEqual(render(cfg, {**values, "_cluster_bot_data_hosts": []}), {})
        self.assertEqual(render(cfg, {**values, "_cluster_bot_data_hosts": ["nfs1"]}), folders)


if __name__ == "__main__":
    unittest.main()
