"""A role's own tasks, picked by name and run by Ansible on localhost, for the tests of a
guard that sits among tasks the test cannot run (a package install, a host path):

    code, out = role_tasks.run("roles/nfs/tasks/server.yml", ["Refuse to remove every export"],
                               {"nfs_exports": []}, replace={"/etc/exports": str(scratch)})

A name inside a block is found there too (the block's vars come with it). REPLACE maps
text in the tasks to what the test runs instead: a host path to a scratch file, a fact
to a variable. The run leaves no record (scripts/deepops/unrecorded.py).
"""

import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402


def tasks(rel, names):
    """The tasks of REL named NAMES, in the file's order; one in a block keeps the
    block's vars."""
    found = []

    def walk(items, inherited):
        for task in items or []:
            scoped = {**inherited, **(task.get("vars") or {})}
            if "block" in task:
                walk(task["block"], scoped)
            elif task.get("name") in names:
                found.append({**task, "vars": scoped} if scoped else task)

    walk(yaml.safe_load((ROOT / rel).read_text()), {})
    missing = sorted(set(names) - {t["name"] for t in found})
    if missing:
        raise LookupError(f"{rel} has no task named {', '.join(missing)}")
    return found


def run(rel, names, variables, replace=None, more=()):
    """(return code, output) of a localhost play of those tasks with VARIABLES, then the
    test's own tasks MORE (one that prints what they registered)."""
    text = yaml.safe_dump(tasks(rel, names))
    for old, new in (replace or {}).items():
        text = text.replace(old, new)
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False,
             "vars": variables, "tasks": [*yaml.safe_load(text), *more]}]  # fmt: skip
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "play.yml").write_text(yaml.safe_dump(play))
        env = unrecorded.env(ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false")
        done = subprocess.run([str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", str(Path(d) / "play.yml")], cwd=ROOT,
                              capture_output=True, text=True, env=env, timeout=unrecorded.TIMEOUT)  # fmt: skip
    return done.returncode, done.stdout + done.stderr
