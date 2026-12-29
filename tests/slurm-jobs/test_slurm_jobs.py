"""roles/slurm/tasks/jobs.yml: what a site that holds Slurm back still gets of the role.

The hold kept the job scripts, a security fix of the epilog among them, and the submit
policy from the hosts for as long as it stood (2026-12-26), though neither needs another
Slurm. What brings them alone must never bring more: no Slurm package, no slurm.conf, no
restart. And it must fit the slurm.conf that runs, which the settings may be ahead of."""

import importlib.util
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [
    str(ROOT / "scripts" / "deepops"),
    str(ROOT / "tests" / "lib"),
    str(ROOT / "roles/slurm/tests"),
]
import component_source as cs  # noqa: E402
import role_tasks  # noqa: E402
import settings  # noqa: E402
from ansible_yaml import load, render, role_variables  # noqa: E402

spec = importlib.util.spec_from_file_location("slurm_conf", ROOT / "plugins/filter/slurm_conf.py")
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)

JOBS = "roles/slurm/tasks/jobs.yml"
# Every tasks file of roles/slurm it may reach; each new one is a decision.
REACHED = {"jobs", "setup-role", "job_scripts", "prolog_epilog", "node-access", "localusers", "job_submit"}
OTHER_ROLES = {"peer_read", "managed_dir", "pam_profile", "component_record", "selinux_module"}
# What starts, stops or reloads a daemon or writes its unit.
SERVICES = {
    "systemd_unit",
    "systemd_dropin",
    "systemd",
    "service",
    "systemd_service",
    "service_retry",
    "meta",
}
PACKAGES = {"repo_package", "package", "apt", "dnf", "yum"}
VARIABLES = role_variables("slurm")


def walk(items):
    for task in items or []:
        yield task
        for key in ("block", "rescue", "always"):
            yield from walk(task.get(key))


def tasks():
    return [(name, t) for name in sorted(REACHED) for t in walk(load(f"roles/slurm/tasks/{name}.yml"))]


class Held(unittest.TestCase):
    """The hold is exactly as strong as before."""

    def test_it_reaches_no_other_part_of_the_role(self):
        reached = cs.Closure(settings.Tree(ROOT)).reached("slurm_jobs")
        self.assertEqual({Path(p).stem for p in reached["slurm"]}, REACHED)
        include = load("roles/slurm_jobs/tasks/main.yml")
        self.assertEqual(
            [t["include_role"] for t in include], [{"name": "slurm", "tasks_from": "jobs", "public": True}]
        )
        for name, task in tasks():
            with self.subTest(file=name, task=task.get("name")):
                for key in ("include_tasks", "import_tasks"):
                    if key in task:
                        file = task[key]["file"] if isinstance(task[key], dict) else task[key]
                        self.assertIn(Path(file).stem, REACHED)
                if role := task.get("include_role") or task.get("import_role"):
                    self.assertIn(role["name"], OTHER_ROLES)

    def test_the_policy_module_touches_no_daemon_and_no_package(self):
        """What lets sshd reach the jobs' steps goes with the PAM lines, held or not."""
        for task in walk(load("roles/selinux_module/tasks/main.yml")):
            with self.subTest(task=task.get("name")):
                self.assertFalse((SERVICES | PACKAGES) & set(task))
                self.assertNotIn("notify", task)

    def test_no_daemon_is_touched(self):
        for name, task in tasks():
            with self.subTest(file=name, task=task.get("name")):
                self.assertFalse(SERVICES & set(task))
                self.assertNotIn("notify", task)
                command = str(task.get("command") or task.get("shell") or task.get("change_command") or "")
                self.assertNotRegex(command, r"systemctl|scontrol|sacctmgr|slurmdbd|\bkill")

    def test_no_slurm_package_is_installed(self):
        names = []
        for _, task in tasks():
            for module in PACKAGES & set(task):
                for family in ("Debian", "RedHat"):
                    values = {**VARIABLES, "ansible_facts": {"os_family": family}}
                    names.append(render(task[module]["name"], values))
        self.assertEqual(
            sorted(names), sorted(["psmisc"] * 2 + ["busybox-static", "busybox", "lua5.4", "lua"])
        )

    def test_no_configuration_of_slurms_is_written(self):
        written = set()
        for _, task in tasks():
            for module in ("template", "copy", "file", "blockinfile", "lineinfile"):
                if module in task:
                    args = task[module]
                    target = str(args.get("dest") or args.get("path"))
                    each = task.get("loop") or task.get("with_items") or [""]
                    for item in each if isinstance(each, list) else [each]:
                        path = render(target.replace("{{ item }}", str(item)), VARIABLES)
                        written.add(path + (Path(args["src"]).name if path.endswith("/") else ""))
            if (task.get("include_role") or {}).get("name") == "managed_dir":
                written.add(render(task["vars"]["managed_dir_path"], VARIABLES))
        etc = "/etc/slurm"
        self.assertEqual(written, {
            etc, f"{etc}/shared", f"{etc}/shared/lib", f"{etc}/shared/bin", f"{etc}/libexec", f"{etc}/libexec/busybox",
            f"{etc}/prolog.sh", f"{etc}/prolog.d", f"{etc}/epilog.sh", f"{etc}/epilog.d",
            f"{etc}/task-prolog.sh", f"{etc}/task-prolog.d", f"{etc}/job_submit.lua", f"{etc}/localusers.backup",
            "/etc/localusers", "/etc/pam.d/sshd", "/var/log/slurm", "/var/spool/slurmd",
        })  # fmt: skip

    def test_the_nodes_first_and_every_refusal_before_any_change(self):
        names = [t["name"] for t in load(JOBS)]
        self.assertLess(
            names.index("Install what the nodes run around each job"),
            names.index("Configure the submit policy by the slurm.conf that runs"),
        )
        first = names.index("Install what the nodes run around each job")
        for refusal in (
            "Refuse a host whose Slurm these are not written for",
            "Refuse to go on without the slurm.conf slurmctld runs on",
            "Refuse a slurm.conf the job scripts do not fit",
        ):
            self.assertLess(names.index(refusal), first)
        self.assertEqual(
            names.index("Refuse a slurm.conf the submit policy does not fit"),
            names.index("Configure the submit policy by the slurm.conf that runs") - 1,
        )


def facts(threads=2, cores=8, mb=65536):
    topology = {"logical_cpus": str(cores * threads), "sockets": "1", "cores_per_socket": str(cores),
                "threads_per_core": str(threads)}  # fmt: skip
    return {"ansible_local": {"memory": {"total_mb": mb}, "topology": {"cpu_topology": topology},
                              "gpus": {"count": 2, "device_ids": ["0x0000"] * 2}}}  # fmt: skip


def cluster(threads=2, **site):
    """The role's variables of a site of two nodes, its GPU and CPU partitions."""
    values = {
        **VARIABLES,
        "groups": {"slurm-master": ["c1"], "slurm-node": ["n1", "n2"]},
        "slurm_job_private_dirs": ["/tmp", "/dev/shm"],
        "slurm_node_policy": {"CoreSpecCount": 1, "RestrictedCoresPerGPU": 2, "MemSpecLimit": 4096},
        "slurm_partition_conf": {"DefCpuPerGPU": 3},
        "slurm_partitions": [
            {"PartitionName": "gpu", "Nodes": "n1"},
            {"PartitionName": "big", "Nodes": "n1,n2", "DefCpuPerGPU": 4, "DefMemPerGPU": 9000},
            {"PartitionName": "cpu", "Nodes": "ALL", "DefCpuPerGPU": None},
        ],
        "slurm_conf": {"Licenses": "one:4,two:2"},
        **site,
    }
    values["hostvars"] = {n: {**values, "ansible_facts": facts(threads)} for n in ("n1", "n2")}
    return values


def slurm_conf(values):
    return render((ROOT / "roles/slurm/templates/etc/slurm/slurm.conf").read_text(), values)


class RunningConf(unittest.TestCase):
    def test_it_gives_the_policy_what_the_settings_it_was_written_from_do(self):
        for threads in (1, 2):
            with self.subTest(threads=threads):
                values = cluster(threads)
                got = sc.slurm_conf_policy(slurm_conf(values))
                for name, key in (
                    ("_slurm_conf_partitions", "partitions"),
                    ("_slurm_conf_licenses", "licenses"),
                    ("_slurm_gpu_defaults", "gpu_defaults"),
                    ("_slurm_partition_cores", "partition_cores"),
                ):
                    self.assertEqual(got[key], render(values[name], values), name)
                self.assertEqual(got["core_cpus"], int(render(values["_slurm_core_cpus"], values)))
                self.assertEqual(got["core_cpus"], threads)
                self.assertTrue(
                    got["gpu_defaults"]["gpu"]["memory"] and got["partition_cores"]["cpu"]["restricted"]
                )

    def test_defaults_lines_host_lists_and_keys_a_later_slurm_dropped(self):
        got = sc.slurm_conf_policy(
            "SelectTypeParameters=CR_Core_Memory\nDefMemPerCPU=100\nNoSuchKeyAnyMore=1\n"
            "NodeName=DEFAULT CPUs=8 Sockets=1 CoresPerSocket=4 ThreadsPerCore=2 OldNodeKey=x\n"
            "NodeName=n[1-2] Gres=gpu:a:2\n"
            "PartitionName=DEFAULT DefCpuPerGPU=2 OldPartitionKey=x\nPartitionName=p Nodes=n[1-2]\n"
            "PartitionName=q Nodes=n1 DefMemPerNode=UNLIMITED\n"
        )
        self.assertEqual(got["partitions"], ["p", "q"])
        self.assertEqual((got["licenses"], got["core_cpus"], got["task_per_core"]), ([], 2, False))
        self.assertEqual(got["gpu_defaults"]["p"], {"cpus": 2, "memory": 200, "core_cpus": 2, "mixed": False})
        self.assertEqual(
            got["partition_cores"]["p"],
            {"cpu_job_cpus": 8, "cpu_jobs_cpus": 16, "restricted": False, "core_cpus": 2, "cpu_memory": 100},
        )
        self.assertEqual(got["partition_cores"]["q"]["cpu_memory"], 100, "UNLIMITED sets none")

    def test_what_the_scripts_count_on(self):
        values = cluster()
        wanted = {
            k: render(values["_slurm_conf_computed"][k], values)
            for k in ("Prolog", "Epilog", "TaskProlog", "PrologFlags")
        }
        conf = slurm_conf(values)
        namespace = yaml.safe_load(
            render((ROOT / "roles/slurm/templates/etc/slurm/namespace.yaml").read_text(), values)
        )
        dirs = values["slurm_job_private_dirs"]
        self.assertEqual(sc.slurm_jobs_unmet(conf, namespace, wanted, dirs), [])
        # namespace.yaml(5): what a file of another release or a bare one means
        for other in ({"defaults": {"dirs": "/dev/shm, /tmp"}}, {"defaults": {}}, None):
            self.assertEqual(sc.slurm_jobs_unmet(conf, other, wanted, dirs), [], other)

        def without(key, instead=""):
            return "\n".join(instead if x.startswith(key + "=") else x for x in conf.splitlines())

        for text, why in (
            (without("TaskProlog"), "TaskProlog is not set"),
            (without("Epilog", "Epilog=/usr/local/old.sh"), "Epilog is /usr/local/old.sh"),
            (without("PrologFlags", "PrologFlags=Alloc"), "PrologFlags has no Serial, Contain"),
            (without("NamespaceType"), "own directories are none"),
        ):
            with self.subTest(why=why):
                got = sc.slurm_jobs_unmet(text, namespace, wanted, dirs)
                self.assertEqual(len(got), 1, got)
                self.assertIn(why, got[0])
        self.assertIn("/var/tmp", sc.slurm_jobs_unmet(conf, namespace, wanted, [*dirs, "/var/tmp"])[0])


class Refusals(unittest.TestCase):
    """The role's own checks, run by Ansible on what a controller would hand them."""

    def check(self, conf, installed="slurm 26.05.6", read=True, **more):
        values = cluster(**more)
        variables = {
            **{k: values[k] for k in ("groups", "slurm_job_private_dirs", "slurm_job_submit_plugins")},
            "slurm_submit_policy": {"gpu_partitions": {"a": ["gpu"]}, "gpu_jobs_use_defaults": True},
            "_slurm_conf_computed": {
                k: render(values["_slurm_conf_computed"][k], values)
                for k in ("Prolog", "Epilog", "TaskProlog", "PrologFlags")
            },
            # no node's facts: the check asks the settings alone
            **{k: values[k] for k in ("slurm_partitions", "slurm_partition_conf_defaults", "slurm_partition_conf", "slurm_conf")},
            "slurm_conf_defaults": {},
            "_slurm_jobs_mark": VARIABLES["_slurm_jobs_mark"],
            "_slurm_jobs_oldest": VARIABLES["_slurm_jobs_oldest"],
            "slurm_config_dir": "/etc/slurm",
            "is_compute": True,
            "is_controller": True,
            "slurm_cluster_primary": "c1",
            "slurm_jobs_version": {"stdout": installed},
            "peer_read_output": {"c1": f"{conf}\n{VARIABLES['_slurm_jobs_mark']}\ndefaults: {{dirs: '/tmp,/dev/shm'}}\n"}
            if read else {},
        }  # fmt: skip
        names = [t["name"] for t in load(JOBS) if "assert" in t or t["name"].startswith("Note what")]
        return role_tasks.run(JOBS, names, variables)

    def test_each_is_refused_with_why(self):
        lua = {"slurm_job_submit_plugins": "lua"}
        conf = slurm_conf(cluster(**lua))
        code, out = self.check(conf, **lua)
        self.assertEqual(code, 0, out)
        for args, why in (
            ({"installed": ""}, "no Slurm this role installed"),
            ({"installed": "slurm 25.05.9"}, "Slurm 25.05.9"),
            ({"read": False}, "could not be read on c1"),
            ({"conf": conf.replace("TaskProlog=", "#")}, "TaskProlog is not set"),
            ({"conf": conf.replace("JobSubmitPlugins=lua", "")}, "no lua in JobSubmitPlugins"),
            ({"conf": conf.replace("DefCPUPerGPU=6", "")}, "DefCpuPerGPU"),
        ):
            with self.subTest(why=why):
                code, out = self.check(**{"conf": conf, **args, **lua})
                self.assertNotEqual(code, 0, out)
                self.assertIn(why, " ".join(out.split()))


if __name__ == "__main__":
    unittest.main()
