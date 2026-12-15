"""plugins/filter/found_files.py, and the tasks that read a directory once with find
instead of one stat per person (roles/enroot user-dirs-clear.yml, roles/people
person_dirs.yml)."""

import importlib.util
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402
from repo_scan import tracked  # noqa: E402

spec = importlib.util.spec_from_file_location("found_files", ROOT / "plugins/filter/found_files.py")
found_files = importlib.util.module_from_spec(spec)
spec.loader.exec_module(found_files)

CLEAR = "roles/enroot/tasks/user-dirs-clear.yml"


def entry(path, isdir=True, islnk=False, uid=1000):
    return {"path": path, "isdir": isdir, "islnk": islnk, "uid": uid}


class Filters(unittest.TestCase):
    def test_found_named_keys_by_base_name_and_keeps_only_the_names(self):
        files = [entry("/s/alice"), entry("/s/bob"), entry("/s/lost+found")]
        self.assertEqual(found_files.found_named(files, ["alice", "carol"]), {"alice": files[0]})

    def test_only_what_is_not_the_persons_own_directory_is_named(self):
        places = ["/run/e/user-$(id -u)", "/tmp/d/user-$(id -u)"]
        files = [
            entry("/run/e/user-1000"),  # their own: kept
            entry("/run/e/user-1001", uid=1000),  # another's: goes
            entry("/tmp/d/user-1000", isdir=False),  # a file: goes
            entry("/tmp/d/user-1001", isdir=False, islnk=True, uid=1001),  # a link: goes
            entry("/tmp/d/user-9999", uid=0),  # no person's place: left
            entry("/tmp/d/other", uid=0),  # not a place: left
        ]
        self.assertEqual(
            found_files.user_places_not_owned(files, places, [1000, 1001]),
            ["/run/e/user-1001", "/tmp/d/user-1000", "/tmp/d/user-1001"],
        )


class EnrootClear(unittest.TestCase):
    """The two tasks run on scratch parents: one find a parent, the strays removed."""

    def test_strays_go_and_own_directories_stay(self):
        me = os.getuid()
        other = me + 1
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d, "a"), Path(d, "b")
            a.mkdir(), b.mkdir()
            Path(a, f"user-{me}").mkdir()  # own
            Path(a, f"user-{other}").mkdir()  # owned by me, not theirs
            Path(b, f"user-{me}").write_text("x")  # a file
            Path(b, f"user-{other}").symlink_to(a)  # a link to a directory
            Path(b, "keep").write_text("x")  # not a place
            places = [f"{a}/user-$(id -u)", f"{b}/user-$(id -u)"]
            code, out = role_tasks.run(
                CLEAR,
                [t["name"] for t in yaml.safe_load(Path(ROOT, CLEAR).read_text())],
                {"enroot_user_dirs": places, "_enroot_user_dir_uids": [me, other]},
            )
            self.assertEqual(code, 0, out)
            left = sorted(str(p.relative_to(d)) for p in Path(d).rglob("*"))
            self.assertEqual(left, ["a", f"a/user-{me}", "b", "b/keep"])
            self.assertTrue(a.is_dir(), "the link's target is left")


class NoStatPerPerson(unittest.TestCase):
    """A loop of stat over every active person (or every UID) is a remote call for each;
    read the parent once (find) and pick from what it returns. A loop over the few
    people being purged, or one test user, is bounded and not this."""

    def test_no_task_stats_once_per_person(self):
        offenders = []
        for path in tracked("roles/*/tasks/*.yml"):
            for task in _walk(yaml.safe_load(path.read_text()) or []):
                module = {"stat", "ansible.builtin.stat"} & set(task)
                loop = str(task.get("loop", task.get("with_items", "")))
                if module and re.search(r"people_active|_uids\b", loop):
                    offenders.append(f"{path.relative_to(ROOT)}: {task.get('name')}")
        self.assertEqual(offenders, [])


def _walk(items):
    for task in items:
        if not isinstance(task, dict):
            continue
        for key in ("block", "rescue", "always"):
            if key in task:
                yield from _walk(task[key])
        yield task


if __name__ == "__main__":
    unittest.main()
