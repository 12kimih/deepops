"""plugins/callback/run_lock.py: one run that changes hosts at a time per cluster.

A rolling upgrade rebooted a node while a Slurm deploy run beside it was configuring
it (2026-11-23). A second real run against the same inventory, or against the same
cluster from another account or clone, now stops before its first play, naming the
first; previews and other inventories run. Another account is stood in for by another
home (its own account locks) sharing one temporary directory as the shared one.
"""

import getpass
import importlib.util
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

BIN = Path(sys.executable).parent
PLUGIN = ROOT / "plugins" / "callback" / "run_lock.py"

spec = importlib.util.spec_from_file_location("run_lock", PLUGIN)
run_lock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_lock)

PLAY = """
- hosts: all
  connection: local
  gather_facts: false
  tasks:
    - ansible.builtin.command: "{{ command | default('true') }}"
      changed_when: false
"""


class Lock(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp()
        self.addCleanup(subprocess.run, ["rm", "-rf", self.base])

    def test_one_inventory_one_lock_whatever_its_spelling(self):
        inventory = os.path.join(self.base, "inventory")
        Path(inventory).write_text("localhost\n")
        same = run_lock.lock_path([inventory, "x,"], self.base)
        self.assertEqual(
            same, run_lock.lock_path(["x,", os.path.join(self.base, ".", "inventory")], self.base)
        )
        self.assertNotEqual(same, run_lock.lock_path(["x,"], self.base))

    def test_a_held_lock_names_its_holder_and_goes_with_its_process(self):
        path = os.path.join(self.base, "locks", "a.lock")
        holder = subprocess.Popen(
            [sys.executable, "-c",
             "import importlib.util, sys, time\n"
             f"spec = importlib.util.spec_from_file_location('m', {str(PLUGIN)!r})\n"
             "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
             f"fd, _ = m.acquire({path!r}, 'the first run'); print('held', flush=True); time.sleep(60)"],
            stdout=subprocess.PIPE, text=True,
        )  # fmt: skip
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        self.assertEqual(run_lock.acquire(path, "the second run"), (None, "the first run"))
        self.assertEqual(oct(os.stat(os.path.dirname(path)).st_mode & 0o777), "0o700")
        holder.kill()
        holder.wait(timeout=10)
        fd, held_by = run_lock.acquire(path, "the second run")
        self.addCleanup(os.close, fd)
        self.assertIsNone(held_by)


class Wait(unittest.TestCase):
    """2026-12-24: two tools that each run several playbooks met between two of them, and the
    one that came second lost the rest."""

    def test_a_lock_is_waited_for_said_once_and_given_up_past_the_wait(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "lock")
            first, _ = run_lock.acquire(path, "the first run")
            said = []
            fd, held_by = run_lock.await_lock(path, "second", 0, said.append)
            self.assertEqual(
                (fd, held_by, said), (None, "the first run", []), "refused at once without a wait"
            )
            threading.Timer(0.5, os.close, (first,)).start()
            fd, held_by = run_lock.await_lock(path, "second", 30, said.append, every=0.1)
            self.addCleanup(os.close, fd)
            self.assertIsNone(held_by)
            self.assertEqual(said, ["waiting for another run to end (the first run)"])


class Files(unittest.TestCase):
    """Who can open a lock file, and what a run does with one it cannot write."""

    def setUp(self):
        self.base = tempfile.mkdtemp()
        self.addCleanup(subprocess.run, ["rm", "-rf", self.base])
        self.lock = run_lock.deploy_lock

    def test_the_shared_directory_is_used_only_when_nobody_else_can_enter(self):
        shared = os.path.join(self.base, "shared")
        self.assertIn("does not exist (roles/deploy_lock", self.lock.shared_dir(shared)[1])
        os.mkdir(shared)
        os.chmod(shared, 0o3777)
        self.assertEqual(self.lock.shared_dir(shared), (None, f"{shared} lets every account in (mode 3777)"))
        os.chmod(shared, 0o3770)
        self.assertEqual(self.lock.shared_dir(shared), (shared, None))
        self.addCleanup(setattr, self.lock, "SYSTEM_SHARED", self.lock.SYSTEM_SHARED)
        self.lock.SYSTEM_SHARED = shared  # the system path: root's only
        self.assertEqual(self.lock.shared_dir(shared), (None, f"{shared} is not a directory owned by root"))

    def test_a_lock_made_in_the_shared_directory_is_its_groups_whatever_the_umask(self):
        shared = os.path.join(self.base, "shared")
        os.mkdir(shared)
        os.chmod(shared, 0o3770)
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        fd, _ = self.lock.acquire(self.lock.cluster_path("x-cluster", shared), "run")
        self.addCleanup(os.close, fd)
        self.assertEqual(oct(os.fstat(fd).st_mode & 0o7777), "0o660")
        fd2, _ = self.lock.acquire(os.path.join(self.base, "own", "a.lock"), "run")
        self.addCleanup(os.close, fd2)
        self.assertEqual(oct(os.fstat(fd2).st_mode & 0o7777), "0o600")  # the account's own

    def test_a_file_it_cannot_write_is_locked_read_only_and_a_link_never_followed(self):
        path = os.path.join(self.base, "cluster-x.lock")
        Path(path).write_text("an earlier run")
        os.chmod(path, 0o400)
        fd, held_by = self.lock.acquire(path, "this run")
        self.assertIsNone(held_by)
        self.assertEqual(self.lock.acquire(path, "a third run"), (None, "an earlier run"))
        os.close(fd)
        os.symlink(path, os.path.join(self.base, "link.lock"))
        with self.assertRaises(OSError):
            self.lock.acquire(os.path.join(self.base, "link.lock"), "run")

    def test_a_system_id_names_its_lock_and_anything_else_is_hashed(self):
        self.assertEqual(self.lock.cluster_path("org-cluster", "/d"), "/d/cluster-org-cluster.lock")
        self.assertRegex(self.lock.cluster_path("../x y", "/d"), r"^/d/cluster-[0-9a-f]{16}\.lock$")

    def test_the_role_lays_down_the_path_the_runs_use(self):
        defaults = yaml.safe_load((ROOT / "roles" / "deploy_lock" / "defaults" / "main.yml").read_text())
        self.assertEqual(defaults["deploy_lock_dir"], self.lock.SYSTEM_SHARED)
        paths = yaml.safe_load((ROOT / "roles" / "deepops_paths" / "defaults" / "main.yml").read_text())
        runs = defaults["deploy_lock_runs_dir"].replace("{{ deepops_state_dir }}", paths["deepops_state_dir"])
        self.assertEqual(runs, self.lock.SYSTEM_RUNS)

    def test_holders_come_from_the_kernels_table(self):
        path = os.path.join(self.base, "a.lock")
        fd, _ = self.lock.acquire(path, None, shared=True)
        self.addCleanup(os.close, fd)
        self.assertEqual(len(self.lock.holders(path)), 1)
        self.assertIn(f"pid {os.getpid()}: ", self.lock.holders(path)[0])
        self.assertEqual(self.lock.holders(os.path.join(self.base, "missing")), [])

    def test_a_line_the_kernel_gave_twice_is_one_holder(self):
        path, table = os.path.join(self.base, "a.lock"), os.path.join(self.base, "locks")
        Path(path).touch()
        st = os.stat(path)
        where = f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}"
        line = f"FLOCK  ADVISORY  READ {os.getpid()} {where} 0 EOF"
        Path(table).write_text(f"7: {line}\n8: {line}\n8: -> {line}\n9: -> {line}\n")
        self.assertEqual(len(self.lock.holders(path, table)), 1)
        self.assertEqual(self.lock.waiting(path, table), [str(os.getpid())])


class TestPlays(unittest.TestCase):
    """unrecorded.env() under the check: each test's plays have lock directories of
    their own inside the check's, so tests side by side never hold each other's lock."""

    def test_each_environment_has_its_own_lock_directories_inside_the_checks(self):
        base = tempfile.mkdtemp()
        self.addCleanup(subprocess.run, ["rm", "-rf", base])
        check = {
            "DEEPOPS_RUN_LOCKS": os.path.join(base, "run"),
            "DEEPOPS_SHARED_LOCKS": os.path.join(base, "shared"),
        }
        for d in check.values():
            os.mkdir(d, 0o700)
        one, two = unrecorded.env(base=check), unrecorded.env(base=check)
        for name, parent in check.items():
            self.assertEqual(os.path.dirname(one[name]), parent)
            self.assertNotEqual(one[name], two[name])
        self.assertEqual(unrecorded.env(base=check, DEEPOPS_RUN_LOCKS="/mine")["DEEPOPS_RUN_LOCKS"], "/mine")
        self.assertNotIn("DEEPOPS_RUN_LOCKS", unrecorded.env(base={"HOME": base}))  # outside the check


class Runs(unittest.TestCase):
    """ansible-playbook with only this callback, the lock in a throwaway home."""

    def setUp(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(d)])
        (d / "callbacks").mkdir()
        (d / "callbacks" / "run_lock.py").symlink_to(PLUGIN)
        (d / "play.yml").write_text(PLAY)
        self.play = d / "play.yml"
        self.shared = d / "shared"  # stands in for /run/deepops-locks
        self.shared.mkdir(mode=0o770)
        self.env = {**unrecorded.env(), "HOME": str(d), "ANSIBLE_CALLBACK_PLUGINS": str(d / "callbacks"),
                    "ANSIBLE_CONFIG": str(ROOT / "ansible.cfg"), "ANSIBLE_LOCALHOST_WARNING": "false",
                    "ANSIBLE_GATHERING": "explicit", "DEEPOPS_SHARED_LOCKS": str(self.shared),
                    "DEEPOPS_RUN_LOCKS": str(d / "run-locks")}  # fmt: skip
        self.dir = d

    def inventory(self, clone, system_id):
        """An inventory in its own clone declaring SYSTEM_ID, as a site config does."""
        inv = self.dir / clone / "config"
        (inv / "group_vars").mkdir(parents=True)
        (self.dir / clone / ".git").mkdir()
        (inv / "inventory").write_text("[slurm-cluster]\nlocalhost ansible_connection=local\n")
        (inv / "group_vars" / "slurm-cluster.yml").write_text(
            f'site_id: {system_id}\ncluster_info:\n  name: "{{{{ site_id }}}}"\n'
        )
        return str(inv / "inventory")

    def wait_for(self, path):
        deadline = time.monotonic() + unrecorded.TIMEOUT
        while not (os.path.exists(path) and os.path.getsize(path)) and time.monotonic() < deadline:
            time.sleep(0.2)

    def run_play(self, *args, inventory="localhost,", env=None):
        return subprocess.run(
            [str(BIN / "ansible-playbook"), "-i", inventory, *args, str(self.play)],
            env=env or self.env, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip

    def test_a_second_real_run_stops_and_a_preview_or_other_inventory_runs(self):
        first = subprocess.Popen(
            [str(BIN / "ansible-playbook"), "-i", "localhost,", "-e", "command='sleep 30'", str(self.play)],
            env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        self.addCleanup(first.kill)
        self.wait_for(run_lock.lock_path(["localhost,"], self.env["DEEPOPS_RUN_LOCKS"]))
        second = self.run_play()
        self.assertEqual(second.returncode, 4, second.stdout + second.stderr)
        self.assertIn(
            f"Another run against this inventory is under way ({getpass.getuser()}, pid", second.stderr
        )
        self.assertNotIn("PLAY [", second.stdout)
        self.assertEqual(self.run_play("--check").returncode, 0)
        self.assertEqual(self.run_play(inventory="127.0.0.1,").returncode, 0)
        # Ctrl-C: ansible ends its workers (each in its own session, so they hold the
        # lock as long as a task of theirs runs) and exits; the lock goes with them.
        first.send_signal(signal.SIGINT)
        first.wait(timeout=unrecorded.TIMEOUT)
        third = self.run_play()
        self.assertEqual(third.returncode, 0, third.stdout + third.stderr)

    def test_a_run_and_a_preview_stop_while_the_checkouts_move_past_the_wait(self):
        base = self.env["DEEPOPS_RUN_LOCKS"]
        fds, _ = run_lock.deploy_lock.hold_checkouts(
            "pid 7, sync.py moving the shared checkouts, since 2026-01-01T00:00:00+00:00",
            [str(ROOT)], base=base, shared_base=str(self.shared),
        )  # fmt: skip
        self.addCleanup(lambda: [os.close(fd) for fd in fds])
        env = {**self.env, "DEEPOPS_SYNC_WAIT": "1"}
        for args in ((), ("--check",)):
            run = self.run_play(*args, env=env)
            self.assertEqual(run.returncode, 4, run.stdout + run.stderr)
            err = " ".join(run.stderr.split())
            self.assertIn("are being moved (pid 7, sync.py", err)
            self.assertRegex(
                err, r"since 2026-01-01T00:00:00\+00:00; held for \d+ s\), past the 1 s this run waits"
            )
            self.assertIn("waiting up to 1 s for the checkouts to finish moving", run.stdout)
            self.assertNotIn("PLAY [", run.stdout)

    def test_a_run_started_during_a_sync_waits_for_it_and_runs(self):
        """A sync holds the checkouts for its moves alone: a run starting meanwhile waits
        (said on screen), then runs."""
        base = self.env["DEEPOPS_RUN_LOCKS"]
        sync = self.spawn_holder(
            f"import sys, time; sys.path.insert(0, {str(ROOT / 'scripts' / 'deepops')!r}); import deploy_lock\n"
            f"fds, _ = deploy_lock.hold_checkouts('pid 8, sync.py, ' + deploy_lock.since(), [{str(ROOT)!r}],"
            f" base={base!r}, shared_base={str(self.shared)!r})\n"
            "print('held', flush=True); time.sleep(600)"
        )
        # Held until the run says it waits, however long it takes to start on a loaded host.
        run = subprocess.Popen(
            [str(BIN / "ansible-playbook"), "-i", "localhost,", str(self.play)],
            env={**self.env, "DEEPOPS_SYNC_WAIT": "600", "PYTHONUNBUFFERED": "1"},
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )  # fmt: skip
        self.addCleanup(run.kill)
        said = ""
        for line in run.stdout:
            said += line
            if "waiting up to 600 s" in line:
                sync.kill()
                sync.wait(timeout=unrecorded.TIMEOUT)
        run.stdout.close()
        self.assertEqual(run.wait(timeout=unrecorded.TIMEOUT), 0, said)
        self.assertIn("waiting up to 600 s for the checkouts to finish moving (pid 8, sync.py", said)
        self.assertLess(said.index("waiting up to"), said.index("PLAY ["))

    def spawn_holder(self, code):
        proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.kill)
        self.assertEqual(proc.stdout.readline().strip(), "held")
        return proc

    def test_a_holder_the_table_missed_once_is_looked_for_again(self):
        tables = [[], [("1", True)], [(str(os.getpid()), False)]]
        with mock.patch.object(run_lock.deploy_lock, "_table", side_effect=tables):
            self.assertEqual(len(run_lock.deploy_lock.holders("/any")), 1)
        with mock.patch.object(run_lock.deploy_lock, "_table", return_value=[]) as table:
            self.assertEqual(run_lock.deploy_lock.holders("/any"), [])
        self.assertEqual(table.call_count, run_lock.deploy_lock.READS)

    def test_a_preview_holds_the_sync_back(self):
        held = Path(self.env["HOME"], "held")
        play = Path(self.env["HOME"], "preview.yml")
        play.write_text(PLAY.replace("changed_when: false", "changed_when: false\n      check_mode: false"))
        preview = subprocess.Popen(
            [str(BIN / "ansible-playbook"), "-i", "localhost,", "--check",
             "-e", f"command='sh -c \\'touch {held}; sleep 30\\''", str(play)],
            env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        self.addCleanup(preview.kill)
        base = self.env["DEEPOPS_RUN_LOCKS"]
        deadline = time.monotonic() + unrecorded.TIMEOUT
        while not held.exists() and preview.poll() is None and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertTrue(held.exists())
        # Another account's sync: its own account lock is free, the checkout's is not.
        other = os.path.join(self.env["HOME"], "other-account")
        held, busy = run_lock.deploy_lock.hold_checkouts(
            "sync", [str(ROOT)], base=other, shared_base=str(self.shared)
        )
        self.assertEqual(held, [])
        self.assertIn("ansible-playbook", busy[0])
        preview.send_signal(signal.SIGINT)
        preview.wait(timeout=unrecorded.TIMEOUT)
        held, busy = run_lock.deploy_lock.hold_checkouts(
            "sync", [str(ROOT)], base=base, shared_base=str(self.shared)
        )
        self.assertEqual((len(held), busy), (2, []))
        for fd in held:
            os.close(fd)

    def test_a_run_of_another_account_against_the_same_cluster_stops(self):
        first = subprocess.Popen(
            [str(BIN / "ansible-playbook"), "-i", self.inventory("clone-a", "x-cluster"),
             "-e", "command='sleep 30'", str(self.play)],
            env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        self.addCleanup(first.kill)
        self.wait_for(str(self.shared / "cluster-x-cluster.lock"))
        other = {
            **self.env,
            "HOME": str(self.dir / "other-home"),
            "DEEPOPS_RUN_LOCKS": str(self.dir / "other-locks"),
        }
        second = self.run_play(inventory=self.inventory("clone-b", "x-cluster"), env=other)
        self.assertEqual(second.returncode, 4, second.stdout + second.stderr)
        self.assertIn(
            f"Another run against x-cluster is under way ({getpass.getuser()}, pid {first.pid}", second.stderr
        )
        self.assertNotIn("PLAY [", second.stdout)
        self.assertEqual(oct(os.stat(self.shared / "cluster-x-cluster.lock").st_mode & 0o777), "0o660")
        # A preview, and a run against another cluster, go on.
        self.assertEqual(
            self.run_play("--check", inventory=self.inventory("clone-c", "x-cluster"), env=other).returncode,
            0,
        )
        self.assertEqual(
            self.run_play(inventory=self.inventory("clone-d", "y-cluster"), env=other).returncode, 0
        )
        first.send_signal(signal.SIGINT)
        first.wait(timeout=unrecorded.TIMEOUT)
        third = self.run_play(inventory=self.inventory("clone-e", "x-cluster"), env=other)
        self.assertEqual(third.returncode, 0, third.stdout + third.stderr)
        self.assertNotIn("Only this account's deploy lock", third.stdout + third.stderr)

    def test_a_play_the_check_runs_opens_no_lock_outside_the_checks_scratch(self):
        """A check's test plays held the operator's checkouts lock shared, and a sync.py
        run meanwhile refused them: seven unrelated tests failed in a push train's check.
        Here the lock directories are the run's own, as scripts/check.sh sets them."""
        run = self.run_play(inventory=self.inventory("clone-a", "x-cluster"))
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertFalse(Path(self.env["HOME"], ".cache", "deepops").exists())
        made = {p.parent.name for p in self.dir.rglob("*") if p.name.endswith((".lock", ".flock"))}
        self.assertEqual(made, {"run-locks", "shared"})

    def test_the_check_gives_its_plays_lock_directories_in_its_scratch(self):
        text = (ROOT / "scripts" / "check.sh").read_text()
        self.assertIn(
            'export DEEPOPS_RUN_LOCKS="${logs}/run-locks" DEEPOPS_SHARED_LOCKS="${logs}/shared-locks"', text
        )
        if "DEEPOPS_RUN_LOCKS" in os.environ and "TMPDIR" in os.environ:  # run by the check
            scratch = os.path.dirname(os.environ["TMPDIR"])
            for name in ("DEEPOPS_RUN_LOCKS", "DEEPOPS_SHARED_LOCKS"):
                self.assertEqual(os.path.dirname(os.environ[name]), scratch, name)

    def test_a_lock_that_cannot_be_opened_stops_the_run(self):
        lock = run_lock.lock_path(["localhost,"], self.env["DEEPOPS_RUN_LOCKS"])
        os.makedirs(os.path.dirname(lock), mode=0o700)
        os.symlink(self.play, lock)  # never followed
        run = self.run_play()
        self.assertEqual(run.returncode, 4, run.stdout + run.stderr)
        self.assertIn("The deploy lock could not be taken (", run.stderr)
        self.assertNotIn("PLAY [", run.stdout)

    def test_without_the_shared_directory_a_run_says_so_and_holds_its_own(self):
        self.shared.rmdir()
        run = self.run_play(inventory=self.inventory("clone-a", "x-cluster"))
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        out = " ".join((run.stdout + run.stderr).split())
        self.assertIn("Only this account's deploy lock is held:", out)
        self.assertIn("against x-cluster is not seen", out)
        plain = self.run_play()  # no system ID declared: nothing to say
        self.assertNotIn("deploy lock", plain.stdout + plain.stderr)


if __name__ == "__main__":
    unittest.main()
