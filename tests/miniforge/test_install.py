"""roles/miniforge: a release is installed beside the one in use, at the path that names none, and
takes its place whole. Each release had a path of its own, which `conda init`, venvs and scripts
wrote down: every new one broke them, or a year of old releases stood beside it."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "lib"), str(ROOT / "scripts" / "deepops")]
import local_scratch  # noqa: E402
import unrecorded  # noqa: E402

# Root of a user namespace of its own may mount in it, as the role's root may.
OWN = ["unshare", "--user", "--map-root-user", "--mount", "--propagation", "private"]
PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  vars_files: [ROOT/roles/miniforge/defaults/main.yml, ROOT/roles/miniforge/vars/main.yml]
  tasks:
    - ansible.builtin.include_tasks: ROOT/roles/miniforge/tasks/install.yml
"""
# What the installer does with its prefix: writes the path into its files, and wants none there
# unless told -f.
INSTALLER = """while getopts bfp: o; do case $o in p) P=$OPTARG;; f) F=1;; esac; done
[ -n "$F" ] || [ ! -e "$P" ] || exit 1
[ ! -e STOP ] || exit 7
mkdir -p "$P/bin" "$P/etc/profile.d"
printf '#!/bin/sh\\necho "RELEASE of %s"\\n' "$P" > "$P/bin/mamba"; chmod +x "$P/bin/mamba"
cat > "$P/.condarc" <<'X'
channels: [conda-forge]
mirrored_channels: {conda-forge: [https://conda.anaconda.org/conda-forge, https://prefix.dev/conda-forge]}
X
"""


@unittest.skipUnless(
    subprocess.run([*OWN, "true"], capture_output=True).returncode == 0, "no user namespaces here"
)
class Install(unittest.TestCase):
    def setUp(self):
        self.base = local_scratch.directory("miniforge")
        self.addCleanup(local_scratch.remove, self.base)
        self.prefix = self.base / "software/miniforge"
        (self.base / "roles/verified_download/tasks").mkdir(parents=True)
        (self.base / "roles/verified_download/tasks/main.yml").write_text(
            "- ansible.builtin.copy: {src: '{{ installer }}', dest: '{{ verified_download_dest }}', mode: '0644'}\n"
        )
        (self.base / "play.yml").write_text(PLAY.replace("ROOT", str(ROOT)))

    def install(self, release, *extra, well=True):
        (self.base / "installer").write_text(
            INSTALLER.replace("RELEASE", release).replace("STOP", str(self.base / "stop"))
        )
        given = {"miniforge_prefix": str(self.prefix), "miniforge_version": release, "_miniforge_namespace": OWN,
                 "miniforge_checksums": {release: {"x86_64": ""}}, "deepops_cache_dir": str(self.base),
                 "installer": str(self.base / "installer"), "ansible_facts": {"architecture": "x86_64"}}  # fmt: skip
        done = subprocess.run(
            [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", str(self.base / "play.yml"),
             "-e", json.dumps(given), *extra],
            cwd=ROOT, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
            env=unrecorded.env(ANSIBLE_ROLES_PATH=f"{self.base}/roles:{ROOT}/roles"),
        )  # fmt: skip
        self.assertEqual(done.returncode == 0, well, done.stdout[-3000:] + done.stderr[-2000:])

    def mamba(self):
        return subprocess.run([self.prefix / "bin/mamba"], capture_output=True, text=True).stdout.strip()

    def beside(self):
        return sorted(p.name for p in self.prefix.parent.iterdir())

    def test_a_release_takes_the_place_of_the_one_before(self):
        (self.prefix / "1.0/bin").mkdir(parents=True)  # a tree of releases each at its own path
        for release in ("2.0", "3.0"):
            self.install(release)
            self.assertEqual(self.mamba(), f"{release} of {self.prefix}", "the path it was installed at")
            self.assertEqual((self.prefix / ".deepops-installed").read_text(), release + "\n")
            self.assertEqual((self.prefix / "etc/profile.d/mamba-hook.sh").read_text().strip(), self.mamba())
            self.assertEqual(self.beside(), ["miniforge"])
        self.assertFalse((self.prefix / "1.0").exists())

    def test_one_that_stops_leaves_the_one_in_use_as_it_was(self):
        self.install("2.0")
        (self.base / "stop").touch()
        self.install("3.0", well=False)
        self.assertEqual(self.mamba(), f"2.0 of {self.prefix}")
        (self.base / "stop").unlink()
        self.install("3.0")
        self.assertEqual((self.mamba(), self.beside()), (f"3.0 of {self.prefix}", ["miniforge"]))

    def test_a_preview_changes_nothing(self):
        self.install("2.0")
        self.install("3.0", "--check")
        self.assertEqual((self.mamba(), self.beside()), (f"2.0 of {self.prefix}", ["miniforge"]))


if __name__ == "__main__":
    unittest.main()
