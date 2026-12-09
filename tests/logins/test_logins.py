"""The one rule of a login name (plugins/filter/logins.py): every name useradd creates on
the supported platforms that nothing in deepops breaks on, and the reason for each one
refused. Generic names only."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
from repo_scan import tracked  # noqa: E402

logins = in_tree.load("plugins/filter/logins.py")

# What shadow-utils' useradd takes on Rocky Linux 9 (4.9, Red Hat's goodname patch),
# Rocky Linux 10 and Ubuntu 26.04 (4.15 and later, upstream): letters of either case,
# digits, '.', '_' and '-', not '-' first, not all digits, not '.' or '..'; less what
# breaks here: a leading '.', a number to int() or strtoul(), more than 32 characters.
TAKEN = ["a", "ab", "a.b", "Ab", "AB", "1ab", "x_y-z.w", "_svc", "a-", "a" * 32, "no", "on", "1e3", "0o17",
         "1.5", "2024-01-01", "null", "True", "0x", "0xg", "1_", "a..b"]  # fmt: skip
REFUSED = {
    "": "empty",
    "1234": "all digits",
    "1_000": "a number",
    "1_2_3": "a number",
    "0x1f": "a number",
    "0X1F": "a number",
    "0b101": "a number",
    "-ab": "starts with '-'",
    ".ab": "starts with '.'",
    ".": "starts with '.'",
    "..": "starts with '.'",
    "a" * 33: "longer than 32",
    "ab$": "only letters",  # a Samba machine account's mark, not a person
    "a b": "only letters",
    "a/b": "only letters",
    "a:b": "only letters",
    "a,b": "only letters",
    "a@b": "only letters",
    "äb": "only letters",
    "ab\n": "only letters",
}


class Rule(unittest.TestCase):
    def test_what_useradd_creates_is_taken(self):
        for name in TAKEN:
            with self.subTest(name=name):
                self.assertEqual(logins.problem(name), "")
                self.assertTrue(logins.LOGIN.fullmatch(name))

    def test_what_breaks_is_refused_with_its_reason(self):
        for name, why in REFUSED.items():
            with self.subTest(name=name):
                self.assertTrue(logins.problem(name).startswith(why), logins.problem(name))
                self.assertIsNone(logins.LOGIN.fullmatch(name), "the expression says the same")

    def test_a_value_yaml_did_not_read_as_text_is_named_with_the_fix(self):
        for value, kind in [
            (False, "true or false"),
            (31, "a number"),
            (1000.0, "a number"),
            (None, "nothing"),
        ]:
            with self.subTest(value=value):
                self.assertEqual(
                    logins.problem(value),
                    f"YAML read it as {kind} ({value!r}), not a name: write the login in quotes",
                )

    def test_names_equal_but_for_case_are_found(self):
        self.assertEqual(logins.same_but_case(["ab", "a.b", "AB", "Ab", "cd"]), [("ab", "AB"), ("ab", "Ab")])
        self.assertEqual(logins.same_but_case(["ab", False, "cd"]), [])

    def test_the_filter_says_the_same(self):
        self.assertEqual(logins.FilterModule().filters()["login_problem"]("1234"), logins.problem("1234"))


# A login's expression written anywhere else: what the rule replaced, copied.
COPY = re.compile(r"""\[a-z_?\]\[a-z0-9_-\]|\[a-z_\]\[a-z0-9_\.?-\]|\^\[a-z\]\[-a-z0-9_\]""")


class OnePlace(unittest.TestCase):
    def test_no_other_code_writes_its_own_login_expression(self):
        """Every place that validates a login imports the rule (or is shipped it): a copy
        of the old one refused a.b in one tool after the roster took it."""
        found = []
        for path in tracked("**/*.py") + tracked("roles/**/*.yml") + tracked("roles/**/*.lua*"):
            if path.name == Path(__file__).name or path.name == "logins.py":
                continue
            for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
                if re.search(r"(?i)login|user", line) and COPY.search(line):
                    found.append(f"{path.relative_to(ROOT)}:{n}: {line.strip()}")
        self.assertEqual(found, [], "use plugins/filter/logins.py")


if __name__ == "__main__":
    unittest.main()
