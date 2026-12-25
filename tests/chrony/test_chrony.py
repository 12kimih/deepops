"""chrony.conf as roles/deepops_chrony renders it: upstream everywhere by default, or
the cluster's own time servers serving the rest; on each platform what its packaged
chrony.conf keeps (conformance/chrony.yml)."""

import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import controller_platform  # noqa: E402
from ansible_yaml import ROOT, condition, load, render, role_variables  # noqa: E402

ROLE = ROOT / "roles/deepops_chrony"
TEMPLATE = (ROLE / "templates/chrony.conf.j2").read_text()
FACTS = {
    "master": {"default_ipv4": {"address": "192.0.2.1"}, "all_ipv4_addresses": ["192.0.2.1", "10.0.0.1"]},
    "n1": {"default_ipv4": {"address": "192.0.2.11"}, "all_ipv4_addresses": ["192.0.2.11", "10.0.0.11"]},
}
# Each platform the role is written for: the family whose vars file it reads, its facts.
PLATFORMS = {
    "ubuntu-24.04": ("debian", {"os_family": "Debian", "distribution": "Ubuntu", "distribution_version": "24.04"}),
    "ubuntu-26.04": ("debian", {"os_family": "Debian", "distribution": "Ubuntu", "distribution_version": "26.04"}),
    "rocky-9": ("redhat", {"os_family": "RedHat", "distribution": "Rocky", "distribution_major_version": "9"}),
    "rocky-10": ("redhat", {"os_family": "RedHat", "distribution": "Rocky", "distribution_major_version": "10"}),
}  # fmt: skip


def variables(host="n1", platform="ubuntu-24.04", **settings):
    family, facts = PLATFORMS[platform]
    return {
        **role_variables("deepops_chrony"),
        **yaml.safe_load((ROLE / f"vars/{family}.yml").read_text()),
        "cluster_networks": ["10.0.0.0/16"],
        **settings,
        "inventory_hostname": host,
        "hostvars": {h: {"ansible_facts": f} for h, f in FACTS.items()},
        "ansible_facts": facts,
        "ansible_managed": "Ansible managed",
    }


def conf(host="n1", platform="ubuntu-24.04", **settings):
    text = render(TEMPLATE, variables(host, platform, **settings))
    return [line for line in text.splitlines() if line and not line.startswith("#")]


def directives(lines, name):
    return [line.split(None, 1)[1] for line in lines if line.split()[0] == name]


def task(name, file="present"):
    tasks = yaml.safe_load((ROLE / f"tasks/{file}.yml").read_text())
    return next(t for t in tasks if t["name"] == name)


class Upstream(unittest.TestCase):
    def test_every_host_takes_upstream_and_serves_none(self):
        lines = conf()
        self.assertEqual(
            directives(lines, "pool"), [f"{n}.pool.ntp.org iburst maxsources 2" for n in range(3)]
        )
        self.assertEqual(directives(lines, "allow") + directives(lines, "local"), [])

    def test_the_distributions_directories_and_leap_seconds_are_kept(self):
        lines = conf()
        self.assertEqual(directives(lines, "confdir"), ["/etc/chrony/conf.d"])
        self.assertEqual(directives(lines, "sourcedir"), ["/run/chrony-dhcp", "/etc/chrony/sources.d"])
        self.assertEqual(directives(lines, "leapsectz"), ["right/UTC"])
        self.assertEqual(directives(lines, "keyfile"), ["/etc/chrony/chrony.keys"])
        for platform in ("rocky-9", "rocky-10"):
            with self.subTest(platform=platform):
                lines = conf(platform=platform)
                self.assertEqual(directives(lines, "confdir"), [], "Rocky Linux's chrony.conf has none")
                self.assertEqual(directives(lines, "sourcedir"), ["/run/chrony-dhcp"])
                self.assertEqual(directives(lines, "driftfile"), ["/var/lib/chrony/drift"])

    def test_each_rocky_release_keeps_its_own_key_file_and_leap_seconds(self):
        # Rocky Linux 9's chrony.conf names /etc/chrony.keys and leapsectz right/UTC;
        # 10's neither (it names leapseclist, commented), and its package installs no
        # key file.
        nine, ten = conf(platform="rocky-9"), conf(platform="rocky-10")
        self.assertEqual(directives(nine, "keyfile"), ["/etc/chrony.keys"])
        self.assertEqual(directives(nine, "leapsectz") + directives(nine, "leapseclist"), ["right/UTC"])
        self.assertEqual(directives(ten, "keyfile") + directives(ten, "leapsectz"), [])
        self.assertEqual(directives(ten, "leapseclist"), ["/usr/share/zoneinfo/leap-seconds.list"])

    def test_ubuntu_2604_takes_leap_seconds_from_the_list_its_tzdata_ships(self):
        # right/UTC is in tzdata-legacy there, which nothing installs.
        lines = conf(platform="ubuntu-26.04")
        self.assertEqual(directives(lines, "leapsectz"), [])
        self.assertEqual(directives(lines, "leapseclist"), ["/usr/share/zoneinfo/leap-seconds.list"])
        self.assertEqual(directives(lines, "keyfile"), ["/etc/chrony/chrony.keys"])

    def test_the_packages_own_pools_go_where_it_ships_them(self):
        # Ubuntu 26.04's package writes its NTS pools, preferred ones, into sources.d, which
        # the role's chrony.conf reads: beside a cluster's own servers they would win.
        steps = (
            "Leave the package's own time sources out",
            "Remove the time sources the package wrote before",
        )
        for platform in PLATFORMS:
            for name in steps:
                with self.subTest(platform=platform, step=name):
                    values = variables(platform=platform)
                    self.assertEqual(condition(task(name)["when"], values), platform == "ubuntu-26.04")
        values = variables(platform="ubuntu-26.04")
        gone = render(task(steps[1])["ansible.builtin.file"]["path"], values)
        self.assertIn(str(Path(gone).parent), directives(conf(platform="ubuntu-26.04"), "sourcedir"))
        names = [t["name"] for t in load("roles/deepops_chrony/tasks/present.yml")]
        self.assertLess(
            names.index(steps[0]), names.index("Install chrony"), "the answer comes before the package"
        )

    def test_the_systems_own_time_service_is_never_removed(self):
        refuse = task("Refuse to remove the OS's own time service", "absent")["ansible.builtin.assert"][
            "that"
        ]
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                values = variables(platform=platform)
                ours = platform == "ubuntu-24.04"
                self.assertEqual(condition(refuse, values), ours)
                self.assertEqual("package:chrony" in render("{{ chrony_items }}", values), ours)

    def test_every_platform_the_role_runs_on_has_its_settings(self):
        table = yaml.safe_load((ROOT / "roles/platforms/vars/main.yml").read_text())["deepops_platforms"]
        ported = {
            k for k, e in table.items() if e["pending"] != "all" and "deepops_chrony" not in e["pending"]
        }
        settings = set(yaml.safe_load((ROLE / "vars/main.yml").read_text())["chrony_platform_config"])
        self.assertLessEqual(ported, settings)
        self.assertLessEqual(settings, set(table))

    def test_no_directive_chrony_dropped(self):
        # chrony 4 warns about each and ignores it; they only hid real warnings.
        for gone in ("stratumweight", "commandkey", "generatecommandkey"):
            self.assertEqual(directives(conf(), gone), [], gone)


HERE = controller_platform.platforms.platform(
    controller_platform.facts(), load("roles/platforms/vars/main.yml")["deepops_platforms"]
)
CHRONYD = shutil.which("chronyd", path="/usr/sbin:/sbin:/usr/bin")


def validate(path):
    """The role's check of a candidate, as Ansible runs it: the file's name for %s."""
    command = load("roles/deepops_chrony/vars/main.yml")["chrony_validate"] % path
    return subprocess.run(shlex.split(command), capture_output=True, text=True)


class Validate(unittest.TestCase):
    """The handler restarted chronyd on whatever the template wrote: a configuration
    chronyd refuses stopped time service until a hand fix. chronyd -p reads the
    candidate first (chronyd(8))."""

    def test_the_candidate_is_read_by_chronyd_before_it_is_installed(self):
        tasks = load("roles/deepops_chrony/tasks/present.yml")
        write = next(t for t in tasks if t.get("name") == "Copy the chrony.conf template file")
        self.assertEqual(write["template"]["validate"], "{{ chrony_validate }}")

    # This host's own platform alone: 24.04's chronyd (4.5) has no leapseclist, which the
    # others are given.
    @unittest.skipUnless(CHRONYD and HERE in PLATFORMS, "no chronyd of a platform of the role here")
    def test_chronyd_takes_what_the_role_renders_and_refuses_a_broken_one(self):
        for host in FACTS:
            for settings in ({}, Serving.SERVED):
                with self.subTest(host=host, served=bool(settings)), tempfile.TemporaryDirectory() as d:
                    path = Path(d, "chrony.conf")
                    path.write_text("\n".join(conf(host, HERE, **settings)) + "\n")
                    done = validate(path)
                    self.assertEqual(done.returncode, 0, done.stderr)
        with tempfile.TemporaryDirectory() as d:
            Path(d, "chrony.conf").write_text("server\n")
            self.assertNotEqual(validate(Path(d, "chrony.conf")).returncode, 0)


class Serving(unittest.TestCase):
    SERVED = {"chrony_serve_hosts": ["master"]}

    def test_the_server_takes_upstream_and_answers_the_cluster(self):
        lines = conf("master", **self.SERVED)
        self.assertEqual(len(directives(lines, "pool")), 3)
        self.assertEqual(directives(lines, "allow"), ["10.0.0.0/16"])
        self.assertEqual(directives(lines, "local"), ["stratum 10 orphan"])
        self.assertIn("/run/chrony-dhcp", directives(lines, "sourcedir"))

    def test_the_rest_take_time_from_it_inside_the_cluster(self):
        lines = conf("n1", **self.SERVED)
        self.assertEqual(directives(lines, "server"), ["10.0.0.1 iburst"])
        self.assertEqual(directives(lines, "pool") + directives(lines, "allow"), [])
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                sourcedirs = directives(conf("n1", platform, **self.SERVED), "sourcedir")
                self.assertNotIn(
                    "/run/chrony-dhcp", sourcedirs, "a client of the cluster's servers takes none of DHCP's"
                )

    def test_several_servers_poll_one_another_for_orphan_mode(self):
        # chrony.conf(5), local orphan: "Each server needs to be configured to poll all
        # other servers"; the same local line on each.
        both = {"chrony_serve_hosts": ["master", "n1"]}
        for host, other in (("master", "10.0.0.11"), ("n1", "10.0.0.1")):
            with self.subTest(host=host):
                lines = conf(host, **both)
                self.assertEqual(directives(lines, "server"), [f"{other} iburst"])
                self.assertEqual(len(directives(lines, "pool")), 3)
                self.assertEqual(directives(lines, "local"), ["stratum 10 orphan"])
        self.assertEqual(directives(conf("master", **self.SERVED), "server"), [], "one server polls no peer")

    def test_a_server_without_facts_is_named(self):
        lines = conf("n1", chrony_serve_hosts=["master", "ntp1"])
        self.assertEqual(directives(lines, "server"), ["10.0.0.1 iburst", "ntp1 iburst"])

    def test_only_a_serving_host_opens_the_ntp_port(self):
        # The Rocky Linux guide's firewall-cmd --add-service=ntp.
        opens = task("Let the clients reach the time server through firewalld")
        self.assertEqual(opens["vars"], {"firewalld_open_services": ["ntp"]})
        for host, settings, expected in (
            ("master", self.SERVED, True),
            ("n1", self.SERVED, False),
            ("n1", {}, False),
        ):
            with self.subTest(host=host, settings=settings):
                values = variables(host, "rocky-9", **settings)
                self.assertEqual(condition(opens["when"], values), expected)


if __name__ == "__main__":
    unittest.main()
