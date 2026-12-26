"""rust/tools/shared_tables.py beside a Python that has moved: it is said, and refuses nobody."""

import ast
import contextlib
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
spec = importlib.util.spec_from_file_location("shared_tables", ROOT / "rust/tools/shared_tables.py")
tables = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tables)


class Moved(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # Two tables of a tree of their own: what the Rust has of the real ones is no matter here.
        self.vocab = mock.Mock(spec=["WORDS"], WORDS="a")
        files = {"one/src/tables.rs": lambda: self.vocab.WORDS, "two/src/tables.rs": lambda: "b"}
        for name in files:
            (Path(tmp.name) / "rust/crates" / name).parent.mkdir(parents=True)
        for patch in (
            mock.patch.object(tables, "RUST", Path(tmp.name) / "rust"),
            mock.patch.object(tables, "FILES", files),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.assertEqual(self.run_it("write"), (0, []))

    def run_it(self, action):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            status = tables.main([action])
        return status, said.getvalue().splitlines()

    def test_a_name_that_is_gone_is_said_and_the_others_are_still_compared(self):
        self.assertEqual(self.run_it("check"), (0, []))
        del self.vocab.WORDS
        tables.FILES["two/src/tables.rs"] = lambda: "c"
        status, said = self.run_it("check")
        self.assertEqual(status, 0)
        self.assertEqual(len(said), 2, said)
        self.assertRegex(said[0], r"^warning: rust/crates/one/src/tables\.rs cannot be read .*WORDS")
        self.assertRegex(said[1], r"^warning: rust/crates/two/src/tables\.rs is not what the Python says")

    def test_a_table_that_cannot_be_read_is_not_written(self):
        before = (tables.RUST / "crates/one/src/tables.rs").read_text()
        del self.vocab.WORDS
        status, said = self.run_it("write")
        self.assertEqual((status, len(said)), (1, 1), said)
        self.assertEqual((tables.RUST / "crates/one/src/tables.rs").read_text(), before)


class Offered(unittest.TestCase):
    def test_the_python_offers_every_name_the_rust_takes(self):
        """The Rust has its palettes, words and Slurm's fields from the Python by these names. What one
        holds may change at any time; one that is renamed takes the table from the Rust, so a module
        offers it by a public name and keeps that."""
        tree = ast.parse(Path(tables.__file__).read_text())
        modules = {
            alias.name
            for node in tree.body
            if isinstance(node, ast.ImportFrom) and node.module == "cluster_tools"
            for alias in node.names
        }
        taken = {
            (node.value.id, node.attr)
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in modules
        }
        self.assertGreater(len(taken), 50)
        self.assertEqual([f"{m}.{n}" for m, n in sorted(taken) if n.startswith("_")], [], "private names")
        gone = [f"{m}.{n}" for m, n in sorted(taken) if not hasattr(getattr(tables, m), n)]
        self.assertEqual(gone, [], "keep the name, or mend rust/tools/shared_tables.py with it")


if __name__ == "__main__":
    unittest.main()
