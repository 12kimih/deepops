"""rust/tools/release_build.py: which programs of a build a deploy may give a host in Rust. The
build and the judge are stand-ins; what a program can load is the package's own."""

import contextlib
import functools
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "rust/tools"))
import release_build  # noqa: E402

LOADED = functools.cache(lambda names, real=release_build.loaded: real(names))  # reads every module: once
HAS = ("pin_watch", "sq", "job_notice", "unix_http")  # what the binary has; the last has no case


class Judged(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name)
        self.rust, self.python, self.wrong, self.asked = "tree1", "r1", set(), []
        self.changed = {}  # {name: its digest instead}

        def loaded(names):
            return {
                name: (self.changed.get(name, digest), closure)
                for name, (digest, closure) in LOADED(tuple(names)).items()
            }

        def equal(_, *words):
            self.asked.append(words[-1])
            return words[-1] not in self.wrong

        def build(out_dir, judge):
            out_dir.mkdir(parents=True)
            (out_dir / "made").write_text(self.python + self.rust)
            return {
                "path": str(out_dir / "made"),
                "sha256": "5",
                "commit": "c",
                "python": self.python,
                **judge("binary"),
            }

        def said_by(*argv):
            return "\n".join(HAS) if argv[-1] == "--list" else self.rust

        for name, stand_in in {"loaded": loaded, "equal": equal, "build": build, "said_by": said_by,
                               "python_release": lambda: self.python}.items():  # fmt: skip
            patch = mock.patch.object(release_build, name, stand_in)
            patch.start()
            self.addCleanup(patch.stop)

    def judged(self):
        self.asked = []
        said = release_build.judged(str(self.top))
        kept = json.loads((self.top / self.python / "judged.json").read_text())
        self.assertEqual(
            (kept, sorted(path.name for path in self.top.iterdir() if path.name.startswith("."))), (said, [])
        )
        self.assertEqual((self.top / self.python / "cluster-tools").read_text(), self.python + self.rust)
        return said

    def test_a_program_that_differs_is_withheld_alone(self):
        self.wrong = {"sq"}
        said = self.judged()
        self.assertEqual((said["programs"], said["differ"]), (["pin_watch", "job_notice"], ["sq"]))
        self.assertIn("probe", self.asked)

    def test_a_difference_in_what_is_shared_withholds_each_that_loads_it(self):
        self.wrong = {"slack"}
        self.assertEqual(self.judged()["programs"], ["pin_watch"], "sq can load it too")
        self.rust, self.wrong = "tree2", {"probe"}
        self.assertEqual(self.judged()["programs"], [])

    def test_only_what_changed_is_judged_again(self):
        self.wrong = {"job_notice"}
        self.judged()
        self.assertGreater(len(self.asked), 40)
        self.judged()
        self.assertEqual(self.asked, [], "nothing changed")
        self.python, self.changed, self.wrong = "r2", {"sq": "another"}, set()
        self.assertEqual(self.judged()["programs"], ["pin_watch", "sq", "job_notice"])
        self.assertEqual(
            self.asked, ["job_notice", "sq", "probe"], "what differed, and what loads another Python"
        )
        self.rust = "tree2"
        self.judged()
        self.assertGreater(len(self.asked), 40, "another Rust")

    def test_the_last_builds_are_kept(self):
        for number in range(release_build.KEPT + 3):
            self.python = f"r{number}"
            self.judged()
            os.utime(self.top / self.python / "judged.json", (number, number))
        self.assertEqual(len(release_build.records(self.top)), release_build.KEPT)
        self.assertIn(self.python, release_build.records(self.top))


class Pushed(unittest.TestCase):
    def test_a_push_starts_the_job_only_where_the_clone_says_how(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree, builds = Path(tmp, "clone"), Path(tmp, "the builds")
            git = ["git", "-C", str(tree), "-c", "user.name=x", "-c", "user.email=x@example.org"]
            subprocess.run(["git", "init", "-q", str(tree)], check=True)
            (tree / "rust/tools").mkdir(parents=True)
            # Stands for the script at that commit: it says where it ran and with what.
            (tree / "rust/tools/release_build.py").write_text(
                "import os, sys\nopen(os.path.join(os.path.dirname(sys.argv[2]), 'ran'), 'w').write(' '.join(sys.argv))\n"
            )
            subprocess.run([*git, "add", "-A"], check=True)
            subprocess.run(
                [*git, "commit", "-qm", "x"], check=True, env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null"}
            )
            commit = subprocess.run(
                [*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True, errors="replace"
            ).stdout.strip()
            with mock.patch.object(release_build, "ROOT", tree), contextlib.redirect_stderr(None):
                self.assertEqual(release_build.pushed(commit), "")
                for key, value in (("rustBuilds", str(builds)), ("rustBuildJob", "sh -c")):
                    self.assertEqual(release_build.pushed(commit), "")
                    subprocess.run([*git, "config", f"deepops.{key}", value], check=True)
            with mock.patch.object(release_build, "ROOT", tree):
                self.assertIn(commit[:12], release_build.pushed(commit))
            ran = Path(tmp, "ran").read_text()
            self.assertTrue(ran.endswith(f"judged {builds}"), ran)
            self.assertFalse(Path(ran.split()[0]).exists(), "its clone goes with it")


if __name__ == "__main__":
    unittest.main()
