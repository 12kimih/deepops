"""scripts/deepops/test_scope.py: the commit hook's check runs the unit tests a change can
reach, by what each read when it last ran traced; all of them when the change touches
what every test stands on."""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
import check_cache  # noqa: E402
import test_scope  # noqa: E402

FILES = {
    "roles/a/files/ledger.py": "print('a')\n",
    "roles/a/tasks/main.yml": "- debug: msg=a\n",
    "roles/b/files/other.py": "print('b')\n",
    "docs/page.md": "a page\n",
}
SCANNER = "unit tests (tests/rules/test_producers)"
READER = "unit tests (tests/one/test_one)"


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout


class Tree(unittest.TestCase):
    """A throwaway repository with a base commit, and a scratch root of its own."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="test-scope-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.tree = self.tmp / "tree"
        for rel, text in FILES.items():
            (self.tree / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.tree / rel).write_text(text)
        git(self.tree.parent, "init", "-q", str(self.tree))
        git(self.tree, "add", "-A")
        git(self.tree, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "base")
        self.base = git(self.tree, "rev-parse", "HEAD").strip()
        env = {**os.environ, "DEEPOPS_SCRATCH_ROOT": str(self.tmp / "scratch")}
        env.pop("DEEPOPS_CHECK_CACHE", None)
        patch = unittest.mock.patch.dict(os.environ, env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def record(self, name, reads):
        """NAME read READS ([(path, kind)], kind s: opened or looked up, l: listed) of
        the tree as it is now."""
        places = check_cache.Places.of(str(self.tree), str(self.tmp))
        self.keep(name, [("T", rel, kind, places.state("T", rel, kind)) for rel, kind in reads])

    def keep(self, name, items, names=""):
        """The record of a step NAME that read ITEMS while the index held NAMES."""
        chunks, texts, states = check_cache.packed(items)
        made = time.time()
        entry = {"key": name, "name": name, "why": "", "asked": {}, "runner": "", "days": "", "chunks": chunks, "notes": [], "names": names,
                 "made": made, "kept": False}  # fmt: skip
        store = check_cache.Store(check_cache.store_dir(self.tree)).load()
        store.add({f"{name}-{made}": entry}, texts, states, {}, {})

    def change(self, rel, text="changed\n"):
        (self.tree / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.tree / rel).write_text(text)
        git(self.tree, "add", "-A")
        return rel

    def scope(self, *changed, names=(SCANNER, READER)):
        return dict(zip(names, test_scope.scope(list(names), list(changed), self.base, str(self.tree))))

    def scan_roles(self):
        """What a test that scans every tracked file under roles/ reads."""
        self.record(SCANNER, [("roles", "l"), ("roles/a", "l"), ("roles/a/files", "l"), ("roles/a/tasks", "l"),
                              ("roles/b", "l"), ("roles/b/files", "l"), ("roles/a/files/ledger.py", "s"),
                              ("roles/a/tasks/main.yml", "s"), ("roles/b/files/other.py", "s")])  # fmt: skip
        self.record(READER, [("docs/page.md", "s")])


class Scope(Tree):
    """Records of what a test read, written as a traced run of it writes them."""

    def test_a_scanner_is_reached_by_a_change_to_any_file_it_scanned(self):
        # tests/monitoring/test_rule_producers reads every tracked file under roles/ and
        # scripts/; a change to a file a role ships reached no test by its name.
        self.scan_roles()
        self.assertEqual(self.scope(self.change("roles/a/files/ledger.py")), {SCANNER: "run", READER: "skip"})

    def test_a_file_added_or_removed_where_it_listed_reaches_it(self):
        self.scan_roles()
        self.assertEqual(self.scope(self.change("roles/a/files/new.py")), {SCANNER: "run", READER: "skip"})
        self.assertEqual(self.scope(self.change("roles/c/tasks/main.yml")), {SCANNER: "run", READER: "skip"})

    def test_a_change_to_nothing_it_read_skips_it(self):
        self.scan_roles()
        self.assertEqual(self.scope(self.change("docs/page.md")), {SCANNER: "skip", READER: "run"})
        git(self.tree, "checkout", "-q", "HEAD", "--", ".")
        self.assertEqual(self.scope(self.change("scripts/new.py")), {SCANNER: "skip", READER: "skip"})

    def test_a_file_added_or_removed_reaches_a_test_that_listed_the_index(self):
        # repo_scan.tracked: git ls-files, then each file read; a new file is in no
        # directory it listed.
        places = check_cache.Places.of(str(self.tree), str(self.tmp))
        items = [("GT", "index", "n", "i:x"), ("T", "roles/a/files/ledger.py", "s",
                 places.state("T", "roles/a/files/ledger.py", "s"))]  # fmt: skip
        self.keep(SCANNER, items)
        self.assertEqual(self.scope(self.change("roles/b/files/new.py"), names=(SCANNER,)), {SCANNER: "run"})
        git(self.tree, "rm", "-q", "--cached", "roles/b/files/new.py")
        os.unlink(self.tree / "roles/b/files/new.py")
        self.assertEqual(
            self.scope(self.change("roles/b/files/other.py"), names=(SCANNER,)), {SCANNER: "skip"}
        )

    def test_a_listing_is_reached_by_a_name_it_would_hold_alone(self):
        places = check_cache.Places.of(str(self.tree), str(self.tmp))
        kind = 'q["", ["roles/a"]]'
        items = [("GT", "index", kind, places.state("GT", "index", kind))]
        self.keep(SCANNER, items)
        self.assertEqual(self.scope(self.change("roles/b/files/new.py"), names=(SCANNER,)), {SCANNER: "skip"})
        self.assertEqual(self.scope(self.change("roles/a/files/new.py"), names=(SCANNER,)), {SCANNER: "run"})
        # Traced on the very tree of the change: the listing is another than the base's.
        places = check_cache.Places.of(str(self.tree), str(self.tmp))
        items = [("GT", "index", kind, places.state("GT", "index", kind))]
        self.keep(SCANNER, items)
        self.assertEqual(self.scope("roles/a/files/new.py", names=(SCANNER,)), {SCANNER: "run"})

    def test_git_is_asked_for_a_listing_only_once_a_name_came_or_went(self):
        places = check_cache.Places.of(str(self.tree), str(self.tmp))
        kind = 'q["", ["roles/a"]]'
        items = [("GT", "index", kind, places.state("GT", "index", kind))]
        names = places.state("GT", "index", "n")
        self.keep(SCANNER, items, names)
        asked = check_cache.Places.listed
        with unittest.mock.patch.object(
            check_cache.Places, "listed", autospec=True, side_effect=asked
        ) as git_asked:
            self.assertEqual(
                self.scope(self.change("roles/a/tasks/main.yml"), names=(SCANNER,)), {SCANNER: "skip"}
            )
            git_asked.assert_not_called()
            self.assertEqual(
                self.scope(self.change("roles/a/files/new.py"), names=(SCANNER,)), {SCANNER: "run"}
            )
            git_asked.assert_called()

    def test_a_path_it_found_absent_that_the_change_adds_reaches_it(self):
        self.record(READER, [("docs/missing.md", "s"), ("docs/page.md", "s")])
        self.assertEqual(self.scope(self.change("docs/missing.md"), names=(READER,)), {READER: "run"})

    def test_a_test_never_traced_here_or_traced_on_another_tree_runs(self):
        self.assertEqual(self.scope(self.change("docs/page.md")), {SCANNER: "run", READER: "run"})
        self.record(READER, [("roles/b/files/other.py", "s")])
        # The file it read differs from the record, though the change is elsewhere: what
        # it reads now is unknown.
        (self.tree / "roles/b/files/other.py").write_text("print('edited')\n")
        git(self.tree, "add", "-A")
        self.assertEqual(self.scope("docs/page.md", names=(READER,)), {READER: "run"})

    def test_what_every_test_stands_on_reaches_them_all_and_other_steps_always_run(self):
        self.scan_roles()
        for path in (
            "tests/lib/fake_slack.py",
            "scripts/check.sh",
            "uv.lock",
            "scripts/deepops/check_cache.py",
        ):
            self.assertEqual(set(self.scope("docs/x.md", path).values()), {"run"}, path)
        self.assertEqual(self.scope("docs/x.md", names=("ruff",)), {"ruff": "run"})

    def test_a_slow_test_runs_only_where_what_it_read_is_reached(self):
        # tests/<suite>/.slow: the full check's; a scanner of one fails at commit once a
        # full check here traced it.
        (self.tree / "tests" / "rules").mkdir(parents=True)
        (self.tree / "tests" / "rules" / ".slow").write_text("")
        self.assertEqual(self.scope(self.change("roles/a/files/ledger.py")), {SCANNER: "skip", READER: "run"})
        self.scan_roles()
        git(self.tree, "checkout", "-q", "HEAD", "--", ".")
        self.assertEqual(self.scope(self.change("roles/a/files/ledger.py")), {SCANNER: "run", READER: "skip"})
        git(self.tree, "checkout", "-q", "HEAD", "--", ".")
        # What every test stands on, or every quick test asked for, runs no slow one.
        self.assertEqual(self.scope("docs/page.md", "uv.lock"), {SCANNER: "skip", READER: "run"})
        names = [SCANNER, READER]
        self.assertEqual(
            test_scope.scope(names, ["docs/x.md"], self.base, str(self.tree), run_all=True), ["skip", "run"]
        )

    def test_the_command_prints_a_word_a_step(self):
        changed = self.tmp / "changed"
        changed.write_text("uv.lock\n")
        run = subprocess.run(
            [sys.executable, str(ROOT / "scripts/deepops/test_scope.py"), "--base", self.base, "--changed", str(changed)],
            input=f"{SCANNER}\nruff\n", capture_output=True, text=True, timeout=bounds.CHILD, cwd=self.tree,
        )  # fmt: skip
        self.assertEqual(run.stdout.split(), ["run", "run"])


TRACER = check_cache.tracer()


@unittest.skipUnless(TRACER, "no strace here that can trace (or this already runs under one)")
class Traced(Tree):
    """A scanner run under the tracer as check.sh runs it: its record is what it read."""

    def test_a_traced_scanner_is_reached_by_what_it_scanned(self):
        scan = (
            "import os\n"
            "for top, dirs, files in os.walk('roles'):\n"
            "    for f in files: open(os.path.join(top, f)).read()\n"
            "open('docs/page.md').read() if os.path.exists('docs/none.md') else None\n"
        )
        command = f'{sys.executable} -c "{scan}"'
        state = self.tmp / "logs" / "cache"
        self.assertEqual(check_cache.plan(state, [(SCANNER, command)], tree=str(self.tree)), ["trace"])
        trace = state.parent / "0.trace"
        began = time.time()
        subprocess.run(
            [*TRACER, str(trace), "bash", "-c", command], cwd=self.tree, check=True, timeout=bounds.CHILD
        )
        # Kept or not (the host's files it loaded may change while it runs), what it read
        # is recorded; the case is about that record.
        check_cache.record(state, 0, trace, f"{began:.6f}")
        check_cache.publish(state)
        names = (SCANNER,)
        self.assertEqual(self.scope(self.change("docs/page.md"), names=names), {SCANNER: "skip"})
        self.assertEqual(self.scope(self.change("roles/a/files/ledger.py"), names=names), {SCANNER: "run"})
        git(self.tree, "checkout", "-q", "HEAD", "--", ".")
        self.assertEqual(self.scope(self.change("roles/b/files/added.py"), names=names), {SCANNER: "run"})
        os.unlink(self.tree / "roles/b/files/added.py")
        git(self.tree, "add", "-A")
        self.assertEqual(self.scope(self.change("docs/none.md"), names=names), {SCANNER: "run"})  # it looked


if __name__ == "__main__":
    unittest.main()
