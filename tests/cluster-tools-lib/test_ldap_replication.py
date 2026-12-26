"""cluster_tools.ldap_replication: whether the directory servers hold the same changes."""

import json
import sys
import tempfile
import threading
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import ldap_replication as lr  # noqa: E402

A, B = "20260101000000.000000Z#000000#001#000000", "20260102000000.000000Z#000000#002#000000"


def answer(*stamps):
    return "dn: dc=example,dc=internal\n" + "".join(f"contextCSN: {s}\n" for s in stamps)


class Check(unittest.TestCase):
    def run_with(self, answers):
        """The textfile of a run where each server gives ANSWERS[its name] ("" this one)."""
        asked = []

        def outcome(argv, timeout):
            asked.append(argv)
            text = answers[argv[argv.index("-H") + 1].split("://")[1].strip("/")]
            return (0, text, "") if text is not None else (1, "", "Can't contact LDAP server")

        with tempfile.TemporaryDirectory() as tmp:
            conf, out = Path(tmp) / "c.json", Path(tmp) / "out.prom"
            conf.write_text(json.dumps({
                "uri": "ldapi:///", "suffix": "dc=example,dc=internal", "peers": ["s2", "s3"], "bind_dn": "cn=r",
                "password_file": "/p", "ca_file": "/ca", "textfile": str(out)}))  # fmt: skip
            with unittest.mock.patch.object(lr.proc, "outcome", outcome):
                rc = lr.main([str(conf)])
            return rc, out.read_text() if out.exists() else "", asked

    def test_the_same_stamps_in_any_order_are_in_step(self):
        rc, text, asked = self.run_with({"": answer(A, B), "s2": answer(B, A), "s3": answer(A)})
        self.assertEqual(rc, 0)
        self.assertIn('ldap_replication_in_step{peer="s2"} 1', text)
        self.assertIn('ldap_replication_in_step{peer="s3"} 0', text, "a change it lacks")
        self.assertIn("-ZZ", asked[1], "a peer over TLS alone")

    def test_a_peer_that_does_not_answer_is_not_in_step(self):
        _, text, _ = self.run_with({"": answer(A), "s2": answer(A), "s3": None})
        self.assertIn('ldap_replication_in_step{peer="s3"} 0', text)
        self.assertIn('ldap_replication_peer_answers{peer="s2"} 1', text)
        self.assertIn('ldap_replication_peer_answers{peer="s3"} 0', text, "off, or its slapd is")

    def test_the_peers_are_asked_at_once(self):
        """In turn, each peer that was off took twenty seconds before the next was asked."""
        together = threading.Barrier(2)
        real = lr.asked

        def asked(cfg, peer=None):
            if peer:
                together.wait(timeout=10)  # fails unless both are asked meanwhile
            return real(cfg, peer)

        with unittest.mock.patch.object(lr, "asked", asked):
            rc, text, _ = self.run_with({"": answer(A), "s2": answer(A), "s3": None})
        self.assertEqual(rc, 0)
        self.assertIn('ldap_replication_in_step{peer="s2"} 1', text)

    def test_without_its_own_place_it_says_nothing(self):
        rc, text, _ = self.run_with({"": None, "s2": answer(A), "s3": answer(A)})
        self.assertEqual((rc, text), (1, ""))


if __name__ == "__main__":
    unittest.main()
