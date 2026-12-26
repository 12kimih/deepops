"""rust/tools/release_build.py: what is delivered for a deploy, and when. The judgement and the
compiler are stand-ins; the record is judged.py's own, in a repository made here."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "rust/tools"))
import judged  # noqa: E402
import release_build  # noqa: E402

# The judging job: it says that it was asked, and what it left behind stands in $BEHIND.
CHECK = """#!/bin/sh
echo "$1" >>"$ASKED"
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
                           }.items():  # fmt: skip
            place = (self.top if path.startswith("bin/") else self.tree) / path
            place.parent.mkdir(parents=True, exist_ok=True)
            place.write_text(text)
            place.chmod(0o755)
        env = {"PATH": f"{self.top}/bin:{os.environ['PATH']}", "ASKED": str(self.asked), "GIT_CONFIG_GLOBAL": "/dev/null",
               **{f"GIT_{who}_{what}": "x@example.org" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}}  # fmt: skip
        self.release = "r1"
        # What judged.py says: rust/judge/test_judged.py holds it to be true.
        self.behind = {"sq": "", "pin_watch": "", "slack": "it was never judged"}
        for patch in (mock.patch.dict(os.environ, env), mock.patch.object(release_build, "ROOT", self.tree),
                      mock.patch.object(judged, "ROOT", self.tree), mock.patch.object(judged, "programs", lambda: self.behind),
                      mock.patch.object(judged, "present", lambda: dict.fromkeys(self.behind, {"ids": {"rust/crates/x.rs": "a blob"}, "mark": "a mark"})),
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

    def test_a_commit_is_judged_built_and_put_where_a_deploy_finds_it(self):
        said, commit = self.deliver(), self.git("rev-parse", "HEAD")
        self.assertEqual(self.took(), ["cargo", "judge"], "what is judged waits for none of the rest")
        place = self.builds / "r1"
        self.assertEqual(json.loads((place / "judged.json").read_text()), said)
        self.assertEqual((said["commit"], said["python"]), (commit, "r1"))
        self.assertEqual(said["programs"], ["sq", "pin_watch"])
        self.assertEqual(said["behind"], {"unix_http": "it has no cases"}, "slack is none of the binary's")
        files = {"x.rs": hashlib.sha256((self.tree / "rust/crates/x.rs").read_bytes()).hexdigest()}
        self.assertEqual(said["files"], {"sq": files, "pin_watch": files}, "what a shadow holds a host to")
        self.assertEqual(said["marks"], {"sq": "a mark", "pin_watch": "a mark"}, "and counts its days by")
        self.assertEqual(sorted(path.name for path in self.builds.iterdir()), ["r1"])
        self.assertTrue(os.access(place / "cluster-tools", os.X_OK))

    def test_a_program_behind_is_left_out_with_what_moved_it_and_the_others_go_on(self):
        self.behind["sq"] = "its Python moved with 1234567 (fix(sq): x): sq"
        said = self.deliver()
        self.assertEqual(said["programs"], ["pin_watch"])
        self.assertEqual(said["behind"]["sq"], self.behind["sq"])
        self.took()
        self.assertEqual((self.deliver(), self.took()), (said, ["judge"]), "looked at again, not built again")
        self.behind["sq"] = ""
        self.assertEqual(self.deliver()["programs"], ["sq", "pin_watch"])
        self.assertEqual(self.took(), ["cargo", "judge"], "the same content, judged since")

    def test_what_the_judgement_adds_is_delivered_after_it(self):
        self.behind["sq"] = "it was never judged"
        judge, seen = release_build.judge, []

        def judges(over):
            seen.append(json.loads((self.builds / "r1/judged.json").read_text())["programs"])
            self.behind["sq"] = ""
            return judge(over)

        with mock.patch.object(release_build, "judge", judges):
            self.assertEqual(self.deliver()["programs"], ["sq", "pin_watch"])
        self.assertEqual((seen, self.took()), ([["pin_watch"]], ["cargo", "judge", "cargo"]))

    def test_nothing_is_built_again_for_what_did_not_change(self):
        before = self.deliver()
        self.commit("docs/x.md", "2\n")
        self.took()
        self.assertEqual((self.deliver(), self.took()), (before, ["judge"]))
        self.commit("rust/crates/x.rs", "3\n")
        self.assertNotEqual(self.deliver()["commit"], before["commit"])
        self.assertEqual(self.took(), ["cargo", "judge"], "the same Python with another Rust")
        self.release = "r2"
        self.deliver()
        self.assertEqual(self.took(), ["cargo", "judge"])

    def test_no_binary_where_nothing_is_judged_or_the_tree_is_no_commit(self):
        self.behind = dict.fromkeys(self.behind, "it was never judged")
        with self.assertRaisesRegex(SystemExit, "hosts run its Python"):
            self.deliver()
        self.assertEqual((self.took(), (self.builds / "r1").exists()), (["judge"], False))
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

    def test_one_a_later_push_has_overtaken_ends_with_all_it_started(self):
        (self.tree / "rust/tools/check.sh").write_text('#!/bin/sh\nsleep 300 &\necho $! >>"$ASKED"\nwait\n')
        self.git("commit", "-qam", "x")
        self.builds.mkdir()
        newest = self.builds / release_build.NEWEST
        newest.write_text(self.git("rev-parse", "HEAD") + "\n")
        looks = []

        def over():
            looks.append(release_build.overtaken(self.builds))
            newest.write_text("a later commit\n")
            return looks[-1]

        with mock.patch.object(release_build, "LOOK", 0.5):
            self.assertIsNone(release_build.deliver(str(self.builds), over))
        self.assertEqual(looks, [False, True])
        cargo, started = self.took()
        self.assertEqual(
            json.loads((self.builds / "r1/judged.json").read_text())["programs"], ["sq", "pin_watch"]
        )
        for _ in range(100):  # a killed one is gone once init has taken it
            if (
                not Path("/proc", started).exists()
                or "Z" in Path("/proc", started, "stat").read_text().split(")")[1]
            ):
                break
            time.sleep(0.05)
        else:
            self.fail("the judgement runs on")
        self.assertIsNone(
            release_build.deliver(str(self.builds), lambda: release_build.overtaken(self.builds))
        )
        self.assertEqual((cargo, self.took()), ("cargo", []), "one that starts late does nothing")


class Pushed(Made):
    def test_a_push_starts_the_job_only_where_the_clone_says_how_and_something_changed(self):
        # Stands for the script at that commit: it says where it ran, with what, and leaves a record.
        commit = self.commit("rust/tools/release_build.py", "import os, subprocess, sys\n"
                             "open(os.environ['ASKED'], 'a').write(' '.join([os.getcwd(), *sys.argv]))\n"
                             "blob = subprocess.run(['git', 'hash-object', '-w', 'docs/x.md'], capture_output=True, text=True, errors='replace').stdout.strip()\n"
                             "subprocess.run(['git', 'update-ref', 'refs/rust-judged/' + sys.argv[2].split('/')[-1].replace(' ', '-'), blob], check=True)\n"
                             "sys.exit(3)\n")  # fmt: skip
        self.assertEqual(release_build.pushed(commit), "")
        for key, value in (("rustBuilds", str(self.builds)), ("rustBuildJob", "sh -c")):
            self.assertEqual((release_build.pushed(commit), self.took()), ("", []))
            self.git("config", f"deepops.{key}", value)
        with self.assertRaises(subprocess.CalledProcessError):  # the job's own status
            release_build.pushed(commit)
        ran = self.asked.read_text()
        self.assertTrue(
            ran.endswith(f"/tree rust/tools/release_build.py deliver {self.builds} --newest"), ran
        )
        self.assertEqual((self.builds / release_build.NEWEST).read_text().strip(), commit)
        self.assertFalse(Path(ran.split()[0]).exists(), "its clone goes with it")
        self.assertIn(
            "refs/rust-judged/the-builds", self.git("for-each-ref", "--format=%(refname)"), "its record stays"
        )
        # The clone's own environment before the pusher's, which may lie where no job sees it.
        clone = Path(self.git("rev-parse", "--path-format=absolute", "--git-common-dir").strip())
        own = clone.with_name(".venv") / "bin/python"
        own.parent.mkdir(parents=True)
        own.write_text(f'#!/bin/sh\necho "$0" > "{self.builds}.python"\n')
        own.chmod(0o755)
        self.assertIn("is judged and built", release_build.pushed(commit))
        self.assertEqual(Path(f"{self.builds}.python").read_text().strip(), str(own))
        self.took()
        place = self.builds / "r1"
        place.mkdir(parents=True)
        (place / "judged.json").write_text(
            json.dumps({"content": release_build.content(commit), "behind": {"unix_http": "it has no cases"}})
        )
        self.assertEqual((release_build.pushed(commit), self.took()), ("", []), "delivered already")


if __name__ == "__main__":
    unittest.main()
