#!/usr/bin/env python3
"""Inert configless, GPU auto-detection and metrics regressions; run with Ansible's Python.

The role's slurm.conf and gres.conf are rendered in memory from the role defaults with
config.example's Slurm settings over them, and the controller's own check of a
slurm.conf template is evaluated against good and bad files. No host is contacted.
"""

import base64
import os
from pathlib import Path
import sys
import unittest

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import condition, load, render, role_variables, same_name  # noqa: E402

ROOT = Path(os.environ.get("DEEPOPS_TEST_ROOT", Path(__file__).resolve().parents[2]))
ROLE = ROOT / "roles/slurm"
DEFAULTS = role_variables("slurm")
EXAMPLE = yaml.safe_load((ROOT / "config.example/group_vars/slurm-cluster.yml").read_text())
FACTS = {
    "ansible_facts": {
        "architecture": "x86_64",
        "ansible_local": {
            "memory": {"total_mb": 4096},
            "topology": {
                "cpu_topology": {
                    "sockets": "1",
                    "cores_per_socket": "8",
                    "threads_per_core": "2",
                    "logical_cpus": "16",
                },
            },
            "gpus": {"count": 2, "device_ids": ["0x0000", "0x0000"]},
        },
    }
}
GROUPS = {"slurm-master": ["ctl01", "ctl02"], "slurm-node": ["node01"]}


def variables(**overrides):
    values = {
        **DEFAULTS,
        **EXAMPLE,
        **FACTS,
        "inventory_dir": str(ROOT / "config.example"),
        "groups": GROUPS,
        "hostvars": {"node01": FACTS},
        **overrides,
    }
    # Each node's local facts and TmpDisk, as the controller works them out before
    # rendering (controller.yml); here the run has every node's facts, none was read.
    values.setdefault("peer_read_output", {})
    if "slurm_nodes_local" not in overrides:
        noted = task("roles/slurm/tasks/tmp-disk.yml", "Note each node's local facts")
        values["slurm_nodes_local"] = render(noted["set_fact"]["slurm_nodes_local"], values)
    if "slurm_tmp_disk" not in overrides:
        work = task("roles/slurm/tasks/tmp-disk.yml", "Work out each node's TmpDisk")
        values["slurm_tmp_disk"] = render(work["set_fact"]["slurm_tmp_disk"], values)
    return values


def rendered(template_var, **overrides):
    values = variables(**overrides)
    return render((ROLE / "templates" / values[template_var]).read_text(), values) or ""


def settings(conf):
    """slurm.conf key=value lines (the last wins, as in Slurm)."""
    found = {}
    for line in conf.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line and " " not in line.split("=", 1)[0]:
            key, value = line.split("=", 1)
            found[key] = value
    return found


def task(path, name):
    found = [t for t in load(path) if same_name(t.get("name"), name)]
    assert len(found) == 1, name
    return found[0]


class SlurmConf(unittest.TestCase):
    def test_controller_serves_the_configuration_and_metrics(self):
        conf = settings(rendered("slurm_conf_template"))
        self.assertIn("enable_configless", conf["SlurmctldParameters"].split(","))
        self.assertEqual(conf["MetricsType"], "metrics/openmetrics")
        self.assertNotIn("SlurmctldPort", conf, "Slurm's default port is left out")
        moved = settings(rendered("slurm_conf_template", slurm_slurmctld_port=7817))
        self.assertEqual(moved["SlurmctldPort"], "7817")
        self.assertEqual(conf["MpiDefault"], "pmix")

    def test_the_sites_own_files_are_included_at_the_end_by_bare_name(self):
        """slurm_conf_includes: Include <name> after the partitions, nothing without it."""
        self.assertNotIn("Include", rendered("slurm_conf_template"))
        lines = rendered("slurm_conf_template", slurm_conf_includes=["urgent.conf"]).splitlines()
        self.assertEqual([line for line in lines if line.startswith("Include")], ["Include urgent.conf"])
        last = max(i for i, line in enumerate(lines) if line.startswith("PartitionName="))
        self.assertGreater(lines.index("Include urgent.conf"), last)

    def test_jobs_take_whole_cores_and_nothing_counts_a_task_as_one(self):
        """With CR_ONE_TASK_PER_CORE Slurm gives a GPU job other CPUs than its partition says
        where a core holds two; the submit policy gives each task its cores."""
        smt = settings(rendered("slurm_conf_template"))["SelectTypeParameters"].split(",")
        self.assertEqual(smt, ["CR_Core_Memory", "CR_CORE_DEFAULT_DIST_BLOCK"])
        one = {"node01": {**FACTS, "slurm_node_conf": {"ThreadsPerCore": 1, "CPUs": 4}}}
        plain = settings(rendered("slurm_conf_template", hostvars=one))["SelectTypeParameters"].split(",")
        self.assertEqual(plain, ["CR_Core_Memory", "CR_CORE_DEFAULT_DIST_BLOCK"])

    def test_health_check_reaches_allocated_nodes(self):
        conf = settings(rendered("slurm_conf_template", slurm_health_check_program="/usr/sbin/nhc"))
        self.assertEqual(conf["HealthCheckNodeState"], "ANY,CYCLE")
        self.assertIn("HealthCheckInterval", conf)

    def test_cluster_name_is_the_setting(self):
        conf = settings(rendered("slurm_conf_template", slurm_cluster_name="renamed"))
        self.assertEqual(conf["ClusterName"], "renamed")

    def test_packaged_plugin_dir_and_runtime_dirs(self):
        conf = settings(rendered("slurm_conf_template"))
        self.assertNotIn("PluginDir", conf)
        self.assertTrue(conf["SlurmctldPidFile"].startswith("/run/slurmctld/"))
        self.assertTrue(conf["SlurmdPidFile"].startswith("/run/slurm/"))
        dbd = settings(rendered("slurm_dbd_conf_template", slurm_db_password="stub"))
        self.assertNotIn("PluginDir", dbd)
        self.assertTrue(dbd["PidFile"].startswith("/run/slurmdbd/"))


def node_line(conf, name="node01"):
    line = next(x for x in conf.splitlines() if x.strip().startswith(f"NodeName={name} "))
    return dict(word.split("=", 1) for word in line.split())


class JobFilesystem(unittest.TestCase):
    """TmpFS and each node's TmpDisk (roles/job_scratch)."""

    def conf(self, size_mb=None, **overrides):
        facts = {
            "ansible_facts": {
                **FACTS["ansible_facts"],
                "ansible_local": dict(FACTS["ansible_facts"]["ansible_local"]),
            }
        }
        if size_mb is not None:
            facts["ansible_facts"]["ansible_local"]["job_scratch"] = {"size_mb": size_mb}
        return rendered("slurm_conf_template", hostvars={"node01": facts}, **overrides)

    def test_slurmd_measures_the_job_directories(self):
        self.assertEqual(settings(self.conf())["TmpFS"], DEFAULTS["slurm_job_private_base"])

    def test_a_node_offers_its_job_filesystem_in_whole_gib(self):
        self.assertEqual(node_line(self.conf(1300000))["TmpDisk"], str(1300000 // 1024 * 1024))

    def test_a_node_the_run_has_no_facts_of_is_measured_from_what_it_read(self):
        """A run on the controller alone (-l) after the fact cache's day knows no node's
        facts; the node's own, read in the run (peer_read), give its line."""
        local = {**FACTS["ansible_facts"]["ansible_local"], "job_scratch": {"size_mb": 1300000}}
        bare = {k: v for k, v in FACTS.items() if k != "ansible_facts"}
        line = node_line(rendered("slurm_conf_template", hostvars={"node01": bare},
                                  peer_read_output={"node01": {"ansible_local": local}}))  # fmt: skip
        self.assertEqual(line["TmpDisk"], str(1300000 // 1024 * 1024))
        self.assertEqual(line["CPUs"], node_line(self.conf(1300000))["CPUs"])

    def test_a_node_not_read_keeps_its_tmpdisk_and_one_read_without_a_filesystem_has_none(self):
        """A node the run could not read keeps the TmpDisk the installed slurm.conf gives
        it; a node read without a job filesystem has none, whatever the file said."""
        import base64

        installed = {"content": base64.b64encode(b"NodeName=node01 CPUs=8 TmpDisk=2048\n").decode()}
        bare = {**{k: v for k, v in FACTS.items() if k != "ansible_facts"},
                "slurm_node_conf": {"CPUs": 8, "RealMemory": 1000}}  # fmt: skip
        kept = node_line(rendered("slurm_conf_template", hostvars={"node01": bare}, peer_read_unread=["node01"],
                                  _slurm_tmp_disk_installed=installed))  # fmt: skip
        self.assertEqual(kept["TmpDisk"], "2048")
        read = node_line(
            rendered("slurm_conf_template", peer_read_unread=[], _slurm_tmp_disk_installed=installed)
        )
        self.assertNotIn("TmpDisk", read)

    def test_no_filesystem_of_its_own_offers_none(self):
        for size in (None, 0, 1000):
            self.assertNotIn("TmpDisk", node_line(self.conf(size)), size)

    def test_the_controller_check_wants_tmpfs_and_each_nodes_tmpdisk(self):
        check = ControllerCheck()
        facts = {"ansible_facts": {**FACTS["ansible_facts"], "ansible_local": {
            **FACTS["ansible_facts"]["ansible_local"], "job_scratch": {"size_mb": 1300000}}}}  # fmt: skip
        conf = self.conf(1300000)
        self.assertTrue(check.passes(conf, hostvars={"node01": facts}))
        # A site's own template that left them out, as one did.
        without_disk = conf.replace(f" TmpDisk={1300000 // 1024 * 1024}", "")
        self.assertFalse(check.passes(without_disk, hostvars={"node01": facts}))
        without_fs = "\n".join(x for x in conf.splitlines() if not x.startswith("TmpFS="))
        self.assertFalse(check.passes(without_fs, hostvars={"node01": facts}))
        # A TmpDisk where the node has no filesystem of its own is refused too.
        self.assertFalse(check.passes(conf))

    def test_without_private_directories_neither(self):
        conf = self.conf(1300000, slurm_job_private_dirs=[])
        self.assertNotIn("TmpFS", settings(conf))
        self.assertNotIn("TmpDisk", node_line(conf))


class GresConf(unittest.TestCase):
    def test_gpus_are_auto_detected_never_listed(self):
        lines = [x for x in rendered("slurm_gres_conf_template").splitlines() if x and not x.startswith("#")]
        self.assertEqual(lines, ["AutoDetect=nvml"])

    def test_no_gpu_management_no_gres(self):
        lines = [
            x
            for x in rendered("slurm_gres_conf_template", slurm_manage_gpus=False).splitlines()
            if x.strip() and not x.startswith("#")
        ]
        self.assertEqual(lines, [])


class ControllerCheck(unittest.TestCase):
    """The controller's check of slurm_conf_template (controller.yml)."""

    CHECK = task("roles/slurm/tasks/controller.yml", "Check the slurm.conf template")

    def passes(self, conf, **overrides):
        values = variables(**overrides)
        values.update(self.CHECK["vars"])
        values["_conf"] = conf
        return condition(self.CHECK["assert"]["that"], values)

    def test_role_template_passes(self):
        self.assertTrue(self.passes(rendered("slurm_conf_template")))

    def test_nhc_ends_before_slurmd_kills_it(self):
        conf = rendered("slurm_conf_template")
        self.assertTrue(self.passes(conf + "\nHealthCheckTimeout=120\n"))
        self.assertFalse(self.passes(conf + "\nHealthCheckTimeout=30\n"), "below nhc_timeout")
        self.assertFalse(self.passes(conf, nhc_nvidia_smi_timeout=20), "nhc_timeout 95 > the default 60")
        self.assertTrue(
            self.passes(conf + "\nHealthCheckTimeout=30\n", slurm_health_check_program=""), "no NHC"
        )

    def test_refuses_a_template_without_configless(self):
        conf = rendered("slurm_conf_template").replace(
            "SlurmctldParameters=enable_configless", "SlurmctldParameters=rl_enable"
        )
        self.assertFalse(self.passes(conf))

    def test_configless_among_other_parameters(self):
        conf = rendered("slurm_conf_template").replace(
            "SlurmctldParameters=enable_configless",
            "SlurmctldParameters=rl_enable,enable_configless,rl_bucket_size=50",
        )
        self.assertTrue(self.passes(conf))

    def test_refuses_another_cluster_name(self):
        self.assertFalse(self.passes(rendered("slurm_conf_template"), slurm_cluster_name="other"))
        conf = rendered("slurm_conf_template")
        self.assertFalse(
            self.passes(
                conf.replace("ClusterName=deepops", "ClusterName=hardcoded"), slurm_cluster_name="deepops"
            )
        )

    def test_refuses_the_source_build_plugin_dir(self):
        conf = rendered("slurm_conf_template") + "\nPluginDir=/usr/local/lib/slurm\n"
        self.assertFalse(self.passes(conf))
        conf = rendered("slurm_conf_template") + "\nPluginDir=/usr/lib/x86_64-linux-gnu/slurm\n"
        self.assertTrue(self.passes(conf))


class JobPrivateDirs(unittest.TestCase):
    """slurm_job_private_dirs alone decides the namespace plugin, its file and Contain."""

    CHECK = ControllerCheck.CHECK

    def test_on_by_default_with_its_file(self):
        conf = settings(rendered("slurm_conf_template"))
        self.assertEqual(conf["NamespaceType"], "namespace/linux")
        self.assertIn("Contain", conf["PrologFlags"].split(","))
        values = variables()
        ns = yaml.safe_load(render((ROLE / "templates/etc/slurm/namespace.yaml").read_text(), values))
        self.assertEqual(
            ns,
            {
                "defaults": {
                    "auto_base_path": True,
                    "base_path": DEFAULTS["slurm_job_private_base"],
                    "dir_confs": [
                        {"path": d, "options": "nodev,nosuid"} for d in DEFAULTS["slurm_job_private_dirs"]
                    ],
                }
            },
        )
        self.assertNotIn(DEFAULTS["slurm_job_private_base"], DEFAULTS["slurm_job_private_dirs"])

    def test_off_leaves_no_plugin_and_contain_to_ssh(self):
        conf = settings(rendered("slurm_conf_template", slurm_job_private_dirs=[], slurm_contain_ssh=False))
        self.assertNotIn("NamespaceType", conf)
        self.assertNotIn("Contain", conf["PrologFlags"].split(","))

    def test_private_dirs_need_contain_even_without_ssh_containment(self):
        conf = settings(rendered("slurm_conf_template", slurm_contain_ssh=False))
        self.assertIn("Contain", conf["PrologFlags"].split(","))

    def test_the_controller_check_follows_the_setting(self):
        check = ControllerCheck()
        on = rendered("slurm_conf_template")
        off = rendered("slurm_conf_template", slurm_job_private_dirs=[])
        self.assertTrue(check.passes(on))
        self.assertTrue(check.passes(off, slurm_job_private_dirs=[]))
        self.assertFalse(check.passes(off), "the setting lists directories, the template names no plugin")
        self.assertFalse(check.passes(on, slurm_job_private_dirs=[]), "a plugin the setting does not ask for")
        self.assertFalse(check.passes(on.replace("namespace/linux", "namespace/tmpfs")))
        self.assertFalse(check.passes(on + "\nJobContainerType=job_container/tmpfs\n"))
        self.assertFalse(check.passes(on.replace("PrologFlags=Alloc,Serial,Contain", "PrologFlags=Alloc")))

    def test_settings_slurmd_would_refuse_are_refused(self):
        check = task("roles/slurm/tasks/controller.yml", "Check the per-job private directories")

        def passes(dirs, base="/var/spool/slurmd-private"):
            values = variables(slurm_job_private_dirs=dirs, slurm_job_private_base=base)
            values.update(
                {k: render(v, values) if isinstance(v, str) else v for k, v in check["vars"].items()}
            )
            return condition(check["assert"]["that"], values)

        self.assertTrue(passes(DEFAULTS["slurm_job_private_dirs"], DEFAULTS["slurm_job_private_base"]))
        self.assertTrue(passes(["/tmp"], "/tmpdata"), "a sibling sharing a prefix is not under it")
        for dirs, base in (
            (["/tmp", "/tmp"], "/var/spool/x"),
            (["tmp"], "/var/spool/x"),
            (["/tmp/"], "/var/spool/x"),
            (["/tmp,/dev/shm"], "/var/spool/x"),
            (["/tmp"], "/tmp"),
            (["/tmp"], "/tmp/base"),
            (["/var/tmp"], "relative"),
        ):
            with self.subTest(dirs=dirs, base=base):
                self.assertFalse(passes(dirs, base))

    def test_the_controller_serves_or_removes_the_file(self):
        put = task("roles/slurm/tasks/controller.yml", "Configure namespace.yaml")
        gone = task("roles/slurm/tasks/controller.yml", "Remove namespace.yaml")
        self.assertTrue(condition(put["when"], variables()))
        self.assertFalse(condition(gone["when"], variables()))
        self.assertTrue(condition(gone["when"], variables(slurm_job_private_dirs=[])))
        self.assertEqual(put["notify"], gone["notify"])


class ClusterNameGuard(unittest.TestCase):
    """The controller refuses a ClusterName its saved state does not belong to."""

    GUARD = task("roles/slurm/tasks/controller.yml", "Refuse a ClusterName change")

    def passes(self, saved, name):
        values = variables(slurm_cluster_name=name)
        values.update(self.GUARD["vars"])
        values["slurm_state_clustername"] = {"content": base64.b64encode(saved.encode()).decode()}
        return condition(self.GUARD["assert"]["that"], values)

    def test_same_name_passes(self):
        self.assertTrue(self.passes("deepops|1234", "deepops"))
        self.assertTrue(self.passes("deepops", "deepops"))

    def test_new_name_is_refused(self):
        self.assertFalse(self.passes("deepops|1234", "renamed"))


class ConfServer(unittest.TestCase):
    def test_slurmd_and_sackd_ask_the_controllers(self):
        self.assertEqual(render(DEFAULTS["slurm_conf_servers"], variables()), "ctl01:6817")
        self.assertEqual(
            render(DEFAULTS["slurm_conf_servers"], variables(slurm_enable_ha=True)), "ctl01:6817,ctl02:6817"
        )

    def test_slurmd_options_carry_the_conf_server(self):
        block = task("roles/slurm/tasks/compute.yml", "Configure slurmd for configless and pmix")[
            "blockinfile"
        ]["block"]
        self.assertIn('SLURMD_OPTIONS="--conf-server ctl01:6817"', render(block, variables()))

    def test_each_cluster_of_several_asks_its_own_controller_and_lists_its_own_nodes(self):
        """Several Slurm clusters in one inventory (each host's slurm_cluster_name): a
        host's slurm.conf, gres.conf and conf server are its own cluster's; one name
        everywhere is the one cluster of before."""
        two = {
            "groups": {"slurm-master": ["ctl01", "ctl02"], "slurm-node": ["node01", "node02"]},
            "hostvars": {
                "ctl01": {"slurm_cluster_name": "a"}, "node01": {**FACTS, "slurm_cluster_name": "a"},
                "ctl02": {"slurm_cluster_name": "b"}, "node02": {**FACTS, "slurm_cluster_name": "b"},
            },
        }  # fmt: skip
        for name, controller, node, other in (
            ("a", "ctl01", "node01", "node02"),
            ("b", "ctl02", "node02", "node01"),
        ):
            with self.subTest(cluster=name):
                values = variables(
                    **two, slurm_cluster_name=name, inventory_hostname=node, slurm_enable_ha=True
                )
                self.assertEqual(render(DEFAULTS["slurm_conf_servers"], values), f"{controller}:6817")
                conf = render((ROLE / "templates" / values["slurm_conf_template"]).read_text(), values)
                self.assertIn(f"NodeName={node} ", conf)
                self.assertNotIn(f"NodeName={other} ", conf)
                self.assertIn(f"SlurmctldHost={controller}", conf)
                self.assertNotIn("SlurmctldHost=" + ({"ctl01", "ctl02"} - {controller}).pop(), conf)

    def test_compute_nodes_keep_no_copy(self):
        removed = task(
            "roles/slurm/tasks/compute.yml", "Remove local copies of the configuration slurmctld serves"
        )
        self.assertEqual(
            removed["loop"], ["slurm.conf", "cgroup.conf", "gres.conf", "mpi.conf", "namespace.yaml"]
        )
        self.assertEqual(removed["file"]["state"], "absent")


class Programs(unittest.TestCase):
    """Every program slurm.conf names is installed where its daemon runs (programs.yml):
    a MailProg whose role never ran sent no job notice (2026-11-23)."""

    TASKS = load("roles/slurm/tasks/programs.yml")
    CONF = (
        "MailProg=/usr/local/sbin/job-notice\n"
        'RebootProgram="/bin/systemctl reboot"\n'
        "#PrologSlurmctld=/x\n"
        "  Prolog=/etc/slurm/prolog.sh\n"
    )

    def programs(self, keys):
        work = next(t for t in self.TASKS if t["name"].startswith("Read the programs"))
        return render(work["set_fact"]["_slurm_programs"], {"_conf": self.CONF, "slurm_programs_keys": keys})

    def test_each_named_program_is_its_first_word(self):
        self.assertEqual(
            self.programs(["MailProg", "PrologSlurmctld", "RebootProgram", "Prolog"]),
            {
                "MailProg": "/usr/local/sbin/job-notice",
                "RebootProgram": "/bin/systemctl",
                "Prolog": "/etc/slurm/prolog.sh",
            },
        )

    def test_a_run_on_some_hosts_reads_them_as_a_whole_one_does(self):
        """A compute node knows nothing of the hosts -l leaves out: no key is refused for them."""
        work = next(t for t in self.TASKS if t["name"].startswith("Read the programs"))
        release = work["vars"]["_slurm_conf_release"]
        self.assertEqual(render(release, {"_slurm_wanted": "26.11.1+nodedefaults"}), "26.11.1+nodedefaults")
        held = {"_slurm_wanted": "26.11.1", "slurm_held_release": "26.05.3"}
        self.assertEqual(render(release, held), "26.05.3", "the one a site holds back to")

    def test_a_missing_program_is_refused_by_name(self):
        check = next(t for t in self.TASKS if t["name"].startswith("Check the programs are installed"))
        found = {"results": [{"item": {"key": "MailProg", "value": "/usr/local/sbin/job-notice"}, "stat": {"exists": False}},
                             {"item": {"key": "RebootProgram", "value": "/bin/systemctl"}, "stat": {"exists": True}}]}  # fmt: skip
        values = {"_slurm_programs_found": found}
        for name in ("_absent", "_missing"):  # in order: one reads the other
            values[name] = render(check["vars"][name], values)
        self.assertEqual(values["_missing"], ["MailProg=/usr/local/sbin/job-notice"])
        said, required = check["block"]
        self.assertFalse(condition(required["assert"]["that"], {**values, "ansible_check_mode": False}))
        preview = {**values, "ansible_check_mode": True}  # it has installed none of them yet
        self.assertTrue(condition(required["assert"]["that"], preview))
        self.assertTrue(condition(said["when"], preview), "and names them")


if __name__ == "__main__":
    unittest.main()
