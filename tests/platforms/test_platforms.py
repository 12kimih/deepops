"""roles/platforms: the one table of the platforms deepops deploys to, the check every
managed role runs first, and that nothing else names a supported release."""

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import controller_platform  # noqa: E402
from repo_scan import tracked  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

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

    def test_a_role_not_offered_stops_the_play_with_why(self):
        """What a role installs may not exist on a platform (NIS on Rocky Linux 9 and later): no
        work ports it, and the play says the reason instead of "not yet"."""
        table = {"u": {**self.TABLE["u"], "not_offered": {"never": "no repository has its packages"}}}
        said = platforms.platform_refusal(table, UBUNTU_24, "never")
        self.assertIn("never is not offered on Ubuntu 24.04", said)
        self.assertIn("no repository has its packages", said)
        self.assertEqual(platforms.platform_refusal(table, UBUNTU_24, "never", acts=False), "")
        self.assertEqual(platforms.platform_pending_roles(table, UBUNTU_24), ["late", "never"])
        self.assertEqual(platforms.platform_pending(table, "u", ["never", "sshd"]), ["never"])
        bad = {"u": {**table["u"], "image": "i", "not_offered": {"late": "", "nope": "why"}}}
        self.assertEqual(platforms.check(bad, ["late"]), [
            "u.not_offered: nope is no managed role", "u.not_offered.late: why, in words",
            "u: late is both pending and not offered",
        ])  # fmt: skip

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


CHECK = """
- hosts: all,localhost
  gather_facts: false
  vars:
    deepops_component_registry:
      held: {role: late}
      broken: "{{ 1 / 0 if registry_read_is_an_error | default(false) else {} }}"
  tasks:
    - name: take the case's system for the host's
      ansible.builtin.set_fact:
        ansible_distribution: "{{ system.distribution }}"
        ansible_distribution_version: "{{ system.distribution_version }}"
        ansible_distribution_major_version: "{{ system.distribution_major_version }}"
        cacheable: true
      when: system is defined
    - name: judge
      ansible.builtin.include_role: {name: platforms}
      vars: {platforms_role: "{{ role }}", platforms_from_controller: "{{ controller | default(false) }}"}
"""


# A host that does not answer, without asking for one.
GONE = """
from ansible.errors import AnsibleConnectionFailure
from ansible.plugins.connection.local import DOCUMENTATION as LOCAL
from ansible.plugins.connection.local import Connection as Local

DOCUMENTATION = LOCAL


class Connection(Local):
    def exec_command(self, *args, **kwargs):
        raise AnsibleConnectionFailure("no route to it")
"""


class Check(unittest.TestCase):
    """The check itself, run over hosts that each stand for a case."""

    def judge(self, hosts):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "play.yml").write_text(CHECK)
            (Path(tmp) / "connection").mkdir()
            (Path(tmp) / "connection" / "gone.py").write_text(GONE)
            inventory = {
                "all": {"hosts": {n: {"ansible_connection": "local", **v} for n, v in hosts.items()}}
            }
            inventory["all"]["vars"] = {
                "deepops_platforms": Filter.TABLE,
                "ansible_python_interpreter": sys.executable,
            }
            (Path(tmp) / "inventory.yml").write_text(yaml.safe_dump(inventory))
            done = subprocess.run(
                [str(Path(sys.executable).parent / "ansible-playbook"), "-i", f"{tmp}/inventory.yml",
                 "-e", json.dumps({"deepops_platforms": Filter.TABLE}), f"{tmp}/play.yml"],
                env=unrecorded.env(ANSIBLE_ROLES_PATH=str(ROOT / "roles"), ANSIBLE_STDOUT_CALLBACK="json",
                                   ANSIBLE_CONNECTION_PLUGINS=f"{tmp}/connection",
                                   ANSIBLE_CONFIG=str(ROOT / "ansible.cfg")),
                capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
        out = json.loads(done.stdout[done.stdout.index("{") :])
        results = {}
        for play in out["plays"]:
            for task in play["tasks"]:
                if "ported to" in task["task"]["name"]:
                    results = {h: (bool(r.get("failed")), r.get("msg", "")) for h, r in task["hosts"].items()}
        return results, out["stats"]

    def test_each_case(self):
        def facts(values):
            return {"system": values}

        found, stats = self.judge({
            "ported": {"role": "sshd", "registry_read_is_an_error": True, **facts(UBUNTU_24)},
            "pending": {"role": "late", **facts(UBUNTU_24)},
            "kept": {"role": "late", "deepops_components": {"held": "kept"}, **facts(UBUNTU_24)},
            "held": {"role": "late", "deepops_components": {"held": "present"}, **facts(UBUNTU_24)},
            "unknown": {"role": "sshd", **facts(UBUNTU_22)},
            "read": {"role": "sshd"},
            "controller": {"role": "bmc_power", "controller": True, **facts(UBUNTU_22)},
            "gone": {"role": "sshd", "ansible_connection": "gone"},
            "old": {"role": "sshd", "deepops_apt_mark": "x", **facts(UBUNTU_24)},
        })  # fmt: skip
        here = platforms.platform_refusal(Filter.TABLE, controller_platform.facts(), "sshd")
        self.assertEqual(found["ported"], (False, ""), "and the registry is not read for it")
        self.assertIn("late is not yet ported", found["pending"][1])
        self.assertEqual(found["kept"], (False, ""))
        self.assertTrue(found["held"][0])
        self.assertIn("This host runs Ubuntu 22.04", found["unknown"][1])
        self.assertEqual(found["read"], (bool(here), here))
        self.assertEqual(found["controller"][0], bool(here))
        self.assertRegex(
            found["old"][1], "^deepops_apt_mark is retired: set deepops_package_mark .* instead.$"
        )
        self.assertFalse(found["gone"][0])
        self.assertIn("does not answer", found["gone"][1])
        self.assertEqual(stats["gone"]["unreachable"], 0)


RUN = """
- hosts: all
  gather_facts: false
  tasks:
    - name: take Ubuntu 24.04 for the host's
      ansible.builtin.set_fact: {ansible_distribution: Ubuntu, ansible_distribution_version: "24.04"}
    - {include_role: {name: platforms}, vars: {platforms_role: sshd}}
    - {include_role: {name: platforms}, vars: {platforms_role: chrony}}
- hosts: all
  gather_facts: false
  pre_tasks:
    - name: take a system deepops does not deploy to, which a host judged again would show
      ansible.builtin.set_fact: {ansible_distribution_version: "22.04"}
      when: inventory_hostname == 'ported'
  roles:
    - {role: platforms, vars: {platforms_role: fail2ban}}
  tasks:
    - {include_role: {name: platforms}, vars: {platforms_role: bmc_power, platforms_from_controller: true}}
    - {include_role: {name: platforms}, vars: {platforms_role: sshd}}
    - {include_role: {name: platforms}, vars: {platforms_role: journald}}
    - {include_role: {name: platforms}, vars: {platforms_role: "{{ last }}"}}
    - ansible.builtin.debug: {msg: went on}
"""


class OnceInARun(unittest.TestCase):
    """A host is judged for the first managed role of a run, and the next ones are answered
    from what was found: only a role that may be refused is judged again."""

    def test_the_later_roles_read_what_the_first_found(self):
        table = {k: {**v, "pending": ["late"]} for k, v in Filter.TABLE.items()}
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "play.yml").write_text(RUN)
            hosts = {
                "ported": {"last": "logind"},
                "pending": {"last": "late"},
                "unnamed": {},
            }
            (Path(tmp) / "inventory.yml").write_text(yaml.safe_dump({"all": {
                "hosts": {n: {**v, "ansible_connection": "local"} for n, v in hosts.items()},
                "vars": {"ansible_python_interpreter": sys.executable},
            }}))  # fmt: skip
            done = subprocess.run(
                [str(Path(sys.executable).parent / "ansible-playbook"), "-i", f"{tmp}/inventory.yml",
                 "-e", json.dumps({"deepops_platforms": table}), f"{tmp}/play.yml"],
                env=unrecorded.env(ANSIBLE_ROLES_PATH=str(ROOT / "roles"), ANSIBLE_STDOUT_CALLBACK="json",
                                   ANSIBLE_CONFIG=str(ROOT / "ansible.cfg")),
                capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
        plays = json.loads(done.stdout[done.stdout.index("{") :])["plays"]
        judged, went_on = {h: [] for h in hosts}, set()
        for task in (t for play in plays for t in play["tasks"]):
            for host, result in task["hosts"].items():
                if "ported to" in task["task"]["name"] and not result.get("skipped"):
                    judged[host].append((result.get("failed", False), result.get("msg", "")))
                if result.get("msg") == "went on":
                    went_on.add(host)
        self.assertEqual(judged["ported"], [(False, "")] * 7, "not one judged again")
        self.assertEqual([failed for failed, _ in judged["pending"]], [False] * 6 + [True])
        self.assertIn("late is not yet ported", judged["pending"][-1][1])
        self.assertTrue(judged["unnamed"][-1][0], "a role that names none is no role that was judged")
        self.assertIn("'last' is undefined", judged["unnamed"][-1][1])
        self.assertEqual(went_on, {"ported"})


if __name__ == "__main__":
    unittest.main()
