"""scripts/deepops/vault_set.py: a value typed twice alike is taken, or one line piped in,
anything else writes nothing, and the recovery password is held to what every place
takes."""

import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import vault_set  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
