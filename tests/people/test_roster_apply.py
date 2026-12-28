"""people.py --apply (scripts/deepops/roster_apply.py): one edit committed, pushed, brought
into the clone deploys run from, deployed and checked; one that stopped is finished."""

import json
import contextlib
import importlib.util
import io
import os
import pwd
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import jinja2.nativetypes
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import roster_apply as ra  # noqa: E402
import sync  # noqa: E402

spec = importlib.util.spec_from_file_location("people_cli", ROOT / "scripts/deepops/people.py")
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)

ROSTER = """\
roles:
  admin: {description: sudo}
member_accounts: {cpu: {}, gpu: {}}
member_default_account: cpu
people:
  amy:
    uid: 1001
    roles: [admin]
"""


def git(repo, *args):
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


class Site(unittest.TestCase):
    """The site config: its origin, and the clone deploys run from."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        env = {f"GIT_{who}_{what}": value for who in ("AUTHOR", "COMMITTER")
               for what, value in (("NAME", "Op"), ("EMAIL", "op@example.invalid"))}  # fmt: skip
        env |= {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
        patch = mock.patch.dict("os.environ", env)
        patch.start()
        self.addCleanup(patch.stop)
        self.origin, self.config = self.d / "origin.git", self.d / "deepops" / "config"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        self.other = self.clone("other")
        (self.other / "people.yml").write_text(ROSTER)
        self.push(self.other, "start")
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.config)], check=True)

    def clone(self, name):
        subprocess.run(
            ["git", "clone", "-q", str(self.origin), str(self.d / name)], check=True, capture_output=True
        )
        return self.d / name

    def push(self, repo, message):
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", message)
        git(repo, "push", "-q", "origin", "HEAD:main")

    def pushed(self):
        return git(self.origin, "show", "main:people.yml")

    def people(self, *argv, finish=lambda *a, **k: 0):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(ra, "finish", finish),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            status = cli.main([*argv, "--file", str(self.config / "people.yml")])
        return status, out.getvalue() + err.getvalue()


class Publish(Site):
    def test_an_edit_is_made_on_the_origins_newest_roster_and_pushed(self):
        """The clone is behind: someone added bob since. Neither edit is lost, and the clone
        deploys read is not touched before sync.py moves it."""
        roster = self.other / "people.yml"
        roster.write_text(roster.read_text() + "  bob:\n    uid: 1002\n")
        self.push(self.other, "bob")
        done = []
        status, said = self.people("add", "cat", "--apply", finish=lambda *a, **k: done.append(a) or 0)
        self.assertEqual(status, 0, said)
        self.assertIn("  bob:", self.pushed())
        self.assertRegex(self.pushed(), r"  cat:\n    uid: 1003")
        self.assertEqual(git(self.origin, "log", "-1", "--format=%s", "main"), "feat(people): add cat")
        self.assertEqual((self.config / "people.yml").read_text(), ROSTER)
        self.assertEqual(git(self.config, "status", "--porcelain"), "")
        self.assertEqual(git(self.config, "worktree", "list").count("\n"), 0, "the worktree is gone")
        config, login, commit = done[0][:3]
        self.assertEqual((config, login, commit), (self.config, "cat", git(self.origin, "rev-parse", "main")))

    def test_someone_who_pushes_meanwhile_is_built_on(self):
        real, raced = ra.git, []

        def race(repo, *args, **kw):
            if args[0] == "push" and not raced:
                raced.append(1)
                roster = self.other / "people.yml"
                roster.write_text(roster.read_text() + "  bob:\n    uid: 1002\n")
                self.push(self.other, "bob")
            return real(repo, *args, **kw)

        with mock.patch.object(ra, "git", race):
            status, said = self.people("add", "cat", "--apply")
        self.assertEqual(status, 0, said)
        self.assertRegex(self.pushed(), r"(?s)  bob:\n    uid: 1002.*  cat:\n    uid: 1003")

    def test_a_refused_edit_or_push_applies_nothing(self):
        never = lambda *a, **k: self.fail("nothing was pushed")  # noqa: E731
        status, _ = self.people("add", "1234", "--apply", finish=never)
        self.assertEqual(status, 1)
        hook = self.origin / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\necho protected >&2\nexit 1\n")
        hook.chmod(0o755)
        status, said = self.people("add", "cat", "--apply", finish=never)
        self.assertEqual(status, 1)
        self.assertIn("protected", said)
        self.assertEqual(self.pushed() + "\n", ROSTER)

    def test_someone_there_already_is_still_carried_to_the_end(self):
        """No commit, and the rest runs: a second `role --grant` after a failed deploy."""
        seen = []
        status, _ = self.people("role", "amy", "--grant", "admin", "--apply",
                                finish=lambda *a, **k: seen.append(a[2]) or 0)  # fmt: skip
        self.assertEqual((status, seen), (0, [None]))

    def test_a_recorded_edit_is_in_the_history_though_it_changed_nothing(self):
        for record in (False, True):
            with self.subTest(record=record):
                status, commit = ra.publish(
                    self.config, lambda path: 0, "feat(people): again", say=lambda *_: None, record=record
                )
                self.assertEqual((status, commit is not None), (0, record))
        self.assertEqual(git(self.origin, "log", "-1", "--format=%s", "main").strip(), "feat(people): again")
        self.assertEqual(self.pushed(), ROSTER.strip())

    def test_an_operator_git_does_not_know_commits_by_their_account(self):
        git(self.config, "config", "user.useConfigOnly", "true")  # no guess from the host
        unknown = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_AUTHOR", "GIT_COMMITTER"))}
        with mock.patch.dict("os.environ", unknown, clear=True):
            status, said = self.people("add", "cat", "--apply")
        self.assertEqual(status, 0, said)
        login = pwd.getpwuid(os.getuid()).pw_name
        self.assertRegex(
            git(self.origin, "log", "-1", "--format=%an <%ae>", "main"), rf"^\S.* <{login}@\S+>$"
        )

    def test_without_apply_only_the_file_changes(self):
        status, said = self.people("add", "cat", finish=lambda *a, **k: self.fail("applied"))
        self.assertEqual(status, 0)
        self.assertIn("  cat:", (self.config / "people.yml").read_text())
        self.assertIn("deploy.py", said)
        self.assertEqual(self.pushed() + "\n", ROSTER)

    def test_every_edit_has_apply_and_a_message_the_standard_takes(self):
        checked = importlib.util.spec_from_file_location("cm", ROOT / "scripts/deepops/commit_message.py")
        cm = importlib.util.module_from_spec(checked)
        checked.loader.exec_module(cm)
        login = "a" * 32
        for argv in (["add", login], ["leave", login], ["leave", login, "--on", "2027-01-01"], ["leave", login, "--cancel"],
                     ["purge", login], ["account", login, "--add", "x"], ["role", login, "--grant", "x"], ["qos", login, "--grant", "x"],
                     ["quota-exception", "grant", login, "--path", "/home", "--factor", "2", "--reason", "r"],
                     ["quota-exception", "revoke", login]):  # fmt: skip
            args = cli.build_parser().parse_args([*argv, "--apply"])
            with self.subTest(argv=argv):
                subject = args.message(args)
                self.assertLessEqual(len(subject), 72)
                self.assertRegex(subject, r"^feat\(people\): [a-z]")


class Finish(Site):
    STEPS = ("sync.py", "deploy.py", "people-check.yml", "directory-password")
    KEYED = ("sync.py", "deploy.py", "people-check.yml", "people-key.yml")

    def run_finish(self, codes, **kw):
        """finish() with each program's exit status from CODES ({name in its argv: [status, ...]})."""
        ran, said = [], []

        def call(argv, **_):
            text = " ".join(map(str, argv))
            name = next(n for n in {*self.STEPS, *self.KEYED} if f"/{n}" in text)
            ran.append(text)
            left = codes.get(name) or [0]
            return types.SimpleNamespace(returncode=left.pop(0) if len(left) > 1 else left[0])

        program = self.d / "directory-password"
        program.write_text("")
        with mock.patch.object(ra.move_config, "__defaults__", (said.append, call, lambda s: None)), \
                mock.patch.object(ra.run_deploy, "__defaults__", (call,)), \
                mock.patch.object(ra.run_playbook, "__defaults__", (call,)), \
                mock.patch.object(ra.first_password, "__defaults__", (said.append, call)), \
                mock.patch.object(ra.deploy, "become_password", lambda prompt: ""):  # fmt: skip
            status = ra.finish(self.config, "amy", None, password_command=str(program), say=said.append, **kw)
        return status, ran, "\n".join(said)

    def test_every_step_runs_in_its_order(self):
        status, ran, said = self.run_finish({})
        self.assertEqual(status, 0, said)
        order = [next(n for n in self.STEPS if f"/{n}" in r) for r in ran]
        self.assertEqual(order, list(self.STEPS))
        self.assertIn("--config-only", ran[0], "an account brings no newer deepops")
        self.assertIn("--only roster", ran[1])
        self.assertIn("--first amy", ran[3])
        self.assertIn("ready to use", said)

    def test_a_running_deploy_is_waited_for(self):
        status, ran, _ = self.run_finish({"sync.py": [sync.BUSY, sync.BUSY, 0]})
        self.assertEqual((status, sum("sync.py" in r for r in ran)), (0, 3))

    def test_a_step_that_fails_stops_it_and_says_how_to_finish(self):
        for name, steps in {
            "sync.py": 1,
            "deploy.py": 2,
            "people-check.yml": 3,
            "directory-password": 4,
        }.items():
            with self.subTest(step=name):
                status, ran, said = self.run_finish({name: [1]})
                self.assertEqual((status, len(ran)), (1, steps))
                self.assertIn("people.py apply amy", said)
                self.assertNotIn("ready", said)

    def test_a_key_goes_into_the_home_in_place_of_a_password(self):
        key = 'ssh-ed25519 AAAA amy\'s "laptop"'
        status, ran, said = self.run_finish({}, key=key)
        self.assertEqual(status, 0, said)
        order = [next(n for n in self.KEYED if f"/{n}" in r) for r in ran]
        self.assertEqual(order, list(self.KEYED))
        variables = json.loads(ran[3][ran[3].index("{") :])
        self.assertEqual(variables, {"people_key_login": "amy", "people_key": key})
        self.assertIn("No password was made", said)

    def test_the_key_playbook_leaves_a_key_someone_has(self):
        """Its two shell scripts, run on a home of our own (not as root, nor as someone else)."""
        play = yaml.safe_load((ROOT / "playbooks/utilities/people-key.yml").read_text())[0]
        task = next(t for t in play["tasks"] if "change_command" in t)["change_command"]
        home = self.d / "home"
        home.mkdir()
        key = "ssh-ed25519 AAAA it's $(id) 100%"

        def words(expression):
            env = jinja2.nativetypes.NativeEnvironment()
            return env.from_string(expression).render(_as_them=["sh", "-c"], _home=str(home), people_key=key)

        self.assertNotEqual(subprocess.run(words(task["unless"]), check=False).returncode, 0)
        subprocess.run(words(task["argv"]), check=True)
        written = home / ".ssh" / "authorized_keys"
        self.assertEqual(written.read_text(), key + "\n")
        self.assertEqual(
            (written.stat().st_mode & 0o777, written.parent.stat().st_mode & 0o777), (0o600, 0o700)
        )
        self.assertEqual(subprocess.run(words(task["unless"]), check=False).returncode, 0)

    def test_someone_who_goes_is_deployed_and_given_nothing(self):
        status, ran, said = self.run_finish({}, active=lambda: False)
        self.assertEqual((status, len(ran)), (0, 2))
        self.assertNotIn("ready", said)


if __name__ == "__main__":
    unittest.main()
