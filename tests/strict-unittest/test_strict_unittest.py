"""tests/lib/strict_unittest.py, the runner of every suite in scripts/check.sh: a run of
no tests fails as `python -m unittest` fails it (exit 5), a passing run passes."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402

STRICT = ROOT / "tests" / "lib" / "strict_unittest.py"


class Exit(unittest.TestCase):
    def run_in(self, source, *names):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "test_m.py").write_text(source)
            return subprocess.run([sys.executable, str(STRICT), "-q", *names], cwd=d,
                                  capture_output=True, text=True, timeout=bounds.CHILD)  # fmt: skip

    def test_no_tests_fails(self):
        run = self.run_in("import unittest\n", "test_m")
        self.assertEqual(run.returncode, 5, run.stderr)
        self.assertIn("no tests ran", run.stderr)

    def test_tests_that_pass_pass_and_one_that_fails_fails(self):
        ok = "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n"
        self.assertEqual(self.run_in(ok, "test_m").returncode, 0)
        self.assertEqual(self.run_in(ok.replace("pass", "self.fail()"), "test_m").returncode, 1)

    def test_what_was_skipped_is_said_in_one_summary_line(self):
        source = "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n"
        self.assertNotIn("summary:", self.run_in(source, "test_m").stdout)
        for name in ("b", "c"):
            source += f"    @unittest.skip('no docker')\n    def test_{name}(self): pass\n"
        run = self.run_in(source, "test_m")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("summary: skipped on this host: 2 (no docker)\n", run.stdout)


class Beyond(unittest.TestCase):
    """What a test asks of another host fails the run, whatever the code under test made
    of the refusal; what the site wrote on this host is not there."""

    def run_body(self, body):
        source = "import socket, unittest\nclass T(unittest.TestCase):\n    def test_a(self):\n" + "".join(
            f"        {line}\n" for line in body.splitlines()
        )
        with tempfile.TemporaryDirectory() as d:
            tests = Path(d, "tests")
            tests.mkdir()
            (tests / "test_m.py").write_text(source)
            return subprocess.run([sys.executable, str(STRICT), "-q", "test_m"], cwd=tests,
                                  capture_output=True, text=True, timeout=bounds.CHILD)  # fmt: skip

    def test_another_host_is_refused_and_named(self):
        for ask, said in (
            ("s.connect(('192.0.2.1', 9090))", "it reached 192.0.2.1 port 9090"),
            ("s.connect(('2001:db8::1', 443))", "it reached 2001:db8::1 port 443"),
            ("socket.create_connection(('monitor.example.org', 80))", "it looked up monitor.example.org"),
        ):
            family = "socket.AF_INET6" if "::" in ask else "socket.AF_INET"
            run = self.run_body(
                f"with socket.socket({family}) as s:\n    try:\n        {ask}\n    except OSError:\n        pass"
            )
            self.assertEqual(run.returncode, 1, run.stderr)
            self.assertIn(said, run.stderr)
            self.assertIn("test_m.py:", run.stderr)

    def test_loopback_and_sockets_of_its_own_are_not(self):
        run = self.run_body(
            "with socket.create_server(('127.0.0.1', 0)) as s:\n"
            "    socket.create_connection(s.getsockname()).close()\n"
            "    socket.create_connection(('localhost', s.getsockname()[1])).close()\n"
            "a, b = socket.socketpair()\na.close(); b.close()"
        )
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_the_sites_files_are_not_there(self):
        run = self.run_body(
            "with self.assertRaises(FileNotFoundError):\n    open('/etc/cluster-tools/cluster.json').close()"
        )
        self.assertEqual(run.returncode, 0, run.stderr)


class FilterPath(unittest.TestCase):
    """A test module that leaves plugins/filter on sys.path fails the run, however it
    built the path (tests/measures/test_timeline did it in a loop over directory names,
    which the text rule in tests/python-rules/test_filter_path cannot see)."""

    OK = "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n"

    def run_in(self, source, *args):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "test_m.py").write_text(source)
            return subprocess.run([sys.executable, str(STRICT), *args, "-q"], cwd=d,
                                  capture_output=True, text=True, timeout=bounds.CHILD)  # fmt: skip

    def test_a_module_that_puts_the_filters_on_the_path_fails(self):
        on_import = (
            "import sys\n"
            f"for part in ('tests/lib', 'plugins/filter'):\n    sys.path.insert(0, {str(ROOT)!r} + '/' + part)\n"
        )
        for args in (["test_m"], ["discover", "-s", "."], ["test_m.T.test_a"]):
            with self.subTest(args=args):
                run = self.run_in(on_import + self.OK, *args)
                self.assertEqual(run.returncode, 1, run.stderr)
                self.assertIn("plugins/filter", run.stderr)
                self.assertIn("after loading test_m", run.stderr)
        spelled_otherwise = str(ROOT / "plugins" / "filter" / ".")
        in_a_test = self.OK.replace("pass", f"import sys; sys.path.append({spelled_otherwise!r})")
        run = self.run_in(in_a_test, "test_m")
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertIn("after the run", run.stderr)

    def test_a_packages_own_directory_on_the_path_fails(self):
        """scripts/deepops/molecule.py put cluster_tools itself on the path: its rich.py
        hid the PyPI package rich from everything imported after."""
        package = ROOT / "roles/cluster_tools_lib/files/cluster_tools"
        run = self.run_in(f"import sys\nsys.path.insert(0, {str(package)!r})\n" + self.OK, "test_m")
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertIn("cluster_tools'", run.stderr)

    def test_a_module_that_leaves_the_path_alone_passes(self):
        self.assertEqual(self.run_in(self.OK, "test_m").returncode, 0)


if __name__ == "__main__":
    unittest.main()
