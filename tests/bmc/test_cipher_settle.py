"""roles/bmc tasks/ciphers.yml and cipher_settle.yml run on localhost against a fake
ipmitool whose firmware reads the privilege list by entry or by number: the role ends
with only the encrypted suite open whichever it is, changes nothing the next time, and
refuses a BMC it cannot reach or that reads the list neither way."""

import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import unrecorded  # noqa: E402
import controller_platform  # noqa: E402

FAKE = """\
#!{python}
import os, sys
from pathlib import Path
state, argv = Path({state!r}), sys.argv[1:]
suites, privs = [1, 2, 3, 6, 7, 8, 11, 12], state.read_text()
if "print" in argv:
    print("RMCP+ Cipher Suites     : " + ",".join(map(str, suites)))
    print("Cipher Suite Priv Max   : " + privs)
elif "cipher_privs" in argv:
    state.write_text(argv[-1])
    with open({state!r} + ".writes", "a") as f:
        f.write(argv[-1] + "\\n")
else:
    suite = int(argv[argv.index("-C") + 1])
    place = {{"entry": suites.index(suite) if suite in suites else None, "number": suite}}.get({reads!r})
    ok = {reads!r} == "open" or place is not None and suite in suites and privs[place] == "a"
    sys.exit(0 if ok else 1)
"""
PLAY = """\
- hosts: localhost
  gather_facts: false
  vars:
    bmc_ipaddr: 192.0.2.10
    bmc_password: test
    bmc_cipher_suites: [3]
  tasks:
    - ansible.builtin.include_role:
        name: bmc
        tasks_from: "{{ item }}"
      loop: [lan_facts, ciphers, cipher_settle]
"""
ENTRY, NUMBER = "XXaXXXXXXXXXXXX", "XXXaXXXXXXXXXXX"


@controller_platform.ported("bmc")
class Settle(unittest.TestCase):
    def role(self, reads, privs, *extra):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / "privs"
            state.write_text(privs)
            tool = Path(d) / "ipmitool"
            tool.write_text(FAKE.format(python=sys.executable, state=str(state), reads=reads))
            tool.chmod(0o755)
            (Path(d) / "play.yml").write_text(textwrap.dedent(PLAY))
            done = subprocess.run(
                [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "-c", "local",
                 str(Path(d) / "play.yml"), *extra],
                cwd=ROOT, env=unrecorded.env(PATH=f"{d}:{os.environ['PATH']}", ANSIBLE_STDOUT_CALLBACK="default"),
                capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
            writes = Path(f"{state}.writes")
            return done, state.read_text(), writes.read_text().split() if writes.exists() else []

    def test_each_firmware_ends_with_its_own_list(self):
        every = "a" * 15
        cases = (
            ("entry", every, ENTRY, [ENTRY]),
            ("number", every, NUMBER, [ENTRY, NUMBER]),
            ("number", ENTRY, NUMBER, [NUMBER]),  # the board found with suite 3 closed and 2 open
            ("number", NUMBER, NUMBER, []),
            ("entry", ENTRY, ENTRY, []),
            ("entry", NUMBER, ENTRY, [ENTRY]),  # an update changed how it reads
        )
        for reads, privs, ends, writes in cases:
            with self.subTest(reads=reads, privs=privs):
                done, now, wrote = self.role(reads, privs)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual((now, wrote), (ends, writes))

    def test_a_declared_reading_is_not_second_guessed(self):
        done, now, wrote = self.role("number", ENTRY, "-e", "bmc_cipher_index=entry")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("auto finds it", done.stdout.replace("\n", " "))
        self.assertEqual((now, wrote), (ENTRY, []))

    def test_no_session_or_no_fitting_reading_is_refused(self):
        for reads, said in (("none", "No session opened"), ("open", "fits no reading")):
            with self.subTest(reads=reads):
                done, now, wrote = self.role(reads, ENTRY)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(said, " ".join(done.stdout.split()))
                self.assertEqual((now, wrote), (ENTRY, []))


if __name__ == "__main__":
    unittest.main()
