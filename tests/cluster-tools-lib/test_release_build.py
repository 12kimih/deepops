"""rust/tools/release_build.py: what is delivered for a deploy, and when. The judgement and the
compiler are stand-ins; the record is judged.py's own, in a repository made here."""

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
import judged  # noqa: E402
import release_build  # noqa: E402

# As the whole judgement ends: it says which commit it judged and what it found.
CHECK = """#!/bin/sh
echo whole >>"$ASKED"
cd "$(dirname "$0")/../.."
{ python3 rust/tools/judged.py begin
echo "summary: 5 cases, ${DIFFER:-0} differ, 0 of them compared nothing"
echo "summary: 3 functions, 9 of 9 calls answered, 0 differ"; } >"$ASKED.told"
python3 rust/tools/judged.py record "$ASKED.told"
"""
CARGO = """#!/bin/sh
echo cargo >>"$ASKED"
mkdir -p "$CARGO_TARGET_DIR/release"
printf '#!/bin/sh\\ncase $1 in --list) printf "sq\\\\npin_watch\\\\nunix_http\\\\n";; *) echo "commit %s"; echo "python %s";; esac\\n' \\
    "$CLUSTER_TOOLS_COMMIT" "$CLUSTER_TOOLS_PYTHON" >"$CARGO_TARGET_DIR/release/cluster-tools"
chmod 755 "$CARGO_TARGET_DIR/release/cluster-tools"
"""


class Made(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(os.path.realpath(tmp.name))
        self.tree, self.builds, self.asked = self.top / "clone", self.top / "the builds", self.top / "asked"
        for path, text in {"rust/tools/check.sh": CHECK, "rust/crates/x.rs": "1\n", "docs/x.md": "1\n", "bin/cargo": CARGO,
                           "rust/tools/judged.py": Path(judged.__file__).read_text()}.items():  # fmt: skip
            place = (self.top if path.startswith("bin/") else self.tree) / path
            place.parent.mkdir(parents=True, exist_ok=True)
            place.write_text(text)
            place.chmod(0o755)
        env = {"PATH": f"{self.top}/bin:{os.environ['PATH']}", "ASKED": str(self.asked), "GIT_CONFIG_GLOBAL": "/dev/null",
               **{f"GIT_{who}_{what}": "x@example.org" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}}  # fmt: skip
        self.release = "r1"
        cases = [Path(f"{name}.py") for name in ("sq", "pin_watch", "slack")]
        for patch in (mock.patch.dict(os.environ, env), mock.patch.object(release_build, "ROOT", self.tree),
                      mock.patch.object(judged, "ROOT", self.tree), mock.patch.object(release_build, "tracked", return_value=cases),
                      mock.patch.object(release_build, "python_release", lambda: self.release)):  # fmt: skip
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("CARGO_TARGET_DIR", None)
        self.git("init", "-q")
        self.commit("rust/crates/x.rs", "2\n")

    def git(self, *words):
        done = subprocess.run(
            ["git", "-C", str(self.tree), *words],
            check=True,
            capture_output=True,
            text=True,
            errors="replace",
        )
        return done.stdout.strip()

    def commit(self, path, text):
        (self.tree / path).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-qm", "x")
        return self.git("rev-parse", "HEAD")

    def took(self):
        said = self.asked.read_text().split() if self.asked.exists() else []
        self.asked.write_text("")
        return said


class Deliver(Made):
    def deliver(self):
        os.environ.pop("CARGO_TARGET_DIR", None)  # deliver's own, for its children
        return release_build.deliver(str(self.builds))

    def test_a_commit_is_judged_whole_built_and_put_where_a_deploy_finds_it(self):
        said, commit = self.deliver(), self.git("rev-parse", "HEAD")
        self.assertEqual(self.took(), ["whole", "cargo"])
        place = self.builds / "r1"
        self.assertEqual(json.loads((place / "judged.json").read_text()), said)
        self.assertEqual(
            (said["commit"], said["python"], said["cases"]),
            (commit, "r1", 5),
            "the one record, and the build",
        )
        self.assertEqual(said["programs"], ["sq", "pin_watch"], "not one without a case")
        self.assertEqual(sorted(path.name for path in self.builds.iterdir()), ["r1"])
        self.assertTrue(os.access(place / "cluster-tools", os.X_OK))

    def test_nothing_is_done_again_for_what_did_not_change(self):
        before = self.deliver()
        self.commit("docs/x.md", "2\n")
        self.took()
        self.assertEqual((self.deliver(), self.took()), (before, []))
        self.commit("rust/crates/x.rs", "3\n")
        self.assertNotEqual(self.deliver()["commit"], before["commit"])
        self.assertEqual(self.took(), ["whole", "cargo"], "the same Python with another Rust")
        self.release = "r2"
        self.deliver()
        self.assertEqual(self.took(), ["cargo"], "the commit has its judgement")

    def test_a_commit_with_a_difference_or_without_a_judgement_gives_no_binary(self):
        with self.assertRaisesRegex(SystemExit, "nobody judged whole"):
            release_build.build(str(self.builds))
        with (
            mock.patch.dict(os.environ, {"DIFFER": "1"}),
            self.assertRaisesRegex(SystemExit, "hosts run its Python"),
        ):
            self.deliver()
        self.assertEqual((self.took(), self.builds.exists()), (["whole"], False))
        (self.tree / "rust/crates/x.rs").write_text("changed\n")
        with self.assertRaisesRegex(SystemExit, "the tree has changes"):
            release_build.build(str(self.builds))

    def test_the_last_builds_are_kept(self):
        for number in range(release_build.KEPT + 3):
            self.release = f"r{number}"
            self.deliver()
            os.utime(self.builds / self.release / "judged.json", (number, number))
        found = release_build.delivered(self.builds)
        self.assertEqual((len(found), self.release in found), (release_build.KEPT, True))


class Pushed(Made):
    def test_a_push_starts_the_job_only_where_the_clone_says_how_and_something_changed(self):
        # Stands for the script at that commit: it says where it ran, with what, and leaves a record.
        commit = self.commit("rust/tools/release_build.py", "import os, subprocess, sys\n"
                             "open(os.environ['ASKED'], 'a').write(' '.join([os.getcwd(), *sys.argv]))\n"
                             "blob = subprocess.run(['git', 'hash-object', '-w', 'docs/x.md'], capture_output=True, text=True, errors='replace').stdout.strip()\n"
                             "subprocess.run(['git', 'update-ref', 'refs/rust-judged/' + sys.argv[-1].split('/')[-1].replace(' ', '-'), blob], check=True)\n"
                             "sys.exit(3)\n")  # fmt: skip
        self.assertEqual(release_build.pushed(commit), "")
        for key, value in (("rustBuilds", str(self.builds)), ("rustBuildJob", "sh -c")):
            self.assertEqual((release_build.pushed(commit), self.took()), ("", []))
            self.git("config", f"deepops.{key}", value)
        with self.assertRaises(subprocess.CalledProcessError):  # the job's own status
            release_build.pushed(commit)
        ran = self.asked.read_text()
        self.assertTrue(ran.endswith(f"/tree rust/tools/release_build.py deliver {self.builds}"), ran)
        self.assertFalse(Path(ran.split()[0]).exists(), "its clone goes with it")
        self.assertIn(
            "refs/rust-judged/the-builds", self.git("for-each-ref", "--format=%(refname)"), "its record stays"
        )
        self.took()
        place = self.builds / "r1"
        place.mkdir(parents=True)
        (place / "judged.json").write_text(json.dumps({"content": judged.key(commit)}))
        self.assertEqual((release_build.pushed(commit), self.took()), ("", []), "delivered already")


if __name__ == "__main__":
    unittest.main()
