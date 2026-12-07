"""scripts/deepops/vault_set.py: a value typed twice alike is taken, anything else writes
nothing, and the recovery password is held to what every place takes."""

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


if __name__ == "__main__":
    unittest.main()
