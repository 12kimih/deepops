"""A check cannot act on the host it runs on (tests/lib/host_guard.py), and a test that
needs containers touches only its own (tests/lib/containers.py). Run with a stand-in for
the host's docker that logs: nothing here reaches a real engine."""

import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
import containers  # noqa: E402
import host_guard  # noqa: E402
from repo_scan import tracked  # noqa: E402

# The host's docker: containers "live" (no label) and "mine" (the label in $MINE).
HOST_DOCKER = """#!/bin/sh
echo "$*" >> "$HOST_LOG"
case "$*" in
*inspect*live*) echo ;;
*inspect*mine*) echo "$MINE" ;;
*inspect*) exit 1 ;;
"ps -a --filter"*) printf '%s\n' "$LEFT" ;;
esac
"""


def script(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class Host(unittest.TestCase):
    """A host of the test's own: its "real" commands in host/, stand-ins in fakes/."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        for name in ("host", "fakes", "guard"):
            (self.d / name).mkdir()
        self.log, self.refused = self.d / "host.log", self.d / "refused.log"
        self.log.write_text("")
        script(self.d / "host/docker", HOST_DOCKER)
        script(self.d / "host/systemctl", '#!/bin/sh\necho "systemctl $*" >> "$HOST_LOG"\n')
        env = {"PATH": f"{self.d / 'host'}:/usr/bin:/bin", "HOST_LOG": str(self.log),
               "DEEPOPS_HOST_GUARD_LOG": str(self.refused)}  # fmt: skip
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        for name in (host_guard.MARK, host_guard.REAL_HOST, "DOCKER_HOST", "CONTAINER_HOST"):
            os.environ.pop(name, None)
        containers.engine.cache_clear()
        self.addCleanup(containers.engine.cache_clear)

    def guarded(self):
        return {**os.environ, **host_guard.environment(self.d / "guard")}

    def sh(self, command, env):
        return subprocess.run(
            ["sh", "-c", command], env=env, capture_output=True, text=True, timeout=bounds.CHILD
        )

    def calls(self):
        return self.log.read_text().splitlines()


class Guard(Host):
    @unittest.skipUnless(os.path.realpath("/bin/sh").endswith("dash"), "dash's search of PATH")
    def test_a_stand_in_that_cannot_run_falls_through_to_the_guard_not_the_host(self):
        script(self.d / "fakes/docker", "#!/bin/sh\necho stand-in\n")
        command = "docker rm -f x"
        for env, reached in ((dict(os.environ), ["rm -f x"]), (self.guarded(), [])):
            env = {**env, "PATH": f"{self.d / 'fakes'}:{env['PATH']}"}
            self.log.write_text("")
            self.assertEqual(self.sh(command, env).stdout, "stand-in\n")
            with open(self.d / "fakes/docker", "a"):  # still being written: "Text file busy"
                self.sh(command, env)
            self.assertEqual(self.calls(), reached)
        self.assertIn("docker rm -f x: refused", self.refused.read_text())

    def test_what_acts_is_refused_and_recorded_what_reads_is_not(self):
        env = self.guarded()
        for command in ("docker ps -q", "systemctl stop x.service", "systemctl -H other show x",
                        "systemctl --now enable show", "systemctl daemon-reload", "systemctl -H other"):  # fmt: skip
            with self.subTest(command=command):
                self.assertEqual(self.sh(command, env).returncode, 126)
                self.assertIn(f"{command}: refused", self.refused.read_text())
        self.assertEqual(self.calls(), [])
        # Bare, systemctl lists the units: ansible's systemd_service runs it so once a
        # `show` failed (a busy systemd), and a refusal failed a check now and then.
        for command in ("systemctl show -p Id x", "systemctl --no-pager show x", "systemctl list-units", "systemctl",
                        "systemctl --no-pager"):  # fmt: skip
            self.assertEqual(self.sh(command, env).returncode, 0, command)
        self.assertEqual(len(self.calls()), 5)
        # A stand-in that passes its reads on to the guard is not called back by it.
        script(self.d / "fakes/systemctl", f'#!/bin/sh\nexec {self.d}/guard/systemctl "$@"\n')
        self.sh("systemctl show x", {**env, "PATH": f"{self.d / 'fakes'}:{self.d / 'guard'}:{env['PATH']}"})
        self.assertEqual(len(self.calls()), 6)

    def test_a_full_path_and_an_api_client_find_no_engine(self):
        env = self.guarded()
        self.assertEqual((env["DOCKER_HOST"], env["CONTAINER_HOST"]), (host_guard.NOWHERE,) * 2)
        self.assertFalse(Path(host_guard.NOWHERE.removeprefix("unix://")).exists())

    def test_a_command_the_host_lacks_stays_missing(self):
        with (
            mock.patch.dict(os.environ, {"PATH": str(self.d / "host")}),
            mock.patch.object(host_guard, "SBIN", ()),
        ):
            host_guard.directory(self.d / "guard")
        self.assertEqual(sorted(p.name for p in (self.d / "guard").iterdir()), ["docker", "systemctl"])

    def test_check_sh_and_a_test_run_alone_are_guarded(self):
        self.assertIn("tests/lib/host_guard.py", (ROOT / "scripts/check.sh").read_text())
        (self.d / "test_x.py").write_text(
            "import os, shutil, unittest\nclass T(unittest.TestCase):\n def test(self):\n"
            "  self.assertIn('host-guard-', shutil.which('docker'))\n"
            f"  self.assertEqual(os.environ['DOCKER_HOST'], {host_guard.NOWHERE!r})\n"
        )
        done = subprocess.run([sys.executable, str(ROOT / "tests/lib/strict_unittest.py"), "-q", "test_x"],
                              cwd=self.d, capture_output=True, text=True, timeout=bounds.CHILD)  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stderr)


class Fetch(unittest.TestCase):
    """A pinned image is on the host before its container is asked for."""

    IMAGE = "registry.example/x:1@sha256:" + "a" * 64

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Path(tmp.name) / "images" / ("a" * 64 + ".tar")
        patch = mock.patch.object(containers, "kept", lambda image: self.archive)
        patch.start()
        self.addCleanup(patch.stop)
        containers.fetch.cache_clear()
        self.addCleanup(containers.fetch.cache_clear)
        self.called, self.answers = [], {}

    def call(self, *args, run=None, stderr=None, **kw):
        self.called.append(args[0])
        answer = self.answers.get(args[0], 0)
        if args[0] == "save":
            Path(args[2]).write_text("the image")
        if run is None:
            return subprocess.CompletedProcess(args, answer, "", "")
        # The pull: ANSWER a shell's words.
        return subprocess.Popen(["sh", "-c", str(answer)], stderr=stderr)

    def run_it(self):
        with mock.patch.object(containers, "call", self.call):
            containers.docker("run", "--rm", self.IMAGE, "x", timeout=5)

    def test_one_that_is_there_is_not_pulled(self):
        self.run_it()
        self.assertEqual(self.called, ["image", "run"])

    def test_a_missing_one_is_pulled_in_its_own_time_and_once(self):
        self.answers = {"image": 1, "pull": "exit 0"}
        self.run_it()
        self.run_it()
        self.assertEqual(self.called, ["image", "pull", "save", "run", "run"])

    def test_what_one_host_pulled_another_loads(self):
        old = self.archive.with_name("b" * 64 + ".tar")
        self.answers = {"image": 1, "pull": "exit 0"}
        old.parent.mkdir()
        old.write_text("nobody's")
        os.utime(old, (1000, 1000))
        self.run_it()
        self.assertEqual(sorted(self.archive.parent.iterdir()), [self.archive], "an old one goes")
        # On the next host the image is there once it was loaded and named.
        containers.fetch.cache_clear()
        self.called, asked = [], []
        with mock.patch.object(self, "call", self.call) as call:
            inner = call

            def call_there(*args, **kw):
                asked.append(args)
                done = inner(*args, **kw)
                if args[0] == "image" and len(asked) > 1:
                    done.returncode = 0
                return done

            self.call = call_there
            self.run_it()
        self.assertEqual(self.called, ["image", "load", "tag", "image", "run"])
        self.assertIn(("tag", "sha256:" + "a" * 64, "registry.example/x:1"), asked)

    def test_a_step_waiting_for_one_is_not_past_its_time(self):
        """check.sh ends a step that stands still past its limit, by its .pid file's time."""
        with tempfile.TemporaryDirectory() as tmp:
            step = Path(tmp) / "7.pid"
            step.write_text("1")
            os.utime(step, (1000, 1000))
            self.answers = {"image": 1, "pull": "sleep 0.2"}
            with mock.patch.dict(os.environ, DEEPOPS_HOST_GUARD_LOG=f"{tmp}/7.host"):
                self.run_it()
            self.assertGreater(step.stat().st_mtime, 1000)
        self.assertRegex((ROOT / "scripts/check.sh").read_text(), r"age=.*stat -c %Y \"\$\{file\}\"")

    def test_one_that_does_not_come_is_said_and_no_container_is_run(self):
        for answer, says in (("echo no route >&2; exit 1", "no route"), ("sleep 30", "not in 0 s")):
            containers.fetch.cache_clear()
            self.called, self.answers = [], {"image": 1, "pull": answer}
            seconds = 0 if "sleep" in answer else 9
            with mock.patch.object(containers, "PULL_SECONDS", seconds):
                with self.assertRaisesRegex(containers.NotHere, says):
                    self.run_it()
            self.assertNotIn("run", self.called)


class Containers(Host):
    def setUp(self):
        super().setUp()
        os.environ.update(self.guarded())
        os.environ["MINE"] = containers.LABEL.split("=")[1]

    def docker(self, *args):
        return containers.docker(*args, capture_output=True, text=True, timeout=bounds.CHILD)

    def test_only_what_the_test_started_is_touched(self):
        self.docker("run", "-d", "--rm", "--name", "mine", "img", "sleep", "9")
        self.assertEqual(
            self.calls(),
            [f"run --label {containers.LABEL} --label {containers.PROCESS} -d --rm --name mine img sleep 9"],
        )
        self.docker("stop", "-t", "5", "mine")
        self.assertEqual(self.calls()[-1], "stop -t 5 mine")
        for args in (("stop", "-t", "5", "live"), ("rm", "-f", "mine", "live"), ("kill", "live"),
                     ("exec", "-i", "live", "sh"), ("stop", ""), ("rm", "-f"), ("rm", "-f", "live"), ("rmi", "-f", "live")):  # fmt: skip
            with self.subTest(args=args), self.assertRaises(containers.NotOurs):
                self.docker(*args)
        for args in (("ps", "-q"), ("system", "prune"), ("image", "prune"), ("container", "rm", "live")):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.docker(*args)
        acted = [c for c in self.calls() if "inspect" not in c]
        self.assertEqual(len(acted), 2)

    def test_what_a_gone_process_left_is_removed_and_nothing_else(self):
        maker = containers.PROCESS.split("=")[1]
        boot, pid, start = maker.split(":")
        os.environ["LEFT"] = "\n".join([
            f"live1 {maker}",  # this process's own
            f"dead1 {boot}:{pid}:{int(start) + 1}",  # its PID, another process
            f"dead2 {boot}:999999999:1",  # no such process
            f"dead3 0-old-boot:{pid}:{start}",  # before this boot
        ])  # fmt: skip
        containers.reap()
        acted = [c for c in self.calls() if not c.startswith(("ps ", "network ls "))]
        self.assertEqual(acted, ["rm -f dead1 dead2 dead3"])


class Repository(unittest.TestCase):
    """The tests go through the two modules; each rule is run on a line that breaks it."""

    CALL = re.compile(r"""(?:run|Popen|call|check_output)\(\s*\[\s*["'](?:/usr/bin/)?(?:docker|podman)["']""")
    HOST_PATH = re.compile(r"""PATH["']:\s*f?["'][^"'\n]*/usr/bin""")

    def test_no_test_goes_around_them(self):
        files = [str(p.relative_to(ROOT)) for p in tracked("tests/**/*.py", "scripts/validation/tests/*.py")]
        self.assertGreater(len(files), 200)
        me = str(Path(__file__).resolve().relative_to(ROOT))
        for rule, why in ((self.CALL, "run containers through tests/lib/containers.py"),
                          (self.HOST_PATH, 'use host_guard.path("/usr/bin:/bin")')):  # fmt: skip
            found = [f for f in files if f != me and rule.search((ROOT / f).read_text())]
            self.assertEqual(found, [], why)
        self.assertRegex('subprocess.run(\n ["docker", "ps"])', self.CALL)
        self.assertRegex('env = {"PATH": f"{fakes}:/usr/bin:/bin"}', self.HOST_PATH)


if __name__ == "__main__":
    unittest.main()
