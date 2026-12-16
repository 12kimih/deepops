"""roles/fail2ban: where the bans are kept, and the web jail's log. A node whose root
filesystem is in memory lost its bans at every reboot: its database goes on its own disk,
where roles/local_tmp keeps one. The log was made as www-data's, an account the RHEL
family does not have."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, render, role_variables  # noqa: E402

PACKAGE = "/var/lib/fail2ban"


def state_dir(image, local_tmp):
    variables = {
        **role_variables("local_disk"),
        **role_variables("fail2ban"),
        "deepops_image_build": image,
        "deepops_components": {"local_tmp": local_tmp},
    }
    return render("{{ fail2ban_state_dir }}", variables).strip()


class State(unittest.TestCase):
    def test_a_node_in_memory_keeps_its_bans_on_its_own_disk(self):
        self.assertEqual(state_dir(True, "present"), "/var/lib/local-tmp/fail2ban")

    def test_every_other_host_keeps_the_package_s_place(self):
        for image, local_tmp in ((True, "absent"), (False, "present"), (False, "absent")):
            self.assertEqual(state_dir(image, local_tmp), PACKAGE)

    def test_the_web_log_belongs_to_an_account_every_family_has(self):
        prepare = next(
            t for t in load("roles/fail2ban/tasks/present.yml") if t["name"] == "Prepare the web jail's log"
        )
        log = next(t for t in prepare["block"] if t["name"] == "Make the log")["copy"]
        self.assertEqual((log["owner"], log["group"], log["force"]), ("root", "adm", False))


if __name__ == "__main__":
    unittest.main()
