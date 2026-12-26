"""cluster_commands (plugins/action, roles/cluster_tools_lib/library): a list of commands
installed and claimed in one task, each as a template task and a claim of its own did it.

Run by Ansible on localhost, in a directory of the test's; the files are this account's
instead of root's (owner and group left out).
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import unrecorded  # noqa: E402

BIN = Path(sys.executable).parent
PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  vars_files: [{root}/roles/cluster_tools_lib/defaults/main.yml]
  tasks:
    - ansible.builtin.include_role: {{name: cluster_tools_lib, tasks_from: only_commands}}
"""
TASKS = """
- cluster_commands:
    commands: "{{ commands }}"
    template: command.j2
    record: "{{ record }}"
  register: done
- ansible.builtin.copy:
    content: "{{ done | to_json }}"
    dest: "{{ said }}"
    mode: "0600"
  check_mode: false
"""
# As one command was installed before: the template module's own text.
OLD = """
- ansible.builtin.template: {src: command.j2, dest: "{{ item.dest }}", mode: "0755"}
  loop: "{{ commands }}"
  vars: {cluster_tools_lib_command: "{{ item }}"}
"""


class Commands(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.bin, self.record = self.dir / "new" / "bin", self.dir / "facts" / "components.fact"
        role = self.dir / "roles" / "cluster_tools_lib"
        (role / "tasks").mkdir(parents=True)
        for part in ("templates", "library"):
            (role / part).symlink_to(ROOT / "roles" / "cluster_tools_lib" / part)
        (role / "tasks" / "only_commands.yml").write_text(TASKS)
        (self.dir / "play.yml").write_text(PLAY.format(root=ROOT))
        self.tasks = role / "tasks" / "only_commands.yml"

    def command(self, name, **more):
        return {"dest": str(self.bin / name), "module": f"cluster_tools.{name.replace('-', '_')}", **more}

    def run_play(self, commands, *args, fails=False):
        said = self.dir / "said"
        said.unlink(missing_ok=True)
        extra = {"commands": commands, "record": str(self.record), "said": str(said),
                 "cluster_tools_lib_python": sys.executable}  # fmt: skip
        done = subprocess.run(
            [str(BIN / "ansible-playbook"), "-i", "localhost,", "-e", json.dumps(extra), *args, str(self.dir / "play.yml")],
            env=unrecorded.env(ANSIBLE_ROLES_PATH=f"{self.dir}/roles:{ROOT}/roles", HOME=str(self.dir)),
            capture_output=True, text=True, cwd=ROOT, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        self.assertEqual(done.returncode != 0, fails, done.stdout + done.stderr)
        self.out = " ".join((done.stdout + done.stderr).split())
        return json.loads(said.read_text()) if said.exists() else {}

    def claims(self):
        return json.loads(self.record.read_text())["items"]

    def test_the_same_files_as_the_template_module_writes_and_each_claimed(self):
        commands = [self.command("sq"), self.command("job-notice", args=["--mail", 'a "b"'])]
        done = self.run_play(commands)
        self.assertEqual((done["changed"], done["written"]), (True, True))
        self.assertEqual(done["installed"], [c["dest"] for c in commands])
        self.assertEqual(
            self.claims(), {f"file:{c['dest']}": [f"cluster_command:{c['dest']}"] for c in commands}
        )
        self.assertEqual(self.record.stat().st_mode & 0o777, 0o644)
        new = {c["dest"]: Path(c["dest"]).read_text() for c in commands}
        self.tasks.write_text(OLD)
        for c in commands:
            Path(c["dest"]).unlink()
        self.run_play(commands)
        for dest, text in new.items():
            self.assertEqual(text, Path(dest).read_text())
            self.assertEqual(Path(dest).stat().st_mode & 0o777, 0o755)

    def test_a_rerun_touches_nothing_and_mends_only_what_differs(self):
        commands = [self.command(n) for n in ("sq", "qos", "usage")]
        self.run_play(commands)
        sq, qos, usage = (Path(c["dest"]) for c in commands)
        text, inodes = qos.read_text(), [p.stat().st_ino for p in (sq, qos, usage)]
        done = self.run_play(commands)
        self.assertEqual((done["changed"], done["installed"], done["written"]), (False, [], False))
        self.assertEqual([p.stat().st_ino for p in (sq, qos, usage)], inodes)
        # A command removed by hand, one edited, one whose mode was changed.
        sq.unlink()
        qos.write_text("#!/bin/sh\n")
        usage.chmod(0o700)
        done = self.run_play(commands, "--check", "--diff")
        self.assertEqual((done["changed"], done["installed"]), (True, [str(sq), str(qos)]))
        self.assertFalse(sq.exists())
        self.assertEqual((qos.read_text(), usage.stat().st_mode & 0o777), ("#!/bin/sh\n", 0o700))
        for shown in (f"--- before: {qos}", "-#!/bin/sh", "-mode: 0700", "+mode: 0755", f"after: {sq}"):
            self.assertIn(shown, self.out, "a preview shows each")
        done = self.run_play(commands)
        self.assertEqual((done["changed"], done["installed"]), (True, [str(sq), str(qos)]))
        self.assertEqual(qos.read_text(), text)
        self.assertEqual([p.stat().st_mode & 0o777 for p in (sq, qos, usage)], [0o755] * 3)
        self.assertEqual(usage.stat().st_ino, inodes[2], "a mode is mended in place")

    def test_one_added_to_the_list_comes_alone_and_a_link_is_replaced_not_followed(self):
        self.run_play([self.command("sq")])
        target = self.dir / "elsewhere"
        target.write_text("theirs\n")
        (self.bin / "qos").symlink_to(target)
        done = self.run_play([self.command("sq"), self.command("qos"), self.command("usage", when=False)])
        self.assertEqual(done["installed"], [str(self.bin / "qos")])
        self.assertFalse((self.bin / "qos").is_symlink())
        self.assertEqual(target.read_text(), "theirs\n")
        self.assertFalse((self.bin / "usage").exists(), "when false: not this host's")
        self.assertEqual(sorted(self.claims()), [f"file:{self.bin}/qos", f"file:{self.bin}/sq"])

    def test_the_rest_of_the_record_stays_as_it_was(self):
        """A second writer of the record: what others keep in it, whatever its name, is theirs."""
        record = {
            "components": {"toolkit": {"state": "present", "version": "1", "source": "aaaa"}},
            "items": {"package:toolkit": ["toolkit"], "file:/etc/x": ["other"]},
            "looked": {"ipmi": {"source": "bbbb", "kind": "bmc", "fact": {"count": 0}}},
            "managed": {"sshd": "cccc"},
            "named": {"toolkit": ["toolkit"]},
            "record_source": "dddd",
        }
        self.record.parent.mkdir()
        self.record.write_text(json.dumps(record))
        self.run_play([self.command("sq")])
        dest = str(self.bin / "sq")
        items = {**record["items"], f"file:{dest}": [f"cluster_command:{dest}"]}
        self.assertEqual(json.loads(self.record.read_text()), {**record, "items": items})

    def test_a_directory_that_is_there_keeps_its_mode(self):
        self.bin.mkdir(parents=True)
        self.bin.chmod(0o750)
        self.run_play([self.command("sq")])
        self.assertEqual(self.bin.stat().st_mode & 0o777, 0o750)

    def test_what_is_refused_is_refused_before_anything_is_written(self):
        good = self.command("sq")
        for bad, why in (
            (self.command("qos", args="--mail"), "must be a list of strings"),
            (self.command("qos", args=[1]), "must be a list of strings"),
            ({"dest": str(self.bin / "qos")}, "a cluster command is dest and module"),
            ({**self.command("qos"), "dest": "bin/qos"}, "not an absolute, normalised path"),
            ({**self.command("qos"), "dest": str(self.dir)}, "a directory on this host"),
        ):
            with self.subTest(why=why):
                self.run_play([good, bad], fails=True)
                self.assertIn(why, self.out)
                self.assertFalse((self.bin / "sq").exists())
        self.record.parent.mkdir()
        self.record.write_text("{")
        self.run_play([good], fails=True)
        self.assertIn("is not JSON", self.out)
        self.assertFalse((self.bin / "sq").exists())


if __name__ == "__main__":
    unittest.main()
