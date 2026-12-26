"""The MUNGE key is never replaced by accident: a -l run makes no new key while a host
it left out may hold the cluster's, and a deploy compares a host's installed key with
the site's before it writes one (roles/site_secrets, roles/slurm/tasks/munge.yml)."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import role_tasks  # noqa: E402
import unrecorded  # noqa: E402
from ansible_yaml import load, role_defaults, same_name  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "site_secrets", ROOT / "roles/site_secrets/filter_plugins/site_secrets.py"
)
plan_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plan_module)
plan = plan_module.site_secrets_plan

DECL = {"path": "/site/munge.key", "kind": "random", "adopt": "/etc/munge/munge.key"}
SITE = [{"item": DECL, "stat": {"exists": False}}]
GROUP = ["ctl01", "node01", "node02"]


def held(checksum=None):
    stat = {"exists": True, "checksum": checksum, "path": DECL["adopt"]} if checksum else {"exists": False}
    return {"results": [{"stat": stat}]}


class NoNewKeyWithoutEveryHost(unittest.TestCase):
    def test_a_limited_run_without_the_controller_makes_no_key(self):
        got = plan(SITE, {"node02": held()}, "ctl01", GROUP)[0]
        self.assertEqual(got["source"], "")
        self.assertEqual(got["unasked"], ["ctl01", "node01"])

    def test_a_run_with_the_controller_may_make_one(self):
        self.assertEqual(plan(SITE, {"ctl01": held(), "node02": held()}, "ctl01", GROUP)[0]["unasked"], [])

    def test_every_host_answering_may_make_one(self):
        self.assertEqual(plan(SITE, {h: held() for h in GROUP}, "", GROUP)[0]["unasked"], [])

    def test_a_held_copy_is_adopted_whoever_is_left_out(self):
        got = plan(SITE, {"node02": held("abc")}, "ctl01", GROUP)[0]
        self.assertEqual((got["source"], got["unasked"]), ("node02", []))

    def test_a_secret_without_adopt_is_made_as_before(self):
        site = [{"item": {"path": "/site/p", "kind": "password"}, "stat": {"exists": False}}]
        self.assertEqual(plan(site, {}, "ctl01", GROUP)[0]["unasked"], [])

    def test_the_role_refuses_an_unasked_plan_before_it_writes(self):
        names = [t.get("name") for t in load("roles/site_secrets/tasks/main.yml")]
        refuse = names.index("Refuse to make a new key while a host that may hold one was not asked")
        self.assertLess(names.index("Plan each secret"), refuse)
        self.assertLess(refuse, names.index("Create or adopt the missing secret files"))

    def run_role(self, limit, adopt_from="", holders=()):
        """(return code, output, whether a key was made) of the role's own tasks over hosts
        ctl01, node01 and node02 limited to LIMIT, HOLDERS having an installed copy."""
        with tempfile.TemporaryDirectory() as tmp:
            for host in holders:
                Path(tmp, f"{host}.key").write_text("the running cluster's key")
            tasks = (
                (ROOT / "roles/site_secrets/tasks/main.yml")
                .read_text()
                .replace("become: true", "become: false")
            )
            Path(tmp, "tasks.yml").write_text(tasks)
            Path(tmp, "play.yml").write_text(
                "- hosts: all\n  connection: local\n  gather_facts: false\n"
                "  tasks: [{ansible.builtin.include_tasks: tasks.yml}]\n"
            )
            made = Path(tmp, "site.key")
            settings = {
                **role_defaults("site_secrets"),
                "site_secrets": [{"path": str(made), "kind": "random", "vault": False,
                                  "adopt": tmp + "/{{ inventory_hostname }}.key"}],
                "site_secrets_adopt_from": adopt_from,
                "site_secrets_adopt_hosts": GROUP,
            }  # fmt: skip
            paths = {
                "ANSIBLE_FILTER_PLUGINS": f"{ROOT}/plugins/filter{os.pathsep}{ROOT}/roles/site_secrets/filter_plugins",
                "ANSIBLE_LIBRARY": str(ROOT / "roles/site_secrets/library"),
            }
            Path(tmp, "group_vars").mkdir()
            Path(tmp, "group_vars", "all.json").write_text(json.dumps(settings))
            done = subprocess.run(
                [str(Path(sys.executable).parent / "ansible-playbook"), "-i", ",".join(GROUP) + ",", "-l", limit,
                 f"{tmp}/play.yml"],
                env=unrecorded.env(ANSIBLE_CONFIG=str(ROOT / "ansible.cfg"), **paths),
                capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
            return done.returncode, done.stdout + done.stderr, made.exists()

    def test_the_role_makes_no_key_in_a_limited_run(self):
        # The plan took the group from no one: the refusal never came (2026-12-26).
        code, out, made = self.run_role("node02", adopt_from="ctl01")
        self.assertIn("ctl01, node01 did not answer", out)
        self.assertNotEqual(code, 0, out)
        self.assertFalse(made)

    def test_the_role_makes_or_adopts_one_where_it_may(self):
        code, out, made = self.run_role("all")
        self.assertEqual((code, made), (0, True), out)
        code, out, made = self.run_role("node01", holders=["node01"])
        self.assertEqual((code, made), (0, True), out)

    def test_the_slurm_play_names_its_whole_group(self):
        play = load("playbooks/slurm-cluster/site-secrets.yml")[0]
        role = next(r for r in play["roles"] if r["role"] == "site_secrets")
        self.assertEqual(role["site_secrets_adopt_hosts"], "{{ groups | machines('slurm-cluster') }}")


class InstalledKey(unittest.TestCase):
    NAMES = [
        "Read whether the host holds a MUNGE key",
        "Compare the installed MUNGE key with slurm_munge_key_file",
        "Refuse to replace a different MUNGE key",
    ]

    def run_with(self, installed, site=b"site key", rotate=False, package_changed=False, image=False):
        with tempfile.TemporaryDirectory() as tmp:
            site_file, host_file = Path(tmp) / "site.key", Path(tmp) / "munge.key"
            site_file.write_bytes(site)
            if installed is not None:
                host_file.write_bytes(installed)
            code, out = role_tasks.run(
                "roles/slurm/tasks/munge.yml",
                self.NAMES,
                {
                    "slurm_munge_key_file": str(site_file),
                    "slurm_munge_key_rotate": rotate,
                    "slurm_munge_package": {"changed": package_changed},
                    "deepops_image_build": image,
                },
                replace={"/etc/munge/munge.key": str(host_file)},
            )
            self.assertEqual(
                host_file.read_bytes() if installed is not None else None, installed, "nothing written"
            )
            return code, out

    def test_another_key_is_refused(self):
        code, out = self.run_with(b"another key")
        self.assertNotEqual(code, 0, out)
        self.assertIn("slurm_munge_key_rotate", out)

    def test_a_node_image_reads_and_refuses_no_key(self):
        """Its nodes get the key at boot (roles/warewulf, runtime overlay); it holds none."""
        code, out = self.run_with(b"another key", image=True)
        self.assertEqual(code, 0, out)

    def test_the_same_key_passes(self):
        code, out = self.run_with(b"site key")
        self.assertEqual(code, 0, out)

    def test_no_key_yet_passes(self):
        code, out = self.run_with(None)
        self.assertEqual(code, 0, out)

    def test_a_rotation_asked_for_passes(self):
        code, out = self.run_with(b"another key", rotate=True)
        self.assertEqual(code, 0, out)

    def test_the_packages_own_new_key_passes(self):
        code, out = self.run_with(b"package key", package_changed=True)
        self.assertEqual(code, 0, out)

    def test_the_comparison_comes_before_the_key_is_written(self):
        names = [t.get("name") for t in load("roles/slurm/tasks/munge.yml")]
        refuse = names.index("Refuse to replace a different MUNGE key")
        self.assertLess(names.index("Install munge"), names.index("Read whether the host holds a MUNGE key"))
        self.assertLess(refuse, names.index("Install the MUNGE key"))
        self.assertLess(refuse, names.index("Start munge"))
        compare = next(
            t for t in load("roles/slurm/tasks/munge.yml") if same_name(t.get("name"), self.NAMES[1])
        )
        self.assertTrue(compare["check_mode"])
        self.assertFalse({"mode", "owner", "group"} & set(compare["copy"]), "only the content may differ")


if __name__ == "__main__":
    unittest.main()
