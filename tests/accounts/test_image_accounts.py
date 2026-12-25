"""roles/local_accounts on a node Warewulf boots: the runtime overlay writes the node's
/etc/passwd and /etc/group from the server's and the image's, so an account made on the
running node was gone a moment later and the play failed without a word on why."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import condition, load, role_variables  # noqa: E402

TASK = next(
    t
    for t in load("roles/local_accounts/tasks/main.yml")
    if t["name"].startswith("Refuse an account a node's")
)


def refused(node, image=False, check=False, has=()):
    """Whether the account `svc` stops the play on a NODE Warewulf boots (or not), reached
    through its IMAGE's chroot or not, in a preview (CHECK) or not, that HAS these accounts."""
    variables = {
        **role_variables("deepops_paths"),
        "ansible_connection": "community.general.chroot" if image else "ssh",
        "inventory_hostname": "login01",
        "groups": {"warewulf-node": ["login01"] if node else []},
        "ansible_check_mode": check,
        "ansible_facts": {"getent_passwd": dict.fromkeys(has), "getent_group": dict.fromkeys(has)},
        "item": "svc",
    }
    return condition(TASK["when"], variables) and not condition(TASK["assert"]["that"], variables)


class ImageAccounts(unittest.TestCase):
    def test_an_account_the_image_lacks_is_refused_on_the_running_node_alone(self):
        self.assertTrue(refused(node=True))
        self.assertFalse(refused(node=True, has=("svc",)))
        self.assertFalse(refused(node=True, image=True))
        self.assertFalse(refused(node=False))
        self.assertFalse(refused(node=True, check=True))


if __name__ == "__main__":
    unittest.main()
