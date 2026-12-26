"""roles/cluster_tools_lib: a program goes from the Python to the Rust and back at its next start
(files/side.py, templates/command.j2, files/release.py rust), on a host made in a directory:
the launcher is the role's own, the binary and systemctl are stand-ins."""

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/lib"))
from command_launcher import install  # noqa: E402


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"roles/cluster_tools_lib/files/{name}.py")
    made = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(made)
    return made


side, release = module("side"), module("release")
CLI = "def line_output():\n    pass\n"
DEMO = "import sys\ndef main():\n    print('python', *sys.argv[1:])\n    return {status}\n"
BINARY = """#!/bin/sh
case "$1" in
--version) echo "commit c0"; echo "python {judged}";;
--list) echo demo; echo other;;
*) echo "rust $*"; exit {status};;
esac
"""
# Shows one unit, demo.service, which runs the launcher; a start runs it and is told in a file.
SYSTEMCTL = """#!/bin/sh
case "$*" in
*list-unit-files*) echo "demo.service enabled"; echo "x@.service static"; echo "sshd.service enabled";;
*ExecStart*) printf 'Id=demo.service\\nExecStart={{ path={command} ; argv[]={command} a b ; ignore_errors=no }}\\n\\nId=sshd.service\\nExecStart={{ path=/usr/sbin/sshd ; argv[]=/usr/sbin/sshd -D ; }}\\n';;
*Monotonic*) printf 'ExecMainStartTimestampMonotonic=5000000\\nExecMainExitTimestampMonotonic=7500000\\n';;
*=Type*) echo {kind};;
*try-restart*) echo restarted >>{log};;
*reset-failed*) echo reset >>{log};;
*start*) {command} >>{log};;
esac
"""


class Switch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name).resolve()
        self.lib, self.bin = self.top / "lib", self.top / "bin"
        self.bin.mkdir()
        self.release("r1")
        self.live("r1")
        config = self.top / "etc"
        self.command = install(self.bin / "demo", {"module": "cluster_tools.demo", "args": ["first"]}, self.lib, config_dir=config)  # fmt: skip
        self.log = self.top / "started"
        systemctl = self.top / "systemctl"
        self.unit(systemctl, "oneshot")
        self.host = side.Host(
            self.lib, config / "rust", (str(self.bin), str(self.top / "none")), str(systemctl)
        )

    def unit(self, systemctl, kind):
        systemctl.write_text(SYSTEMCTL.format(command=self.command, log=self.log, kind=kind))
        systemctl.chmod(0o755)

    def release(self, name, python=0):
        package = self.lib / "releases" / name / "cluster_tools"
        package.mkdir(parents=True)
        proc = ROOT / "roles/cluster_tools_lib/files/cluster_tools/proc.py"
        for file, text in {"__init__": "", "cli": CLI, "demo": DEMO.format(status=python), "proc": proc.read_text()}.items():  # fmt: skip
            (package / f"{file}.py").write_text(text)

    def binary(self, name, judged=None, status=0):
        """The Rust put beside release NAME, as a deploy does."""
        built = self.top / "built"
        built.write_text(BINARY.format(judged=judged or name, status=status))
        built.chmod(0o755)
        release.add_rust(str(self.lib / "releases" / name), str(built))

    def live(self, name):
        release.switch(str(self.lib / "cluster_tools"), str(self.lib / "releases" / name), "r1")

    def run_it(self, *words, **env):
        done = subprocess.run([self.command, *words], capture_output=True, text=True, errors="replace", env={**os.environ, **env})  # fmt: skip
        return done.stdout.strip()

    def tell(self, *words):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = side.main(list(words), self.host)
        return status, (out.getvalue() + err.getvalue()).strip()

    def test_a_program_goes_over_and_back_at_its_next_start(self):
        self.assertEqual(self.run_it("x"), "python first x")
        self.binary("r1")
        self.assertEqual(self.run_it("x"), "python first x", "a binary alone switches nothing")
        self.assertEqual(self.tell("set", "demo"), (0, '{"changed": ["demo: rust"], "held": {}}'))
        self.assertEqual(self.run_it("x", "y z"), "rust demo first x y z")
        self.assertEqual(self.tell("set", "demo"), (0, '{"changed": [], "held": {}}'), "a second deploy")
        self.assertEqual(self.tell("back", "demo", "it counted wrong")[0], 0)
        self.assertEqual(self.run_it("x"), "python first x")
        self.assertEqual(self.tell("status"), (0, "demo: python  held back: it counted wrong"))
        # A deploy does not take a held program over again.
        self.assertEqual(
            self.tell("set", "demo"), (0, '{"changed": [], "held": {"demo": "it counted wrong"}}')
        )
        self.assertEqual(self.run_it("x"), "python first x")
        self.assertEqual(self.tell("again", "demo")[0], 0)
        self.assertEqual(self.run_it("x"), "rust demo first x")
        self.assertEqual(self.tell("set"), (0, '{"changed": ["demo: python"], "held": {}}'))
        self.assertEqual(self.run_it("x"), "python first x")

    def test_a_program_that_runs_all_the_time_is_restarted_onto_its_side(self):
        self.binary("r1")
        self.tell("set", "demo")
        self.tell("back", "demo", "x")
        self.assertFalse(self.log.exists(), "a timer's run ends as it began")
        self.unit(self.top / "systemctl", "simple")
        for words in (("again", "demo"), ("back", "demo", "x"), ("set", "demo"), ("set",)):
            self.assertEqual(self.tell(*words)[0], 0)
        self.assertEqual(self.log.read_text(), "restarted\n" * 3, "again, back, and the last set")

    def test_an_image_without_a_running_systemd_takes_its_list(self):
        """A node image is a chroot: systemctl lists its unit files there and shows no unit."""
        self.binary("r1")
        stand_in = self.top / "systemctl"
        listed = 'case "$*" in *list-unit-files*) echo "demo.service enabled"; exit 0;; esac'
        stand_in.write_text(f"#!/bin/sh\n{listed}\necho 'Running in chroot, ignoring command' >&2\nexit 1\n")
        self.assertEqual(self.tell("set", "demo"), (0, '{"changed": ["demo: rust"], "held": {}}'))
        self.assertEqual(self.run_it("x"), "rust demo first x")

    def test_the_way_back_is_tried_before_a_program_stays_over(self):
        self.binary("r1")
        # A launcher of an older deploy asks no file: it would never go back, nor over.
        old = "import sys\nsys.path.insert(0, %r)\nfrom cluster_tools.demo import main\nmain()\n" % str(
            self.lib
        )
        (self.bin / "older").write_text(f"#!{sys.executable} -I\n{old}")
        (self.bin / "older").chmod(0o755)
        status, said = self.tell("set", "demo")
        self.assertEqual(status, 1)
        self.assertIn("stays on the Python", said)
        self.assertEqual((self.host.files(), self.run_it()), ((set(), {}), "python first"))

    def test_both_sides_are_of_one_release(self):
        with self.assertRaisesRegex(SystemExit, "judged against release r0, not r1"):
            self.binary("r1", judged="r0")
        self.assertEqual(self.tell("set", "demo")[0], 1, "no binary")
        self.binary("r1")
        self.tell("set", "demo")
        # The next release comes without a binary: its Python runs, and with one the Rust again.
        self.release("r2")
        self.live("r2")
        self.assertEqual((self.run_it(), self.tell("status")[1]), ("python first", "demo: python"))
        self.assertIn('cluster_tools_rust{program="demo"} 0', self.host.metrics())
        self.binary("r2")
        self.assertEqual(self.run_it(), "rust demo first")
        self.live("r1")  # a rollback of the package takes both
        self.assertEqual(self.run_it(), "rust demo first")

    def test_only_what_the_binary_has_and_the_host_runs_goes_over(self):
        self.binary("r1")
        # One list serves every host: what this one has no command for is no fault.
        self.assertEqual(self.tell("set", "other"), (0, '{"changed": [], "held": {}}'))
        install(self.bin / "newer", {"module": "cluster_tools.newer"}, self.lib, config_dir=self.top / "etc")
        self.assertEqual(self.tell("set", "newer"), (1, "side.py: newer: not in the binary"))
        self.assertEqual(self.host.files(), (set(), {}))

    def test_the_shadow_reads_the_launcher_and_asks_it_for_the_python(self):
        sys.path.insert(0, str(ROOT / "rust/tools"))
        self.addCleanup(sys.path.remove, str(ROOT / "rust/tools"))
        import shadow

        self.assertEqual(shadow.launched(self.command), ("demo", ["first"], str(self.lib)))
        self.binary("r1")
        self.tell("set", "demo")
        self.assertNotIn("CLUSTER_TOOLS_SIDE", shadow.ENV["rust"])
        done = subprocess.run([self.command], capture_output=True, text=True, errors="replace", env=shadow.ENV["python"])  # fmt: skip
        self.assertEqual(done.stdout, "python first\n", "a program that is live in Rust")

    def test_a_person_chooses_for_themselves(self):
        self.binary("r1")
        self.assertEqual(self.run_it("x", CLUSTER_TOOLS_SIDE="rust"), "rust demo first x")
        self.tell("set", "demo")
        self.assertEqual(self.run_it("x", CLUSTER_TOOLS_SIDE="python"), "python first x")
        self.assertEqual(self.run_it("x", CLUSTER_TOOLS_SIDE="say"), "rust")
        self.tell("back", "demo", "x")
        self.assertEqual(self.run_it("x", CLUSTER_TOOLS_SIDE="say"), "python")

    def test_a_binary_that_does_not_start_leaves_the_python(self):
        self.binary("r1")
        self.tell("set", "demo")
        (self.lib / "releases/r1/cluster-tools").write_bytes(b"\x7fELF of another machine")
        self.assertEqual(self.run_it("x"), "python first x")

    def test_a_unit_that_fails_on_the_rust_alone_goes_back_by_itself(self):
        self.binary("r1", status=134)
        self.tell("set", "demo")
        status, said = self.tell("failed", "demo.service")
        self.assertEqual(status, 0)
        self.assertIn("ran on the Python: it stays there", said)
        self.assertEqual(self.log.read_text(), "reset\npython first\n", "once more, on the Python")
        self.assertEqual(self.host.side("demo"), "python")
        self.assertEqual(self.tell("failed", "demo.service"), (0, "demo.service: not of the Rust"))
        self.assertEqual(self.tell("failed", "sshd.service"), (0, "sshd.service: not of the Rust"))

    def test_a_unit_that_fails_on_both_stays_on_the_rust(self):
        self.release("r3", python=3)
        self.live("r3")
        self.binary("r3", status=3)
        self.tell("set", "demo")
        self.assertIn("fails on the Python too", self.tell("failed", "demo.service")[1])
        self.assertEqual(self.host.side("demo"), "rust")

    def test_what_is_measured(self):
        self.binary("r1")
        self.tell("set", "demo")
        self.assertEqual(self.host.metrics().splitlines(), [
            'cluster_tools_run_seconds{name="demo.service",program="demo",side="python"} 2.5',
            'cluster_tools_run_seconds{name="demo.service",program="demo",side="rust"} 2.5',
            'cluster_tools_rust_held{program="demo"} 0', 'cluster_tools_rust{program="demo"} 1'])  # fmt: skip
        path = self.top / "side.prom"
        self.assertEqual(self.tell("metrics", str(path))[0], 0)
        self.assertEqual(path.read_text(), self.host.metrics())

    def test_the_files_say_who_and_when_and_no_half_is_left(self):
        self.binary("r1")
        self.tell("set", "demo")
        self.tell("back", "demo", "why")
        left = sorted(path.name for path in Path(self.host.sides).iterdir())
        self.assertEqual(left, [".lock", "demo", "demo.held"])
        self.assertEqual(json.loads((Path(self.host.sides) / "demo.held").read_text())["why"], "why")
        self.assertEqual(self.tell("back", "nothing", "x")[0], 1)
        self.assertEqual(self.tell("bogus")[0], 2)


if __name__ == "__main__":
    unittest.main()
