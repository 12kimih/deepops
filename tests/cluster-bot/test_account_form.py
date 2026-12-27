"""An account request's form (cluster_bot.account_form): nothing but the form passes, and an
approval is bound to all of it."""

import base64
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for path in ("roles/cluster_bot/files", "roles/cluster_tools_lib/files"):
    sys.path.insert(0, str(ROOT / path))
from cluster_bot import account_form as af  # noqa: E402


def key(comment="ann@laptop"):
    fields = (b"ssh-ed25519", bytes(range(32)))
    blob = b"".join(struct.pack(">I", len(f)) + f for f in fields)
    return f"ssh-ed25519 {base64.b64encode(blob).decode()} {comment}".rstrip()


def join(**more):
    return af.make("join", **{"login": "ann", "name": "Ann Lee", "key": key(), **more})


class Form(unittest.TestCase):
    def test_a_form_reads_back_as_itself(self):
        for form in (join(), join(member="intern", slack="U0123ABC"), af.make("leave", login="ann", ends="2027-02-28"),
                     af.make("remove", login="ann")):  # fmt: skip
            with self.subTest(kind=form["kind"]):
                self.assertEqual(af.read(dict(form)), form)

    def test_what_is_no_field_of_it_is_refused(self):
        with self.assertRaisesRegex(af.Invalid, "leave has no command"):
            af.make("leave", login="ann", ends="2027-02-28", command="id")
        with self.assertRaisesRegex(af.Invalid, "join needs key"):
            af.make("join", login="ann", name="Ann")
        for kind in ("purge", "", None):
            with self.subTest(kind=kind), self.assertRaises(af.Invalid):
                af.read({"kind": kind, "login": "ann"})

    def test_no_value_leaves_its_shape(self):
        for field, value in (
            ("login", "-rf"), ("login", "../root"), ("login", "ann;id"), ("login", "ann\n"),
            ("name", "x:0:0"), ("name", "a" * 81), ("member", "intern h1"), ("account", "$(id)"),
            ("slack", "ann"), ("key", 'command="id" ' + key()), ("key", "-----BEGIN OPENSSH " + "PRIVATE KEY-----"),
            ("login", 7),
        ):  # fmt: skip
            with self.subTest(field=field, value=value), self.assertRaises(af.Invalid):
                join(**{field: value})
        for day in ("2027-02-30", "tomorrow", "2027-02-28; id"):
            with self.subTest(day=day), self.assertRaises(af.Invalid):
                af.make("leave", login="ann", ends=day)

    def test_a_form_spelled_otherwise_is_not_read(self):
        """What is applied is what was shown: a value make() would tidy is refused as it came."""
        with self.assertRaisesRegex(af.Invalid, "own spelling"):
            af.read({**join(), "name": "Ann  Lee"})

    def test_a_key_is_one_line_whatever_was_pasted(self):
        self.assertEqual(join(key=key() + "\n")["key"], key())
        with self.assertRaises(af.Invalid):
            join(key=key() + "\nssh-ed25519 AAAA other")

    def test_the_digest_is_of_every_field(self):
        form = join()
        self.assertEqual(af.digest(form), af.digest(dict(reversed(form.items()))))
        for change in ({"login": "bob"}, {"name": "Ann"}, {"key": key("other")}, {"member": "intern"}):
            with self.subTest(change=change):
                self.assertNotEqual(af.digest(form), af.digest(join(**change)))


if __name__ == "__main__":
    unittest.main()
