"""chrony.conf as roles/deepops_chrony renders it: upstream everywhere by default, or
the cluster's own time servers serving the rest."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import ROOT, load, render, role_defaults  # noqa: E402

ROLE = ROOT / "roles/deepops_chrony"
TEMPLATE = (ROLE / "templates/chrony.conf.j2").read_text()
FACTS = {
    "master": {"default_ipv4": {"address": "192.0.2.1"}, "all_ipv4_addresses": ["192.0.2.1", "10.0.0.1"]},
    "n1": {"default_ipv4": {"address": "192.0.2.11"}, "all_ipv4_addresses": ["192.0.2.11", "10.0.0.11"]},
}


def conf(host="n1", os="debian", **settings):
    values = {
        **role_defaults("deepops_chrony"),
        **yaml.safe_load((ROLE / "vars/main.yml").read_text()),
        **yaml.safe_load((ROLE / f"vars/{os}.yml").read_text()),
        "cluster_networks": ["10.0.0.0/16"],
        **settings,
        "inventory_hostname": host,
        "hostvars": {h: {"ansible_facts": f} for h, f in FACTS.items()},
        "ansible_facts": {"os_family": "Debian" if os == "debian" else "RedHat"},
        "ansible_managed": "Ansible managed",
    }
    return [line for line in render(TEMPLATE, values).splitlines() if line and not line.startswith("#")]


def directives(lines, name):
    return [line.split(None, 1)[1] for line in lines if line.split()[0] == name]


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
        self.assertEqual(directives(lines, "sourcedir"), ["/etc/chrony/sources.d"])
        self.assertEqual(directives(lines, "leapsectz"), ["right/UTC"])
        self.assertEqual(directives(conf(os="redhat"), "confdir"), [], "RHEL's chrony.conf has none")

    def test_no_directive_chrony_dropped(self):
        # chrony 4 warns about each and ignores it; they only hid real warnings.
        for gone in ("stratumweight", "commandkey", "generatecommandkey"):
            self.assertEqual(directives(conf(), gone), [], gone)


CHRONYD = shutil.which("chronyd", path="/usr/sbin:/sbin:/usr/bin")


class Validate(unittest.TestCase):
    """The handler restarted chronyd on whatever the template wrote: a configuration
    chronyd refuses stopped time service until a hand fix. chronyd -p reads the
    candidate first (chronyd(8))."""

    def test_the_candidate_is_read_by_chronyd_before_it_is_installed(self):
        tasks = load("roles/deepops_chrony/tasks/present.yml")
        write = next(t for t in tasks if t.get("name") == "Copy the chrony.conf template file")
        self.assertEqual(write["template"]["validate"], "chronyd -p -f %s")

    @unittest.skipUnless(CHRONYD, "chronyd is not installed here")
    def test_chronyd_takes_what_the_role_renders_and_refuses_a_broken_one(self):
        for os_name in ("debian", "redhat"):
            for settings in ({}, Serving.SERVED):
                with self.subTest(os=os_name, served=bool(settings)), tempfile.TemporaryDirectory() as d:
                    path = Path(d, "chrony.conf")
                    path.write_text("\n".join(conf(os=os_name, **settings)) + "\n")
                    done = subprocess.run([CHRONYD, "-p", "-f", str(path)], capture_output=True, text=True)
                    self.assertEqual(done.returncode, 0, done.stderr)
        with tempfile.TemporaryDirectory() as d:
            Path(d, "chrony.conf").write_text("server\n")
            done = subprocess.run(
                [CHRONYD, "-p", "-f", str(Path(d, "chrony.conf"))], capture_output=True, text=True
            )
            self.assertNotEqual(done.returncode, 0)


class Serving(unittest.TestCase):
    SERVED = {"chrony_serve_hosts": ["master"]}

    def test_the_server_takes_upstream_and_answers_the_cluster(self):
        lines = conf("master", **self.SERVED)
        self.assertEqual(len(directives(lines, "pool")), 3)
        self.assertEqual(directives(lines, "allow"), ["10.0.0.0/16"])
        self.assertEqual(directives(lines, "local"), ["stratum 10 orphan"])

    def test_the_rest_take_time_from_it_inside_the_cluster(self):
        lines = conf("n1", **self.SERVED)
        self.assertEqual(directives(lines, "server"), ["10.0.0.1 iburst"])
        self.assertEqual(directives(lines, "pool") + directives(lines, "allow"), [])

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


if __name__ == "__main__":
    unittest.main()
