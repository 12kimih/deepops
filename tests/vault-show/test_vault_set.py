"""scripts/deepops/vault_set.py: a value typed twice alike is taken, or one line piped in,
anything else writes nothing, and the recovery password is held to what every place
takes."""

import contextlib
import io
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import vault_set  # noqa: E402
import yaml  # noqa: E402


class Ask(unittest.TestCase):
    def ask(self, *typed, **kw):
        answers = iter(typed)
        return vault_set.ask("x", read=lambda prompt: next(answers), **kw)

    def test_typed_twice_alike(self):
        self.assertEqual(self.ask("a b", "a b"), "a b")
        for typed in (("one", "two"), ("",)):
            with self.subTest(typed=typed), self.assertRaises(SystemExit):
                self.ask(*typed)

    def test_the_recovery_password_is_one_the_bmcs_take_too(self):
        self.assertEqual(self.ask("Ab3!efgh", "Ab3!efgh", recovery=True), "Ab3!efgh")
        for bad in (
            "short12",
            "x" * 21,
            "has space1",
            'quote"1234',
            "hash#12345",
            "tilde~1234",
            "quote'1234",
            "비밀번호비밀번호",
        ):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                self.ask(bad, bad, recovery=True)


class Piped(unittest.TestCase):
    def test_one_line_is_taken_without_its_newline(self):
        self.assertEqual(vault_set.piped("x", io.StringIO("a b\n")), "a b")

    def test_anything_but_one_value_writes_nothing(self):
        for text in ("", "\n", "one\ntwo\n"):
            with self.subTest(text=text), self.assertRaises(SystemExit):
                vault_set.piped("x", io.StringIO(text))

    def test_the_terminal_is_no_pipe(self):
        class Terminal(io.StringIO):
            def isatty(self):
                return True

        with self.assertRaises(SystemExit):
            vault_set.piped("x", Terminal("a\n"))

    def test_the_recovery_rules_hold_a_piped_value_too(self):
        self.assertEqual(vault_set.held("Ab3!efgh", recovery=True), "Ab3!efgh")
        with self.assertRaises(SystemExit):
            vault_set.held("short12", recovery=True)


class Into(unittest.TestCase):
    """--into: one value, typed once, vaulted for each config with that config's password."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.files = []
        for site, password in (("one", "first password"), ("two", "second password")):
            (self.dir / site / "group_vars").mkdir(parents=True)
            (self.dir / site / ".vault-pass").write_text(password + "\n")
            self.files.append(self.dir / site / "group_vars" / "all.yml")
        self.files[0].write_text("kept: 1")

    def run_with(self, *argv, value="xoxp-shared"):
        with (
            mock.patch.object(vault_set, "piped", lambda name: value),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            vault_set.main(["token", "--stdin", *argv])

    def read(self, path, password):
        """The value of token in PATH decrypted with PASSWORD, and PATH's other keys."""
        from ansible.parsing.vault import VaultLib, VaultSecret

        text = path.read_text()
        body = re.search(r"^token: !vault \|\n((?:[ \t]+\S.*\n?)+)", text, re.M).group(1)
        cipher = "\n".join(line.strip() for line in body.splitlines()).encode()
        value = VaultLib([("default", VaultSecret(password.encode()))]).decrypt(cipher).decode()
        return value, yaml.safe_load(re.sub(r"^token: !vault \|\n(?:[ \t]+\S.*\n?)+", "", text, flags=re.M))

    def test_each_config_gets_it_with_its_own_password(self):
        self.run_with("--into", str(self.files[0]), "--into", str(self.files[1]))
        first, loaded = self.read(self.files[0], "first password")
        self.assertEqual(first, "xoxp-shared")
        self.assertEqual(loaded["kept"], 1)
        self.assertEqual(self.read(self.files[1], "second password")[0], "xoxp-shared")

    def test_a_file_that_sets_it_already_stops_all(self):
        self.files[1].write_text("token: old\n")
        with self.assertRaises(SystemExit):
            self.run_with("--into", str(self.files[0]), "--into", str(self.files[1]))
        self.assertEqual(self.files[0].read_text(), "kept: 1")

    def test_a_file_in_no_config_stops_all(self):
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside)
        with self.assertRaises(SystemExit):
            self.run_with("--into", str(self.files[0]), "--into", str(outside / "all.yml"))
        self.assertEqual(self.files[0].read_text(), "kept: 1")


if __name__ == "__main__":
    unittest.main()
