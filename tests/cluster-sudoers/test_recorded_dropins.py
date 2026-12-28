"""roles/cluster_sudoers prunes only drop-ins nothing owns: not ours, not kept, owned by
no package and recorded by no component. A component's own drop-in (the cluster bot's
sudo rule, which fail2ban.yml writes before this role runs) was pruned (2026-11-23).
The role's second file, where sudo is told to send no mail, is its own from the run
that writes it: the claim that records it is written only at the role's end."""

import base64
import json
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import load, render, same_name  # noqa: E402

MAIL_FILE = yaml.safe_load((ROOT / "roles/cluster_sudoers/vars/main.yml").read_text())[
    "_cluster_sudoers_mail_file"
]
TASKS = load("roles/cluster_sudoers/tasks/main.yml")
CLASSIFY = next(t for t in TASKS if same_name(t.get("name"), "Classify the sudoers drop-ins"))
DROPINS = {
    "stdout_lines": ["no deepops-admins", "no deepops-cluster-bot-access", "no stray", "yes pkg", "no README"]
}
RECORD = {"components": {}, "items": {"file:/etc/sudoers.d/deepops-cluster-bot-access": ["cluster_bot_access"],
                                       "file:/etc/elsewhere": ["x"]}}  # fmt: skip


def classified(records, dropins=()):
    values = {"cluster_sudoers_file": "deepops-admins", "cluster_sudoers_keep": ["README", "root"],
              "_cluster_sudoers_mail_file": MAIL_FILE,
              "_cluster_sudoers_path_file": "/etc/sudoers.d/deepops-secure-path",
              "_cluster_sudoers_unattended_file": "/etc/sudoers.d/cluster-unattended",
              "cluster_sudoers_dropins": dict(DROPINS, stdout_lines=DROPINS["stdout_lines"] + list(dropins)),
              "cluster_sudoers_records": records}  # fmt: skip
    for name in (
        "cluster_sudoers_own",
        "cluster_sudoers_recorded_owners",
        "cluster_sudoers_recorded",
        "cluster_sudoers_outgrown_names",
        "cluster_sudoers_unmanaged_names",
    ):  # each reads those before
        values[name] = render(CLASSIFY["vars"][name], values)
    return values


def unmanaged(records, dropins=()):
    return classified(records, dropins)["cluster_sudoers_unmanaged_names"]


def going(prune, unmanaged_now, outgrown):
    task = next(t for t in TASKS if same_name(t.get("name"), "Remove the drop-ins that go"))
    values = {"cluster_sudoers_prune": prune, "cluster_sudoers_outgrown": outgrown}
    if prune:
        values["cluster_sudoers_prune_now"] = unmanaged_now
    return render(task["vars"]["cluster_sudoers_going"], values)


class RecordedDropins(unittest.TestCase):
    def test_a_components_own_drop_in_is_never_pruned(self):
        content = base64.b64encode(json.dumps(RECORD).encode()).decode()
        self.assertEqual(unmanaged({"content": content}), ["stray"])

    def test_without_a_record_only_the_rest_is_kept(self):
        self.assertEqual(unmanaged({"failed": True}), ["deepops-cluster-bot-access", "stray"])

    def test_the_roles_own_mail_file_stays_before_any_record_names_it(self):
        ours = f"no {Path(MAIL_FILE).name}"
        self.assertEqual(unmanaged({"failed": True}, [ours]), ["deepops-cluster-bot-access", "stray"])


class Outgrown(unittest.TestCase):
    """The administrators' rule changed its name (2026-12-28): the old file goes with the run
    that writes the new one, on every site, and nothing another component wrote does."""

    def names(self, items, dropins):
        record = {"items": {f"file:/etc/sudoers.d/{name}": owners for name, owners in items.items()}}
        content = base64.b64encode(json.dumps(record).encode()).decode()
        return classified({"content": content}, [f"no {name}" for name in dropins])

    def test_what_the_role_wrote_under_another_name_goes(self):
        found = self.names({"cluster-admins": ["cluster_sudoers"], "deepops-admins": ["cluster_sudoers"],
                            "shared": ["cluster_sudoers", "fail2ban"], "bot": ["fail2ban"],
                            "gone": ["cluster_sudoers"]}, ["cluster-admins", "shared", "bot"])  # fmt: skip
        self.assertEqual(found["cluster_sudoers_outgrown_names"], ["cluster-admins"])
        self.assertNotIn("cluster-admins", found["cluster_sudoers_unmanaged_names"])

    def test_whether_or_not_the_site_prunes(self):
        self.assertEqual(going(False, ["stray"], ["cluster-admins"]), ["cluster-admins"])
        self.assertEqual(going(True, ["stray"], ["cluster-admins"]), ["cluster-admins", "stray"])
        self.assertEqual(going(False, ["stray"], []), [])


if __name__ == "__main__":
    unittest.main()
