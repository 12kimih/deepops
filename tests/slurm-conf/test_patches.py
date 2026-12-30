"""Slurm built with a patch of roles/slurm (slurm_patches): its keys reach slurm.conf only where
every Slurm that reads it has them, and the packages say which patches they carry."""

import hashlib
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "lib"), str(Path(__file__).resolve().parent)]
from ansible_yaml import condition, load, render, role_variables  # noqa: E402
from repo_scan import tracked  # noqa: E402
from test_render import facts, rendered, sc, variables  # noqa: E402

PATCHES = sorted(tracked("roles/slurm/files/patches/*.patch"))
SLURM = role_variables("slurm")
PINNED = SLURM["slurm_version"]
ONE = ["nodedefaults"]
# What each patch's number in slurm_patch_revisions stands for: a changed file is a new number,
# or hosts keep the packages built before it.
BUILT = {"nodedefaults": (1, "2071110ce8cc19ca"), "preemptgrace": (1, "1db9b12da3849779")}

# (threads, cores of a socket, GPUs, type) of a cluster whose nodes of one type differ.
NODES = {
    "n1": (2, 48, 8, "a"),
    "n2": (2, 72, 8, "a"),
    "n3": (2, 40, 6, "b"),
    "n4": (2, 48, 1, "b"),
}
SITE = {
    "slurm_node_policy": {"CoreSpecCount": 4, "MemSpecLimit": 49152},
    "slurm_partitions": [
        {"PartitionName": "a", "Nodes": "n[1-2]"},
        {"PartitionName": "b", "Nodes": "n[3-4]"},
        {"PartitionName": "cpu", "Nodes": "n[1-4]", "PriorityTier": 0},
    ],
    "slurm_job_submit_policy": {
        "cpu_partitions": "cpu", "force_cpu_partition": True, "gpu_partitions": {"a": ["a"], "b": ["b"]},
        "gpu_nodes_shared": True, "gpu_jobs_use_defaults": True, "cpu_jobs_use_default_memory": True,
    },
}  # fmt: skip


def cluster(patches=ONE, built=ONE, own=None, without=(), **site):
    """The variables of the cluster above: PATCHES the site's, BUILT those of the packages the
    hosts have, but of those in WITHOUT; OWN: {node: its slurm_node_conf}."""

    def packages(host):
        return {
            "slurm_installed_version": PINNED,
            "slurm_installed_patches": [] if host in without else built,
        }

    hosts = {
        name: {
            "ansible_facts": facts(cpus=2 * cores * threads, sockets=2, cores=cores, threads=threads, mb=515072, gpus=gpus),
            "slurm_gres": [{"Name": "gpu", "Type": of, "Count": gpus}],
            "slurm_node_conf": (own or {}).get(name, {}),
            **packages(name),
        }
        for name, (threads, cores, gpus, of) in NODES.items()
    }  # fmt: skip
    v = variables(
        {"slurm_cluster_hosts": ["ctl01", *hosts], "slurm_patches": patches, **SITE, **site}, hosts=hosts
    )
    v["hostvars"]["ctl01"] = {k: x for k, x in v.items() if k != "hostvars"}
    v["hostvars"]["ctl01"].update(ansible_facts=facts(), **packages("ctl01"))
    v["slurm_nodes_release"] = dict.fromkeys(hosts, PINNED)
    return v


def records(values):
    """{(kind, name): fields} of the slurm.conf VALUES render."""
    return sc.slurm_conf_parse(rendered("slurm.conf", values), "slurm.conf")["records"]


def sizes(values):
    """{node: (DefCPUPerGPU, DefMemPerCPU)} and the partitions' names of slurm.conf."""
    found = records(values)
    nodes = {
        n: (f.get("defcpupergpu"), f.get("defmempercpu")) for (kind, n), f in found.items() if kind == "node"
    }
    return nodes, [n for kind, n in found if kind == "partition"]


class Files(unittest.TestCase):
    def test_a_changed_patch_has_a_new_number(self):
        now = {p.stem: (SLURM["slurm_patch_revisions"].get(p.stem), hashlib.sha256(p.read_bytes()).hexdigest()[:16]) for p in PATCHES}  # fmt: skip
        self.assertEqual(now, BUILT, "a patch changed: raise its slurm_patch_revisions, then note both here")

    def test_the_keys_of_every_patch_are_on_record(self):
        """scripts/deepops/slurm_parameters.py reads them from the patched source."""
        self.assertEqual(sorted(sc.PARAMETERS["patches"]), [p.stem for p in PATCHES])
        self.assertEqual(sorted(SLURM["slurm_patch_revisions"]), [p.stem for p in PATCHES])


class Packages(unittest.TestCase):
    def test_their_version_says_what_they_were_built_with(self):
        for patches, deb, rpm in (
            ([], "", ""),
            (ONE, "+nodedefaults1", ".nodedefaults1"),
            (
                ["nodedefaults", "preemptgrace"],
                "+nodedefaults1+preemptgrace2",
                ".nodedefaults1.preemptgrace2",
            ),
        ):
            v = {
                **SLURM,
                "slurm_patches": patches,
                "slurm_patch_revisions": {"nodedefaults": 1, "preemptgrace": 2},
            }
            version, release = render("{{ slurm_deb_version }}", v), render("{{ slurm_rpm_release }}", v)
            with self.subTest(patches=patches):
                self.assertTrue(version.endswith(f"+deepops{SLURM['slurm_deb_packaging']}{deb}"), version)
                self.assertTrue(release.endswith(f"deepops{SLURM['slurm_rpm_packaging']}{rpm}"), release)
                for said in (f"slurm-smd {version}", f"slurm {PINNED}-{release}.el10"):
                    self.assertEqual(sc.slurm_built_patches([said]), patches)

    def test_a_host_nobody_tells_of_reads_the_files_that_run(self):
        """A node that is off, or a login host left out: "26.11+one" was no version (2026-12-30)."""
        pinned = sc.slurm_patched(PINNED, ONE)
        running = sc.slurm_patched(PINNED.rsplit(".", 1)[0], ONE)  # as slurm_conf_known_to says it
        for installed in ({}, {"n1": pinned}):
            with self.subTest(installed=installed):
                self.assertEqual(
                    sc.slurm_conf_release(pinned, ["n1", "n2"], installed, {}, {}, running), pinned
                )

    def test_a_patch_the_role_has_not_is_refused(self):
        with self.assertRaisesRegex(Exception, "slurm_patches: other"):
            sc.slurm_patched(PINNED, ["other"])

    def test_the_keys_of_a_patch_go_before_it(self):
        name = "Refuse to take a patch from a Slurm whose slurm.conf has its keys"
        task = next(t for t in load("roles/slurm/tasks/version.yml") if t["name"] == name)
        conf = {"slurm.conf": "NodeName=n1 CPUs=4 DefCpuPerGPU=2\n"}
        for running, patches, fine in (
            (conf, [], False),
            (conf, ONE, True),
            ({"slurm.conf": "NodeName=n1 CPUs=4\n"}, [], True),
        ):
            v = {"slurm_conf_running_release": sc.slurm_conf_known_to(running), "slurm_patches": patches}
            v["_used"] = render(task["vars"]["_used"], v)
            with self.subTest(running=running, patches=patches):
                self.assertEqual(condition(task["assert"]["that"], v), fine)


class NodeDefaults(unittest.TestCase):
    def test_unlike_nodes_stand_in_one_partition_each_with_its_sizes(self):
        nodes, partitions = sizes(cluster(own={"n1": {"DefCpuPerGPU": 10}, "n4": {"DefCpuPerGPU": 10}}))
        self.assertEqual(partitions, ["cpu", "a", "b"])
        self.assertEqual(nodes["n1"], ("20", "2528"))  # 465920 MiB over 184 CPUs, down to 32
        self.assertEqual(nodes["n4"], ("20", "2528"))
        self.assertEqual(nodes["n2"][1], "1664")
        self.assertEqual(nodes["n3"][1], "3040")

    def test_auto_is_what_a_partition_of_that_node_alone_would_have(self):
        together, _ = sizes(cluster())
        apart = [{"PartitionName": n, "Nodes": n} for n in NODES]
        policy = {**SITE["slurm_job_submit_policy"], "cpu_partitions": "n1", "force_cpu_partition": False,
                  "gpu_partitions": {"a": ["n1", "n2"], "b": ["n3", "n4"]}}  # fmt: skip
        found = records(cluster(patches=[], built=[], slurm_partitions=apart, slurm_job_submit_policy=policy))
        for name in NODES:
            self.assertEqual(together[name][0], found[("partition", name)]["defcpupergpu"], name)

    def test_a_partitions_own_number_is_its_nodes_too(self):
        partitions = [{**p, **({"DefCpuPerGPU": 9} if p["PartitionName"] == "a" else {})} for p in SITE["slurm_partitions"]]  # fmt: skip
        nodes, _ = sizes(cluster(slurm_partitions=partitions, own={"n2": {"DefCpuPerGPU": 16}}))
        self.assertEqual((nodes["n1"][0], nodes["n2"][0]), ("18", "32"))

    def test_no_key_of_it_while_one_host_has_other_packages(self):
        for case in (
            {"without": ["n3"]},
            {"without": ["ctl01"]},
            {"built": []},
            {"patches": [], "built": []},
        ):
            with self.subTest(case=case):
                nodes, partitions = sizes(cluster(**case))
                self.assertEqual(set(nodes.values()), {(None, None)})
                self.assertIn("a.cpu", partitions)  # MaxCPUsPerNode stands in for the nodes' own

    def test_a_site_switches_the_sizes_off_and_keeps_the_packages(self):
        policy = {**SITE["slurm_node_policy"], "DefCpuPerGPU": None, "DefMemPerCPU": None}
        with_, without = (
            rendered("slurm.conf", cluster(patches=p, built=p, slurm_node_policy=policy)) for p in (ONE, [])
        )
        self.assertEqual(with_, without)

    def test_a_sites_own_key_is_refused_without_the_patch(self):
        with self.assertRaisesRegex(Exception, "nodedefaults"):
            rendered("slurm.conf", cluster(patches=[], built=[], own={"n1": {"DefCpuPerGPU": 10}}))

    def test_not_beside_one_task_per_core(self):
        """The patch counts CPUs, and under it Slurm counts a GPU's in cores."""
        conf = {"SelectTypeParameters": "CR_Core_Memory,CR_ONE_TASK_PER_CORE"}
        with self.assertRaisesRegex(Exception, "CR_ONE_TASK_PER_CORE"):
            rendered("slurm.conf", cluster(slurm_conf=conf))
        rendered("slurm.conf", cluster(patches=[], built=[], slurm_conf=conf))


if __name__ == "__main__":
    unittest.main()
