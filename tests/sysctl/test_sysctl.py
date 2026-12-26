"""roles/host_baseline/tasks/sysctl.yml: the boot-order reading, and that each role's
kernel settings go to its own file, which boot applies after everyone else's."""

import base64
import importlib.util
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, render  # noqa: E402
from repo_scan import ansible_files  # noqa: E402
import yaml_load  # noqa: E402

spec = importlib.util.spec_from_file_location("sysctl", ROOT / "plugins" / "filter" / "sysctl.py")
sysctl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sysctl)

KEY = "kernel.apparmor_restrict_unprivileged_userns"
# What a node printed with the old file names: the role's file, then the administrator's
# /etc/sysctl.conf, which won.
BOOT = f"""# /usr/lib/sysctl.d/10-apparmor.conf
{KEY} = 1

# /etc/sysctl.d/90-enroot.conf
user.max_user_namespaces=65536
{KEY}=1

# /etc/sysctl.d/99-sysctl.conf
# /etc/sysctl.conf - Configuration file for setting system variables
kernel/apparmor_restrict_unprivileged_userns=0
"""


SHIPPED = """# /etc/sysctl.conf - Configuration file for setting system variables
#kernel.domainname = example.com
"""
# A node's /etc/sysctl.conf with hand lines (gpu7 and gpu8 had some, 2026-11-23): one key
# deepops' own file sets too, one nothing else sets.
HAND = (
    SHIPPED
    + """vm.max_map_count = 262144
net.core.rmem_max=1048576
"""
)
DEEPOPS = """# /etc/sysctl.d/99-sysctl.conf
vm.max_map_count = 262144
net.core.rmem_max = 1048576

# /etc/sysctl.d/zz-deepops-docker.conf
vm.max_map_count = 262144
"""


class HandSettings(unittest.TestCase):
    """What putting a package's version of a file back drops, and whether deepops sets it."""

    def test_each_hand_line_is_reported_with_whether_deepops_sets_it(self):
        got = sysctl.sysctl_hand_settings(HAND, SHIPPED, DEEPOPS, "/etc/sysctl.d/zz-deepops-")
        self.assertEqual(
            got,
            [
                {"key": "vm.max_map_count", "value": "262144", "covered": True},
                {"key": "net.core.rmem_max", "value": "1048576", "covered": False},
            ],
        )

    def test_a_file_as_shipped_or_with_lines_taken_out_drops_nothing(self):
        self.assertEqual(
            sysctl.sysctl_hand_settings(SHIPPED, SHIPPED, DEEPOPS, "/etc/sysctl.d/zz-deepops-"), []
        )
        shipped = "a.b = 1\nc.d = 2\n"
        self.assertEqual(sysctl.sysctl_hand_settings("a.b = 1\n", shipped, "", "/x"), [])

    def test_a_shipped_key_set_otherwise_is_dropped(self):
        got = sysctl.sysctl_hand_settings("a.b = 3\n", "a.b = 1\n", "", "/x")
        self.assertEqual(got, [{"key": "a.b", "value": "3", "covered": False}])


class BootOrder(unittest.TestCase):
    def test_the_last_file_wins(self):
        self.assertEqual(
            sysctl.sysctl_boot_values(BOOT)[KEY], {"value": "0", "file": "/etc/sysctl.d/99-sysctl.conf"}
        )

    def test_a_later_file_undoing_the_role_is_reported(self):
        self.assertEqual(
            sysctl.sysctl_boot_mismatches(BOOT, {KEY: "1", "user.max_user_namespaces": 65536}),
            [f"{KEY}: boot applies 0 from /etc/sysctl.d/99-sysctl.conf, not 1"],
        )

    def test_a_key_is_one_key_in_either_separator(self):
        # sysctl.d(5): the first separator decides; after a dot, dots and slashes swap.
        boot = "# /etc/sysctl.d/10-a.conf\nnet/ipv4/conf/eth0.100/rp_filter = 2\nnet/ipv4/ip_forward = 1\n"
        self.assertEqual(
            sysctl.sysctl_boot_mismatches(
                boot, {"net.ipv4.conf.eth0/100.rp_filter": 2, "net.ipv4.ip_forward": 1}
            ),
            [],
        )
        self.assertEqual(
            sysctl.sysctl_boot_mismatches(boot, {"net.ipv4.conf.eth0.100.rp_filter": 2}),
            ["net.ipv4.conf.eth0.100.rp_filter: boot applies nothing, not 2"],
        )

    def test_a_missing_key_is_reported(self):
        self.assertEqual(
            sysctl.sysctl_boot_mismatches("", {"vm.x": "1 2"}), ["vm.x: boot applies nothing, not 1 2"]
        )
        # null: a key the role does not set, so nothing is asked of boot.
        self.assertEqual(sysctl.sysctl_boot_mismatches("", {"vm.x": None}), [])


# The login node on 2026-12-03: enroot's earlier file beside the one it writes now, and a
# site's file of that name that says something else.
MOVED = f"""# /etc/sysctl.d/90-enroot.conf
user.max_user_namespaces=65536
{KEY}=1

# /etc/sysctl.d/zz-deepops-enroot.conf
user.max_user_namespaces = 65536
user.max_mnt_namespaces=65536
{KEY}=1
"""


class EarlierNames(unittest.TestCase):
    NEW = "/etc/sysctl.d/zz-deepops-enroot.conf"
    OLD = "/etc/sysctl.d/90-enroot.conf"

    def test_the_roles_earlier_file_is_superseded(self):
        self.assertTrue(sysctl.sysctl_superseded(MOVED, self.OLD, self.NEW))

    def test_a_file_saying_something_else_is_kept(self):
        self.assertFalse(sysctl.sysctl_superseded(MOVED.replace("=65536\n", "=1\n", 1), self.OLD, self.NEW))
        extra = MOVED.replace(f"{KEY}=1\n\n", f"{KEY}=1\nvm.swappiness=1\n\n", 1)
        self.assertFalse(sysctl.sysctl_superseded(extra, self.OLD, self.NEW), "a setting the role has not")

    def test_an_absent_or_empty_file_and_the_file_itself_are_never_removed(self):
        self.assertFalse(sysctl.sysctl_superseded(MOVED, "/etc/sysctl.d/none.conf", self.NEW))
        self.assertFalse(sysctl.sysctl_superseded(MOVED, self.NEW, self.NEW))

    def test_every_earlier_name_belongs_to_a_role_that_sets_kernel_settings(self):
        retired = yaml_load.load((ROOT / "roles/host_baseline/vars/main.yml").read_text())[
            "_host_baseline_sysctl_retired"
        ]
        roles = {r for r, _ in role_sysctl_calls()}
        self.assertLessEqual(set(retired), roles)
        prefix = yaml_load.load((ROOT / "roles/deepops_paths/defaults/main.yml").read_text())[
            "deepops_sysctl_prefix"
        ]
        for paths in retired.values():
            self.assertFalse([p for p in paths if p.startswith(prefix)], "an earlier name, not a current one")


def role_sysctl_calls():
    """(role, the vars of its include of host_baseline tasks_from: sysctl) for every call."""
    for path in ansible_files():
        parts = path.relative_to(ROOT).parts
        if parts[0] != "roles" or "molecule" in parts:
            continue
        for task in yaml_load.load(path.read_text()) or []:
            include = task.get("ansible.builtin.include_role") or {}
            if include.get("name") == "host_baseline" and include.get("tasks_from") == "sysctl":
                yield parts[1], task["vars"]


def role_vars(role):
    out = {}
    for name in ("defaults", "vars"):
        path = ROOT / "roles" / role / name / "main.yml"
        if path.is_file():
            out.update(yaml_load.load(path.read_text()) or {})
    return out


class CoredumpAbsent(unittest.TestCase):
    """roles/coredump absent gives the core pattern back as boot sets it without the
    role's file: `core` was written everywhere, and on RHEL, whose systemd ships the
    handler and its pipe, it lost every core until the next boot set the pipe again."""

    PIPE = "|/usr/lib/systemd/systemd-coredump %P %u %g %s %t %c %h"
    MINE = "/etc/sysctl.d/zz-deepops-coredump.conf"

    def without(self, boot):
        from ansible_yaml import role_variables

        variables = {**role_variables("coredump"), "deepops_sysctl_prefix": "/etc/sysctl.d/zz-deepops-",
                     "coredump_sysctl_boot": {"stdout": boot}}  # fmt: skip
        return render("{{ coredump_core_pattern_without }}", variables)

    def test_rhel_gets_systemds_pipe_back(self):
        boot = (f"# /usr/lib/sysctl.d/50-coredump.conf\nkernel.core_pattern={self.PIPE}\n"
                f"# {self.MINE}\nkernel.core_pattern = |/usr/lib/systemd/systemd-coredump %P %c\n")  # fmt: skip
        self.assertEqual(self.without(boot), self.PIPE)

    def test_without_a_distribution_pattern_the_kernels_own(self):
        self.assertEqual(self.without(f"# {self.MINE}\nkernel.core_pattern = |/x %P\n"), "core")
        self.assertEqual(self.without(""), "core")

    def test_the_role_reads_boot_before_it_puts_the_pattern_back(self):
        names = [t["name"] for t in load("roles/coredump/tasks/absent.yml")]
        self.assertLess(names.index("Read the kernel settings boot applies"),
                        names.index("Give the core pattern back as boot sets it"))  # fmt: skip
        self.assertLess(names.index("Remove what this component installed"),
                        names.index("Read the kernel settings boot applies"))  # fmt: skip


class CoredumpPresent(unittest.TestCase):
    """The core pattern is the installed package's own with %c, the crashing process's core
    size limit, where Ubuntu 24.04's passes the largest number there is, so a user's
    ulimit -c decides on every platform."""

    HANDLER = "|/usr/lib/systemd/systemd-coredump %P %u %g %s %t"
    PACKAGES = {
        "ubuntu-24.04": (f"{HANDLER} 9223372036854775808 %h %d", f"{HANDLER} %c %h %d"),
        "ubuntu-26.04": (f"{HANDLER} %c %h %d %F", f"{HANDLER} %c %h %d %F"),
        "rocky-9.4": (f"{HANDLER} %c %h", f"{HANDLER} %c %h"),
        "rocky-10": (f"{HANDLER} %c %h %d %F", f"{HANDLER} %c %h %d %F"),
    }

    def rendered(self, template, **variables):
        from ansible_yaml import role_variables

        table = yaml_load.load((ROOT / "roles/platforms/vars/main.yml").read_text())["deepops_platforms"]
        return render(template, {**role_variables("coredump"), "deepops_platforms": table,
                                 "deepops_sysctl_prefix": "/etc/sysctl.d/zz-deepops-", **variables})  # fmt: skip

    def test_the_packages_pattern_with_the_core_size_limit(self):
        for release, (shipped, wanted) in self.PACKAGES.items():
            with self.subTest(release=release):
                text = f"# See core(5).\nkernel.core_pattern={shipped}\nkernel.core_pipe_limit=16\n"
                content = base64.b64encode(text.encode()).decode()
                pattern = self.rendered(
                    "{{ coredump_core_pattern }}", coredump_package_sysctl={"content": content}
                )
                self.assertEqual(pattern, wanted)

    def test_no_pattern_without_the_package(self):
        self.assertEqual(self.rendered("{{ coredump_core_pattern }}", coredump_package_sysctl={}), "")

    def test_the_limit_is_held_only_where_the_package_raises_it(self):
        ubuntu = {"os_family": "Debian", "distribution": "Ubuntu"}
        for release, raised in (("24.04", False), ("26.04", True)):
            with self.subTest(release=release):
                facts = {**ubuntu, "distribution_version": release}
                items = self.rendered("{{ coredump_items }}", ansible_facts=facts)
                self.assertEqual("file:/etc/security/limits.d/zz-deepops-coredump.conf" in items, raised)
                self.assertEqual("file:/etc/systemd/system.conf.d/20-coredump-debian.conf" in items, raised)


class RoleFiles(unittest.TestCase):
    def test_each_role_writes_its_own_file_named_after_it(self):
        paths = yaml_load.load((ROOT / "roles/deepops_paths/defaults/main.yml").read_text())
        prefix = paths["deepops_sysctl_prefix"]
        calls = list(role_sysctl_calls())
        self.assertEqual(
            sorted({r for r, _ in calls}),
            [
                "apparmor_userns",
                "coredump",
                "crash_restart",
                "docker",
                "enroot",
                "ingress_policy",
                "nat_gateway",
                "nfs",
                "nfs_common",
            ],
        )
        for role, args in calls:
            with self.subTest(role=role):
                path = render(
                    args["host_baseline_sysctl_file"],
                    {"apparmor_userns_sysctl_file": paths["apparmor_userns_sysctl_file"]}
                    | role_vars(role)
                    | {"deepops_sysctl_prefix": prefix},
                )
                self.assertEqual(path, f"{prefix}{role}.conf")

    def test_the_role_files_sort_after_the_administrators(self):
        prefix = yaml_load.load((ROOT / "roles/deepops_paths/defaults/main.yml").read_text())[
            "deepops_sysctl_prefix"
        ]
        name = Path(prefix + "a.conf").name
        self.assertEqual(sorted([name, "99-sysctl.conf", "99-zz.conf", "README.conf"])[-1], name)

    def test_no_key_is_set_by_two_roles(self):
        # The role files sort among themselves by name, so a key two roles set would be
        # decided by the names, not by anyone.
        owner = {}
        for role, args in role_sysctl_calls():
            values = args["host_baseline_sysctls"]
            if isinstance(values, str):
                values = role_vars(role)[values.strip("{} ")]
            pairs = values.items() if isinstance(values, dict) else ((k, k) for k in values)
            for key in (k for k, v in pairs if v is not None):  # null: the role lets go of it
                with self.subTest(key=key):
                    self.assertIn(owner.setdefault(key, role), (role,), f"{key}: {owner[key]} and {role}")


if __name__ == "__main__":
    unittest.main()
