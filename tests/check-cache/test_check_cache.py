"""scripts/deepops/check_cache.py: scripts/check.sh does not run a step again whose
inputs are what they were when it passed. Every commit hook and push ran all of its
thousand steps, about 13,000 CPU-seconds, whatever the commit changed (2026-12-15).

The tracer's log is read as strace writes it (Parse), and steps run under strace itself
in a throwaway git tree (Steps): what they read, changed, met absent or listed, and what
only a run may keep. This suite runs under no tracer of check.sh's (check_cache.UNCACHED):
a traced process cannot be traced again."""

import concurrent.futures
import datetime
import errno
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import own_inputs  # noqa: E402

cc = in_tree.load("scripts/deepops/check_cache.py")
SCRIPT = ROOT / "scripts/deepops/check_cache.py"
CHECK = (ROOT / "scripts/check.sh").read_text()


def parsed(text):
    return cc.parse(text.splitlines(keepends=True))


class Parse(unittest.TestCase):
    def test_a_call_split_by_another_process_is_joined(self):
        t = parsed(
            '10 openat(AT_FDCWD</w>, "a.txt", O_RDONLY <unfinished ...>\n'
            '11 newfstatat(AT_FDCWD</w>, "/etc/x", 0x7f, 0) = -1 ENOENT (No such file or directory)\n'
            "10 <... openat resumed>) = 3</w/a.txt>\n"
        )
        self.assertEqual(t.first, {"/w/a.txt": "ok", "/etc/x": "absent"})
        self.assertIn("/w/a.txt", t.read)
        self.assertEqual(t.problems, [])

    def test_a_relative_path_is_read_from_the_working_directory_a_child_inherits(self):
        t = parsed(
            '10 openat(AT_FDCWD</w>, "/x", O_RDONLY) = 3</x>\n'
            "10 vfork( <unfinished ...>\n"
            '11 access("rel/file", R_OK)     = 0\n'
            "10 <... vfork resumed>) = 11\n"
            '11 chdir("sub")                 = 0\n'
            '11 stat("f", 0x7f)              = -1 ENOENT (No such file or directory)\n'
        )
        self.assertEqual(t.first.get("/w/rel/file"), "ok")
        self.assertEqual(t.first.get("/w/sub/f"), "absent")
        self.assertEqual(t.problems, [])

    def test_where_a_program_began_is_known_though_its_start_is_logged_first(self):
        """strace may log a child's execve before the clone that made it returns: a git
        listing was then asked from nowhere known, and counted every name."""
        trace = parsed(
            "7 clone(child_stack=NULL, flags=SIGCHLD <unfinished ...>\n"
            '8 execve("/usr/bin/git", ["git", "-C", "/t/d", "rev-parse"], 0x7f /* 9 vars */) = 0\n'
            "7 <... clone resumed>) = 8\n"
            '8 openat(AT_FDCWD</t>, "/etc/ld.so.cache", O_RDONLY|O_CLOEXEC) = 3</etc/ld.so.cache>\n'
            '8 chdir("/t/d") = 0\n'
            '8 openat(AT_FDCWD</t/d>, "/t/.git/HEAD", O_RDONLY) = 3</t/.git/HEAD>\n'
        )
        self.assertEqual(trace.readers["/t/.git/HEAD"], {(("git", "-C", "/t/d", "rev-parse"), "/t")})

    def test_a_relative_path_from_nowhere_known_is_a_problem(self):
        t = parsed('12 stat("f", 0x7f) = 0\n')
        self.assertTrue(any("does not show" in p for p in t.problems), t.problems)

    def test_made_written_listed_and_read_then_written(self):
        t = parsed(
            '10 openat(AT_FDCWD</w>, "new", O_RDWR|O_CREAT|O_EXCL|O_CLOEXEC, 0600) = 3</w/new>\n'
            '10 openat(AT_FDCWD</w>, "old", O_RDONLY) = 3</w/old>\n'
            '10 openat(AT_FDCWD</w>, "old", O_WRONLY|O_TRUNC) = 3</w/old>\n'
            '10 mkdir("/w/d", 0777) = -1 EEXIST (File exists)\n'
            "10 getdents64(3</w/d>, 0x5 /* 4 entries */, 32768) = 112\n"
            '10 renameat2(AT_FDCWD</w>, "a", AT_FDCWD</w>, "b", RENAME_NOREPLACE) = 0\n'
        )
        self.assertEqual(t.first["/w/new"], "made")
        self.assertEqual(t.first["/w/old"], "ok")
        self.assertIn("/w/old", t.read)
        self.assertIn("/w/old", t.written)
        self.assertEqual(t.first["/w/d"], "ok")
        self.assertEqual(t.listed, {"/w/d"})
        self.assertIn("/w/a", t.written)
        self.assertIn("/w/b", t.written)

    def test_sockets_and_the_ports_it_bound(self):
        t = parsed(
            '10 bind(3<socket:[1]>, {sa_family=AF_INET, sin_port=htons(8080), sin_addr=inet_addr("127.0.0.1")}, 16) = 0\n'
            '10 connect(4<socket:[2]>, {sa_family=AF_UNIX, sun_path="/run/x.sock"}, 110) = 0\n'
            "10 connect(5<socket:[3]>, {sa_family=AF_INET6, sin6_port=htons(443), sin6_flowinfo=htonl(0), "
            'inet_pton(AF_INET6, "2001:db8::1", &sin6_addr), sin6_scope_id=0}, 28) = -1 ENETUNREACH (Network is unreachable)\n'
        )
        self.assertEqual(t.ports, {8080})
        self.assertEqual(t.reached[0][:2], ("unix", "/run/x.sock"))
        self.assertEqual(t.reached[1][:3], ("tcp", "2001:db8::1", 443))

    def test_escapes_and_padding(self):
        t = parsed('10 stat("/w/a\\"b\\303\\251", 0x7f)    = 0\n')
        self.assertIn('/w/a"bé', t.first)


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


TRACER = cc.tracer()


class Services(unittest.TestCase):
    """What a step asked of the host's own services: asked again when its pass is judged."""

    def places(self, tmp):
        git(tmp, "init", "-q")
        for rel in ("a/one", "a/two", "b"):
            (Path(tmp) / rel).parent.mkdir(exist_ok=True)
            if not (Path(tmp) / rel).exists():
                (Path(tmp) / rel).write_text("x")
        git(tmp, "add", "-A")
        return cc.Places.of(tmp, f"{tmp}/logs")

    def test_a_unit_by_what_a_step_tells_it_by_and_a_container_by_its_images_digest(self):
        pinned = "registry.example/x:1@sha256:" + "a" * 64
        with tempfile.TemporaryDirectory() as tmp:
            places = self.places(tmp)

            def asked(*argv):
                found = cc.service_questions(argv, places, lambda path: path.startswith("/run/made/"))
                return (
                    found if found is None else [(k, r if k == "T" else json.loads(r)) for k, r, _ in found]
                )

            engine = ("S", ["docker", "docker"])
            for argv, questions in (
                (["systemctl", "show", "a.service"], [("S", ["unit", "systemctl", "a.service"])]),
                (["systemctl", "is-active", "--quiet", "a", "b"], [("S", ["unit", "systemctl", "a"]), ("S", ["unit", "systemctl", "b"])]),
                (["systemctl", "restart", "a.service"], None),
                (["systemctl", "show"], None),
                (["systemctl", "list-unit-files", "--type=service"],
                 [("S", ["ask", ["systemctl", "list-unit-files", "--type=service"]])]),
                (["systemctl", "list-units"], None),
                (["systemctl", "show", "-H", "other", "a"], None),
                (["docker", "run", "--rm", pinned, "x"], [engine]),
                (["docker", "run", "--rm", "registry.example/x:1", "x"], None),
                (["docker", "run", "--mount", f"type=bind,src={tmp}/a,dst=/a", pinned], [engine, ("T", "a")]),
                (["docker", "run", "--mount", f"type=bind,src={tmp}/logs/x,dst=/a", pinned], [engine]),
                (["docker", "run", "--mount", "type=bind,src=/etc,dst=/a", pinned], None),
                (["docker", "run", "--env-file", "/etc/x", pinned], None),
                (["docker", "run", "--mount", "type=bind,src=/run/made/x,dst=/a", pinned], [engine]),
                (["docker", "stop", "mine"], [engine]),
                (["docker", "image", "inspect", pinned], [engine]),
                (["docker", "pull", "--quiet", pinned], [engine]),
                (["docker", "pull", "registry.example/x:1"], None),
                (["docker", "load", "--input", "/x.tar"], [engine]),
                (["docker", "images"], None),
                (["docker", "run", pinned, "..."], None),
                (["python3", "x.py"], None),
            ):  # fmt: skip
                self.assertEqual(asked(*argv), questions, argv)

    def test_a_service_is_asked_past_the_guard_the_steps_run_under(self):
        """check.sh names a daemon that is nowhere: every answer was none, no pass kept."""
        with tempfile.TemporaryDirectory() as tmp:
            engine = Path(tmp) / "docker"
            engine.write_text('#!/bin/sh\necho "at ${DOCKER_HOST-its default}"\n')
            engine.chmod(0o755)
            answers = []
            for given in ({"DOCKER_HOST": "unix:///nowhere", "DEEPOPS_REAL_DOCKER_HOST": ""}, {},
                          {"DOCKER_HOST": "unix:///nowhere", "DEEPOPS_REAL_DOCKER_HOST": "unix:///real"}):  # fmt: skip
                with unittest.mock.patch.dict(os.environ, given):
                    if not given:
                        os.environ.pop("DOCKER_HOST", None)
                        os.environ.pop("DEEPOPS_REAL_DOCKER_HOST", None)
                    answers.append(cc._service("docker", str(engine)))
            self.assertEqual(answers[0], answers[1])
            self.assertNotEqual(answers[0], answers[2])

    def test_all_in_a_directory_a_container_was_given_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = self.places(tmp).state("T", "a", "t")
            (Path(tmp) / "b").write_text("another")
            self.assertEqual(self.places(tmp).state("T", "a", "t"), first)
            (Path(tmp) / "a" / "two").write_text("another")
            self.assertNotEqual(self.places(tmp).state("T", "a", "t"), first)

    def test_a_port_nobody_listens_at_is_closed_until_somebody_does(self):
        for kind, name in ((socket.SOCK_STREAM, "tcp"), (socket.SOCK_DGRAM, "udp")):
            with socket.socket(socket.AF_INET, kind) as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
                if name == "tcp":
                    s.listen()
                self.assertEqual(cc._port(name, "127.0.0.1", port), "open")
            self.assertEqual(cc._port(name, "127.0.0.1", port), "closed")

    def test_a_socket_named_through_its_directorys_descriptor(self):
        trace = parsed(
            '10 openat(AT_FDCWD</w>, "/tmp/a", O_RDONLY|O_PATH|O_DIRECTORY) = 5</tmp/a>\n'
            '10 connect(4<socket:[1]>, {sa_family=AF_UNIX, sun_path="/proc/self/fd/5/s"}, 110) = 0\n'
        )
        self.assertEqual(trace.reached[0][1], "/tmp/a/s")
        trace = parsed(
            '10 openat(AT_FDCWD</w>, "/tmp/a/s", O_RDONLY|O_PATH|O_CLOEXEC) = 5</tmp/a/s>\n'
            '10 connect(4<socket:[1]>, {sa_family=AF_UNIX, sun_path="/proc/self/fd/5"}, 110) = 0\n'
        )
        self.assertEqual(trace.reached[0][1], "/tmp/a/s")

    def test_a_thread_asks_for_its_program(self):
        """docker connects from a thread of its own: no question of it was known."""
        trace = parsed(
            '10 execve("/usr/bin/docker", ["docker", "version"], 0x7f /* 9 vars */) = 0\n'
            "10 clone(child_stack=0x1, flags=CLONE_VM|CLONE_THREAD) = 11\n"
            '11 connect(4<socket:[1]>, {sa_family=AF_UNIX, sun_path="/var/run/docker.sock"}, 23) = 0\n'
        )
        self.assertEqual(trace.reached[0][-1], ("docker", "version"))

    def test_a_datagram_socket_connected_to_no_host_reads_the_routes_alone(self):
        trace = parsed(
            "10 socket(AF_INET, SOCK_DGRAM|SOCK_CLOEXEC, IPPROTO_IP) = 4<socket:[1]>\n"
            '10 connect(4<socket:[1]>, {sa_family=AF_INET, sin_port=htons(22), sin_addr=inet_addr("0.0.0.0")}, 16) = 0\n'
            '10 connect(4<socket:[1]>, {sa_family=AF_INET, sin_port=htons(53), sin_addr=inet_addr("192.0.2.1")}, 16) = 0\n'
        )
        self.assertEqual(
            (trace.routed, [r[:3] for r in trace.reached]), ({"AF_INET"}, [("udp", "192.0.2.1", 53)])
        )

    def test_a_pipe_opened_by_its_descriptor_is_no_file(self):
        trace = parsed('10 openat(AT_FDCWD</w>, "/dev/fd/63", O_RDONLY) = 3<pipe:[615759862]>\n')
        self.assertEqual(set(trace.first), {"/dev/fd/63"})

    def test_a_process_that_outlives_the_step_says_nothing_more(self):
        self.assertEqual(parsed("10 ???( <detached ...>\n").problems, [])


@unittest.skipUnless(TRACER, "no strace here that can trace (or this already runs under one)")
class Steps(unittest.TestCase):
    """Steps in a throwaway tree, planned, run under strace and recorded as check.sh does,
    judged by what is under the case's own directory alone (own_inputs.py)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="check-cache-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.tree = self.tmp / "tree"
        self.tree.mkdir()
        git(self.tree, "init", "-q")
        (self.tree / "a.txt").write_text("a\n")
        (self.tree / "d").mkdir()
        (self.tree / "d" / "b.txt").write_text("b\n")
        git(self.tree, "add", "-A")
        self.outside = self.tmp / "outside.txt"
        self.outside.write_text("outside\n")
        os.utime(self.outside, (1000, 1000))  # long before the steps (one changed while it ran is not kept)
        self.runs = 0
        self.env = {**os.environ, "DEEPOPS_SCRATCH_ROOT": str(self.tmp / "scratch")}
        for name in (
            "DEEPOPS_CONFIG_DIR",
            "UV_PROJECT_ENVIRONMENT",
            "DEEPOPS_CHECK_CACHE",
        ):  # the check's own, in a hook
            self.env.pop(name, None)
        patch = unittest.mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        blind = own_inputs.only_under(cc, self.tmp)
        blind.start()
        self.addCleanup(blind.stop)

    def plan(self, command, name="step", now=None):
        """The word the cache has for COMMAND now, and the run's state directory."""
        self.runs += 1
        state = self.tmp / f"logs{self.runs}" / "cache"
        word = cc.plan(state, [(name, command)], tree=self.tree, now=now)[0]
        return word, state

    def run_step(self, command, name="step", keep=True):
        """Plan COMMAND, run it under the tracer when planned so, and record a pass.
        (the word planned, the problems recording met)"""
        word, state = self.plan(command, name)
        if word != "trace":
            return word, []
        trace = state.parent / "0.trace"
        time.sleep(0.03)  # past the kernel's tick: what the case made was there before (_changed_at)
        began = time.time()
        done = subprocess.run([*TRACER, str(trace), "bash", "-c", command], cwd=self.tree, env=self.env,
                              capture_output=True, text=True)  # fmt: skip
        self.log = done.stdout
        (state.parent / "0").write_text(done.stdout)
        if done.returncode != 0 or not keep:
            return word, None
        problems = cc.record(state, 0, trace, f"{began:.6f}", state.parent / "0")
        cc.publish(state)
        return word, problems

    def assertKept(self, command, name="step"):
        word, problems = self.run_step(command, name)
        self.assertEqual((word, problems), ("trace", []))
        self.assertEqual(self.plan(command, name)[0], "cached")

    def test_unchanged_inputs_are_cached_and_a_changed_file_runs_again(self):
        self.assertKept("cat a.txt d/b.txt")
        (self.tree / "d" / "b.txt").write_text("changed\n")  # in the worktree only
        self.assertEqual(self.plan("cat a.txt d/b.txt")[0], "trace")
        git(self.tree, "add", "-A")  # and in the index
        self.assertEqual(self.plan("cat a.txt d/b.txt")[0], "trace")
        self.assertKept("cat a.txt d/b.txt")

    def test_another_file_or_another_command_is_no_input(self):
        self.assertKept("cat a.txt")
        (self.tree / "d" / "b.txt").write_text("changed\n")
        git(self.tree, "add", "-A")
        self.assertEqual(self.plan("cat a.txt")[0], "cached")
        self.assertEqual(self.plan("cat  a.txt")[0], "trace")

    def test_a_new_file_in_a_listed_directory_runs_it_again(self):
        self.assertKept("ls d")
        (self.tree / "d" / "c.txt").write_text("c\n")  # untracked
        self.assertEqual(self.plan("ls d")[0], "trace")
        git(self.tree, "add", "-A")
        self.assertEqual(self.plan("ls d")[0], "trace")

    def test_a_file_looked_up_absent_that_now_exists_runs_it_again(self):
        self.assertKept("test -e maybe.txt || echo none")
        (self.tree / "maybe.txt").write_text("here\n")
        self.assertEqual(self.plan("test -e maybe.txt || echo none")[0], "trace")

    def test_a_directory_outside_the_tree_is_listed_by_its_names(self):
        # A file of /etc written anew (a rename over it) moves the directory's time and no name.
        d = self.tmp / "etc"
        d.mkdir()
        (d / "conf").write_text("x")
        os.utime(d, (1000, 1000))
        self.assertKept(f"ls {d}")
        os.utime(d, (2000, 2000))
        self.assertEqual(self.plan(f"ls {d}")[0], "cached")
        # A file in it written anew beside the old one while another step ran: the names
        # are those of the run's beginning, which the first pass made known.
        os.utime(d)
        self.assertKept(f"ls {d} | cat")
        # A name that came meanwhile: what the step saw is not known.
        ls = shutil.which("ls")
        with unittest.mock.patch.object(
            cc, "parse", lambda f, real=cc.parse: ((d / "new").touch(), real(f))[1]
        ):
            self.assertIn("etc changed while it ran", self.run_step(f"{ls} {d}")[1][0])
        (d / "more").write_text("x")
        self.assertEqual(self.plan(f"ls {d}")[0], "trace")

    def test_a_name_looked_up_reads_the_hosts_routes(self):
        ask = ("python3 -c \"import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); "
               "s.connect(('192.0.2.1', 0)); s.close()\" || true")  # fmt: skip
        with unittest.mock.patch.dict(cc.ROUTES, AF_INET=str(self.tmp / "routes")):
            local = "|-- {}\n              /32 host LOCAL\n"
            (self.tmp / "routes").write_text(local.format("127.0.0.1") + local.format("192.0.2.5"))
            self.assertKept(ask)
            (self.tmp / "routes").write_text(local.format("127.0.0.1") + local.format("192.0.2.6"))
            self.assertEqual(self.plan(ask)[0], "cached", "another host's address orders names alike")
            (self.tmp / "routes").write_text(local.format("127.0.0.1"))
            self.assertEqual(self.plan(ask)[0], "trace")
        self.assertTrue(cc._content(cc.ROUTES["AF_INET"], "s").startswith("c:"), "the kernel shows them")

    def test_a_file_outside_the_tree_that_changed_runs_it_again(self):
        """By content: another host has the same file under another inode and time."""
        command = f"cat {self.outside}"
        self.assertKept(command)
        text = self.outside.read_text()
        self.outside.unlink()
        self.outside.write_text(text)
        self.assertEqual(self.plan(command)[0], "cached")
        self.outside.write_text("0utside\n")
        self.assertEqual(self.plan(command)[0], "trace", "the same size")
        self.outside.write_text(text)
        self.assertEqual(self.plan(command)[0], "cached")
        self.outside.chmod(0o600)
        self.assertEqual(self.plan(command)[0], "trace", "another mode")

    def test_a_file_on_shared_storage_is_judged_without_reading_it(self):
        st = os.stat(self.outside)
        with unittest.mock.patch.object(cc.digests(), "shared", {st.st_dev}):
            state = cc._meta(str(self.outside))
            self.assertIn(f":{st.st_mtime_ns}:{st.st_ino}", state)
            os.utime(self.outside, (2000, 2000))
            self.assertNotEqual(cc._meta(str(self.outside)), state)

    def test_a_file_this_account_cannot_read_counts_by_its_being_there(self):
        with unittest.mock.patch.object(cc.Digests, "of", lambda *_: ""):  # as open() refused it
            first = cc._meta(str(self.outside))
            self.outside.write_text("longer than it was\n")
            self.assertEqual(cc._meta(str(self.outside)), first)
            self.outside.write_text("")
            self.assertNotEqual(cc._meta(str(self.outside)), first)

    def test_what_a_program_says_of_the_host_is_an_input(self):
        """hostname(1), uname -n and ip(8) ask the kernel, and open no file that says it."""
        for argv, files in ((["uname", "-n"], [cc.NAME]), (["uname", "-s"], []), (["/bin/hostname"], [cc.NAME]),
                            (["ip", "addr"], list(cc.ROUTES.values())), (["ls", "-n"], []),
                            (["/usr/sbin/ip", "link"], [])):  # fmt: skip
            words = ", ".join(f'"{a}"' for a in argv)
            trace = parsed(f'10 execve("/usr/bin/x", [{words}], 0x7f /* 9 vars */) = 0\n')
            self.assertEqual(sorted(set(trace.first) - {"/usr/bin/x"}), sorted(files), argv)

    def test_a_failed_step_is_never_kept(self):
        # check.sh's own runner, as the step runner tests run it (tests/check-limits).
        run_one = re.search(r"^run_one\(\) \{\n.*?^\}$", CHECK, re.S | re.M).group(0)
        (self.tree / "scripts").symlink_to(ROOT / "scripts")  # what run_one runs to record
        python = self.tmp / "python"  # its record judged as this case's are (own_inputs.py)
        python.write_text(f'#!/bin/sh\nexec {sys.executable} {own_inputs.__file__} {self.tmp} "$@"\n')
        python.chmod(0o755)
        for command, kept in (("cat a.txt; exit 1", "trace"), ("cat a.txt", "cached")):
            _, state = self.plan(command)
            logs = state.parent
            script = (f"set -euo pipefail; cd {self.tree}; logs={logs}; python={python}; names=(step)\n"
                      f'commands=("$1"); cache_mode=(trace); tracer=("${{@:2}}")\n{run_one}\n'
                      "run_one 0")  # fmt: skip
            subprocess.run(
                ["bash", "-c", script, "_", command, *TRACER], check=True, capture_output=True, env=self.env
            )
            if (state / "entries").exists():
                cc.publish(state)
            self.assertEqual(self.plan(command)[0], kept, command)
            self.assertFalse((logs / "0.trace").exists())

    def test_a_hooks_tree_with_a_link_for_its_submodule_and_a_changed_mode(self):
        # The commit hook's tree (scripts/deepops/export-tree.sh) has a link to the
        # clone's submodule where the index has a gitlink.
        git(self.tree, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},sub")
        (self.tree / "sub").symlink_to(self.tmp)
        self.assertKept("cat a.txt; ls sub >/dev/null")
        (self.tree / "a.txt").chmod(0o755)  # the same blob, another mode
        self.assertEqual(self.plan("cat a.txt; ls sub >/dev/null")[0], "trace")

    def why(self, command, name="step", now=None):
        """What plan says of COMMAND, of the step and in the one line."""
        said = io.StringIO()
        self.runs += 1
        state = self.tmp / f"logs{self.runs}" / "cache"
        cc.plan(state, [(name, command)], tree=self.tree, now=now, why=said)
        line = (state / "why").read_text() if (state / "why").exists() else ""
        return said.getvalue().strip(), line.strip()

    def test_it_says_why_a_step_has_no_pass_to_take(self):
        """A check that ran everything said nothing: which of a variable, a config a commit
        further or another tree it was had to be guessed (2026-12-26)."""
        command = f"cat a.txt {self.outside} no-such; ls d; true"
        self.assertEqual(self.why(command)[0], "step: no pass of it yet")
        self.assertKept(command)
        self.assertEqual(self.why(command), ("", ""))
        (self.tree / "a.txt").write_text("changed\n")
        each, line = self.why(command)
        self.assertEqual(each, "step: a.txt")
        self.assertRegex(line, r"^Not taken from the store \(1 steps\).*: 1 a\.txt$")
        git(self.tree, "checkout", "--", "a.txt")
        self.outside.write_text("changed\n")
        self.assertEqual(self.why(command)[0], f"step: {self.outside}")
        (self.tree / "no-such").write_text("")
        self.assertEqual(self.why(command)[0], f"step: {self.outside} and 1 more")
        (self.tree / "no-such").unlink()
        self.outside.write_text("outside\n")
        with unittest.mock.patch.dict(os.environ, LANG="tlh", DEEPOPS_X="1"):
            self.assertEqual(self.why(command)[0], "step: another DEEPOPS_X, LANG")
        self.assertEqual(self.why(command + " "), ("step: another command", unittest.mock.ANY))
        tomorrow = time.time() + 86400
        self.assertEqual(self.why(command, now=tomorrow)[0], "step: its pass is of another day")
        with unittest.mock.patch.object(cc, "runner_key", lambda places: ["another"]):
            self.assertIn("another check.sh", self.why(command)[0])
        with unittest.mock.patch.object(cc, "host_key", lambda: ["another"]):
            self.assertEqual(self.why(command)[0], "step: another kernel")
        with unittest.mock.patch.dict(os.environ, DEEPOPS_X="hunter2"):
            self.assertKept(command)
        store = b"".join(p.read_bytes() for p in cc.store_dir(self.tree).glob("v*/*.pack"))
        self.assertNotIn(
            b"hunter2",
            store
            + b"".join(
                map(zlib.decompress, [p.read_bytes() for p in cc.store_dir(self.tree).glob("v*/*.pack")])
            ),
        )

    def test_every_kind_of_input_runs_it_again_and_back_as_it_was_it_is_taken(self):
        """The rule the cache stands on, a kind at a time: changed, the step is not skipped;
        as it was, its pass is good again; and the reason said is that input."""
        host = self.tmp / "etc"
        tool, link = host / "bin" / "tool", host / "current"
        tool.parent.mkdir(parents=True)
        tool.write_text("#!/bin/sh\necho 1.0\n")
        tool.chmod(0o755)
        (host / "conf").write_text("a\n")
        link.symlink_to("conf")
        command = f"cat a.txt {link}; {tool}; ls d {host}; [ -e {host}/absent ]; [ -e d/none ]; git ls-files d; true"
        self.assertKept(command)

        def rewritten(path, text):
            before = path.read_text()
            return lambda: path.write_text(text), lambda: path.write_text(before)

        def there(path):
            return lambda: path.write_text("x"), path.unlink

        def relinked():
            link.unlink()
            link.symlink_to("bin/tool")

        def linked_back():
            link.unlink()
            link.symlink_to("conf")

        for what, (change, back), says in (
            ("a file of the tree", rewritten(self.tree / "a.txt", "b\n"), "a.txt"),
            ("its mode", (lambda: (self.tree / "a.txt").chmod(0o755), lambda: (self.tree / "a.txt").chmod(0o644)), "a.txt"),
            ("a name in a directory of the tree", there(self.tree / "d" / "new"), "d"),
            ("a file of the tree that was not there", there(self.tree / "d" / "none"), "d"),
            ("a file of the host", rewritten(host / "conf", "b\n"), "etc/"),
            ("its owner's right to it", (lambda: (host / "conf").chmod(0o600), lambda: (host / "conf").chmod(0o644)), "etc/"),
            ("where a link leads", (relinked, linked_back), "etc/current"),
            ("a tool of another version", rewritten(tool, "#!/bin/sh\necho 1.1\n"), "bin/tool"),
            ("a name in a directory of the host", there(host / "new"), "etc"),
            ("a file of the host that was not there", there(host / "absent"), "etc"),
        ):  # fmt: skip
            with self.subTest(what=what):
                change()
                self.assertEqual(self.plan(command)[0], "trace")
                self.assertIn(says, self.why(command)[0])
                back()
                self.assertEqual(self.plan(command)[0], "cached", "as it was")

    def test_a_file_looked_at_and_not_opened_counts_by_its_being_there(self):
        """A deploy that wrote /etc/hosts ran the two hundred tests again that look at each
        name in /etc for the distribution's release; so did one role's edit every scanner."""
        other = self.tree / "d" / "b.txt"
        command = f"[ -f a.txt ] && test -x d/b.txt; ls -d {self.outside}; [ -e {self.outside} ]; cat d/b.txt"
        self.assertKept(command)
        (self.tree / "a.txt").write_text("other words\n")
        self.outside.write_text("other words, and more of them\n")
        self.assertEqual(self.plan(command)[0], "cached", "neither was opened")
        other.write_text("other words\n")
        self.assertEqual(self.plan(command)[0], "trace", "it read this one")
        other.write_text("b\n")
        for change, back in (
            (lambda: (self.tree / "a.txt").unlink(), lambda: (self.tree / "a.txt").write_text("a\n")),
            (lambda: self.outside.chmod(0o600), lambda: self.outside.chmod(0o644)),
            (lambda: self.outside.write_text(""), lambda: self.outside.write_text("x")),
        ):
            change()
            self.assertEqual(self.plan(command)[0], "trace")
            back()
            self.assertEqual(self.plan(command)[0], "cached")

    def test_a_look_that_is_a_reading_counts_the_content(self):
        """By a link or another name of the step's own, by its bytecode's times."""
        module = self.tree / "mod.py"
        module.write_text("x = 1\n")
        (self.tree / "n.txt").write_text("1\n")
        script = self.outside.with_name("script")
        script.write_text("#!/bin/sh\necho 1\n")
        script.chmod(0o755)
        own = self.tmp / "own"
        for command, path in (
            ("test -f mod.py", module),
            (f"mkdir {own}; ln -s {self.outside} {own}/link; cat {own}/link; rm -r {own}", self.outside),
            (f"mkdir {own}; ln n.txt {own}/hard; cat {own}/hard; rm -r {own}", self.tree / "n.txt"),
            (f"mkdir {own}; ln -s {script} {own}/run; {own}/run; rm -r {own}", script),
        ):
            with self.subTest(command=command):
                self.assertKept(command, name=command)
                before = path.read_text()
                path.write_text(before.replace("1", "2").replace("outside", "0utside"))
                self.assertEqual(self.plan(command, name=command)[0], "trace")
                path.write_text(before)
                self.assertEqual(self.plan(command, name=command)[0], "cached")

    def test_a_module_is_an_input_by_the_name_it_was_asked_for(self):
        """One more tool beside the others ran every step that imports one of them."""
        tools = self.tree / "tools"
        tools.mkdir()
        by_name = self.tree / "scripts/deepops/by_name/sitecustomize.py"
        by_name.parent.mkdir(parents=True)
        shutil.copy(ROOT / "scripts/deepops/by_name/sitecustomize.py", by_name)
        (tools / "one.py").write_text(
            "import json\ntry:\n    import two\nexcept ImportError:\n    print('no two')\n"
        )
        git(self.tree, "add", "-A")
        code = "import sys; sys.path.insert(0, 'tools'); import one"
        given = f'PYTHONPATH=scripts/deepops/by_name PYTHONDONTWRITEBYTECODE=1 {sys.executable} -c "{code}"'
        lists = f"{given[:-1]}; import os; os.listdir('tools')\""
        # As Ansible does at its start: each directory of the path is looked through for it.
        version = "import importlib.metadata as m; list(m.entry_points()); m.version('PyYAML')"
        finds = given.replace(code, f"import sys; sys.path.insert(0, 'tools'); {version}; import one")
        for command in (given, lists, finds):
            self.assertKept(command)
        (tools / "three.py").write_text("")
        (tools / "tool.sh").write_text("")
        self.assertEqual(self.plan(given)[0], "cached", "nobody asked for it")
        self.assertEqual(self.plan(finds)[0], "cached", "nor for a package of its name")
        self.assertEqual(self.plan(lists)[0], "trace", "it listed the directory for itself")
        for name in ("two.py", "json.py"):
            (tools / name).write_text("")
            self.assertEqual(self.plan(given)[0], "trace", f"{name}: a name it asked for")
            self.assertEqual(self.plan(finds)[0], "trace", f"{name}: and here")
            (tools / name).unlink()
            self.assertEqual(self.plan(given)[0], "cached")
        (tools / "x.dist-info").mkdir()
        (tools / "x.dist-info" / "METADATA").write_text("Name: x\n")
        self.assertEqual(
            [self.plan(c)[0] for c in (given, finds)], ["cached", "trace"], "a package's metadata"
        )
        shutil.rmtree(tools / "x.dist-info")
        (tools / "two").mkdir()
        (tools / "two" / "__init__.py").write_text("")
        self.assertEqual(self.plan(given)[0], "trace", "a package of that name")

    def test_an_archives_code_is_compiled_once_and_is_the_sources(self):
        """Each Ansible module a test ran compiled the library it brings along again."""
        archive, caches = self.tmp / "a.zip", self.tmp / "caches"
        env = {
            **os.environ, "PYTHONPATH": str(ROOT / "scripts/deepops/by_name"), "XDG_CACHE_HOME": str(caches),
        }  # fmt: skip

        def run(text, name="a.zip"):
            path = archive.with_name(name)
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("inside.py", text)
            code = f"import sys; sys.path.insert(0, {str(path)!r}); import inside; inside.f()"
            return subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)

        def kept():
            return {p: p.stat().st_mtime_ns for p in caches.rglob("*") if p.is_file()}

        said = "def f():\n    print('one')\n"
        self.assertEqual(run(said).stdout, "one\n")
        first = kept()
        self.assertEqual(len(first), 1)
        self.assertEqual(run(said).stdout, "one\n")
        self.assertEqual(kept(), first, "not compiled again")
        self.assertEqual(run(said.replace("one", "two")).stdout, "two\n", "another source is another code")
        fault = "def f():\n    raise ValueError('here')\n"
        run(fault)
        self.assertIn(
            'other.zip/inside.py", line 2', run(fault, "other.zip").stderr, "its place is said right"
        )
        for path in kept():
            path.write_bytes(path.read_bytes()[:-9])
        self.assertEqual(run(said).stdout, "one\n", "code cut short is compiled again")
        env.pop("XDG_CACHE_HOME")
        before = kept()
        self.assertEqual(run(said + "# more\n").stdout, "one\n")
        self.assertEqual(kept(), before)

    def test_a_question_to_git_counts_by_its_answer(self):
        """Forty steps ran again at every commit, whatever it touched: they had asked git
        something, and HEAD and the index counted whole."""
        commit = ("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm")
        for path in ("a.txt", "d/b.txt"):  # older than the index, or git reads them to be sure
            os.utime(self.tree / path, (1e9, 1e9))
        git(self.tree, "add", "-A")
        git(self.tree, *commit, "one")
        git(self.tree, "branch", "base")
        asks = {
            "git ls-files -s -- d": "d/b.txt",
            "git diff --stat base HEAD -- d": "d/b.txt",
            f"git -C {self.tree} merge-base HEAD base": None,
            "git diff-files --name-only -- d; cd d && git status --porcelain -- .": None,
            "git rev-parse HEAD": "a.txt",
        }
        for command in asks:
            self.assertKept(command, name=command)
        (self.tree / "new.txt").write_text("x")
        git(self.tree, "add", "-A")
        git(self.tree, *commit, "two")
        for command in asks:
            word = "trace" if "rev-parse" in command else "cached"
            self.assertEqual(self.plan(command, name=command)[0], word, command)
        (self.tree / "d" / "b.txt").write_text("c\n")
        git(self.tree, "add", "-A")
        git(self.tree, *commit, "three")
        for command, hangs_on in asks.items():
            self.assertEqual(self.plan(command, name=command)[0], "trace" if hangs_on else "cached", command)
        self.assertIn(
            "git's answer to: git ls-files -s -- d",
            self.why("git ls-files -s -- d", "git ls-files -s -- d")[0],
        )

    def test_a_listing_of_etc_is_as_it_was_by_its_names(self):
        """A deploy writes there for minutes, each file under another name first."""
        etc, other = self.outside.parent / "etc", self.outside.parent / "other"
        for d in (etc, other):
            d.mkdir()
            (d / "hosts").write_text("a")
        rewrite = "echo b >{0}/.tmp; mv {0}/.tmp {0}/hosts"
        with unittest.mock.patch.object(cc, "SAME_NAMES", str(etc)):
            for n, (where, change, kept) in enumerate(
                [(etc, rewrite, True), (other, rewrite, False), (etc, "touch {0}/new", False)]
            ):
                with self.subTest(where=where.name, change=change):
                    _, state = self.plan(f"ls {where}", f"s{n}")
                    trace = state.parent / "0.trace"
                    names = [f"{where}/{x}" for x in os.listdir(where)]
                    Path(f"{trace}.etc").write_text("".join(x + "\0" for x in names))
                    time.sleep(0.03)
                    began = time.time()
                    subprocess.run([*TRACER, str(trace), "bash", "-c", f"ls {where}"], cwd=self.tree,
                                   env=self.env, capture_output=True, check=True)  # fmt: skip
                    subprocess.run(["bash", "-c", change.format(where)], check=True)  # another's, meanwhile
                    problems = cc.record(state, 0, trace, f"{began:.6f}")
                    self.assertEqual(problems, [] if kept else [f"{where} changed while it ran"])

    def test_a_link_that_is_not_this_accounts_to_read_is_no_fault(self):
        """[ -e /proc/1/root ]: twenty steps ran again each time, their trace not read."""
        link = self.outside.with_name("closed")
        link.symlink_to("/proc/1/root")
        with unittest.mock.patch.object(cc.os, "readlink", side_effect=PermissionError(errno.EACCES, "no")):
            self.assertEqual(cc._leads(str(link)), "EACCES")
            self.assertIn("EACCES", cc._meta(str(link)))
        self.assertKept(f"[ -e /proc/1/root ]; [ -L {link} ]; true")

    def test_a_question_asked_through_a_link_is_the_other_clones(self):
        """roles/galaxy leads into the main clone, whose git config every new branch rewrites."""
        other = self.tmp / "other"
        (other / "shared").mkdir(parents=True)
        (other / "shared/f").write_text("")
        git(other, "init", "-q")
        (self.tree / "shared").symlink_to(other / "shared")
        command = "cd shared && git status --porcelain -- ."
        self.assertKept(command)
        git(other, "config", "branch.b.remote", "origin")
        self.assertEqual(self.plan(command)[0], "cached")
        (other / "shared/new").write_text("")
        git(other, "add", "shared/f")
        self.assertEqual(self.plan(command)[0], "trace", "its answer is another one")

    def test_what_reads_git_itself_counts_what_it_read(self):
        git(self.tree, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "one")
        command = "git rev-parse --show-toplevel; cat .git/HEAD"
        self.assertKept(command)
        git(self.tree, "checkout", "-q", "-b", "other")
        self.assertEqual(self.plan(command)[0], "trace")

    def test_which_host_it_is_counts_until_the_step_has_passed_on_two(self):
        """A test that gathers facts read this host's name, and ran again on every other."""
        name, other = self.tmp / "hostname", self.tmp / "other"
        name.write_text("one\n")
        other.write_text("x\n")
        command = f"cat {name} {other}"
        with unittest.mock.patch.object(cc, "IDENTITY", re.compile(re.escape(str(name)))):
            with unittest.mock.patch.object(cc.platform, "node", lambda: "one"):
                self.assertKept(command)
            name.write_text("two\n")
            self.assertEqual(self.plan(command)[0], "trace", "it may hang on the name")
            self.assertEqual(self.why(command)[0], f"step: {cc.WHICH_HOST}")
            with unittest.mock.patch.object(cc.platform, "node", lambda: "two"):
                self.assertKept(command)
            name.write_text("three\n")
            self.assertEqual(self.plan(command)[0], "cached", "it passed on two")
            other.write_text("y\n")
            self.assertEqual(self.plan(command)[0], "trace", "what is no name counts as before")

    def test_a_tools_cache_in_the_tree_is_no_input(self):
        # ruff reads and writes its cache in the tree it checks, keyed by what it checks.
        step = "mkdir -p .ruff_cache; cat .ruff_cache/k 2>/dev/null; date +%N > .ruff_cache/k; cat a.txt"
        self.assertKept(step)
        (self.tree / ".ruff_cache" / "k").write_text("another\n")
        self.assertEqual(self.plan(step)[0], "cached")

    def test_a_list_of_the_tracked_names_depends_on_the_names_alone(self):
        # repo_files.tracked: git ls-files, then each file it wants read; a commit that
        # edits other files leaves it cached.
        names = "git ls-files -z -- '*.txt' >/dev/null; cat a.txt"
        stages = "git ls-files -s >/dev/null"
        self.assertKept(names)
        self.assertKept(stages)
        (self.tree / "d" / "b.txt").write_text("edited\n")
        git(self.tree, "add", "-A")
        self.assertEqual(self.plan(names)[0], "cached")
        self.assertEqual(self.plan(stages)[0], "trace")  # it printed every blob id
        (self.tree / "d" / "c.txt").write_text("new\n")
        git(self.tree, "add", "-A")
        self.assertEqual(self.plan(names)[0], "trace")

    def test_a_new_file_no_pathspec_names_is_no_input_of_a_listing(self):
        # Most steps list some of the tracked files; each ran again for any new file.
        (self.tree / "sub").symlink_to(self.tree / "d")
        listings = [
            "git ls-files -z -- '*.txt' >/dev/null",
            "git ls-files -z -- a.txt d >/dev/null",
            "cd d && git ls-files >/dev/null",
            f"git -C {self.tree}/d ls-files -z --cached >/dev/null",
        ]
        worktree = "git ls-files -z --others --exclude-standard >/dev/null"
        for command in (*listings, worktree):
            self.assertKept(command)
        (self.tree / "other.md").write_text("new\n")
        git(self.tree, "add", "-A")
        self.assertEqual([self.plan(c)[0] for c in listings], ["cached"] * 4)
        self.assertEqual(self.plan(worktree)[0], "trace")
        (self.tree / "d" / "new.txt").write_text("new\n")
        git(self.tree, "add", "-A")
        self.assertEqual([self.plan(c)[0] for c in listings], ["trace"] * 4)

    def test_a_listing_with_more_arguments_than_the_trace_shows_counts_every_name(self):
        for more in (" ".join(f"x{n}" for n in range(300)), "y" * 300):
            command = f"git ls-files -z -- a.txt {more} >/dev/null"
            self.assertKept(command)
            (self.tree / f"{len(more)}.md").write_text("new\n")
            git(self.tree, "add", "-A")
            self.assertEqual(self.plan(command)[0], "trace")

    def test_a_listing_is_of_the_index_the_run_began_with(self):
        command = "git ls-files -z -- '*.txt' >/dev/null"
        _, state = self.plan(command)
        (self.tree / "late.txt").write_text("staged while it runs\n")
        git(self.tree, "add", "-A")
        places = cc.Places.from_json(json.loads((state / "state.json").read_text())["places"])
        self.assertNotIn(b"late.txt", places.listed('q["", ["*.txt"]]'))

    def test_the_branch_checked_out_is_no_input_of_a_list_of_the_tracked_names(self):
        # The commit hook's tree is detached, a push's is on a branch of its own.
        git(self.tree, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "c")
        names = "git ls-files -z >/dev/null; git rev-parse --show-toplevel >/dev/null; cat a.txt"
        branch = "git rev-parse --abbrev-ref HEAD"
        both = "git ls-files -z >/dev/null; cat .git/HEAD"
        for command in (names, branch, both):
            self.assertKept(command)
        git(self.tree, "checkout", "-q", "-b", "another")
        self.assertEqual([self.plan(c)[0] for c in (names, branch, both)], ["cached", "trace", "trace"])
        git(self.tree, "checkout", "-q", "--detach")
        self.assertEqual(self.plan(names)[0], "cached")
        (self.tree / ".git" / "HEAD").write_text("nothing\n")  # no repository to git
        self.assertEqual(cc._head(self.tree / ".git" / "HEAD"), "v:no")

    def test_a_commit_named_by_its_digest_is_one_whatever_is_checked_out(self):
        for argv, only_finds in (
            (("git", "archive", "1c426637^", "roles/a", "roles/b"), True),
            (("git", "-C", "/x", "show", "1c426637:roles/a.py"), True),
            (("git", "ls-tree", "-r", "1c426637~2"), True),
            (("git", "show", "HEAD:roles/a.py"), False),
            (("git", "archive", "main", "1c426637"), False),
            (("git", "show", "1c426637", "HEAD"), False),
            (("git", "show"), False),
            (("git", "ls-tree", "-r", "HEAD"), False),
            (("git", "log", "1c426637"), False),
        ):
            self.assertEqual(cc._finds_repository(argv), only_finds, argv)

    def test_the_environment_is_one_place_under_every_name_it_has(self):
        """A worktree has a link .venv and a commit hook's tree has none: it runs in the
        repository's (UV_PROJECT_ENVIRONMENT). Every step reads it, so no pass of the one
        was ever found by the other (2026-12-26)."""
        env = self.tmp / "env"
        (env / "lib").mkdir(parents=True)
        module = env / "lib" / "module.py"
        module.write_text("x\n")
        for path in (module, module.parent):  # long before the step
            os.utime(path, (1000, 1000))
        (self.tree / ".git" / "info" / "exclude").write_text(".venv\n")
        (self.tree / ".venv").symlink_to(env)
        command = (
            "cat ${UV_PROJECT_ENVIRONMENT:-.venv}/lib/module.py; ls ${UV_PROJECT_ENVIRONMENT:-.venv}/lib"
        )
        # check.sh names the environment it runs in, a worktree's by its link.
        with unittest.mock.patch.dict(os.environ, UV_PROJECT_ENVIRONMENT=str(self.tree / ".venv")):
            self.env = dict(os.environ)
            self.assertKept(command)
        (self.tree / ".venv").unlink()
        with unittest.mock.patch.dict(os.environ, UV_PROJECT_ENVIRONMENT=str(env)):
            self.assertEqual(self.plan(command)[0], "cached")
            module.write_text("y\n")
            self.assertEqual(self.plan(command)[0], "trace")
            module.write_text("x\n")
            (env / "lib" / "more.py").write_text("")
            self.assertEqual(self.plan(command)[0], "trace")

    def test_the_git_variables_a_step_drops_are_not_its_own(self):
        self.assertKept("env -u GIT_EDITOR -u GIT_DIR cat a.txt")
        self.assertEqual(self.plan("env cat a.txt")[0], "cached")
        self.assertEqual(self.plan("env -u HOME cat a.txt")[0], "trace")

    def test_the_trees_config_is_the_config_it_links_to(self):
        """A hook's tree, a push's and a checkout each link config/ to another checkout of
        the same site config."""
        for name in ("one", "other"):
            (self.tmp / name).mkdir()
            (self.tmp / name / "inventory").write_text("h1\n")
        link = self.tree / "config"

        def at(name):
            link.unlink(missing_ok=True)
            link.symlink_to(self.tmp / name)
            return unittest.mock.patch.dict(os.environ, DEEPOPS_CONFIG_DIR=str(self.tmp / name))

        with at("one"):
            self.assertKept("cat config/inventory")
        with at("other"):
            self.assertEqual(self.plan("cat config/inventory")[0], "cached")
            (self.tmp / "other" / "inventory").write_text("h2\n")
            self.assertEqual(self.plan("cat config/inventory")[0], "trace")

    def test_a_pass_ends_at_the_next_midnight(self):
        self.assertKept("cat a.txt")
        self.assertEqual(self.plan("cat a.txt", now=time.time() + 86400)[0], "trace")

    def test_a_linters_pass_outlives_the_day(self):
        name = "ansible-lint (roles/x)"
        self.assertEqual(self.run_step("cat a.txt", name=name)[1], [])
        self.assertEqual(self.plan("cat a.txt", name=name, now=time.time() + 5 * 86400)[0], "cached")
        (self.tree / "a.txt").write_text("another\n")
        git(self.tree, "add", "-A")
        self.assertEqual(self.plan("cat a.txt", name=name)[0], "trace")

    def test_utcs_midnight_in_the_working_day_ends_no_pass(self):
        noon = datetime.datetime(2026, 12, 17, 8, 50, tzinfo=datetime.timezone(datetime.timedelta(hours=9)))
        self.assertEqual(cc.days(noon.timestamp()), cc.days(noon.timestamp() + 1200))

    def test_a_step_named_uncached_runs_untraced(self):
        self.assertKept("cat a.txt")
        with unittest.mock.patch.dict(cc.UNCACHED, {r"^step$": "a reason"}):
            self.assertEqual(self.plan("cat a.txt")[0], "plain")

    def test_what_a_step_cannot_keep(self):
        others = socket.create_server(("127.0.0.1", 0))  # a service of the host's, not of the step's
        self.addCleanup(others.close)
        ask = ("python3 -c \"import socket; s = socket.socket(); s.settimeout(1); "
               "s.connect_ex(('127.0.0.1', {})); s.close()\"")  # fmt: skip
        port = others.getsockname()[1]
        for command, says in (
            (ask.format(port), f"reached 127.0.0.1 port {port}"),
            ("cat a.txt > /dev/null; echo x >> a.txt", "changed the tracked file a.txt"),
            (f"cat {self.outside} > /dev/null; echo x >> {self.outside}", "after reading it"),
        ):
            word, problems = self.run_step(command)
            self.assertEqual(word, "trace")
            self.assertTrue(any(says in p for p in problems), (command, problems))
            self.assertEqual(self.plan(command)[0], "trace")
            git(self.tree, "checkout", "--", "a.txt")

        # Nobody there: the step was refused, and is again until somebody is.
        others.close()
        self.assertKept(ask.format(port))
        with unittest.mock.patch.object(cc, "_port", lambda *_: "open"):
            self.assertEqual(self.plan(ask.format(port))[0], "trace")

    def test_a_server_of_its_own_and_its_own_files_are_kept(self):
        server = (
            "python3 -c \"import socket; s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(); "
            'c = socket.create_connection(s.getsockname()); c.close(); s.close()"'
        )
        self.assertKept(server)
        own = self.tmp / "own"
        self.assertKept(f"mkdir {own} && echo x > {own}/f && cat {own}/f && rm -r {own}")

    def test_notes_of_a_pass_are_said_again(self):
        self.assertKept("echo 'warning: a requirement past its date'; cat a.txt")
        word, state = self.plan("echo 'warning: a requirement past its date'; cat a.txt")
        self.assertEqual(word, "cached")
        self.assertEqual((state / "notes" / "0").read_text(), "warning: a requirement past its date\n")

    def test_two_runs_recording_at_once_leave_whole_entries(self):
        commands = [f"cat a.txt; echo {n}" for n in range(8)] * 2
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            results = list(pool.map(lambda c: self.run_step(c, name=c), commands))
        self.assertTrue(all(p in ([], None) for _, p in results), results)
        for path in (self.tmp / "scratch" / "check-cache" / "entries").rglob("*.json"):
            json.loads(path.read_text())
        for command in set(commands):
            self.assertEqual(self.plan(command, name=command)[0], "cached", command)


class States(unittest.TestCase):
    def test_what_the_host_does_at_the_moment_is_no_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            git(tmp, "init", "-q")
            places = cc.Places.of(tmp, str(Path(tmp) / "logs"))
            for path in ("/proc/uptime", "/proc/stat", "/proc/loadavg", "/proc/4242/stat", "/proc/1/status", "/proc/net/tcp",
                         "/proc/pressure/cpu", "/proc/sys/kernel/random/uuid", "/proc/sys/kernel/random/boot_id"):  # fmt: skip
                self.assertIsNone(places.place(path), path)
            for path in ("/proc/meminfo", "/proc/1/comm", "/proc/net/route",
                         "/proc/modules"):  # fmt: skip
                self.assertEqual(places.place(path), ("P", path))
            self.assertEqual(places.state("P", "/proc", "l"), "n:")
        with tempfile.TemporaryDirectory() as tmp:
            held = []
            for total in (527430656, 527430660, 263715328):
                info = Path(tmp) / "meminfo"
                info.write_text(f"MemTotal:       {total} kB\nMemFree:        {total // 3} kB\n")
                with unittest.mock.patch.dict(cc.PROC_STEADY, {str(info): cc.PROC_STEADY["/proc/meminfo"]}):
                    held.append(cc._read(str(info)))
            self.assertEqual(held[0], held[1], "two hosts of one make")
            self.assertNotEqual(held[0], held[2])
        first = cc._read("/proc/meminfo")
        held = bytearray(b"x" * (64 << 20))  # MemFree is another number now
        self.assertEqual(cc._read("/proc/meminfo"), first)
        del held

    def test_the_runs_own_control_group_has_one_name_in_every_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            git(tmp, "init", "-q")
            found = []
            for session in ("session-7.scope", "session-91.scope"):
                own = f"/sys/fs/cgroup/user.slice/{session}"
                with unittest.mock.patch.object(cc, "OWN_CGROUP", own):
                    places = cc.Places.of(tmp, f"{tmp}/logs")
                    found.append(places.place(f"{own}/memory.max"))
                    # Its share of the CPUs, up to the root, is what check.sh deals out.
                    for above in (own, "/sys/fs/cgroup/user.slice", "/sys/fs/cgroup"):
                        self.assertIsNone(places.place(f"{above}/cpu.max"))
                    self.assertIsNotNone(places.place("/sys/fs/cgroup/another.slice/cpu.max"))
            self.assertEqual(found, [("P", "/sys/fs/cgroup/<this run's>/memory.max")] * 2)

    def test_the_branches_others_make_are_no_input_of_gits_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_text('[core]\n\tbare = false\n[remote "o"]\n\turl = x\n')
            first = cc._git_config(config)
            text = config.read_text()
            config.write_text(
                text + '[branch "a/b"]\n\tremote = o\n\tmerge = refs/heads/main\n[branch "c"]\n'
            )
            self.assertEqual(cc._git_config(config), first)
            config.write_text(
                text.replace("[remote", '[branch "a"]\n\tremote = o\n[remote').replace("= x", "= y")
            )
            self.assertNotEqual(cc._git_config(config), first)

    def test_another_jobs_mounts_are_no_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            git(tmp, "init", "-q")
            with unittest.mock.patch.object(cc, "_numbered_mounts", lambda: ["/var/spool/jobs/4711"]):
                places = cc.Places.of(tmp, f"{tmp}/logs")
            self.assertIsNone(places.place("/var/spool/jobs/4711/x"))
            self.assertEqual(places.place("/var/spool/jobs/4712"), ("O", "/var/spool/jobs/4712"))

    def test_a_submodule_is_judged_by_its_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            sub = Path(tmp) / "sub"
            sub.mkdir()
            git(sub, "init", "-q")
            (sub / "f").write_text("f\n")
            git(sub, "add", "-A")
            git(sub, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "f")
            states = []
            for n, change in enumerate((None, None, "another\n")):
                tree = Path(tmp) / f"tree{n}"
                git(tmp, "init", "-q", str(tree))
                git(tree, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "mod")
                git(tree, "add", "-A")
                if change:
                    (tree / "mod" / "f").write_text(change)
                places = cc.Places.of(str(tree), str(tree / "logs"))
                states.append([places.state("T", p, "s") for p in ("mod/f", "mod/none")])
            self.assertEqual(states[0], states[1], "two checkouts of one commit")
            self.assertRegex(states[0][0], "^m:[0-9a-f]{40}$")
            self.assertEqual(states[0][1], "-")
            self.assertNotEqual(states[2][0], states[0][0], "a changed one is judged by its files")

    def test_a_cache_the_host_refreshes_is_no_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            git(tmp, "init", "-q")
            places = cc.Places.of(tmp, str(Path(tmp) / "logs"))
            for path in (
                "/var/lib/sss/mc/group",
                "/var/tmp/dnf-someone-abc/metadata_lock.pid",
                "/run/netns/cni-1",
                "/var/lib/docker/rootfs/overlayfs/ab",
                "/run/log/journal/ab/system.journal",
            ):
                self.assertIsNone(places.place(path), path)
            self.assertEqual(places.place("/var/lib/sss/db"), ("O", "/var/lib/sss/db"))

    def test_the_mount_table_without_the_mounts_of_containers_and_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            table = Path(tmp) / "mounts"
            base = "/dev/sda1 / xfs rw 0 0\nproc /proc proc rw 0 0\n"
            with unittest.mock.patch.object(cc, "MOUNT_TABLES", re.compile(re.escape(str(table)))):
                table.write_text(base + "overlay /var/lib/docker/overlay2/abc/merged overlay rw 0 0\n")
                first = cc._read(str(table))
                for point in ("/run/user/1000", "/var/spool/jobs/4711"):
                    table.write_text(base + f"tmpfs {point} tmpfs rw 0 0\n")
                    self.assertEqual(cc._read(str(table)), first)
                devices = "devtmpfs /dev devtmpfs rw,size=4096k,nr_inodes={},mode=755 0 0\n"
                table.write_text(base + devices.format(65962199))
                second = cc._read(str(table))
                table.write_text(base + devices.format(65962201))
                self.assertEqual(cc._read(str(table)), second, "what each host's kernel counted")
                table.write_text("".join(reversed(base.splitlines(keepends=True))) + devices.format(1))
                self.assertEqual(cc._read(str(table)), second, "in another order")
                table.write_text(base + "server:/export /home nfs4 rw 0 0\n")
                self.assertNotEqual(cc._read(str(table)), first)

    def test_a_jobs_own_tmp_is_one_in_every_job(self):
        line = "1066 1029 0:{} /var/spool/jobs/{}/.{}/_tmp /tmp rw,nosuid - tmpfs tmpfs rw\n"
        with tempfile.TemporaryDirectory() as tmp:
            table, held = Path(tmp) / "mountinfo", []
            with unittest.mock.patch.object(cc, "MOUNT_TABLES", re.compile(re.escape(str(table)))):
                for device, job in ((34, 4711), (51, 4712)):
                    table.write_text(line.format(device, job, job))
                    held.append(cc._read(str(table)))
                table.write_text(line.format(34, 4711, 4711).replace("/tmp ", "/var/tmp "))
                held.append(cc._read(str(table)))
        self.assertEqual(held[0], held[1])
        self.assertNotEqual(held[0], held[2])

    def test_a_link_into_proc_is_judged_by_what_it_shows(self):
        with tempfile.TemporaryDirectory() as tmp:
            link = Path(tmp) / "mtab"
            link.symlink_to("/proc/self/mounts")
            self.assertRegex(cc._meta(str(link)), r"^L:/proc/self/mounts\|c:")
            self.assertIsNone(cc._changed_at(str(link)), "its time is when it is looked at")


class Packs(unittest.TestCase):
    """The store: a pack a run on shared storage, no lock, one of all once there are many."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "store"

    def entry(self, key, made, days="today", kept=True, chunk=None, runner="r"):
        chunk = chunk or f"c-{key}"
        return {"key": key, "name": f"step {key}", "why": "", "asked": {}, "runner": runner, "days": days, "chunks": {chunk: "d"}, "notes": [],
                "names": "", "made": made, "kept": kept}  # fmt: skip

    def add(self, ident, entry, used=None, hosts=None):
        chunks = {name: json.dumps([["O", "/x", "s"]]) for name in entry["chunks"]}
        cc.Store(self.root).load().add({ident: entry}, chunks, {}, used or {}, hosts or {})

    def packs(self):
        return list((self.root / cc.VERSION).glob("*.pack"))

    def store(self):
        return cc.Store(self.root).load()

    def test_what_any_run_kept_every_run_finds(self):
        self.add("a", self.entry("k", 1, chunk="shared"))
        self.add("b", self.entry("k", 2, chunk="shared"))
        self.assertEqual(self.store().passes("k"), ["b", "a"], "the latest first")
        self.assertEqual(len(self.packs()), 2, "a file a run")
        self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)

    def test_what_a_step_read_without_a_pass_is_no_pass(self):
        self.add("a", self.entry("k", 1, kept=False))
        self.assertEqual(self.store().passes("k"), [])
        self.assertEqual(self.store().by_name, {"step k": "a"})

    def test_a_pack_cut_short_or_of_another_format_is_none(self):
        self.add("a", self.entry("k", 1))
        self.add("b", self.entry("j", 1))
        first, second = sorted(self.packs())
        first.write_bytes(first.read_bytes()[:-3])
        self.assertEqual(sorted(self.store().entries), ["b"])
        self.assertEqual((self.store().packs, self.store().damaged), ([second], [first]))

    def test_no_version_of_the_file_removes_what_another_wrote(self):
        """One in an older worktree merged the packs of the newest with its own, which it
        could not read, and every landing of that evening ran everything."""
        self.add("a", self.entry("k", 1))
        ours = self.packs()
        older = [self.root / "1-1-0.pack", self.root / "v1" / "1-1-0.pack"]
        for path in older:
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"what this version cannot read")
        with unittest.mock.patch.object(cc, "VERSION", "v1"), unittest.mock.patch.object(cc, "MAX_PACKS", 0):
            cc.Store(self.root).load().tidy("today")
        self.assertEqual(sorted([*self.packs(), *older]), sorted([*ours, *older]))
        os.utime(older[0], (1000, 1000))
        with unittest.mock.patch.object(cc, "MAX_PACKS", 0):
            self.store().tidy("today")
        self.assertEqual([p.exists() for p in older], [False, True], "days later, another's goes")
        self.assertEqual(self.store().passes("k"), ["a"])

    def test_many_packs_become_one_of_what_is_still_good(self):
        for n in range(cc.MAX_PACKS + 1):
            self.add(f"k{n}", self.entry(f"k{n}", time.time(), days="yesterday" if n == 0 else "today"))
        old = self.entry("k0", time.time() - (cc.READS_DAYS + 1) * 86400, days="yesterday")
        self.add("k0", old)
        # Another run reads the packs before they go, and finds the directory changed.
        reader = cc.Store(self.root)
        gone = sorted(self.packs())[0]
        self.assertTrue(reader._read(gone))
        self.store().tidy("today")
        self.assertEqual(len(self.packs()), 1)
        left = set(reader.load().entries) & set(self.store().entries)
        self.assertEqual(left, {f"k{n}" for n in range(1, cc.MAX_PACKS + 1)})
        self.assertEqual(set(self.store().chunks), {f"c-k{n}" for n in range(1, cc.MAX_PACKS + 1)})

    def test_the_passes_of_a_runner_no_longer_in_use_go(self):
        """An edit of check.sh or of this file leaves every pass before it unknown: a day of
        them took three quarters of the store, and five seconds of every check's start."""
        for n in range(cc.RUNNERS + 2):
            self.add(f"k{n}", self.entry("k", 1000 + n, runner=f"r{n}"))
        with unittest.mock.patch.object(cc, "MAX_PACKS", 1):
            self.store().tidy("today")
        self.assertEqual(self.store().passes("k"), [f"k{n}" for n in range(cc.RUNNERS + 1, 1, -1)])

    def test_the_hosts_a_step_passed_on_are_known_past_its_passes(self):
        self.add("a", self.entry("k", 1), hosts={"step k": ["h1"]})
        self.assertFalse(self.store().anywhere("step k"))
        self.add("b", self.entry("k", 2), hosts={"step k": ["h1"]})
        self.assertFalse(self.store().anywhere("step k"), "the same host twice")
        self.add("c", self.entry("k", 3), hosts={"step k": ["h2"]})
        with unittest.mock.patch.object(cc, "MAX_PACKS", 1):
            self.store().tidy("tomorrow")
        self.assertEqual(self.store().passes("k"), [])
        self.assertTrue(self.store().anywhere("step k"))
        self.assertFalse(self.store().anywhere("step j"))

    def test_past_the_bounds_the_least_recently_used_pass_goes(self):
        for n in range(cc.PER_STEP + 2):
            self.add(f"p{n}", self.entry("k", n, chunk=f"c{n}"), used={"p0": 10**10} if n else {})
        self.store().tidy("today", limit=1)
        self.assertEqual(self.store().passes("k")[0], "p0", "used last, made first")
        for n in range(cc.PER_STEP + 2):
            self.add(f"q{n}", self.entry("j", n, chunk=f"c{n}"))
        with unittest.mock.patch.object(cc, "MAX_PACKS", 1):
            self.store().tidy("today")
        self.assertEqual(self.store().passes("j"), [f"q{n}" for n in range(cc.PER_STEP + 1, 1, -1)])


class Wiring(unittest.TestCase):
    def steps_path(self, *front, **given):
        """The directories of the steps' PATH from a shell whose own has FRONT first, what
        check.sh says, and the stand-ins it knows."""
        block = re.search(r"^system_path=.*?^export PATH=[^\n]*$", CHECK, re.S | re.M)[0]
        script = f'tools=(sh:x:x); python=python3\n{block}\necho "@$PATH@$DEEPOPS_CHECK_WRAPPERS"'
        env = {"PATH": ":".join([*map(str, front), "/usr/bin", "/bin"]), **given}
        said = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True,
                              errors="replace", check=True).stdout  # fmt: skip
        text, path, wrappers = said.rsplit("@", 2)
        return path.split(":"), text, wrappers.strip()

    def test_a_guard_on_a_command_of_the_system_stays_first_and_the_rest_is_said(self):
        """A session's guard on rm was dropped with the modules' directories: what the steps
        delete is what it is there to watch."""
        with tempfile.TemporaryDirectory() as tmp:
            guard, own, mixed = (Path(tmp) / n for n in ("guard", "own", "mixed"))
            for place, name, text in ((guard, "rm", "#!/bin/sh\n"), (own, "no-such-command", "#!/bin/sh\n"),
                                      (mixed, "rm", "\x7fELF")):  # fmt: skip
                place.mkdir()
                (place / name).write_text(text)
                (place / name).chmod(0o755)
            path, said, wrappers = self.steps_path(own, guard, mixed)
            self.assertEqual((path[0], wrappers), (str(guard), str(guard)))
            self.assertNotIn(str(own), path)
            self.assertRegex(said, f"Left out of the steps' PATH .*{own} {mixed}")
            path, said, _ = self.steps_path(own, guard, DEEPOPS_CHECK_PATH=str(own))
            self.assertEqual(path[:2], [str(guard), str(own)])
            self.assertNotIn(str(own), said)

    def test_whose_guard_a_step_ran_under_is_no_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            git(tmp, "init", "-q")
            keys = []
            for name in ("one", "two"):
                guard = f"{tmp}/{name}"
                with unittest.mock.patch.dict(
                    os.environ, PATH=f"{guard}:/usr/bin", DEEPOPS_CHECK_WRAPPERS=guard
                ):
                    places = cc.Places.of(tmp, f"{tmp}/logs")
                    self.assertIsNone(places.place(f"{guard}/rm"))
                    keys.append(cc.environment_key(places)["PATH"])
            self.assertEqual(keys, ["/usr/bin"] * 2)

    def test_a_step_has_the_same_variables_from_every_shell(self):
        """A batch job's shell says how many threads its CPUs make: every pass of a job of 64
        was unknown to one of 48."""
        block = re.search(
            r"^while IFS= read -r name; do\n    case .*?^done < <\(compgen -e\)$", CHECK, re.S | re.M
        )
        given = {
            "PATH": os.environ["PATH"], "HOME": "/h", "LC_ALL": "C", "DEEPOPS_X": "1", "UV_CACHE_DIR": "/u",
            "GIT_PAGER": "cat", "GIT_CONFIG_COUNT": "0", "DOCKER_CONFIG": "/d", "CONTAINERS_STORAGE_CONF": "/c", "SLURM_JOB_ID": "7", "HOSTNAME": "a", "LS_COLORS": "x", "ANSIBLE_ROLES_PATH": "/r",
            "UV_CONCURRENT_BUILDS": "48", "CARGO_BUILD_JOBS": "48", "OMP_NUM_THREADS": "48", "MAKEFLAGS": "-j48",
        }  # fmt: skip
        said = subprocess.run(["bash", "-c", f"{block[0]}\nenv"], env=given, capture_output=True, text=True,
                              errors="replace", check=True).stdout  # fmt: skip
        self.assertEqual({line.split("=")[0] for line in said.splitlines()} - {"SHLVL", "_"},
                         {"PATH", "HOME", "LC_ALL", "DEEPOPS_X", "UV_CACHE_DIR", "DOCKER_CONFIG", "CONTAINERS_STORAGE_CONF"})  # fmt: skip
        said = subprocess.run(["bash", "-c", f"{block[0]}\nenv"], env={**given, "CI": "1"}, capture_output=True,
                              text=True, errors="replace", check=True).stdout  # fmt: skip
        self.assertIn("GIT_CONFIG_COUNT=0", said.splitlines())
        self.assertRegex(CHECK, r"export .*\bOMP_NUM_THREADS=1\b.*\bCARGO_BUILD_JOBS=1\b")

    def test_check_sh_runs_every_step_without_the_cache_when_told_or_in_ci(self):
        self.assertIn('if [ -z "${CHECK_NO_CACHE:-}" ] && [ -z "${CI:-}" ]; then', CHECK)
        workflow = (ROOT / ".github/workflows/checks.yml").read_text()
        self.assertRegex(workflow, r"CHECK_NO_CACHE: 1")

    def test_this_suite_runs_untraced(self):
        self.assertTrue(
            any(re.search(p, "unit tests (tests/check-cache/test_check_cache)") for p in cc.UNCACHED)
        )


if __name__ == "__main__":
    unittest.main()
