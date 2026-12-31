"""cluster_tools.shadow_mirror: the account source's passwords, in the directory when they
change."""

import base64
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import config  # noqa: E402
from cluster_tools import shadow_mirror as sm  # noqa: E402

SUFFIX = "dc=example,dc=internal"
OLD, NEW = "$y$j9T$aaaa$old", "$y$j9T$bbbb$new"
SHADOW = f"root:*:1::::::\nalice:{NEW}:20000:0:99999:7:::\nbob:!{OLD}:20000::::::\ncarol:{OLD}:20000::::::\n"


def b64(text):
    return base64.b64encode(text.encode()).decode()


# What ldapsearch prints: a password in base64, one entry without any, one not mirrored.
FOUND = f"""dn: uid=alice,ou=people,{SUFFIX}
uid: alice
userPassword:: {b64("{CRYPT}" + OLD)}

dn: uid=bob,ou=people,{SUFFIX}
uid: bob
userPassword:: {b64("{CRYPT}" + OLD)}

dn: uid=carol,ou=people,{SUFFIX}
uid: carol
userPassword:: {b64("{CRYPT}" + OLD)}

dn: uid=dan,ou=people,{SUFFIX}
uid: dan
"""


class Mirror(unittest.TestCase):
    def test_what_changed_there_changes_here_and_nothing_else(self):
        source, have = sm.shadow_passwords(SHADOW), sm.directory_passwords(FOUND)
        self.assertEqual(have["dan"], [])
        todo = sm.changes(["alice", "bob", "carol", "dan", "erin", "root"], source, have)
        self.assertEqual(todo, [("alice", "{CRYPT}" + NEW), ("bob", None)],
                         "a new hash, a locked account; carol is the same, dan is not in the file")  # fmt: skip
        self.assertEqual(sm.changes(["carol"], source, have), [], "only the logins named")

    def test_the_change_removes_the_password_of_a_locked_account(self):
        text = sm.ldif([("alice", "{CRYPT}" + NEW), ("bob", None)], SUFFIX)
        first, second = text.strip().split("\n\n")
        self.assertIn(f"userPassword:: {b64('{CRYPT}' + NEW)}", first)
        self.assertEqual(second.splitlines(), [f"dn: uid=bob,ou=people,{SUFFIX}", "changetype: modify",
                                               "replace: userPassword", "-"])  # fmt: skip

    def test_a_password_of_their_own_is_not_asked_to_be_changed(self):
        """The server marks each password root writes; the change after it takes that off,
        for one with a password alone."""
        text = sm.ldif([("alice", "{CRYPT}" + NEW), ("bob", None)], SUFFIX, "pwdReset")
        records = [r.splitlines() for r in text.strip().split("\n\n")]
        self.assertEqual(
            [r[0].split(",")[0] + " " + r[2] for r in records],
            ["dn: uid=alice replace: userPassword", "dn: uid=alice replace: pwdReset", "dn: uid=bob replace: userPassword"],
        )  # fmt: skip
        self.assertEqual(records[1][3:], ["-"], "no value: the attribute goes")

    def test_a_run_names_people_and_never_a_hash(self):
        calls = []

        def run(argv, **kw):
            calls.append((argv, kw.get("input")))
            return subprocess.CompletedProcess(argv, 0, stdout=FOUND)

        with tempfile.TemporaryDirectory() as tmp:
            conf, shadow = Path(tmp) / "c.json", Path(tmp) / "shadow"
            conf.write_text(json.dumps({"uri": "ldapi:///", "suffix": SUFFIX, "logins": ["alice", "bob"]}))
            shadow.write_text(SHADOW)
            out = io.StringIO()
            with (unittest.mock.patch.object(sm.proc, "run", run), unittest.mock.patch.object(sm, "SHADOW", shadow),
                  contextlib.redirect_stdout(out)):  # fmt: skip
                self.assertEqual(sm.main([str(conf)]), 0)
        self.assertEqual([argv[0] for argv, _ in calls], ["ldapsearch", "ldapmodify"])
        said = out.getvalue() + " ".join(a for argv, _ in calls for a in argv)
        for secret in (OLD, NEW, b64("{CRYPT}" + NEW)):
            self.assertNotIn(secret, said)
        self.assertEqual(out.getvalue(), "alice: the password set in the directory\n"
                                         "bob: no password in the directory\n")  # fmt: skip

    def test_a_failure_names_what_failed(self):
        """A client that is not there was told as /etc/shadow: FileNotFoundError."""

        def runs(missing):
            def run(argv, **_kw):
                if argv[0] == missing:
                    raise FileNotFoundError(2, "No such file or directory", argv[0])
                return subprocess.CompletedProcess(argv, 0, stdout=FOUND)

            return run

        with tempfile.TemporaryDirectory() as tmp:
            conf, shadow, gone = Path(tmp) / "c.json", Path(tmp) / "shadow", Path(tmp) / "gone"
            conf.write_text(json.dumps({"uri": "ldapi:///", "suffix": SUFFIX, "logins": ["alice"]}))
            shadow.write_text(SHADOW)
            for missing, source, named in (("ldapsearch", shadow, "ldapsearch"), ("ldapmodify", shadow, "ldapmodify"),
                                           ("", gone, str(gone))):  # fmt: skip
                err = io.StringIO()
                with (self.subTest(named=named), unittest.mock.patch.object(sm.proc, "run", runs(missing)),
                      unittest.mock.patch.object(sm, "SHADOW", source), contextlib.redirect_stderr(err)):  # fmt: skip
                    self.assertEqual(sm.main([str(conf)]), 1)
                    self.assertEqual(err.getvalue(), f"directory-shadow-mirror: {named}: FileNotFoundError\n")

    def test_a_config_it_could_not_run_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "c.json"
            for bad in (
                {"uri": "", "suffix": SUFFIX, "logins": []},
                {"uri": "x", "suffix": SUFFIX, "logins": ["a,b"]},
            ):
                conf.write_text(json.dumps(bad))
                with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                    sm.load_config(conf)


if __name__ == "__main__":
    unittest.main()
