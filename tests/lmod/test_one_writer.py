"""The shared software tree (sm_prefix) has one writer a cluster: over NFS a client's root may
write nothing (root_squash), and every host making its directories at once failed a login
node's first deploy (2026-12-26). A role that runs on more hosts writes there only where the
tree is on the host's own disk, or on one host it chooses."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load  # noqa: E402
from repo_scan import tracked  # noqa: E402

WRITES = ("file", "copy", "template", "unarchive", "lineinfile", "blockinfile", "git", "get_url")
# file -> why a role of many hosts may write the tree there
ONE_HOST = {
    "roles/lmod/tasks/tree.yml": "the host that holds the tree first, then those that mount it find it there",
    "roles/slurm/tasks/packages-build.yml": "on the primary controller (playbooks/slurm-cluster/slurm.yml)",
}


def shared_names():
    """The settings whose value lies under sm_prefix, by name, however many steps away."""
    settings = {}
    for path in tracked("roles/*/defaults/main.yml"):
        for name, value in (load(str(path.relative_to(ROOT))) or {}).items():
            if isinstance(value, str):
                settings[name] = value
    found = {"sm_prefix"}
    while True:
        more = {n for n, v in settings.items() if re.match(r"\{\{ (%s) \}\}" % "|".join(found), v)} - found
        if not more:
            return found
        found |= more


def tasks_of(items):
    for task in items or []:
        yield task
        for key in ("block", "rescue", "always"):
            yield from tasks_of(task.get(key))


class OneWriter(unittest.TestCase):
    def test_a_role_of_many_hosts_leaves_the_tree_alone(self):
        names = shared_names()
        self.assertGreater(names, {"sm_software_path", "job_examples_dir", "slurm_repo_dir"})
        under = re.compile(r"^\{\{ (%s) \}\}" % "|".join(names))
        registry = load("roles/deploy_defaults/vars/main.yml")["deepops_component_registry"]
        many, known = set(), set()
        for name, component in registry.items():
            role = (component or {}).get("role", name)
            known.add(role)
            rules = (component or {}).get("rules") or []
            if any(r["group"].startswith("slurm-") and not r.get("first") for r in rules):
                many.add(role)
        found = {}
        for path in tracked("roles/*/tasks/*.yml"):
            rel = str(path.relative_to(ROOT))
            if rel.split("/")[1] in known - many:
                continue
            for task in tasks_of(load(rel)):
                loop = task.get("loop") if isinstance(task.get("loop"), list) else []
                for module in WRITES:
                    args = task.get(module)
                    if isinstance(args, dict):
                        where = str(args.get("dest") or args.get("path") or "")
                        places = [str(i) for i in loop] if where == "{{ item }}" else [where]
                        if any(under.match(p) for p in places):
                            found.setdefault(rel, task.get("name"))
        self.assertEqual(set(found) - set(ONE_HOST), set(), found)
        self.assertEqual(set(ONE_HOST) - set(found), set(), "each reason is still needed")


if __name__ == "__main__":
    unittest.main()
