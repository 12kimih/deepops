"""roles/nis_server refuses access rules that would serve the password hashes to anyone
securenets lets in. ypserv.conf(5), ypserv 4.2: "All rules are tried one by one. If no
match is found, access to a map is allowed", and security is "one of none, port, deny".
The assertion took `des` too, a word of an older ypserv this one does not know."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402

FILE = "roles/nis_server/tasks/present.yml"
TASK = "Assert the protected maps are restricted and ordered ahead of any catch-all"
OPEN = {"host": "*", "domain": "*", "map": "*", "security": "none"}


def shadow(security):
    return {"host": "*", "domain": "*", "map": "shadow.byname", "security": security}


def accepted(rules):
    code, _ = role_tasks.run(
        FILE,
        [TASK],
        {
            "nis_server_manage_ypserv_conf": True,
            "nis_server_ypserv_rules": rules,
            "nis_server_ypserv_protected_maps": ["shadow.byname"],
        },
    )
    return code == 0


class ProtectedMaps(unittest.TestCase):
    def test_a_word_ypserv_knows_before_the_catch_all_passes(self):
        for security in ("port", "deny"):
            with self.subTest(security=security):
                self.assertTrue(accepted([shadow(security), OPEN]))

    def test_anything_else_is_refused(self):
        for security in ("none", "des", ""):
            with self.subTest(security=security):
                self.assertFalse(accepted([shadow(security), OPEN]))

    def test_a_rule_after_the_catch_all_or_none_at_all_is_refused(self):
        self.assertFalse(accepted([OPEN, shadow("port")]))
        self.assertFalse(accepted([OPEN]))

    def test_an_ipv6_network_is_refused_while_a_map_is_protected(self):
        """Over IPv6 ypserv applies no access rule: the hashes would go to anyone there."""
        task = "Refuse an IPv6 network while a map is protected by an access rule"
        four = ["255.0.0.0 127.0.0.0", "10.0.0.0/8"]
        for nets, maps, passes in (
            (four, ["shadow.byname"], True),
            ([*four, "2001:db8::/32"], ["shadow.byname"], False),
            ([*four, "host ::1"], ["shadow.byname"], False),
            ([*four, "2001:db8::/32"], [], True),
        ):
            with self.subTest(nets=nets, maps=maps):
                given = {"nis_server_securenets": nets, "nis_server_ypserv_protected_maps": maps}
                code, out = role_tasks.run(FILE, [task], given)
                self.assertEqual(code == 0, passes, out)


if __name__ == "__main__":
    unittest.main()
