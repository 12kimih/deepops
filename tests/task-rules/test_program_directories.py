"""A role that puts a program of its own in /usr/local/libexec makes that directory: Ubuntu has
none until something does, and copy makes no parent. Four roles did not, and stopped on a
host where no other role had run before them (a fresh Ubuntu 24.04, 2026-12-28)."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, role_variables  # noqa: E402
from repo_scan import tracked  # noqa: E402

NOT_THERE = "/usr/local/libexec"  # FHS has it, and no package of Ubuntu's or Rocky Linux's
ONE = re.compile(r"\{\{ (\w+) \}\}")
MADE = re.compile(r"\{\{ (\w+) \| dirname \}\}")


def flat(tasks):
    for task in tasks or []:
        yield task
        for part in ("block", "rescue", "always"):
            yield from flat(task.get(part))


def below(value):
    return str(value).rpartition("/")[0] == NOT_THERE


class ProgramDirectories(unittest.TestCase):
    def test_who_writes_there_makes_it(self):
        writes, makes = {}, set()
        for path in tracked("roles/*/tasks/*.yml"):
            role = path.relative_to(ROOT).parts[1]
            text = path.read_text()
            if "dest:" not in text and "dirname" not in text:
                continue
            values = None
            for task in flat(load(str(path.relative_to(ROOT)))):
                made = task.get("file") or {}
                copied = task.get("copy") or task.get("template") or {}
                dest = ONE.fullmatch(str(copied.get("dest", "")))
                if not dest and made.get("state") != "directory":
                    continue
                values = values or role_variables(role)
                if dest and below(values.get(dest[1])):
                    writes.setdefault(role, []).append(task["name"])
                named = MADE.findall(f"{made.get('path')} {task.get('loop')}") if made else []
                if any(below(values.get(name)) for name in named):
                    makes.add(role)
        self.assertLessEqual({"docker", "nvidia_driver", "os_updates"}, set(writes))
        self.assertEqual({r: names for r, names in writes.items() if r not in makes}, {})


if __name__ == "__main__":
    unittest.main()
