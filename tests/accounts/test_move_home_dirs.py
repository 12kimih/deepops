"""roles/move-home-dirs: a one-shot move of each host's LOCAL homes. A home on a network
or shared filesystem is the same tree on every host that mounts it, and the role ran on
every host at once, each killing its owner's processes and moving it; it also took a
person to be any UID from 1000 up."""

import base64
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import condition, load, render, same_name  # noqa: E402

TASKS = "roles/move-home-dirs/tasks/main.yml"
PASSWD = """root:x:0:0:root:/root:/bin/bash
svc:x:999:999::/var/lib/svc:/usr/sbin/nologin
alice:x:2001:2001::/home/alice:/bin/bash
slurm:x:22078:22078::/var/spool/slurm:/usr/sbin/nologin
moved:x:2002:2002::/local/moved:/bin/bash
nobody:x:65534:65534::/nonexistent:/usr/sbin/nologin
ansible-tmp-user-move_home_dirs:x:2003:2003::/home/tmp:/bin/sh
sub:x:70000:70000::/home/sub:/bin/sh
"""


def block():
    return next(t for t in load(TASKS) if same_name(t.get("name"), "Move the homes once"))


def named(name):
    return next(t for t in block()["block"] if same_name(t.get("name"), name))


class MoveHomeDirs(unittest.TestCase):
    def test_the_people_are_the_roster_s_uid_range(self):
        shell = named("Find non-system users who need moving")["shell"]
        self.assertIn("people_uid_min", shell)
        self.assertNotIn("1000", shell)
        values = {
            "people_uid_min": 1000,
            "people_uid_max": 60000,
            "tmp_user": "ansible-tmp-user-move_home_dirs",
            "move_home_dirs_new_root": "/local",
            # deepops' service accounts, in the range too (2026-12-15): never moved
            "system_account_uids": [472, 22078],
        }
        with tempfile.TemporaryDirectory() as tmp:
            passwd = Path(tmp) / "passwd"
            passwd.write_text(PASSWD)
            command = render(shell, values).replace("/etc/passwd", str(passwd))
            done = subprocess.run(["bash", "-c", command], capture_output=True, text=True, check=True)
        self.assertEqual(done.stdout.split(), ["alice:/home/alice"])

    def test_a_home_on_a_network_filesystem_is_refused(self):
        refuse = named("Refuse homes on a network filesystem")

        def places(**fstypes):
            paths = {"/local": "xfs", "/home/alice": "ext4", "/home/bob": "xfs", **fstypes}
            return {
                "move_home_dirs_places": {
                    "paths": {p: {"fstype": t, "network": t in ("gpfs", "nfs4")} for p, t in paths.items()}
                },
                **refuse["vars"],
            }

        shared = places(**{"/home/bob": "gpfs"})
        self.assertEqual(render("{{ _shared }}", shared), ["/home/bob is on gpfs"])
        self.assertFalse(condition(refuse["assert"]["that"], shared))
        self.assertTrue(condition(refuse["assert"]["that"], places()))
        self.assertFalse(
            condition(refuse["assert"]["that"], places(**{"/local": "nfs4"})), "the new root too"
        )

    def test_a_run_on_the_host_itself_never_moves_its_own_operator(self):
        """pkill ended the run in the middle, with the temporary user's sudo rule in place."""
        refuse = named("Refuse to end this very run")

        def allowed(here, *people):
            values = {
                "_here": here,
                "_operator": "alice",
                "user_list": {"stdout_lines": [f"{p}:/home/{p}" for p in people]},
            }
            return condition(refuse["assert"]["that"], values)

        self.assertFalse(allowed(True, "alice", "bob"))
        self.assertTrue(allowed(True, "bob"))
        self.assertTrue(allowed(False, "alice", "bob"), "from another host")
        boot = Path("/proc/sys/kernel/random/boot_id").read_bytes()
        for content, here in ((boot, True), (b"another\n", False)):
            read = {"move_home_dirs_boot": {"content": base64.b64encode(content).decode()}}
            self.assertEqual(
                render(refuse["vars"]["_here"].replace("ansible.builtin.file", "file"), read), here
            )

    def test_the_refusal_comes_before_any_move_and_the_move_runs_once(self):
        names = [t.get("name") for t in block()["block"]]
        self.assertLess(names.index("Refuse to end this very run"), names.index("Skip if no work to do"))
        self.assertLess(
            names.index("Refuse homes on a network filesystem"), names.index("Skip if no work to do")
        )
        self.assertEqual(names[-1], "Record that this host's homes were moved")
        self.assertEqual(block()["when"], "not move_home_dirs_done.stat.exists")
        moves = load("roles/move-home-dirs/tasks/move_users.yml")
        each = next(
            t for t in moves if same_name(t.get("name"), "Move the home directories as a temporary user")
        )
        loop = next(t for t in each["block"] if same_name(t.get("name"), "Move each user"))
        self.assertEqual(loop["loop"], "{{ move_home_dirs_users }}")


if __name__ == "__main__":
    unittest.main()
