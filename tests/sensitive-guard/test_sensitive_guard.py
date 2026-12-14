"""Tests for scripts/deepops/sensitive_guard.py against throwaway git repositories."""

import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

GUARD = Path(__file__).resolve().parents[2] / "scripts" / "deepops" / "sensitive_guard.py"
PRE_PUSH = GUARD.parent / "pre-push.sh"
# The user's own git configuration (deepops.sensitivePatterns among it) stays out.
ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
ENV.pop("DEEPOPS_SENSITIVE_PATTERNS", None)
# Secret-shaped strings are assembled at run time so this file never trips the guard.
SLACK_TOKEN = "xo" + "xb-" + "1234567890-abcdefghij"
SITE_HOST = "login.site" + ".invalid"


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "Test")
        site = self.repo / "config"
        site.mkdir()
        (site / "vars.yml").write_text(
            textwrap.dedent("""\
            other: 1
            user_map:
              alice01: U1
              'bob-x': U2
              shared: U3
              carol9:
                team: blue
            after: 2
            servers:
              lab:
                head: 203.0.113.17  # a comment
                node1: "203.0.113.200"
            end: 3
            """)
        )
        (site / "sensitive-patterns").write_text(
            textwrap.dedent(f"""\
            # comment
            literal:{SITE_HOST}==>cluster.example.com
            regex:(?<![0-9A-Za-z])48123(?![0-9A-Za-z])==>3001
            keys:vars.yml:user_map==>user
            allow:shared
            regex:(?i)\\blabsite\\b==>site
            addresses:vars.yml:servers==>A.B.C.D
            """)
        )
        (self.repo / ".gitignore").write_text("config/\n")
        self.commit("base", {"README": "hello\n"})

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.repo, check=True, capture_output=True, text=True, env=ENV
        ).stdout

    def commit(self, message, files):
        for name, content in files.items():
            (self.repo / name).write_text(content)
            self.git("add", name)
        # The pre-push hook checks the message standard too (commit_message.py).
        self.git("commit", "-q", "-m", f"test: {message}")

    def guard(self, *args, stdin=None, env=None):
        run = subprocess.run(
            [sys.executable, str(GUARD), *args],
            cwd=self.repo,
            input=stdin if stdin is not None else "",
            text=True,
            capture_output=True,
            env={**ENV, **(env or {})},
        )
        return run.returncode, run.stdout + run.stderr

    def test_staged_clean_and_dirty(self):
        (self.repo / "a.txt").write_text("generic text\n")
        self.git("add", "a.txt")
        self.assertEqual(self.guard("staged")[0], 0)
        (self.repo / "b.txt").write_text(f"ok\nssh {SITE_HOST} -p 48123\n")
        self.git("add", "b.txt")
        code, out = self.guard("staged")
        self.assertEqual(code, 1)
        self.assertIn("b.txt:2: site rule 2", out)
        self.assertIn("b.txt:2: site rule 3", out)
        self.assertNotIn(SITE_HOST, out)

    def test_port_rule_ignores_longer_numbers(self):
        (self.repo / "c.txt").write_text("sha 1481232 and a48123b\n")
        self.git("add", "c.txt")
        self.assertEqual(self.guard("staged")[0], 0)

    def test_account_keys_are_words(self):
        (self.repo / "d.txt").write_text("alice012 bob-xy\n")
        self.git("add", "d.txt")
        self.assertEqual(self.guard("staged")[0], 0)
        (self.repo / "d2.txt").write_text("a shared account\n")
        self.git("add", "d2.txt")
        self.assertEqual(self.guard("staged")[0], 0)
        (self.repo / "e.txt").write_text("job of alice01 and bob-x\n")
        self.git("add", "e.txt")
        self.assertEqual(self.guard("staged")[0], 1)

    def test_a_korean_particle_hides_no_word(self):
        """2026-12-14: Python's \\w counts Hangul, so 'alice01님' and 'LabSite의' passed."""
        (self.repo / "k.txt").write_text("alice01님이 LabSite의 노드\n")
        self.git("add", "k.txt")
        code, out = self.guard("staged")
        self.assertEqual(code, 1, out)
        self.assertIn("site rule 4", out)
        self.assertIn("site rule 6", out)

    def test_every_listed_server_address_is_refused(self):
        (self.repo / "m.txt").write_text("203.0.113.1 and 203.0.113.170 and 1203.0.113.17\n")
        self.git("add", "m.txt")
        self.assertEqual(self.guard("staged")[0], 0, "only the listed addresses, whole")
        (self.repo / "n.txt").write_text("ping 203.0.113.200; ssh 203.0.113.17\n")
        self.git("add", "n.txt")
        code, out = self.guard("staged")
        self.assertEqual(code, 1)
        self.assertIn("site rule 7", out)
        self.assertNotIn("203.0.113", out)

    def test_only_direct_keys_are_accounts(self):
        (self.repo / "g.txt").write_text("the team is blue\n")
        self.git("add", "g.txt")
        self.assertEqual(self.guard("staged"), (0, ""))
        (self.repo / "h.txt").write_text("ask carol9\n")
        self.git("add", "h.txt")
        self.assertEqual(self.guard("staged")[0], 1)

    def test_builtin_secret_and_allow_pragma(self):
        (self.repo / "f.txt").write_text(f"token {SLACK_TOKEN}\n")
        self.git("add", "f.txt")
        code, out = self.guard("staged")
        self.assertEqual(code, 1)
        self.assertIn("Slack token", out)
        self.assertNotIn(SLACK_TOKEN, out)
        (self.repo / "f.txt").write_text(f"token {SLACK_TOKEN}  # sensitive-guard: allow\n")
        self.git("add", "f.txt")
        self.assertEqual(self.guard("staged")[0], 0)

    def test_file_name_is_checked(self):
        (self.repo / f"{SITE_HOST}.md").write_text("x\n")
        self.git("add", ".")
        code, out = self.guard("staged")
        self.assertEqual(code, 1)
        self.assertIn("(file name)", out)

    def test_message(self):
        msg = self.repo / "MSG"
        msg.write_text("feat: open port 48123\n")
        self.assertEqual(self.guard("message", str(msg))[0], 1)
        # -m "#..." keeps the line in the commit, so a "#" line is message too.
        msg.write_text("fix\n\n#48123 was down\n")
        self.assertEqual(self.guard("message", str(msg))[0], 1)
        # Below the scissors is the diff `commit -v` shows: a line it removes is no leak.
        msg.write_text("fix: generic\n# ------------------------ >8 ------------------------\n-port 48123\n")
        self.assertEqual(self.guard("message", str(msg))[0], 0)
        # The editor template's comment lines (they list untracked names) are stripped by git.
        template = "# Please enter the commit message for your changes. Lines starting\n# with '#' will {}\n"
        msg.write_text("fix: generic\n" + template.format("be ignored, and an empty message aborts the commit.")
                       + "# Untracked files:\n#\tport-48123.txt\n")  # fmt: skip
        self.assertEqual(self.guard("message", str(msg))[0], 0)
        # With commit.cleanup=whitespace git keeps those lines, so they are scanned.
        msg.write_text("fix: generic\n" + template.format("be kept; you may remove them yourself if you want to.")
                       + "#\tport-48123.txt\n")  # fmt: skip
        self.assertEqual(self.guard("message", str(msg))[0], 1)

    def test_renamed_binary_and_plus_lines(self):
        self.commit("other", {"other.txt": "x\n"})
        self.git("mv", "other.txt", f"{SITE_HOST}.txt")
        code, out = self.guard("staged")
        self.assertEqual((code, "(file name)" in out), (1, True), "a pure rename keeps its new name")
        self.git("reset", "-q", "--hard")
        (self.repo / "blob.dat").write_bytes(b"\x00\x01" + f"host {SITE_HOST} here".encode() + b"\x00")
        self.git("add", "blob.dat")
        code, out = self.guard("staged")
        self.assertEqual((code, "blob.dat (binary)" in out), (1, True))
        self.git("commit", "-qm", "test: bin")
        self.assertEqual(self.guard("history", "HEAD", "^HEAD~1")[0], 1)
        self.assertEqual(self.guard("tree")[0], 1)
        self.git("rm", "-q", "blob.dat")
        self.git("commit", "-qm", "test: rm")
        # An added line that starts with "++ " is a line, not a file header.
        (self.repo / "p.txt").write_text("++ port 48123\nfine\n")
        self.git("add", "p.txt")
        code, out = self.guard("staged")
        self.assertEqual((code, "p.txt:1: site rule 3" in out), (1, True), out)

    def test_utf16_compressed_and_quoted_names_are_read(self):
        # Each passed every mode: UTF-16 has no ASCII run, compressed text none at all,
        # and a quoted name was never matched to its blob.
        import gzip
        import io
        import zipfile

        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("word/document.xml", f"<t>{SITE_HOST}</t>" * 50)
        files = {
            "u16.txt": f"host {SITE_HOST}\n".encode("utf-16-le"),
            "u16be.txt": f"host {SITE_HOST}\n".encode("utf-16-be"),
            "notes.gz": gzip.compress(f"host {SITE_HOST}\n".encode() * 50),
            "doc.docx": packed.getvalue(),
            'q"uoted.bin': b"\x00\x01" + f"host {SITE_HOST}".encode() + b"\x00",
        }
        for name, data in files.items():
            with self.subTest(name=name):
                (self.repo / name).write_bytes(data)
                self.git("add", name)
                code, out = self.guard("staged")
                self.assertEqual(code, 1, out)
                self.assertIn(name, out)
                self.git("commit", "-qm", "test: bin")
                self.assertEqual(self.guard("history", "HEAD", "^HEAD~1")[0], 1, name)
                self.assertEqual(self.guard("tree")[0], 1, name)
                self.git("rm", "-q", name)
                self.git("commit", "-qm", "test: rm")

    def test_history_and_push(self):
        base = self.git("rev-parse", "HEAD").strip()
        self.commit("add docs", {"g.txt": "fine\n"})
        self.assertEqual(self.guard("history", "HEAD", f"^{base}")[0], 0)
        self.commit(f"mention {SITE_HOST}", {"h.txt": "fine\n"})
        code, out = self.guard("history", "HEAD", f"^{base}")
        self.assertEqual(code, 1)
        self.assertIn("message:1: site rule 2", out)
        head = self.git("rev-parse", "HEAD").strip()
        stdin = f"refs/heads/main {head} refs/heads/main {base}\n"
        self.assertEqual(self.guard("push", stdin=stdin)[0], 1)
        delete = f"(delete) {'0' * 40} refs/heads/old {base}\n"
        self.assertEqual(self.guard("push", stdin=delete)[0], 0)
        self.assertEqual(self.guard("push")[0], 2, "no refs at all is not a clean push")

    def remote(self):
        remote = Path(self.tmp.name + "-remote")
        self.addCleanup(subprocess.run, ["rm", "-rf", str(remote)])
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True, env=ENV)
        self.git("remote", "add", "origin", str(remote))
        self.git("push", "-q", "origin", "main")
        (self.repo / ".git" / "hooks" / "pre-push").symlink_to(PRE_PUSH)

    def push(self, *refspec):
        run = subprocess.run(
            ["git", "push", "-q", "origin", *refspec], cwd=self.repo, capture_output=True, text=True, env=ENV
        )
        return run.returncode, run.stdout + run.stderr

    def test_a_push_from_a_detached_head_is_checked(self):
        # The workflow branch-guard asks for: commit on a detached HEAD, push HEAD:main.
        # Under pre-commit nothing was checked (no branch held the commit).
        self.remote()
        self.git("checkout", "-q", "--detach")
        self.commit("leak", {"k.txt": "port 48123\n"})
        code, out = self.push("HEAD:main")
        self.assertNotEqual(code, 0, out)
        self.assertIn("k.txt:1: site rule 3", out)
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.commit("fine", {"k.txt": "fine\n"})
        self.assertEqual(self.push("HEAD:main")[0], 0)

    def test_the_guards_of_the_tree_that_pushes(self):
        """The hook runs where setup.sh linked it, the main worktree, which can be far
        behind the worktree pushing: its old guard refused a word a fixed one allows
        (2026-12-14). It runs the pushing tree's own guards where it has them."""
        self.remote()
        own = self.repo / "scripts" / "deepops"
        own.mkdir(parents=True)
        for name in ("sensitive_guard.py", "no_silent_revert.py", "commit_message.py"):
            (own / name).write_text(f"#!/bin/sh\ncat >/dev/null\necho 'own {name}' >&2\n")
            (own / name).chmod(0o755)
        self.commit("own guards", {"k.txt": "port 48123\n"})
        code, out = self.push("HEAD:main")
        self.assertEqual(code, 0, out)
        self.assertIn("own sensitive_guard.py", out)

    def test_a_peers_unpushed_branch_does_not_block_a_push(self):
        self.remote()
        self.git("checkout", "-q", "-b", "peer-wip")
        self.commit("peer leak", {"k.txt": "port 48123\n"})
        self.git("checkout", "-q", "main")
        self.commit("mine", {"m.txt": "fine\n"})
        code, out = self.push("main")
        self.assertEqual(code, 0, out)

    def test_a_linked_worktree_reads_the_site_rules(self):
        # config/ is git-ignored, so only the main worktree has it.
        linked = Path(self.tmp.name + "-linked")
        self.addCleanup(subprocess.run, ["rm", "-rf", str(linked)])
        self.git("worktree", "add", "-q", "--detach", str(linked))
        (linked / "w.txt").write_text(f"ssh {SITE_HOST}\n")
        subprocess.run(["git", "add", "w.txt"], cwd=linked, check=True, env=ENV)
        run = subprocess.run(
            [sys.executable, str(GUARD), "staged"], cwd=linked, capture_output=True, text=True, env=ENV
        )
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)

    def test_every_sites_rules_apply_at_once(self):
        """A checkout serves several sites: a second site's file, named in git config (one
        value per site) or the environment, adds its rules to this checkout's own."""
        other = Path(self.tmp.name + "-other")
        other.mkdir()
        self.addCleanup(subprocess.run, ["rm", "-rf", str(other)])
        (other / "sensitive-patterns").write_text("regex:\\bnode-of-b\\b==>node01\n")
        (self.repo / "k.txt").write_text("ssh node-of-b\n")
        self.git("add", "k.txt")
        self.assertEqual(self.guard("staged")[0], 0, "not named yet")
        self.git("config", "--add", "deepops.sensitivePatterns", str(other / "sensitive-patterns"))
        code, out = self.guard("staged")
        self.assertEqual(code, 1, out)
        (self.repo / "k.txt").write_text(f"ssh {SITE_HOST}\n")
        self.git("add", "k.txt")
        self.assertEqual(self.guard("staged")[0], 1, "this checkout's own rules still apply")
        self.git("config", "--unset-all", "deepops.sensitivePatterns")
        (self.repo / "k.txt").write_text("ssh node-of-b\n")
        self.git("add", "k.txt")
        env = {
            "DEEPOPS_SENSITIVE_PATTERNS": os.pathsep.join(["/nonexistent", str(other / "sensitive-patterns")])
        }
        self.assertEqual(self.guard("staged", env=env)[0], 1)
        self.assertIn("node-of-b", self.guard("replace-text", env=env)[1])

    def test_tree(self):
        self.assertEqual(self.guard("tree")[0], 0)
        self.commit("bad", {"i.txt": "port 48123\n"})
        self.assertEqual(self.guard("tree")[0], 1)

    def test_no_site_and_missing_site_file(self):
        (self.repo / "j.txt").write_text("port 48123\n")
        self.git("add", "j.txt")
        self.assertEqual(self.guard("--no-site", "staged")[0], 0)
        self.assertEqual(
            self.guard("staged", env={"DEEPOPS_SENSITIVE_PATTERNS": str(self.repo / "nope")})[0],
            1,
            "a named file that is missing leaves this checkout's own rules",
        )
        self.assertEqual(self.guard("--patterns", str(self.repo / "nope"), "staged")[0], 2)

    def test_a_public_rule_passes_only_in_the_sites_public_repositories(self):
        patterns = self.repo / "config" / "sensitive-patterns"
        patterns.write_text(patterns.read_text() + "public:regex:(?i)labname==>example\n")
        self.commit("name", {"n.txt": "the LabName docs, port 48123\n"})
        code, out = self.guard("tree")
        self.assertEqual((code, out.count("site rule")), (1, 2), out)
        code, out = self.guard("--site-public", "tree")
        self.assertEqual((code, out.count("site rule")), (1, 1), "only the public rule passes")
        # As pre-commit runs a hook: its args after the entry's mode, then the file.
        message = self.repo / "MSG"
        message.write_text("docs: the LabName pages\n")
        self.assertEqual(self.guard("message", str(message))[0], 1)
        self.assertEqual(self.guard("message", "--site-public", str(message))[0], 0)
        self.assertIn("labname==>example", self.guard("replace-text")[1], "history is scrubbed of it")

    def test_the_private_repositorys_own_name_never_passes(self):
        """2026-12-14: a site's public docs named its private config repository; the
        site's public: rules let its name through. The repository holding the site file
        is refused by its own name everywhere, its site's public repositories too."""
        site = self.repo / "config"
        subprocess.run(["git", "init", "-q"], cwd=site, check=True, env=ENV)
        subprocess.run(["git", "remote", "add", "origin", "git@example.com:org/lab-cluster-config.git"],
                       cwd=site, check=True, env=ENV)  # fmt: skip
        patterns = site / "sensitive-patterns"
        patterns.write_text(patterns.read_text() + "public:regex:(?i)\\blab\\b==>example\n")
        self.commit("repos", {"r.txt": "settings: Lab-Cluster-Config (private)\n"})
        for public in ((), ("--site-public",)):
            code, out = self.guard(*public, "tree")
            self.assertEqual(code, 1, out)
            self.assertIn("private repository's name", out)
        self.commit("repos", {"r.txt": "the lab-cluster-configs and lab-cluster-config2 differ\n"})
        self.assertEqual(self.guard("--site-public", "tree")[0], 0, "only the whole name")

    def test_a_hooks_git_environment_names_no_other_repository(self):
        """2026-12-14: under a hook git sets GIT_DIR to the repository being committed, so
        the site file's own repository was read as that one, and its name refused."""
        self.git("remote", "add", "origin", "git@example.com:org/tools.git")
        site = self.repo / "config"
        subprocess.run(["git", "init", "-q"], cwd=site, check=True, env=ENV)
        subprocess.run(["git", "remote", "add", "origin", "git@example.com:org/lab-cluster-config.git"],
                       cwd=site, check=True, env=ENV)  # fmt: skip
        message = self.repo / "MSG"
        message.write_text("feat: the tools of lab-cluster-config\n")
        hook = {"GIT_DIR": str(self.repo / ".git")}
        self.assertEqual(self.guard("message", str(message), env=hook)[0], 1)
        message.write_text("feat: the tools, as tools does\n")
        self.assertEqual(self.guard("message", str(message), env=hook), (0, ""))

    def test_replace_text(self):
        code, out = self.guard("replace-text")
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(lines[0], f"{SITE_HOST}==>cluster.example.com")
        self.assertEqual(lines[1], "regex:(?<![0-9A-Za-z])48123(?![0-9A-Za-z])==>3001")
        self.assertTrue(
            lines[2].startswith("regex:")
            and "alice01" in lines[2]
            and lines[2].endswith("==>user")
            and "shared" not in lines[2]
        )
        self.assertEqual(lines[3], "regex:(?i)\\blabsite\\b==>site")
        self.assertEqual(
            lines[4], r"regex:(?<![0-9.])(?:203\.0\.113\.200|203\.0\.113\.17)(?![0-9])==>A.B.C.D"
        )
        self.assertEqual(len(lines), 5)

    def test_an_empty_roster_guards_no_names_and_is_no_error(self):
        """A cluster before its first person (people: {}) commits like any other."""
        (self.repo / "config" / "vars.yml").write_text("user_map: {}  # none yet\nservers:\n  a: 192.0.2.1\n")
        self.assertEqual(self.guard("tree")[0], 0)

    def test_bad_rule(self):
        for bad in (
            "nonsense\n",
            "regex:([==>x\n",
            "keys:vars.yml:missing==>x\n",
            "addresses:vars.yml:missing==>x\n",
            "glob:*==>x\n",
        ):
            (self.repo / "config" / "sensitive-patterns").write_text(bad)
            self.assertEqual(self.guard("tree")[0], 2, bad)


class HookManifestTest(unittest.TestCase):
    """The published hooks (.pre-commit-hooks.yaml) and this repository's own local hooks
    must run the guard the same way."""

    def test_local_hooks_match_published_hooks(self):
        import yaml

        root = GUARD.parents[2]
        published = {h["id"]: h for h in yaml.safe_load((root / ".pre-commit-hooks.yaml").read_text())}
        config = yaml.safe_load((root / ".pre-commit-config.yaml").read_text())
        local = {
            h["id"]: h
            for repo in config["repos"]
            if repo["repo"] == "local"
            for h in repo["hooks"]
            if h["id"].startswith("sensitive-guard")
        }
        self.assertTrue(local)
        for hook_id, hook in local.items():
            self.assertIn(hook_id, published)
            for key in ("entry", "pass_filenames", "always_run"):
                self.assertEqual(hook.get(key), published[hook_id].get(key), f"{hook_id} {key}")
            self.assertEqual(hook.get("stages", ["pre-commit"]), published[hook_id]["stages"], hook_id)


if __name__ == "__main__":
    unittest.main()
