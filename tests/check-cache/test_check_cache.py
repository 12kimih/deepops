"""scripts/deepops/check_cache.py: scripts/check.sh does not run a step again whose
inputs are what they were when it passed. Every commit hook and push ran all of its
thousand steps, about 13,000 CPU-seconds, whatever the commit changed (2026-12-15).

The tracer's log is read as strace writes it (Parse), and steps run under strace itself
in a throwaway git tree (Steps): what they read, changed, met absent or listed, and what
only a run may keep. This suite runs under no tracer of check.sh's (check_cache.UNCACHED):
a traced process cannot be traced again."""

import concurrent.futures
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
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
        self.assertEqual(t.reached[1][:3], ("inet", "2001:db8::1", 443))

    def test_escapes_and_padding(self):
        t = parsed('10 stat("/w/a\\"b\\303\\251", 0x7f)    = 0\n')
        self.assertIn('/w/a"bé', t.first)


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


TRACER = cc.tracer()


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
        for name in ("DEEPOPS_CONFIG_DIR", "UV_PROJECT_ENVIRONMENT"):  # the check's own, in a hook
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
        began = time.time()
        time.sleep(0.01)
        done = subprocess.run([*TRACER, str(trace), "bash", "-c", command], cwd=self.tree, env=self.env,
                              capture_output=True, text=True)  # fmt: skip
        self.log = done.stdout
        (state.parent / "0").write_text(done.stdout)
        if done.returncode != 0 or not keep:
            return word, None
        return word, cc.record(state, 0, trace, f"{began:.6f}", state.parent / "0")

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
        os.utime(d)  # now: what it held as the step listed it is not known
        self.assertIn("etc changed while it ran", self.run_step(f"ls {d} | cat")[1][0])
        (d / "more").write_text("x")
        self.assertEqual(self.plan(f"ls {d}")[0], "trace")

    def test_a_name_looked_up_reads_the_hosts_routes(self):
        ask = ("python3 -c \"import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); "
               "s.connect(('192.0.2.1', 0)); s.close()\" || true")  # fmt: skip
        with unittest.mock.patch.dict(cc.ROUTES, AF_INET=str(self.tmp / "routes")):
            (self.tmp / "routes").write_text("one")
            os.utime(self.tmp / "routes", (1000, 1000))
            self.assertKept(ask)
            (self.tmp / "routes").write_text("another")
            self.assertEqual(self.plan(ask)[0], "trace")
        self.assertTrue(cc._content(cc.ROUTES["AF_INET"], "s").startswith("c:"), "the kernel shows them")

    def test_a_file_outside_the_tree_that_changed_runs_it_again(self):
        self.assertKept(f"cat {self.outside}")
        os.utime(self.outside, ns=(time.time_ns(), time.time_ns() - 10**10))
        self.assertEqual(self.plan(f"cat {self.outside}")[0], "trace")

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
        self.assertKept(command)
        (self.tree / ".venv").unlink()
        with unittest.mock.patch.dict(os.environ, UV_PROJECT_ENVIRONMENT=str(env)):
            self.assertEqual(self.plan(command)[0], "cached")
            os.utime(module, (2000, 2000))
            self.assertEqual(self.plan(command)[0], "trace")
            os.utime(module, (1000, 1000))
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
        loopback = ("python3 -c \"import socket; s = socket.socket(); s.settimeout(1); "
                    "s.connect_ex(('127.0.0.1', 9)); s.close()\"")  # fmt: skip
        for command, says in (
            (loopback, "reached 127.0.0.1 port 9"),
            ("cat a.txt > /dev/null; echo x >> a.txt", "changed the tracked file a.txt"),
            (f"cat {self.outside} > /dev/null; echo x >> {self.outside}", "after reading it"),
        ):
            word, problems = self.run_step(command)
            self.assertEqual(word, "trace")
            self.assertTrue(any(says in p for p in problems), (command, problems))
            self.assertEqual(self.plan(command)[0], "trace")
            git(self.tree, "checkout", "--", "a.txt")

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
                         "/proc/pressure/cpu", "/proc/sys/kernel/random/uuid"):  # fmt: skip
                self.assertIsNone(places.place(path), path)
            for path in ("/proc/meminfo", "/proc/1/comm", "/proc/sys/kernel/random/boot_id", "/proc/net/route",
                         "/proc/modules"):  # fmt: skip
                self.assertEqual(places.place(path), ("P", path))
            self.assertEqual(places.state("P", "/proc", "l"), "n:")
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
                    found.append(cc.Places.of(tmp, f"{tmp}/logs").place(f"{own}/cpu.max"))
            self.assertEqual(found, [("P", "/sys/fs/cgroup/<this run's>/cpu.max")] * 2)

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
            for path in ("/var/lib/sss/mc/group", "/var/tmp/dnf-someone-abc/metadata_lock.pid"):
                self.assertIsNone(places.place(path), path)
            self.assertEqual(places.place("/var/lib/sss/db"), ("O", "/var/lib/sss/db"))

    def test_the_mount_table_without_the_mounts_of_containers_and_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            table = Path(tmp) / "mounts"
            base = "/dev/sda1 / xfs rw 0 0\nproc /proc proc rw 0 0\n"
            with unittest.mock.patch.object(cc, "MOUNT_TABLES", re.compile(re.escape(str(table)))):
                table.write_text(base + "overlay /var/lib/docker/overlay2/abc/merged overlay rw 0 0\n")
                first = cc._read(str(table))
                table.write_text(base + "tmpfs /run/user/1000 tmpfs rw 0 0\n")
                self.assertEqual(cc._read(str(table)), first)
                table.write_text(base + "server:/export /home nfs4 rw 0 0\n")
                self.assertNotEqual(cc._read(str(table)), first)

    def test_a_link_into_proc_is_judged_by_what_it_shows(self):
        with tempfile.TemporaryDirectory() as tmp:
            link = Path(tmp) / "mtab"
            link.symlink_to("/proc/self/mounts")
            self.assertRegex(cc._meta(str(link), "s"), r"^L:/proc/self/mounts\|c:")


class Sweep(unittest.TestCase):
    def test_passes_of_another_day_and_past_the_bound_go_least_recently_used_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            # key1 and key2 share a chunk; key0 is of another day; key3 is the newest.
            named = {0: {"c0": "d"}, 1: {"c1": "d", "shared": "d"}, 2: {"shared": "d"}, 3: {"c3": "d"}}
            for n, day in enumerate(("yesterday", "today", "today", "today")):
                entry = cache / "entries" / "aa" / f"key{n}" / "d.json"
                entry.parent.mkdir(parents=True)
                entry.write_text(json.dumps({"days": day, "chunks": named[n]}))
                os.utime(entry, (1000 + n, 1000 + n))
            for name in ("c0", "c1", "shared", "c3", "orphan-new"):
                chunk = cache / "chunks" / name[:2] / name
                chunk.parent.mkdir(parents=True, exist_ok=True)
                chunk.write_bytes(b"x" * 1000)
                os.utime(chunk, (1000, 1000) if name != "orphan-new" else (5000, 5000))
            cc.sweep(cache, "today", limit=3000, now=5000)
            left = sorted(p.parent.name for p in (cache / "entries").rglob("*.json"))
            self.assertEqual(left, ["key2", "key3"])
            # The orphan written a moment ago may be a pass's still being written.
            self.assertEqual(sorted(p.name for p in (cache / "chunks").rglob("*") if p.is_file()),
                             ["c3", "orphan-new", "shared"])  # fmt: skip


class Wiring(unittest.TestCase):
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
