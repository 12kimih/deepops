"""playbooks/k8s-cluster.yml's own tasks around kubespray: the runtime packages it
un-holds must stay installed, and the swap it takes out of /etc/fstab must be swap; and
how the roles for the cluster call its clients."""

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402
from repo_files import tracked  # noqa: E402

PLAYBOOK = ROOT / "playbooks" / "k8s-cluster.yml"


def task(name):
    for play in yaml.safe_load(PLAYBOOK.read_text()):
        for t in play.get("tasks") or []:
            if t.get("name") == name:
                return t
    raise LookupError(name)


FSTAB = """# /etc/fstab: static file system information.
UUID=1111-root / ext4 errors=remount-ro 0 1
UUID=2222-swap none swap sw 0 0
/swap.img\tnone\tswap\tsw\t0\t0
  /dev/sdb2 none swap defaults 0 0
# UUID=3333-old none swap sw 0 0
UUID=4444-data /srv/swapfiles xfs defaults 0 2
server:/export/swap /mnt/swap nfs4 rw 0 0
/dev/sdc1 /data ext4 defaults,noswap 0 2
"""

KEPT = """# /etc/fstab: static file system information.
UUID=1111-root / ext4 errors=remount-ro 0 1
# UUID=3333-old none swap sw 0 0
UUID=4444-data /srv/swapfiles xfs defaults 0 2
server:/export/swap /mnt/swap nfs4 rw 0 0
/dev/sdc1 /data ext4 defaults,noswap 0 2
"""


class Swap(unittest.TestCase):
    def test_only_swap_entries_leave_fstab(self):
        removal = task("Remove swap from fstab")["ansible.builtin.lineinfile"]
        self.assertEqual(removal["state"], "absent")
        pattern = re.compile(removal["regexp"])
        kept = "".join(line for line in FSTAB.splitlines(keepends=True) if not pattern.search(line))
        self.assertEqual(kept, KEPT)

    def test_ansible_removes_the_same_lines(self):
        removal = dict(task("Remove swap from fstab")["ansible.builtin.lineinfile"])
        with tempfile.TemporaryDirectory() as d:
            fstab = Path(d) / "fstab"
            fstab.write_text(FSTAB)
            removal["path"] = str(fstab)
            play = [{"hosts": "localhost", "connection": "local", "gather_facts": False,
                     "tasks": [{"ansible.builtin.lineinfile": removal}]}]  # fmt: skip
            (Path(d) / "play.yml").write_text(yaml.safe_dump(play))
            env = unrecorded.env(
                ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false"
            )
            done = subprocess.run(
                [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", str(Path(d) / "play.yml")],
                cwd=ROOT, capture_output=True, text=True, env=env, timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual(fstab.read_text(), KEPT)


class Unhold(unittest.TestCase):
    def test_the_packages_stay_installed(self):
        unhold = task("Un-hold container runtime packages on Ubuntu")["ansible.builtin.dpkg_selections"]
        self.assertEqual(unhold["selection"], "install")


class Clients(unittest.TestCase):
    def test_the_roles_call_kubectl_by_its_path(self):
        """Kubespray puts kubectl in /usr/local/bin, which sudo's secure_path leaves out on
        Rocky Linux: a root task that names it alone finds no such command (2026-12-26)."""
        by_name = re.compile(r"(?:argv: \[|cmd: |[|&]\s*)(?:kubectl|helm)\b")
        found = [
            f"{path.relative_to(ROOT)}:{n}"
            for path in tracked("roles/*/tasks/*.yml")
            for n, line in enumerate(path.read_text().splitlines(), 1)
            if not line.lstrip().startswith("#") and by_name.search(line)
        ]
        self.assertEqual(found, [], "use kubectl_bin or helm_bin (roles/deepops_paths)")


if __name__ == "__main__":
    unittest.main()
