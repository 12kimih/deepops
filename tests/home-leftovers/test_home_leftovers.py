"""roles/home_leftovers: what a rule takes from a home, and what it leaves, on scratch
homes the test's own user owns (the module acts as each person; here as itself)."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
from ansible_yaml import render, role_vars  # noqa: E402

mod = in_tree.load("roles/home_leftovers/library/home_leftovers.py")

BLOCK = (
    "# Added by Warewulf  2024-07-22\nHost *\n   IdentityFile ~/.ssh/cluster\n   StrictHostKeyChecking=no\n"
)
CSH_BLOCK = (
    "# Added by Warewulf 2024-07-22\nHost *\n   IdentityFile ~/.ssh/cluster\n   StrictHostKeyChecking=no\n"
)
CONDA = {
    "name": "conda",
    "blocks": [
        {
            "path": ".bashrc",
            "begin": "# >>> conda initialize >>>$",
            "text": "# >>> conda initialize >>>\n(?:(?!# <<<).*\n)*?# <<< conda initialize <<<\n",
            "names": ["/opt/anaconda3/"],
        }
    ],
}


def known():
    return role_vars("home_leftovers")["home_leftovers_known"]


def ww3():
    return mod.check_rules([dict(known()["warewulf3-cluster-key"], name="warewulf3-cluster-key")])


def keygen(where, kind="ed25519", comment="Warewulf Cluster key"):
    subprocess.run(["ssh-keygen", "-q", "-t", kind, "-N", "", "-C", comment, "-f", str(where)], check=True)


class Rules(unittest.TestCase):
    def test_known_rules_are_valid(self):
        for name, rule in known().items():
            mod.check_rules([dict(rule, name=name)])

    def test_names_resolve_and_site_rules_pass_through(self):
        variables = dict(role_vars("home_leftovers"), home_leftovers=["warewulf3-cluster-key", CONDA])
        rules = render("{{ _home_leftovers_rules }}", variables)
        self.assertEqual([r["name"] for r in rules], ["warewulf3-cluster-key", "conda"])
        self.assertIn("blocks", rules[0])

    def test_a_path_outside_the_home_is_refused(self):
        for path in ("/etc/passwd", "../x", ".ssh/../../x", ""):
            with self.assertRaises(mod.RuleError):
                mod.check_rules([{"name": "r", "files": [{"path": path, "text": "x"}]}])

    def test_a_file_entry_needs_one_way_to_match(self):
        with self.assertRaises(mod.RuleError):
            mod.check_rules([{"name": "r", "files": [{"path": "a"}]}])
        with self.assertRaises(mod.RuleError):
            mod.check_rules([{"name": "r", "files": [{"path": "a", "text": "x", "key_comment": "y"}]}])


class Judge(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        keygen(self.tmp / "cluster", "ed25519")
        self.key = (self.tmp / "cluster").read_bytes()
        self.pub = (self.tmp / "cluster.pub").read_bytes()

    def judge(self, found, rules=None):
        return mod.judge((rules or ww3())[0], found)

    def test_everything_the_script_made_goes(self):
        found = {
            ".ssh/cluster": self.key,
            ".ssh/cluster.pub": self.pub,
            ".ssh/config": BLOCK.encode(),
            ".ssh/authorized_keys": self.pub,
        }
        v = self.judge(found)
        self.assertEqual(
            set(v["remove"]), {".ssh/cluster", ".ssh/cluster.pub", ".ssh/config", ".ssh/authorized_keys"}
        )
        self.assertEqual(v["edit"], {})
        self.assertEqual(v["kept"], {})
        self.assertEqual(v["remove"][".ssh/config"][1], [BLOCK])
        self.assertIsNone(v["remove"][".ssh/cluster"][1])

    def test_the_persons_own_lines_and_settings_stay(self):
        own = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOwn own@laptop\n"
        config = "Host git\n  User me\n\n" + CSH_BLOCK
        found = {
            ".ssh/cluster": self.key,
            ".ssh/cluster.pub": self.pub,
            ".ssh/config": config.encode(),
            ".ssh/authorized_keys": own.encode() + self.pub,
        }
        v = self.judge(found)
        self.assertEqual(v["edit"][".ssh/config"][0], "Host git\n  User me\n\n")
        self.assertEqual(v["edit"][".ssh/authorized_keys"][0], own)
        self.assertIn(".ssh/cluster", v["remove"])

    def test_an_edited_block_stays_and_so_does_the_key(self):
        config = BLOCK.replace("StrictHostKeyChecking=no", "StrictHostKeyChecking=yes")
        found = {
            ".ssh/cluster": self.key,
            ".ssh/cluster.pub": self.pub,
            ".ssh/config": config.encode(),
            ".ssh/authorized_keys": self.pub,
        }
        v = self.judge(found)
        self.assertEqual(v["remove"], {})
        self.assertEqual(v["edit"], {})
        self.assertIn("differs", v["kept"][".ssh/config"])
        self.assertIn("named in .ssh/config", v["kept"][".ssh/cluster"])
        self.assertEqual(v["kept"][".ssh/cluster.pub"], ".ssh/cluster stays")
        self.assertEqual(v["kept"][".ssh/authorized_keys"], ".ssh/cluster stays")

    def test_a_key_another_host_uses_stays(self):
        config = BLOCK + "Host git.example.org\n  IdentityFile ~/.ssh/cluster\n"
        found = {".ssh/cluster": self.key, ".ssh/cluster.pub": self.pub, ".ssh/config": config.encode()}
        v = self.judge(found)
        self.assertEqual(v["edit"][".ssh/config"][0], "Host git.example.org\n  IdentityFile ~/.ssh/cluster\n")
        self.assertIn(".ssh/cluster", v["kept"])
        self.assertNotIn(".ssh/cluster.pub", v["remove"])

    def test_a_key_of_its_own_comment_stays(self):
        keygen(self.tmp / "mine", "ed25519", comment="me@laptop")
        found = {
            ".ssh/cluster": (self.tmp / "mine").read_bytes(),
            ".ssh/cluster.pub": (self.tmp / "mine.pub").read_bytes(),
        }
        v = self.judge(found)
        self.assertEqual(v["remove"], {})
        self.assertEqual(v["kept"][".ssh/cluster"], "differs from the generated one")

    def test_a_key_with_a_passphrase_stays(self):
        subprocess.run(
            [
                "ssh-keygen",
                "-q",
                "-t",
                "ed25519",
                "-N",
                "secret",
                "-C",
                "Warewulf Cluster key",
                "-f",
                str(self.tmp / "p"),
            ],
            check=True,
        )
        self.assertIsNone(mod.key_comment((self.tmp / "p").read_bytes()))

    def test_an_rsa_key_is_read(self):
        keygen(self.tmp / "rsa", "rsa")
        self.assertEqual(
            mod.key_comment((self.tmp / "rsa").read_bytes()), ("ssh-rsa", "Warewulf Cluster key")
        )
        self.assertEqual(
            mod.key_comment((self.tmp / "rsa.pub").read_bytes()), ("ssh-rsa", "Warewulf Cluster key")
        )

    def test_an_authorized_line_without_its_key_goes(self):
        v = self.judge({".ssh/authorized_keys": b"own-key-line\n" + self.pub})
        self.assertEqual(v["edit"][".ssh/authorized_keys"], ("own-key-line\n", [self.pub.decode()]))

    def test_a_path_not_looked_into_is_reported(self):
        v = self.judge({".ssh/config": "not a regular file", ".ssh/cluster": "not the person's"})
        self.assertEqual(v["kept"], {".ssh/config": "not a regular file", ".ssh/cluster": "not the person's"})

    def test_a_conda_block_goes_only_where_it_names_the_removed_tree(self):
        rules = mod.check_rules([CONDA])
        ours = "# >>> conda initialize >>>\n__conda_setup=\"$('/opt/anaconda3/bin/conda' 'shell.bash' 'hook')\"\n# <<< conda initialize <<<\n"
        other = ours.replace("/opt/anaconda3/", "/home/me/miniforge3/")
        v = mod.judge(rules[0], {".bashrc": ("export A=1\n" + ours).encode()})
        self.assertEqual(v["edit"][".bashrc"][0], "export A=1\n")
        v = mod.judge(rules[0], {".bashrc": ("export A=1\n" + other).encode()})
        self.assertEqual(v["edit"], {})
        self.assertEqual(v["kept"], {})
        v = mod.judge(rules[0], {".bashrc": b"# >>> conda initialize >>>\nunfinished\n"})
        self.assertIn("differs", v["kept"][".bashrc"])


class Apply(unittest.TestCase):
    """The run on a home of the test's own user."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.home = self.tmp / "home"
        (self.home / ".ssh").mkdir(parents=True)
        keygen(self.home / ".ssh" / "cluster", "rsa")
        pub = (self.home / ".ssh" / "cluster.pub").read_text()
        (self.home / ".ssh" / "authorized_keys").write_text("own-key-line\n" + pub)
        (self.home / ".ssh" / "authorized_keys").chmod(0o640)
        (self.home / ".ssh" / "config").write_text(BLOCK)
        self.record = self.tmp / "state" / "home-leftovers.jsonl"
        self.login = __import__("pwd").getpwuid(os.getuid()).pw_name

    def run_module(self, apply):
        return mod.run(ww3(), {self.login: str(self.home)}, str(self.record), apply)

    def test_check_mode_changes_nothing(self):
        before = sorted(p.name for p in (self.home / ".ssh").iterdir())
        result = self.run_module(apply=False)
        self.assertTrue(result["changed"])
        self.assertEqual(sorted(p.name for p in (self.home / ".ssh").iterdir()), before)
        self.assertFalse(self.record.exists())
        self.assertIn("-   StrictHostKeyChecking=no", result["diff"]["prepared"])

    def test_apply_removes_keeps_the_mode_and_records(self):
        result = self.run_module(apply=True)
        self.assertEqual(sorted(p.name for p in (self.home / ".ssh").iterdir()), ["authorized_keys"])
        keys = self.home / ".ssh" / "authorized_keys"
        self.assertEqual(keys.read_text(), "own-key-line\n")
        self.assertEqual(keys.stat().st_mode & 0o777, 0o640)
        entries = [json.loads(line) for line in self.record.read_text().splitlines()]
        self.assertEqual(
            {e["path"] for e in entries},
            {".ssh/cluster", ".ssh/cluster.pub", ".ssh/config", ".ssh/authorized_keys"},
        )
        key = next(e for e in entries if e["path"] == ".ssh/cluster")
        self.assertEqual(set(key) - {"time", "login", "rule", "path", "action"}, {"sha256"})
        self.assertEqual(self.record.stat().st_mode & 0o777, 0o600)
        self.assertEqual(result["counts"]["warewulf3-cluster-key: removed .ssh/cluster"], 1)
        # A second run finds nothing.
        self.assertFalse(self.run_module(apply=True)["changed"])

    def test_a_key_an_included_config_names_stays(self):
        # ssh_config(5): a relative Include is under ~/.ssh, globs expand, nesting follows.
        ssh = self.home / ".ssh"
        (ssh / "config").write_text("Include config.d/*.conf\n" + BLOCK)
        (ssh / "config.d").mkdir()
        (ssh / "config.d" / "a.conf").write_text("Include ~/.ssh/deeper\n")
        (ssh / "deeper").write_text("Host hub\n  IdentityFile ~/.ssh/cluster\n")
        result = self.run_module(apply=True)
        self.assertTrue((ssh / "cluster").exists(), result)
        self.assertTrue((ssh / "cluster.pub").exists())
        self.assertNotIn("Added by Warewulf", (ssh / "config").read_text())

    def test_an_include_outside_the_home_is_not_followed(self):
        self.assertEqual(mod.ssh_includes("Include /etc/ssh/x ../../y\n", str(self.home)), [])
        self.assertEqual(mod.ssh_includes("include=extra\n", str(self.home)), [".ssh/extra"])

    def test_a_person_without_an_account_or_home_is_unread(self):
        result = mod.run(
            ww3(),
            {"no-such-login-here": str(self.home), self.login: str(self.tmp / "none")},
            str(self.record),
            True,
        )
        self.assertEqual(result["unread"], {"no-such-login-here": "no account", self.login: "no home"})


if __name__ == "__main__":
    unittest.main()
