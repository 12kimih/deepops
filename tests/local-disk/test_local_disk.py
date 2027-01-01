"""roles/local_disk's decisions, the mounts of each use (plugins/filter/local_disk.py)
and roles/local_tmp's, evaluated as the tasks state them against made-up readings of a
host: which disks are formatted, which are cleared first and only where the site names
them, how several are striped, what each use mounts where, and which node's disks two
uses claim. No host is contacted."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import in_tree  # noqa: E402
from ansible_yaml import condition, load, render, role_defaults, role_vars, same_name  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
ld = in_tree.load("plugins/filter/local_disk.py")


def flat(tasks):
    for item in tasks:
        yield item
        yield from flat(item.get("block", []))


MAKE = load("roles/local_disk/tasks/make.yml")
MAKE_TASKS = list(flat(MAKE))
BLOCK = next(t for t in MAKE if same_name(t.get("name"), "Make the filesystem on the disks"))
TMP = list(flat(load("roles/local_tmp/tasks/present.yml")))
DEFAULTS = role_defaults("local_tmp")
# deploy_defaults' own, which reads the inventory, stands in values() as what it gives.
VARS = {
    k: v for k, v in role_vars("local_tmp").items() if k not in load("roles/deploy_defaults/vars/main.yml")
}
TWO = ["/dev/disk/by-id/a", "/dev/disk/by-id/b"]


def task(name, tasks=MAKE_TASKS):
    found = [t for t in tasks if same_name(t.get("name"), name)]
    assert len(found) == 1, name
    return found[0]


def values(components=None, **settings):
    """A host's settings and the role vars rendered over them, in order."""
    out = {
        **DEFAULTS,
        "deepops_image_build": False,
        "deepops_warewulf_booted": settings.get("deepops_image_build", False),
        **dict.fromkeys(
            ("deepops_components", "deepops_component_states"),
            components if components is not None else {"local_tmp": "present"},
        ),
        "local_disk_use": "local_tmp",
        **settings,
    }
    for key, value in VARS.items():
        out[key] = render(value, out)
    return out


def found(v, *said):
    """The readings of each disk of local_disk_devices, in order."""
    return {
        **v,
        "local_disk_found": {
            "results": [{"item": d, "stdout": s} for d, s in zip(v["local_disk_devices"], said)]
        },
    }


def holds(name, v):
    t = task(name)
    return condition(t["assert"]["that"], {**v, **render(t.get("vars", {}), {**v, **BLOCK["vars"]})})


class Request(unittest.TestCase):
    def test_disks_by_name_wipe_among_them_one_use(self):
        check = "Check the disks requested"
        self.assertTrue(holds(check, values(local_disk_devices=TWO)))
        self.assertTrue(holds(check, values(local_disk_devices=TWO, local_disk_wipe=TWO[:1])))
        for bad in (
            {"local_disk_devices": []},
            {"local_disk_devices": "/dev/sda"},
            {"local_disk_devices": ["sda"]},
            {"local_disk_devices": TWO, "local_disk_wipe": ["/dev/disk/by-id/c"]},
            {"local_disk_devices": TWO, "local_disk_wipe": TWO[0]},
        ):
            self.assertFalse(holds(check, values(**bad)), bad)
        both = values({"local_tmp": "present", "job_scratch": "present"}, local_disk_devices=TWO)
        self.assertFalse(holds(check, both), "one host's disks serve one use")
        self.assertTrue(
            holds(check, values({"local_tmp": "present", "job_scratch": "absent"}, local_disk_devices=TWO))
        )


class Clearing(unittest.TestCase):
    CHECK = "Check every disk is empty or may be cleared"
    CLEAR = "Clear the disks the site lets go"
    HOLDS = "holds: /dev/disk/by-id/a has 4 partitions and gpt PMBR xfs"

    def cleared(self, v):
        loop = render(task(self.CLEAR)["loop"], v)
        return [r["item"] for r in loop]

    def test_empty_disks_are_formatted_as_they_are(self):
        v = found(values(local_disk_devices=TWO), "empty", "empty")
        self.assertTrue(holds(self.CHECK, v))
        self.assertEqual(self.cleared(v), [])

    def test_a_disk_that_holds_anything_stops_the_run(self):
        v = found(values(local_disk_devices=TWO), self.HOLDS, "empty")
        self.assertFalse(holds(self.CHECK, v))

    def test_only_the_disks_the_site_names_are_cleared(self):
        v = found(values(local_disk_devices=TWO, local_disk_wipe=TWO[:1]), self.HOLDS, "empty")
        self.assertTrue(holds(self.CHECK, v))
        self.assertEqual(self.cleared(v), TWO[:1])
        v = found(values(local_disk_devices=TWO, local_disk_wipe=TWO[1:]), self.HOLDS, "empty")
        self.assertFalse(holds(self.CHECK, v))
        self.assertEqual(self.cleared(v), [])

    def test_a_disk_is_cleared_in_one_wipefs_under_its_lock(self):
        """wipefs(8) recommends --lock against udevd, which reads a disk as it changes."""
        [line] = [
            x for x in str(task("Clear the disks the site lets go")).split("\\n") if "wipefs --all" in x
        ]
        self.assertIn("wipefs --all --quiet --lock -- ", line)
        self.assertEqual(line.count("wipefs"), 1)

    def test_a_disk_in_use_is_never_cleared(self):
        for said in ("refused: /dev/disk/by-id/a is in use (mounted or swap)",
                     "refused: /dev/disk/by-id/a is not a whole disk",
                     "refused: /dev/sda1 is unreadable"):  # fmt: skip
            v = found(values(local_disk_devices=TWO, local_disk_wipe=TWO), said, "empty")
            self.assertFalse(holds(self.CHECK, v), said)
            self.assertEqual(self.cleared(v), [])

    def test_a_labelled_filesystem_is_taken_as_it_is(self):
        self.assertFalse(condition(BLOCK["when"], {"local_disk_labelled": {"rc": 0}}))
        self.assertTrue(condition(BLOCK["when"], {"local_disk_labelled": {"rc": 2}}))


class Making(unittest.TestCase):
    def test_several_disks_are_striped_one_is_not(self):
        stripe = "Stripe the disks into one"
        two, one = values(local_disk_devices=TWO), values(local_disk_devices=TWO[:1])
        self.assertTrue(condition(task(stripe)["when"], two))
        self.assertFalse(condition(task(stripe)["when"], one))
        argv = render(task(stripe)["change_command"]["argv"], two)
        self.assertIn("--level=0", argv)
        self.assertEqual(argv[-2:], TWO)
        mkfs = task("Make the filesystem")["change_command"]["argv"]
        self.assertEqual(render(mkfs, two)[-2:], ["local-tmp", "/dev/md/local-tmp"])
        self.assertEqual(render(mkfs, one)[-1], TWO[0])

    def test_job_scratch_keeps_its_label(self):
        v = values({"job_scratch": "present"}, local_disk_devices=TWO, local_disk_use="job_scratch")
        self.assertEqual(render(task("Make the filesystem")["change_command"]["argv"], v)[-2:],
                         ["job-scratch", "/dev/md/job-scratch"])  # fmt: skip


class Mounts(unittest.TestCase):
    USE = {"label": "local-tmp", "root": "/var/lib/local-tmp", "options": "nodev,nosuid", "early": True,
           "dirs": {"/tmp": "1777", "/var/tmp": "1777"}, "private": "login_private_dirs",
           "waits": "/run/deepops-local-tmp-waits"}  # fmt: skip

    def test_the_filesystem_then_each_directory_bound_from_it(self):
        mounts = ld.local_disk_mounts(self.USE)
        self.assertEqual([m["file"] for m in mounts], ["/var/lib/local-tmp", "/tmp", "/var/tmp"])
        self.assertEqual(mounts[0]["spec"], "LABEL=local-tmp")
        self.assertEqual(mounts[2]["spec"], "/var/lib/local-tmp/var-tmp")
        for m in mounts:
            opts = m["mntops"].split(",")
            self.assertIn("nofail", opts, "a boot without the disk goes on")
            self.assertIn("x-systemd.before=local-fs.target", opts)
        for m in mounts[1:]:
            self.assertEqual(m["vfstype"], "none")
            self.assertIn("bind", m["mntops"].split(","))
            opts = m["mntops"].split(",")
            self.assertIn("x-systemd.after=/var/lib/local-tmp", opts)
            self.assertFalse([o for o in opts if o.startswith("x-systemd.requires")],
                             "a bind that requires the disk fails every PrivateTmp service with it")  # fmt: skip

    def test_each_bind_is_mounted_only_while_the_filesystem_holds_it(self):
        conds = ld.local_disk_bind_conditions(self.USE, private=True)
        self.assertEqual([c["path"] for c in conds], ["/tmp", "/var/tmp", "/tmp-inst", "/var/tmp-inst"])
        self.assertEqual(conds[1]["conditions"], [
            "ConditionPathIsMountPoint=/var/lib/local-tmp",
            "ConditionPathIsDirectory=/var/lib/local-tmp/var-tmp",
            "ConditionPathExists=!/run/deepops-local-tmp-waits",
        ])  # fmt: skip

    def test_each_logins_instances_go_there_too(self):
        dirs = ld.local_disk_dirs(self.USE, private=True)
        self.assertEqual([d["path"] for d in dirs], ["/tmp", "/var/tmp", "/tmp-inst", "/var/tmp-inst"])
        self.assertEqual([d["mode"] for d in dirs], ["1777", "1777", "0000", "0000"])

    def test_the_instance_parents_are_login_private_dirs_own(self):
        lpd = {**role_defaults("login_private_dirs")}
        parents = render(load("roles/login_private_dirs/vars/main.yml")["login_private_dirs_parents"], lpd)
        dirs = ld.local_disk_dirs(
            {**self.USE, "dirs": {p: "1777" for p in lpd["login_private_dirs_paths"]}}, True
        )
        self.assertEqual([d["path"] for d in dirs if d["mode"] == "0000"], parents)

    def test_the_registry_is_what_the_roles_use(self):
        v = values({"local_tmp": "present", "login_private_dirs": "present"}, local_disk_devices=TWO)
        self.assertEqual(
            [m["file"] for m in v["_local_tmp_mounts"]],
            ["/var/lib/local-tmp", "/tmp", "/var/tmp", "/tmp-inst", "/var/tmp-inst"],
        )
        self.assertEqual(len(values(local_disk_devices=TWO)["_local_tmp_mounts"]), 3)

    def test_nodes_get_the_mounts_of_the_one_use_on_them(self):
        uses = {
            "local_tmp": self.USE,
            "job_scratch": {"label": "job-scratch", "root": "/j", "options": "noatime", "dirs": {}},
        }
        hostvars = {
            "l1": {"local_disk_devices": TWO},
            "l2": {},
            "c1": {"local_disk_devices": TWO},
            "x": {"local_disk_devices": TWO},
        }
        on = {"local_tmp": ["l1", "l2", "x"], "job_scratch": ["c1", "x"], "login_private_dirs": ["l1"]}
        out = ld.local_disk_node_mounts(uses, hostvars, ["l1", "l2", "c1"], on)
        self.assertEqual(sorted(out), ["c1", "l1"], "a node that names no disk gets nothing")
        self.assertEqual(len(out["l1"]), 5)
        self.assertEqual([m["file"] for m in out["c1"]], ["/j"])
        with self.assertRaises(ValueError):
            ld.local_disk_node_mounts(uses, hostvars, ["x"], on)


class WarewulfNodes(unittest.TestCase):
    """roles/warewulf's own entries of each node: the mounts of the use on it, from the
    component map, the private component's instance parents where that is on too."""

    def test_each_node_gets_its_uses_mounts(self):
        uses = render(
            load("roles/local_disk/vars/main.yml")["local_disk_uses"], {"slurm_job_private_base": "/j"}
        )
        rule = lambda group: {"rules": [{"switch": True, "group": group}]}  # noqa: E731
        groups = {"all": ["l1", "n1", "n2"], "slurm-login": ["l1"], "slurm-node": ["n1", "n2"],
                  "warewulf-node": ["l1", "n1", "n2"], "ungrouped": []}  # fmt: skip
        out = render(
            load("roles/warewulf/vars/main.yml")["_warewulf_node_own_fstab"],
            {
                "local_disk_uses": uses,
                "deepops_component_registry": {
                    "local_tmp": rule("slurm-login"),
                    "login_private_dirs": rule("slurm-login"),
                    "job_scratch": rule("slurm-node"),
                },
                "deepops_component_removals": [],
                "groups": groups,
                "slurm_clusters": [["n1", "n2"]],  # roles/slurm_paths, as a play has it
                "hostvars": {
                    "l1": {"local_disk_devices": TWO},
                    "n1": {"local_disk_devices": TWO[:1]},
                    "n2": {},
                },
            },
        )
        self.assertEqual(sorted(out), ["l1", "n1"])
        self.assertEqual(
            [m["file"] for m in out["l1"]],
            ["/var/lib/local-tmp", "/tmp", "/var/tmp", "/tmp-inst", "/var/tmp-inst"],
        )
        self.assertEqual([m["spec"] for m in out["n1"]], ["LABEL=job-scratch"])


class LocalTmp(unittest.TestCase):
    DROPINS = ["file:/etc/systemd/system/tmp.mount.d/50-deepops-local-tmp.conf",
               "file:/etc/systemd/system/var-tmp.mount.d/50-deepops-local-tmp.conf",
               "unit:local-tmp-limits.service", "file:/etc/systemd/system/local-tmp-limits.service"]  # fmt: skip

    def test_one_limit_for_everyone_on_a_filesystem_mounted_to_count(self):
        """One person could fill the login node's /tmp for everyone."""
        use = role_vars("local_disk")["local_disk_uses"]["local_tmp"]
        self.assertIn("usrquota", use["options"].split(","), "XFS takes it only at the mount")
        unit = (ROOT / "roles/local_tmp/templates/local-tmp-limits.service.j2").read_text()
        for gib, files in ((0, 0), (50, 1000000)):
            v = values(local_tmp_person_gib=gib, local_tmp_person_files=files, ansible_managed="x")
            self.assertIn(
                f"-c 'limit -u -d bhard={gib}g ihard={files}' {use['root']}\n",
                render(unit, {**v, "_local_tmp": use}) + "\n",
            )

    def test_nothing_is_mounted_without_disks_or_in_an_image(self):
        self.assertFalse(values()["_local_tmp_on_disks"])
        # Ubuntu 26.04's systemd mounts a tmpfs on /tmp by its own tmp.mount: a drop-in of
        # that name would keep it off a host whose /tmp is to stay where it is.
        self.assertEqual(values()["local_tmp_items"], self.DROPINS[2:], "no mount, no drop-in")
        node = values(deepops_warewulf_booted=True)
        self.assertEqual(node["local_tmp_items"], self.DROPINS, "its image's, for its own disks")
        image = values(local_disk_devices=TWO, deepops_image_build=True)
        self.assertFalse(image["_local_tmp_on_disks"])
        self.assertEqual(
            image["local_tmp_items"], self.DROPINS, "an image's nodes skip the binds without a disk"
        )
        on = values(local_disk_devices=TWO)
        self.assertTrue(on["_local_tmp_on_disks"])
        self.assertEqual(on["local_tmp_items"],
                         ["mount:/var/lib/local-tmp", "mount:/tmp", "mount:/var/tmp", *self.DROPINS])  # fmt: skip

    def test_each_drop_in_is_its_binds_unit(self):
        v = values({"local_tmp": "present", "login_private_dirs": "present"}, local_disk_devices=TWO)
        self.assertEqual(
            v["_local_tmp_dropins"][2], "/etc/systemd/system/tmp\\x2dinst.mount.d/50-deepops-local-tmp.conf"
        )
        drop = task("Mount each directory only while the filesystem holds it", TMP)
        self.assertEqual(render(drop["loop"], v)[3][0]["path"], "/var/tmp-inst")
        self.assertEqual(render(drop["loop"], values()), [], "none on a host that names no disk")

    def test_each_condition_is_a_line_of_its_own(self):
        # systemd reads one condition per line: written joined with an escape that YAML
        # left as two characters, both became one path that never exists, and every
        # node booted with its binds skipped.
        v = values({"local_tmp": "present"}, local_disk_devices=TWO)
        drop = task("Mount each directory only while the filesystem holds it", TMP)
        v["item"] = render(drop["loop"], v)[0]
        unit = render(drop["systemd_dropin"]["content"], v).split("[Unit]\n", 1)[1]
        self.assertEqual(
            unit.splitlines(),
            [
                "ConditionPathIsMountPoint=/var/lib/local-tmp",
                "ConditionPathIsDirectory=/var/lib/local-tmp/tmp",
                "ConditionPathExists=!/run/deepops-local-tmp-waits",
            ],
        )

    def test_the_mark_and_the_labels_come_before_the_binds(self):
        """A service with PrivateTmp= pulled /var/tmp in over the live one before the reboot,
        and on unlabelled directories systemd could make it no private one: hostnamed did not
        start on a login host of Rocky Linux 10."""
        names = [t["name"] for t in TMP]
        bind = names.index("Bind the directories into place from the next boot")
        for name in ("Label them so now", "Keep the binds for the next boot"):
            self.assertLess(names.index(name), bind, name)
        mark = task("Keep the binds for the next boot", TMP)
        moving = {"_local_tmp_moving": ["/tmp"], "deepops_containerized": False}
        self.assertTrue(condition(mark["when"], moving))
        self.assertFalse(
            condition(mark["when"], {**moving, "_local_tmp_moving": []}), "a boot has moved them"
        )
        rule = task("Have SELinux label them as the directories they are bound to", TMP)
        self.assertEqual(rule["sefcontext"]["substitute"], "{{ item.path }}")

    def test_the_limit_is_set_once_the_filesystem_is_mounted(self):
        """Its unit is skipped where the filesystem is not mounted: set before the mount, it held
        only from the next run or boot."""
        names = [t["name"] for t in TMP]
        limit = names.index("Set the limit at every boot, and now when it changed")
        self.assertGreater(limit, names.index("Mount the filesystem"))
        unit = (ROOT / "roles/local_tmp/templates/local-tmp-limits.service.j2").read_text()
        self.assertIn("ConditionPathIsMountPoint={{ _local_tmp.root }}", unit)

    def test_the_directories_move_at_the_next_boot(self):
        binds = task("Bind the directories into place from the next boot", TMP)
        self.assertFalse(binds["vars"]["maintenance_mount_now"])
        self.assertEqual(binds["loop"], "{{ _local_tmp_mounts[1:] }}")
        block = next(t for t in load("roles/local_tmp/tasks/present.yml") if "block" in t)
        v = values(local_disk_devices=TWO)
        v["local_tmp_live"] = {"results": [{"item": {"path": "/tmp"}, "stdout": ""},
                                           {"item": {"path": "/var/tmp"}, "stdout": "local-tmp"}]}  # fmt: skip
        self.assertEqual(render(block["vars"]["_local_tmp_moving"], v), ["/tmp"])


if __name__ == "__main__":
    unittest.main()
