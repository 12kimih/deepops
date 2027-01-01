"""plugins/action gather_facts and read_facts (plugins/module_utils/deepops_facts.py): facts are read
whole or the host is refused. Ansible's setup module succeeds without a part whose collector
failed, and says so on stderr alone.

Run for real on this host, by an interpreter that adds a collector's error to as many reads as
it is told, and gives no read the host itself tore: another test's interface that goes meanwhile
does it."""

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [
    str(ROOT / "scripts" / "deepops"),
    str(ROOT / "tests" / "lib"),
    str(ROOT / "plugins" / "module_utils"),
]
import unrecorded  # noqa: E402
import ansible.modules.setup  # noqa: E402
from deepops_facts import ERROR, MINIMAL, NEEDED, TRIES, asked  # noqa: E402
from repo_scan import ansible_files, module, tasks, tracked  # noqa: E402

SAID = "TypeError(\"int() argument must be a string, a bytes-like object or a real number, not 'NoneType'\")"
PLAY = """
- hosts: all
  gather_facts: {play}
  module_defaults: {{ansible.builtin.setup: &own {{fact_path: /nonexistent}}, read_facts: *own}}  # not this host's own
  tasks:
    - {task}
    - ansible.builtin.debug: {{msg: WENT ON}}
"""
READERS = {"a play": ("true", "ansible.builtin.meta: noop"), "a task": ("false", "gather_facts:"),
           "read_facts": ("false", "read_facts: {gather_subset: [network]}")}  # fmt: skip
# ansible.builtin.setup of one part, a collector of its own: there is no other to lose unseen.
ONE_PART = {
    "playbooks/bootstrap/bootstrap-ssh.yml": "before Python and the rest are there",
    "playbooks/bootstrap/bootstrap-sudo.yml": "before Python and the rest are there",
}


class Whole(unittest.TestCase):
    def play(self, reader, torn, without="interfaces"):
        """The run of a play that reads facts by READER while the first TORN reads say an error and
        lack the fact WITHOUT."""
        with tempfile.TemporaryDirectory() as tmp:
            count, python, play = (Path(tmp, name) for name in ("count", "python", "play.yml"))
            count.write_text(f"{torn}\n")
            python.write_text(f"""#!{sys.executable}
import pathlib, re, subprocess, sys
count = pathlib.Path({str(count)!r})
left = int(count.read_text())
given = sys.stdin.read()
for _ in range(20):
    done = subprocess.run([{sys.executable!r}, *sys.argv[1:]], input=given, capture_output=True, text=True)
    if {SAID!r} not in done.stderr:  # a real one, which would be one more than TORN
        break
if left > 0 and "ansible_facts" in done.stdout:
    count.write_text(str(left - 1))
    done.stdout = done.stdout.replace({f'"ansible_{without}"'!r}, '"ansible_gone"')
    print({SAID!r}, file=sys.stderr)
sys.stdout.write(done.stdout)
sys.stderr.write(done.stderr)
sys.exit(done.returncode)
""")
            python.chmod(0o755)
            play.write_text(PLAY.format(play=READERS[reader][0], task=READERS[reader][1]))
            done = subprocess.run(
                [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "h1,", "-c", "local",
                 "-e", f"ansible_python_interpreter={python}", str(play)],
                cwd=ROOT, env=unrecorded.env(), capture_output=True, text=True, timeout=unrecorded.TIMEOUT)  # fmt: skip
            return done, int(count.read_text())

    def test_a_torn_read_is_read_again(self):
        for reader in READERS:
            with self.subTest(reader=reader):
                done, left = self.play(reader, TRIES - 1)
                self.assertEqual((done.returncode, left), (0, 0), done.stdout[-2000:] + done.stderr[-2000:])
                self.assertIn("WENT ON", done.stdout)

    def test_a_host_whose_reads_all_lose_a_part_is_refused_with_the_collectors_words(self):
        for reader in READERS:
            with self.subTest(reader=reader):
                done, _ = self.play(reader, 99)
                self.assertNotEqual(done.returncode, 0)
                self.assertNotIn("WENT ON", done.stdout)
                said = " ".join(done.stdout.split())
                self.assertIn("int() argument must be", said)
                self.assertIn("network (roles/deepops_hosts", said)

    def test_a_host_that_never_gives_another_part_is_warned_of_and_goes_on(self):
        done, left = self.play("a play", 99, without="memtotal_mb")
        self.assertEqual((done.returncode, left), (0, 99 - TRIES), done.stdout[-2000:])
        self.assertIn("WENT ON", done.stdout)
        self.assertIn("int() argument must be", " ".join((done.stdout + done.stderr).split()))

    def test_only_a_part_that_was_asked_for_can_be_missing(self):
        for subset, want in ((None, list(NEEDED)), ("network", list(NEEDED)), (["!all", "!min", "interfaces"], ["network"]),
                             (["!all", "!min", "local"], []), (["all", "!network"], [x for x in NEEDED if x != "network"])):  # fmt: skip
            self.assertEqual(asked(subset), want, subset)

    def test_the_smallest_set_is_setups_own(self):
        source = Path(ansible.modules.setup.__file__).read_text()
        said = re.search(r"minimal_gather_subset = frozenset\(\[(.*?)\]\)", source, re.S)
        self.assertEqual(set(re.findall(r"'(\w+)'", said[1])), set(MINIMAL))

    def test_the_roles_named_beside_a_part_read_it(self):
        reads = {"distribution": r"ansible_distribution|deepops_platforms", "platform": r"ansible_facts\.architecture",
                 "network": r"\.interfaces|'interfaces'", "selinux": r"ansible_facts\.selinux"}  # fmt: skip
        self.assertEqual(set(reads), set(NEEDED))
        for part, (_, why) in NEEDED.items():
            for role in re.findall(r"roles/(\w+)", why):
                text = "".join(p.read_text() for p in tracked(f"roles/{role}") if p.suffix in (".yml", ".j2"))
                self.assertRegex(text, reads[part], role)

    def test_what_ssh_or_a_shell_say_is_no_collectors_error(self):
        for line in ("Warning: Permanently added '192.0.2.1' (ED25519) to the list of known hosts.",
                     "Shared connection to n1 closed.", "sudo: unable to resolve host n1", "",
                     "/etc/profile.d/x.sh: line 3: f(): not found", "** Authorized use (only) **"):  # fmt: skip
            self.assertIsNone(ERROR.search(line), line)
        for error in (
            TypeError("int()"),
            KeyError("eth0"),
            FileNotFoundError(2, "No such file"),
            OSError(5, "a\nb"),
        ):
            self.assertEqual(ERROR.findall(f"a banner\n{error!r}\n"), [repr(error)])

    def test_no_task_takes_setups_answer_for_whole(self):
        """By the name as it is written: ansible.builtin.gather_facts is Ansible's, gather_facts ours."""
        offenders, seen, ours = [], set(), 0
        for path in ansible_files():
            name = path.relative_to(ROOT).as_posix()
            if "/molecule/" in name:
                continue
            for task in tasks(path):
                action, args = module(task)
                if action not in ("setup", "gather_facts"):
                    continue
                if "gather_facts" in task:
                    ours += 1
                elif name in ONE_PART and action == "setup":
                    seen.add(name)
                elif action == "gather_facts" or (
                    args.get("filter") != "ansible_local"
                    and args.get("gather_subset") != ["!all", "!min", "distribution"]
                ):
                    offenders.append(name)
        self.assertEqual(offenders, [], "say gather_facts (plugins/action/gather_facts.py)")
        self.assertGreater(ours, 2)
        self.assertEqual(seen, set(ONE_PART), "a file of ONE_PART reads no facts any more")


if __name__ == "__main__":
    unittest.main()
