"""NHC checks services through systemd, with the unit names of each OS family.

A process check missed a socket-activated sshd (no process until the first
login) and a colonless daemon name failed on every Ubuntu node, so NHC drained
healthy idle nodes. Asking systemd also fails a node whose systemd hangs.
"""

from pathlib import Path
import re
import sys
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import render, role_defaults  # noqa: E402

ROLE = ROOT / "roles" / "nhc"
FACTS = {
    "hostname": "node1",
    "memtotal_mb": 1000,
    "interfaces": ["lo", "eth0"],
    "mount_points": {m: {"mount": m} for m in ("/", "/boot", "/var/spool")},
    "ansible_local": {
        "gpus": {"count": 0},
        "topology": {"cpu_topology": {"sockets": 2, "physical_cores": 8, "logical_cpus": 16}},
    },
}


def conf(varfile, family, gpus=0, record=None, **overrides):
    """nhc.conf for a host of FAMILY with GPUS, whose component record (roles/component_record)
    holds RECORD ({component: state})."""
    local = {**FACTS["ansible_local"], "gpus": {"count": gpus}}
    components = {k: {"state": v, "version": ""} for k, v in (record or {}).items()}
    paths = role_defaults("deepops_paths")
    variables = {
        **{
            name: paths[name]
            for name in ("units_kept_program", "units_kept_snapshot", "gres_topology_program")
        },
        **role_defaults("nhc"),
        **yaml.safe_load((ROLE / "vars" / varfile).read_text()),
        "ansible_managed": "",
        "ansible_facts": {**FACTS, "os_family": family, "ansible_local": local},
        "component_record_read": {} if record is None else {"components": components},
        "_nhc_hosts": yaml.safe_load((ROLE / "vars" / "main.yml").read_text())["_nhc_hosts"],
        "deepops_image_build": False,
        **overrides,
    }
    return render((ROLE / "templates" / "nhc.conf.j2").read_text(), variables)


class NhcConf(unittest.TestCase):
    def test_a_node_image_checks_each_node_by_its_own_name_and_hardware(self):
        """In a chroot the facts are the server's: an image's file names each node it boots,
        with what the image play read from it, and the interfaces its own variables name."""
        nodes = {
            "n1": {
                "hostname": "n1",
                "memtotal_mb": 2000,
                "local": {**FACTS["ansible_local"], "gpus": {"count": 8}},
            },
            "n2": {"hostname": "n2", "memtotal_mb": 1000, "local": FACTS["ansible_local"]},
        }
        text = conf(
            "redhat.yml", "RedHat", deepops_image_build=True, deepops_image_nodes=nodes,
            hostvars={"n1": {"nhc_check_interfaces": ["ib0"]}, "n2": {}},
        )  # fmt: skip
        self.assertNotIn("node1", text, "never the server's own name")
        self.assertIn(" n1 || check_nv_gpu_count 8", text)
        self.assertNotIn(" n2 || check_nv_gpu_count", text)
        self.assertIn(" n1 || check_hw_physmem 1900m 2100m", text)
        self.assertIn(" n2 || check_hw_physmem 950m 1050m", text)
        self.assertIn(" n1 || check_hw_eth ib0", text)
        self.assertNotIn(" n2 || check_hw_eth", text)

    def test_services_are_checked_through_systemd(self):
        for varfile, family, ssh in (
            ("debian.yml", "Debian", "ssh.service ssh.socket"),
            ("redhat.yml", "RedHat", "sshd.service sshd.socket"),
        ):
            with self.subTest(family=family):
                text = conf(varfile, family)
                self.assertNotIn("check_ps_service", text)
                self.assertIn(f"systemctl is-active --quiet {ssh}", text)
                self.assertIn("systemctl is-active --quiet slurmd.service", text)

    def test_gpu_faults_drain_gpu_nodes_only(self):
        xids = " ".join(str(x) for x in role_defaults("nhc")["nhc_gpu_drain_xids"])
        gpu = conf("debian.yml", "Debian", gpus=8)
        self.assertIn(f"check_nv_xid {xids}\n", gpu)
        self.assertIn("check_nv_remapped_rows", gpu)
        cpu = conf("debian.yml", "Debian")
        self.assertNotIn("check_nv_", cpu)

    def test_the_file_does_not_follow_the_interfaces_up_now(self):
        """Docker's bridges and veths come and go with containers: listing what is up now
        changed nhc.conf on every run. Only nhc_check_interfaces is checked."""
        churn = {**FACTS, "interfaces": ["lo", "eth0", "br-1a2b", "veth9c8d", "docker0"]}
        self.assertEqual(
            conf("debian.yml", "Debian"),
            conf("debian.yml", "Debian", ansible_facts={**churn, "os_family": "Debian"}),
        )
        self.assertNotIn("check_hw_eth", conf("debian.yml", "Debian"))
        text = conf("debian.yml", "Debian", nhc_check_interfaces=["eth0", "ib0"])
        self.assertIn(" node1 || check_hw_eth eth0\n node1 || check_hw_eth ib0\n", text)

    def test_infiniband_ports_up_when_read_are_checked_at_their_rate(self):
        """A port that drops or trains at a lower rate drains the node; one down when the
        facts were read (unused, uncabled) and RoCE ports are not checked."""
        ports = [
            {"port": "mlx5_0:1", "state": "ACTIVE", "phys_state": "LinkUp", "rate": "200", "link_layer": "InfiniBand"},
            {"port": "mlx5_1:1", "state": "DOWN", "phys_state": "Disabled", "rate": "10", "link_layer": "InfiniBand"},
            {"port": "mlx5_2:1", "state": "ACTIVE", "phys_state": "LinkUp", "rate": "100", "link_layer": "Ethernet"},
            {"port": "mlx5_3:1", "state": "ACTIVE", "phys_state": "LinkUp", "rate": "400", "link_layer": "InfiniBand"},
        ]  # fmt: skip
        local = {**FACTS["ansible_local"], "infiniband": {"present": True, "ports": ports}}
        facts = {**FACTS, "os_family": "RedHat", "ansible_local": local}
        text = conf("redhat.yml", "RedHat", ansible_facts=facts)
        self.assertIn(" node1 || check_hw_ib 200 mlx5_0:1\n node1 || check_hw_ib 400 mlx5_3:1\n", text)
        self.assertNotIn("mlx5_1", text)
        self.assertNotIn("mlx5_2", text)
        self.assertNotIn(
            "check_hw_ib", conf("redhat.yml", "RedHat", ansible_facts=facts, nhc_check_infiniband=False)
        )
        self.assertNotIn("check_hw_ib", conf("redhat.yml", "RedHat"), "a host without the fact's ports")

    def test_each_gpu_check_turns_off(self):
        text = conf("debian.yml", "Debian", gpus=8, nhc_gpu_drain_xids=[], nhc_gpu_check_remapped_rows=False)
        self.assertNotIn("check_nv_xid", text)
        self.assertNotIn("check_nv_remapped_rows", text)

    def test_the_units_kept_before_an_upgrade_are_verified_on_every_node(self):
        """After a rolling update's reboot the node takes jobs only when what it kept up
        before the upgrade runs again; the check passes by itself where no upgrade waits."""
        paths = role_defaults("deepops_paths")
        line = f"check_units_kept {paths['units_kept_program']} {paths['units_kept_snapshot']}\n"
        self.assertIn(line, conf("debian.yml", "Debian"))
        self.assertIn(line, conf("redhat.yml", "RedHat", gpus=8))
        reboot = (ROOT / "roles/os_updates/templates/deepops-reboot.j2").read_text()
        snapshot = reboot.index("{{ units_kept_program }} snapshot {{ units_kept_snapshot }}")
        self.assertLess(snapshot, reboot.index("{{ _os_updates_upgrade_command }}"), "before the upgrade")
        self.assertIn("exit 1", reboot[snapshot : reboot.index("upgrading first")], "no snapshot, no upgrade")

    def test_acs_is_checked_where_its_component_is_installed(self):
        """The record says what a host has; the configured state only what it should get.
        Configured present before roles/pcie_acs had run, the check ran a program no node
        had yet and would have drained them all."""
        program = role_defaults("deepops_paths")["pcie_acs_program"]
        for state, checked in (("present", True), ("begin", False), ("absent", False)):
            with self.subTest(recorded=state):
                text = conf("debian.yml", "Debian", record={"pcie_acs": state}, pcie_acs_program=program)
                self.assertEqual(f"check_pcie_acs {program}\n" in text, checked)
        configured_only = conf(
            "debian.yml",
            "Debian",
            record={},
            deepops_components={"pcie_acs": "present"},
            pcie_acs_program=program,
        )
        self.assertNotIn("check_pcie_acs", configured_only)
        self.assertNotIn("check_pcie_acs", conf("debian.yml", "Debian"))

    def test_a_full_local_filesystem_drains_the_node(self):
        """Each path is named by the mount it lives on (NHC's check matches mount
        points only and passes on any other directory), once per filesystem."""
        on = conf("debian.yml", "Debian")
        free = [
            line.split("|| ")[1]
            for line in on.splitlines()
            if "check_fs_free" in line or "check_fs_ifree" in line
        ]
        self.assertEqual(
            free,
            [
                "check_fs_free / 5%",
                "check_fs_ifree / 5%",
                "check_fs_free /var/spool 5%",
                "check_fs_ifree /var/spool 5%",
            ],
        )
        off = conf("debian.yml", "Debian", slurm_job_private_dirs=[])
        self.assertIn("check_fs_free / 5%", off)
        self.assertNotIn("/var/spool", off)
        # 2026-12-24: 5% of a disk of 1.6 TiB drained a node with 74 GiB free.
        points = {"/": {"mount": "/", "size_total": 1600 * 2**30},
                  "/var/spool": {"mount": "/var/spool", "size_total": 200 * 2**30}}  # fmt: skip
        with mock.patch.dict(FACTS, mount_points=points):
            large = conf("debian.yml", "Debian")
            self.assertIn("check_fs_free / 32G\n", large)
            self.assertIn("check_fs_ifree / 5%\n", large)
            self.assertIn("check_fs_free /var/spool 5%\n", large)
            self.assertIn("check_fs_free / 10G\n", conf("debian.yml", "Debian", nhc_min_free="10G"))
        same = conf("debian.yml", "Debian", nhc_check_free_paths=["/", "/srv/a", "/srv/b"])
        self.assertEqual(same.count("check_fs_free"), 1)


class SharedMounts(unittest.TestCase):
    def test_each_mount_goes_through_the_check_that_tolerates_its_removal(self):
        text = conf("debian.yml", "Debian", nhc_check_mounts=["/home", "/scratch"])
        self.assertIn("check_shared_mount /home\n", text)
        self.assertIn("check_shared_mount /scratch\n", text)
        self.assertNotIn("check_fs_mount_rw -f", text)
        # df reads every mount: one whose server is gone is named before a df hangs on it.
        self.assertLess(text.index("check_shared_mount /scratch"), text.index("check_fs_free"))


class Sysconfig(unittest.TestCase):
    """NHC's own bound on a run (TIMEOUT, 30 s by default) ended a run before the
    nvidia-smi bound and its retry could: it is set, and covers them."""

    def render(self, **overrides):
        values = {**role_defaults("nhc"), "ansible_managed": "", "slurm_install_prefix": "/usr", **overrides}
        text = render((ROLE / "templates" / "sysconfig_nhc.j2").read_text(), values)
        return dict(
            line.split("=", 1) for line in text.splitlines() if "=" in line and not line.startswith("#")
        )

    def test_the_run_bound_covers_two_tries_of_each_nvidia_smi_check(self):
        settings = self.render()
        per_try = int(settings["NV_SMI_TIMEOUT"])
        self.assertEqual(per_try, role_defaults("nhc")["nhc_nvidia_smi_timeout"])
        self.assertGreaterEqual(int(settings["TIMEOUT"]), 2 * 2 * per_try)

    def test_the_run_bound_ends_before_slurmd_kills_it(self):
        """slurmd kills the health check after HealthCheckTimeout, 60 s when slurm.conf
        sets none (man slurm.conf): NHC must end, and drain if it must, before that."""
        found = re.search(
            r"HealthCheckTimeout=(\d+)", (ROOT / "roles/slurm/templates/etc/slurm/slurm.conf").read_text()
        )
        self.assertLess(int(self.render()["TIMEOUT"]), int(found[1]) if found else 60)

    def test_it_follows_the_nvidia_smi_bound(self):
        self.assertEqual(int(self.render(nhc_nvidia_smi_timeout=5)["TIMEOUT"]), 2 * 2 * 5 + 15)


if __name__ == "__main__":
    unittest.main()
