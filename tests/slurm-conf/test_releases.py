"""Every file of Slurm's the role renders holds only keys the oldest release that reads it
knows. One it does not stops every command and daemon of that release: SerializerPlugins,
new in 26.11, did so to 26.05.6 ("Parsing error at unrecognized key", 2026-12-28)."""

import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "lib"), str(Path(__file__).resolve().parent)]
from ansible_yaml import render, role_variables  # noqa: E402
from repo_scan import tracked  # noqa: E402
from test_render import facts, rendered, sc, variables  # noqa: E402

TASKS, READERS = ROOT / "roles/slurm/tasks", "conf-readers.yml"
FILES = ("slurm.conf", "cgroup.conf", "gres.conf", "mpi.conf", "slurmdbd.conf")
PINNED = role_variables("slurm")["slurm_version"]
OLDER = sorted(sc.PARAMETERS["later"])


def major(version):
    return ".".join(version.split(".")[:2])


def cluster(release=PINNED, **site):
    """The variables of a cluster whose one node still runs RELEASE, with SITE's settings."""
    values = variables({"slurm_cluster_hosts": ["ctl01", "node01"], "slurm_db_password": "x", **site},
                       hosts={"node01": {"ansible_facts": facts(cpus=64, sockets=2, cores=16, threads=2, gpus=2), "slurm_gres": [{"Name": "gpu", "Type": "a", "File": "/dev/nvidia[0-1]"}]}})  # fmt: skip
    values["hostvars"]["ctl01"] = {"ansible_facts": facts(), "slurm_installed_version": PINNED}  # fmt: skip
    values["slurm_nodes_release"] = {"node01": release} if release[:1].isdigit() else {}
    return values


def unknown(conf, text, release):
    """What of TEXT, a rendered CONF, Slurm RELEASE does not know: (part, key)."""
    parsed, found = sc.slurm_conf_parse(text, conf), []
    parts = [("global", parsed["global"])] + [
        (kind, fields) for (kind, _), fields in parsed["records"].items()
    ]
    for part, fields in parts:
        gone = {k.lower() for k in sc._unread(conf, part, release)}
        found += [(part, key) for key in fields if key in gone]
    return found


def flat(tasks):
    """TASKS with those of their blocks in place, in order."""
    for task in tasks or []:
        inner = [t for part in ("block", "rescue", "always") for t in task.get(part) or []]
        yield from flat(inner) if "block" in task else [task]


def renderings(name, asked):
    """(file, task) of each rendering of slurm.conf an entry of the role, NAME, comes to with
    nobody ASKED ([] at first) yet who reads it."""
    for task in flat(yaml.safe_load((TASKS / name).read_text())):
        more = next((v for k, v in task.items() if re.search(r"(include|import)_tasks$", k)), None)
        if more:
            more = more if isinstance(more, str) else more["file"]
            if more == READERS:
                asked.append(more)
            elif (TASKS / more).is_file():
                yield from renderings(more, asked)
        elif "slurm_conf_template" in str(task) and not asked:
            yield name, task["name"]


class Asked(unittest.TestCase):
    def test_every_entry_asks_who_reads_the_file_before_it_renders_it(self):
        """The roster's (people.yml) did not: every host had the patch, the run knew of none, and
        refused the site's keys of it (2026-12-30)."""
        entries = {"main.yml"}
        for path in tracked("playbooks/", "roles/"):
            if path.suffix == ".yml":
                named = re.findall(r"name: slurm\n\s+tasks_from: ([\w-]+)", (ROOT / path).read_text())
                entries |= {f"{name}.yml" for name in named}
        self.assertLessEqual({"people.yml", "conf-compare.yml", "jobs.yml"}, entries)
        # settings.yml: for a site that holds Slurm back, whose release it reads itself.
        for entry in sorted(entries - {"settings.yml"}):
            with self.subTest(entry=entry):
                self.assertEqual(list(renderings(entry, [])), [])
        self.assertTrue(list(renderings("accounting.yml", [])), "what this looks for is there")


class Rendered(unittest.TestCase):
    def test_every_release_an_upgrade_starts_from_is_known(self):
        """A new pin moves the window; slurm_parameters.py --older then wants the next one."""
        year, month = map(int, major(PINNED).split("."))
        behind = [year * 2 + (month > 6) - n for n in (3, 2, 1)]
        window = [f"{n // 2}.{'11' if n % 2 else '05'}" for n in behind]
        self.assertEqual(OLDER, window)
        self.assertIn(role_variables("slurm")["_slurm_jobs_oldest"], [*OLDER, major(PINNED)])

    def test_no_file_has_a_key_its_oldest_reader_does_not_know(self):
        for release in [*(f"{r}.1" for r in OLDER), PINNED]:
            values = cluster(release, slurm_held_release=release if release != PINNED else "")
            for conf in FILES:
                with self.subTest(release=release, conf=conf):
                    self.assertEqual(unknown(conf, rendered(conf, values), release), [])

    def test_a_key_a_node_of_the_upgrade_does_not_know_waits_for_it(self):
        """slurmctld is on the new release, a node this run left out on the old: slurmctld says so."""
        old = f"{OLDER[-1]}.6"
        self.assertNotIn("SerializerPlugins", rendered("slurm.conf", cluster(old)))
        self.assertIn("EnforcePartLimits=ANY", rendered("slurm.conf", cluster(old)))
        self.assertIn("SerializerPlugins=json,", rendered("slurm.conf", cluster()))

    def test_a_client_of_the_older_release_counts_too(self):
        values = cluster()
        values["hostvars"]["node01"]["slurm_installed_version"] = f"{OLDER[-1]}.6"
        self.assertNotIn("SerializerPlugins", rendered("slurm.conf", values))

    def test_a_sites_own_key_is_refused_with_the_release_it_needs(self):
        old, need = (
            f"{OLDER[-1]}.6",
            f"needs Slurm {major(PINNED)}, and a host of this cluster may run Slurm {OLDER[-1]}.6",
        )
        for conf, site in (
            ("slurm.conf", {"slurm_conf": {"SerializerPlugins": "json"}}),
            ("slurm.conf", {"slurm_partition_conf": {"DefSegmentSize": 2}}),
            ("slurm.conf", {"slurm_node_policy": {"MaxDrainedTres": "gres/gpu:1"}}),
            ("cgroup.conf", {"slurm_cgroup_conf": {"ConstrainDeviceMemory": "yes"}}),
            ("slurmdbd.conf", {"slurm_dbd_conf": {"SerializerPlugins": "json"}, "slurm_held_release": old}),
        ):
            with self.subTest(conf=conf, site=site):
                with self.assertRaisesRegex(Exception, need):
                    rendered(conf, cluster(old, **site))
                rendered(conf, cluster(**{**site, "slurm_held_release": ""}))

    def test_an_upgrade_names_every_such_key_before_it_stops_anything(self):
        plays = yaml.safe_load((ROOT / "playbooks/slurm-cluster/slurm-upgrade.yml").read_text())
        at = {
            t.get("name"): (n, i, t) for n, p in enumerate(plays) for i, t in enumerate(p.get("tasks") or [])
        }
        first = at["Refuse a setting of the site's that the Slurm it comes from does not know"]
        self.assertLess(first[:2], at["Stop and back up the controllers behind slurm_version"][:2])
        site = {
            "slurm_conf": {"serializerplugins": "json", "KillWait": 30, "RelayIOPlugin": None},
            "slurm_partition_conf": {"DefSegmentSize": 2},
            "slurm_node_policy": {"MaxDrainedTres": "gres/gpu:1"},
            "slurm_cgroup_conf": {"ConstrainDeviceMemory": True},
        }
        unread = first[2]["vars"]["_unread"]
        self.assertEqual(
            render(unread, cluster(f"{OLDER[-1]}.6", **site)),
            [
                "cgroup.conf: ConstrainDeviceMemory",
                "slurm.conf: DefSegmentSize",
                "slurm.conf: MaxDrainedTres",
                "slurm.conf: SerializerPlugins",
            ],
        )
        self.assertEqual(render(unread, cluster(**site)), [])
        self.assertEqual(render(unread, cluster(f"{OLDER[-1]}.6")), [])

    def test_null_takes_a_default_out_at_any_release(self):
        for release in (f"{OLDER[-1]}.6", PINNED):
            text = rendered("slurm.conf", cluster(release, slurm_conf={"SerializerPlugins": None}))
            self.assertNotIn("SerializerPlugins", text)

    def test_the_release_is_noted_again_once_the_packages_changed(self):
        """Or the upgrade's last rendering would still be for the release it came from."""
        names = [t.get("name") for t in yaml.safe_load((ROOT / "roles/slurm/tasks/packages.yml").read_text())]
        self.assertGreater(
            names.index("Note the Slurm this host has now"), names.index("Change the Slurm packages")
        )

    def test_who_reads_the_files(self):
        """slurmctld forgets every node's version as it restarts, until the node registers again: a
        node of 26.05.6 then counted as none, got 26.11's keys and lost every command (a lab,
        2026-12-28)."""
        hosts = ["ctl", "login", "n1", "n2"]
        packages = {"ctl": "26.11.1", "login": "26.11.1", "n1": "26.11.1"}

        def oldest(installed=packages, told=None, now=None, running="25.11"):
            return sc.slurm_conf_release("26.11.1", hosts, installed, told or {}, now or {}, running)

        for why, want, args in (
            ("it says so", "26.05.6", {"now": {"n1": "26.11.1", "n2": "26.05.6"}}),
            ("it said so before its restart", "26.05.6", {"told": {"n1": "26.05.6", "n2": "26.05.6"}}),
            ("nobody tells", "25.11", {}),
            ("nobody tells, and they read a new key today", "26.11.1", {"running": "26.11"}),
            ("nobody tells, and no file runs yet", "26.11.1", {"running": ""}),
            ("new packages, its slurmd not started on them", "26.05.6",
             {"installed": {**packages, "n2": "26.11.1"}, "now": {"n2": "26.05.6"}}),
            ("upgraded since it was asked", "26.11.1",
             {"installed": {**packages, "n2": "26.11.1"}, "told": {"n1": "26.05.6", "n2": "26.05.6"}}),
            ("no Slurm there yet", "26.11.1", {"installed": {**packages, "n2": ""}}),
            ("a login host left out", "25.11",
             {"installed": {"ctl": "26.11.1", "n1": "26.11.1", "n2": "26.11.1"}}),
            ("by number, not by letter", "26.05.9", {"now": {"n1": "26.05.10", "n2": "26.05.9"}}),
        ):  # fmt: skip
            with self.subTest(why):
                self.assertEqual(oldest(**args), want)

    def test_what_the_files_that_run_show(self):
        known = lambda conf, **more: sc.slurm_conf_known_to({"slurm.conf": conf, **more})  # noqa: E731
        self.assertEqual(known("ClusterName=c\n"), OLDER[0])
        self.assertEqual(known("MetricsType=metrics/openmetrics\n"), "25.11")
        self.assertEqual(known("SerializerPlugins=json\n"), major(PINNED))
        self.assertEqual(known("NodeName=n1 MaxDrainedTres=cpu:4\n"), major(PINNED), "a node's line too")
        self.assertEqual(
            known("ClusterName=c\n", **{"cgroup.conf": "ConstrainDeviceMemory=no\n"}), major(PINNED)
        )
        self.assertEqual(sc.slurm_conf_known_to({}), "")

    def test_what_slurmctld_says_is_read_by_the_node(self):
        note = next(t for t in yaml.safe_load((TASKS / READERS).read_text())
                    if t.get("name") == "Note who reads it")  # fmt: skip
        for rc, lines, want in ((0, ["n1 26.11.1", "n2 N/A"], {"n1": "26.11.1"}), (1, [], {})):
            values = {"slurm_node_versions": {"rc": rc, "stdout_lines": lines}}
            self.assertEqual(render(note["vars"]["_now"], values), want)

    def test_an_untold_node_keeps_new_keys_out_of_the_file(self):
        """The rendering, as the lab's upgrade met it: n2 neither in the run nor known."""
        values = cluster()
        values["slurm_nodes_release"] = {}
        for running, there in (("25.11", False), (major(PINNED), True)):
            text = rendered("slurm.conf", {**values, "slurm_conf_running_release": running})
            self.assertEqual("SerializerPlugins=" in text, there)
            self.assertIn("MetricsType=", text, "what they read today stays")

    def test_a_release_without_a_table_is_refused_not_guessed(self):
        with self.assertRaisesRegex(Exception, "is not known"):
            rendered("slurm.conf", cluster("23.11.4"))

    def test_the_newest_release_gets_them_all(self):
        text = rendered("slurm.conf", cluster())
        for layer in (role_variables("slurm")["slurm_conf_defaults"],):
            for key in layer:
                if render(str(layer[key]), cluster()) not in ("", "None"):
                    self.assertIn(f"\n{key}=", "\n" + text)


if __name__ == "__main__":
    unittest.main()
