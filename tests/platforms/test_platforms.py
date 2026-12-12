"""roles/platforms: the one table of the platforms deepops deploys to, the check every
managed role runs first, and that nothing else names a supported release."""

import importlib.util
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import tracked  # noqa: E402

spec = importlib.util.spec_from_file_location("platforms", ROOT / "plugins/filter/platforms.py")
platforms = importlib.util.module_from_spec(spec)
spec.loader.exec_module(platforms)

TABLE = yaml.safe_load((ROOT / "roles/platforms/vars/main.yml").read_text())["deepops_platforms"]
VARS = yaml.safe_load((ROOT / "roles/deploy_defaults/vars/main.yml").read_text())
MANAGED = sorted(
    {(c or {}).get("role") or k for k, c in VARS["deepops_component_registry"].items()}
    | set(VARS["deepops_managed_roles"])
)
ROLES = sorted({p.relative_to(ROOT).parts[1] for p in tracked("roles")})

UBUNTU_24 = {"distribution": "Ubuntu", "distribution_version": "24.04", "distribution_major_version": "24"}
ROCKY_9 = {"distribution": "Rocky", "distribution_version": "9.4", "distribution_major_version": "9"}
UBUNTU_22 = {"distribution": "Ubuntu", "distribution_version": "22.04", "distribution_major_version": "22"}


def releases(distribution):
    """The release values of DISTRIBUTION's platforms, as their facts give them."""
    return {
        str(v)
        for e in TABLE.values()
        if e["facts"]["distribution"] == distribution
        for k, v in e["facts"].items()
        if k != "distribution"
    }


class Filter(unittest.TestCase):
    TABLE = {
        "u": {"name": "Ubuntu 24.04", "facts": {"distribution": "Ubuntu", "distribution_version": "24.04"},
              "pending": ["late"]},
        "r": {"name": "Rocky Linux 9", "facts": {"distribution": "Rocky", "distribution_major_version": "9"},
              "pending": "all"},
    }  # fmt: skip

    def test_a_host_is_named_by_its_facts(self):
        self.assertEqual(platforms.platform(UBUNTU_24, self.TABLE), "u")
        self.assertEqual(platforms.platform({"ansible_" + k: v for k, v in ROCKY_9.items()}, self.TABLE), "r")
        self.assertEqual(platforms.platform(UBUNTU_22, self.TABLE), "")

    def test_a_role_runs_only_where_it_is_ported(self):
        self.assertEqual(platforms.platform_refusal(self.TABLE, UBUNTU_24, "sshd"), "")
        self.assertIn(
            "late is not yet ported to Ubuntu 24.04",
            platforms.platform_refusal(self.TABLE, UBUNTU_24, "late"),
        )
        self.assertIn(
            "not yet ported to Rocky Linux 9", platforms.platform_refusal(self.TABLE, ROCKY_9, "sshd")
        )
        self.assertIn(
            "This host runs Ubuntu 22.04; deepops deploys to Ubuntu 24.04, Rocky Linux 9",
            platforms.platform_refusal(self.TABLE, UBUNTU_22, "sshd"),
        )
        self.assertIn("an unknown system", platforms.platform_refusal(self.TABLE, {}, "sshd"))

    def test_a_role_with_nothing_to_do_runs_anywhere_deepops_deploys(self):
        """The component map keeps a pending role's components (roles/deploy_defaults)."""
        self.assertEqual(platforms.platform_refusal(self.TABLE, UBUNTU_24, "late", acts=False), "")
        self.assertEqual(platforms.platform_refusal(self.TABLE, ROCKY_9, "sshd", acts=False), "")
        self.assertIn("Ubuntu 22.04", platforms.platform_refusal(self.TABLE, UBUNTU_22, "sshd", acts=False))

    def test_the_roles_pending_on_a_hosts_platform(self):
        self.assertEqual(platforms.platform_pending_roles(self.TABLE, UBUNTU_24), ["late"])
        self.assertEqual(platforms.platform_pending_roles(self.TABLE, ROCKY_9), "all")
        self.assertEqual(platforms.platform_pending_roles(self.TABLE, UBUNTU_22), [])

    def test_the_check_refuses_a_bad_table(self):
        self.assertEqual(
            platforms.check(self.TABLE | {}, ["late"]),
            [
                "u: needs image",
                "r: needs image",
            ],
        )
        bad = {
            "x": {"name": "X", "facts": {"distribution": "X"}, "image": "i", "pending": ["b", "a", "nope"]},
            "y": {"name": "Y", "facts": {"distribution": "X"}, "image": "i", "pending": []},
        }
        self.assertEqual(platforms.check(bad, ["a", "b"]), [
            "x.pending: nope is no managed role", "x.pending: sorted, each role once", "y: the same facts as x",
        ])  # fmt: skip

    def test_a_fact_is_text(self):
        """distribution_version: 22.10 unquoted reads as 22.1, which no host reports."""
        table = yaml.safe_load(
            "u: {name: U, facts: {distribution: Ubuntu, distribution_version: 22.10}, image: i, pending: []}"
        )
        self.assertEqual(platforms.check(table, []), [
            "u.facts.distribution_version: 22.1 is not text: quote it (YAML read it as float)",
        ])  # fmt: skip


class Table(unittest.TestCase):
    def test_the_table_is_valid(self):
        self.assertEqual(platforms.check(TABLE, ROLES), [])

    def test_the_four_platforms(self):
        self.assertEqual(sorted(TABLE), ["rocky-10", "rocky-9", "ubuntu-24.04", "ubuntu-26.04"])
        self.assertEqual(releases("Ubuntu"), {"24.04", "26.04"})
        self.assertEqual(releases("Rocky"), {"9", "10"})


class EveryRole(unittest.TestCase):
    def test_each_managed_role_runs_the_check_first(self):
        for role in MANAGED:
            with self.subTest(role=role):
                meta = yaml.safe_load((ROOT / "roles" / role / "meta/main.yml").read_text())
                first = (meta.get("dependencies") or [None])[0]
                # A role acting from the machine running Ansible says so, and the check
                # reads that machine instead (out-of-band power).
                expected = {"platforms_role": role}
                if (first or {}).get("vars", {}).get("platforms_from_controller") is True:
                    expected["platforms_from_controller"] = True
                self.assertEqual(first, {"role": "platforms", "vars": expected})

    def test_only_managed_roles_run_it(self):
        for path in tracked("roles"):
            if path.name == "main.yml" and path.parent.name == "meta":
                role = path.parent.parent.name
                deps = (yaml.safe_load(path.read_text()) or {}).get("dependencies") or []
                named = [d for d in deps if isinstance(d, dict) and d.get("role") == "platforms"]
                with self.subTest(role=role):
                    # And deploy_defaults, every deploy play's first role: the component
                    # map reads the table, and a host of no platform stops there.
                    self.assertEqual(len(named), 1 if role in MANAGED or role == "deploy_defaults" else 0)

    def test_no_role_meta_lists_platforms(self):
        """The table is the one list: a role's own (Galaxy's platforms) said jammy and EL 8
        long after neither was tested."""
        for path in tracked("roles"):
            if path.name == "main.yml" and path.parent.name == "meta":
                with self.subTest(meta=str(path.relative_to(ROOT))):
                    info = (yaml.safe_load(path.read_text()) or {}).get("galaxy_info") or {}
                    self.assertNotIn("platforms", info)


class ReleaseTables(unittest.TestCase):
    """A table keyed by release covers the platforms' releases and no other."""

    def keys(self, path, name):
        return {str(k) for k in yaml.safe_load((ROOT / path).read_text())[name]}

    def test_ubuntu_tables(self):
        for path, name in (("roles/nvidia-dgx/vars/main.yml", "dgx_ubuntu_releases"),):
            with self.subTest(table=name):
                self.assertLessEqual(self.keys(path, name), releases("Ubuntu"))

    def test_platform_tables(self):
        """A table keyed by platform (the keys of deepops_platforms) names no other."""
        for path, name in (("roles/slurm/defaults/main.yml", "slurm_build_images"),):
            with self.subTest(table=name):
                self.assertLessEqual(self.keys(path, name), set(TABLE))

    def test_el_tables(self):
        for path, name in (
            ("roles/nvidia-dgx/vars/redhat.yml", "dgx_redhat_repo_setup_rpms"),
            ("roles/nvidia-dgx/vars/redhat.yml", "dgx_redhat_subscription_repos"),
            ("roles/openhpc_repos/defaults/main.yml", "openhpc_repos_releases"),
        ):
            with self.subTest(table=name):
                self.assertLessEqual(self.keys(path, name), releases("Rocky"))

    def test_openhpc_rows(self):
        """Each OpenHPC line's row: its release on that line, the key's whole fingerprint."""
        rows = yaml.safe_load((ROOT / "roles/openhpc_repos/defaults/main.yml").read_text())[
            "openhpc_repos_releases"
        ]
        for key, row in rows.items():
            with self.subTest(release=key):
                self.assertEqual(set(row), {"release", "tree", "package", "fingerprint"})
                self.assertRegex(row["fingerprint"], r"^[0-9A-F]{40}$")
                self.assertTrue(row["release"].startswith(row["tree"] + "."))


if __name__ == "__main__":
    unittest.main()
