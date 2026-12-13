"""roles/job_scratch's decisions, evaluated as the tasks state them against made-up
readings of a host: the image's size (job_scratch_size at most, what the filesystem
has room for beyond the reserve, never less than the image has), when it may be
created or grown, when the first mount must wait for the node's jobs to end, and on
a node's own disks, which disks it formats, how, and what a node image gets. No host
is contacted."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import condition, load, render, role_defaults, same_name  # noqa: E402


def flat(tasks):
    for item in tasks:
        yield item
        yield from flat(item.get("block", []))


COMMON = load("roles/job_scratch/tasks/present.yml")
TASKS = [*flat(COMMON), *flat(load("roles/job_scratch/tasks/present-image.yml"))]
DISKS = [*flat(load("roles/job_scratch/tasks/present-disks.yml"))]
DEFAULTS = role_defaults("job_scratch")
# The shared role's vars first (job_scratch_disk_mount), then the role's own over them.
VARS = {**load("roles/job_scratch_defaults/vars/main.yml"), **load("roles/job_scratch/vars/main.yml")}
GIB = 1024**3
TB2 = 2 * 1000**4  # a "2 TB" disk


def task(name, tasks=TASKS):
    found = [t for t in tasks if same_name(t.get("name"), name)]
    assert len(found) == 1, name
    return found[0]


def reading(size=TB2, avail=TB2 - 30 * GIB, image=0, mounted="- -", occupied="", fstype="ext4", **settings):
    """The decisions for a host whose filesystem, image and job directories read so."""
    values = {
        **DEFAULTS,
        "deepops_image_build": False,
        **settings,
        "job_scratch_host_fs": {"stdout": f"{size} {avail}"},
        "job_scratch_found": {"stdout_lines": [str(image)]},
        "job_scratch_mount_found": {"stdout_lines": [mounted] + ([occupied] if occupied else [])},
        # The kernel's mounts as roles/facts gives them: the image file's directory is on
        # the root filesystem.
        "ansible_facts": {"mount_points": {"/": {"fstype": fstype}, "/sw": {"fstype": "nfs"}}},
    }
    for key, value in VARS.items():  # in order: each may use the ones before it
        values[key] = render(value, values)
    note = task("Note what is mounted there")
    values.update(render(note["vars"], values))
    values["_job_scratch_mount"] = render(note["set_fact"]["_job_scratch_mount"], values)
    values["_job_scratch_kind"] = render(note["set_fact"]["_job_scratch_kind"], values)
    work = task("Work out the image's size")
    values.update(render(work["vars"], values))
    values["_job_scratch"] = render(work["set_fact"]["_job_scratch"], values)
    values["_job_scratch"] = render(
        task("Size the image within the space it can get")["set_fact"]["_job_scratch"], values
    )
    return values


def holds(name, values, tasks=TASKS):
    found = task(name, tasks)
    return condition(found["assert"]["that"], {**values, **render(found.get("vars", {}), values)})


def runs(name, values, tasks=TASKS):
    return condition(task(name, tasks)["when"], values)


class Size(unittest.TestCase):
    def test_a_percentage_of_the_filesystem_in_whole_gib(self):
        wanted = int(reading()["_job_scratch"]["wanted"])
        self.assertEqual(wanted, TB2 * 70 // 100 // GIB * GIB)

    def test_an_absolute_size(self):
        self.assertEqual(int(reading(job_scratch_size="1200G")["_job_scratch"]["wanted"]), 1200 * GIB)
        self.assertEqual(int(reading(job_scratch_size="1T")["_job_scratch"]["wanted"]), 1024 * GIB)

    def test_the_request_is_checked(self):
        for good in ({}, {"job_scratch_size": "85%"}, {"job_scratch_size": "900G"}):
            self.assertTrue(holds("Check the request", reading(**good)), good)
        disks = reading(job_scratch_devices=["/dev/nvme0n1", "/dev/disk/by-id/nvme-x"])
        self.assertTrue(holds("Check the request", disks))
        for bad in (
            {"job_scratch_size": "90%"},  # with the 15% reserve, over 100%
            {"job_scratch_size": "70"},
            {"job_scratch_size": "0%"},
            {"job_scratch_reserve": "15"},
            {"job_scratch_file": "/var/spool/slurmd-private/scratch.img"},
            {"slurm_job_private_dirs": []},
            {"job_scratch_devices": "/dev/nvme0n1"},
            {"job_scratch_devices": ["nvme0n1"]},
            {"job_scratch_devices": ["/dev/nvme0n1 /dev/nvme1n1"]},
        ):
            self.assertFalse(holds("Check the request", reading(**bad)), bad)


GROWS = "Check the image only grows"
SPACE = "Check the filesystem has room for an image"


def fits(values):
    return holds(GROWS, values) and holds(SPACE, values)


class CreateAndGrow(unittest.TestCase):
    def test_a_new_image_is_created_where_it_fits(self):
        values = reading()
        self.assertTrue(fits(values))
        self.assertTrue(runs("Create the image", values))
        self.assertFalse(runs("Grow the image and its filesystem", values))

    def test_a_fuller_disk_gets_a_smaller_image_never_the_reserve(self):
        # A disk already a quarter used: the image takes what is free beyond the reserve.
        values = reading(avail=TB2 * 3 // 4)
        self.assertTrue(fits(values))
        wanted = int(values["_job_scratch"]["wanted"])
        self.assertLess(wanted, TB2 * 70 // 100)
        self.assertLessEqual(wanted, TB2 * 3 // 4 - TB2 * 15 // 100)
        self.assertGreater(wanted, TB2 * 3 // 4 - TB2 * 15 // 100 - GIB)

    def test_a_disk_with_no_room_beyond_the_reserve_refuses(self):
        values = reading(avail=TB2 * 10 // 100)
        self.assertTrue(holds(GROWS, values))
        self.assertFalse(holds(SPACE, values))

    def test_a_larger_size_grows_it(self):
        values = reading(image=1000 * GIB, avail=TB2 - 1030 * GIB, mounted="/dev/loop3 xfs")
        self.assertTrue(fits(values))
        self.assertFalse(runs("Create the image", values))
        self.assertTrue(runs("Grow the image and its filesystem", values))

    def test_the_same_size_does_nothing(self):
        image = TB2 * 70 // 100 // GIB * GIB
        values = reading(image=image, avail=TB2 - image - 30 * GIB, mounted="/dev/loop3 xfs")
        self.assertTrue(fits(values))
        self.assertFalse(runs("Create the image", values))
        self.assertFalse(runs("Grow the image and its filesystem", values))

    def test_never_shrinks(self):
        values = reading(image=1800 * GIB, mounted="/dev/loop3 xfs")
        self.assertFalse(holds(GROWS, values))
        self.assertTrue(holds(SPACE, values), "shrinking needs no space: only the growth check refuses")

    def test_an_image_larger_than_the_room_is_kept_as_it_is(self):
        # The root filesystem filled up after the image was made: nothing grows, nothing shrinks.
        values = reading(image=1300 * GIB, avail=50 * GIB, mounted="/dev/loop3 xfs")
        self.assertTrue(fits(values))
        self.assertEqual(int(values["_job_scratch"]["wanted"]), 1300 * GIB)
        self.assertFalse(runs("Grow the image and its filesystem", values))


class FirstMount(unittest.TestCase):
    CHECK = "Check no job uses the directories the filesystem will be mounted on"

    def test_an_idle_node_is_mounted(self):
        self.assertTrue(holds(self.CHECK, reading()))

    def test_running_jobs_stop_the_first_mount(self):
        self.assertFalse(holds(self.CHECK, reading(occupied="/var/spool/slurmd-private/4242")))

    def test_once_mounted_jobs_are_expected(self):
        values = reading(
            image=1300 * GIB, mounted="/dev/loop3 xfs", occupied="/var/spool/slurmd-private/4242"
        )
        self.assertTrue(holds(self.CHECK, values))


class InMemory(unittest.TestCase):
    """A host whose root filesystem is memory and that names no disks gets no filesystem:
    an image file would take its memory. Its job directories stay as they are."""

    def test_the_filesystem_comes_from_the_disks_an_image_file_or_nowhere(self):
        self.assertEqual(reading()["_job_scratch_kind"], "image")
        self.assertEqual(
            reading(job_scratch_devices=["/dev/disk/by-id/x"], fstype="tmpfs")["_job_scratch_kind"], "disks"
        )
        self.assertEqual(reading(deepops_image_build=True)["_job_scratch_kind"], "none")
        for fstype in ("tmpfs", "rootfs", "ramfs"):
            values = reading(fstype=fstype)
            self.assertEqual(values["_job_scratch_kind"], "none", fstype)
            self.assertFalse(runs("Make the filesystem", values, COMMON))
            self.assertFalse(runs("Mount it at the job directories", values))
            self.assertFalse(
                runs("Check the job directories are on it", {**values, "ansible_check_mode": False})
            )
            self.assertTrue(runs("Say a host in memory without disks keeps its job directories", values))


class OwnDisks(unittest.TestCase):
    """job_scratch_devices: the filesystem on the node's own empty disks, by its label."""

    TWO = ["/dev/nvme0n1", "/dev/nvme1n1"]

    def disks(self, devices, labelled=2, said=("empty", "empty"), **settings):
        values = reading(job_scratch_devices=devices, **settings)
        values["job_scratch_labelled"] = {"rc": labelled}
        values["job_scratch_disks"] = {"results": [{"stdout": s} for s in said[: len(devices)]]}
        return values

    def test_the_mount_names_the_label_and_never_waits_for_ever(self):
        mount = self.disks(self.TWO)["_job_scratch_entry"]
        self.assertEqual(mount["spec"], "LABEL=job-scratch")
        self.assertEqual(mount["file"], DEFAULTS["slurm_job_private_base"])
        opts = mount["mntops"].split(",")
        self.assertIn("nofail", opts)
        self.assertIn("prjquota", opts)
        self.assertNotIn("loop", opts)
        self.assertTrue(any(o.startswith("x-systemd.device-timeout=") for o in opts))
        self.assertNotIn("file:" + DEFAULTS["job_scratch_file"], self.disks(self.TWO)["job_scratch_items"])
        image = reading()
        self.assertEqual(image["_job_scratch_entry"]["spec"], image["job_scratch_file"])
        self.assertIn("loop", image["_job_scratch_entry"]["mntops"].split(","))
        self.assertIn("file:" + image["job_scratch_file"], image["job_scratch_items"])

    def test_the_way_follows_the_setting(self):
        make = task("Make the filesystem", COMMON)
        self.assertEqual(render(make["include_tasks"], self.disks(self.TWO)), "present-disks.yml")
        self.assertEqual(render(make["include_tasks"], reading()), "present-image.yml")
        self.assertFalse(condition(make["when"], reading(fstype="tmpfs")))

    def test_only_empty_whole_disks_are_formatted(self):
        check = "Check every disk is empty"
        self.assertTrue(holds(check, self.disks(self.TWO), DISKS))
        for said in (("empty", "/dev/nvme1n1: holds xfs"), ("/dev/nvme0n1: holds partitions", "empty"),
                     ("/dev/nvme0n1: unreadable", "empty"), ("/dev/nvme0n1: not a whole disk", "empty")):  # fmt: skip
            self.assertFalse(holds(check, self.disks(self.TWO, said=said), DISKS), said)

    def test_a_labelled_filesystem_is_taken_as_it_is(self):
        block = next(t for t in DISKS if same_name(t.get("name"), "Make the filesystem on the disks"))
        self.assertFalse(condition(block["when"], self.disks(self.TWO, labelled=0)))
        self.assertTrue(condition(block["when"], self.disks(self.TWO, labelled=2)))

    def test_several_disks_are_striped_one_is_not(self):
        stripe = "Stripe the disks into one"
        self.assertTrue(runs(stripe, self.disks(self.TWO), DISKS))
        self.assertFalse(runs(stripe, self.disks(self.TWO[:1]), DISKS))
        argv = render(task(stripe, DISKS)["change_command"]["argv"], self.disks(self.TWO))
        self.assertIn("--level=0", argv)
        self.assertEqual(argv[-2:], self.TWO)
        mkfs = render(task("Make the filesystem", DISKS)["change_command"]["argv"], self.disks(self.TWO))
        self.assertEqual(mkfs[-2:], ["job-scratch", "/dev/md/job-scratch"])
        one = render(task("Make the filesystem", DISKS)["change_command"]["argv"], self.disks(self.TWO[:1]))
        self.assertEqual(one[-1], "/dev/nvme0n1")

    def test_a_node_image_gets_the_tools_and_the_ordering_alone(self):
        for values in (reading(deepops_image_build=True), self.disks(self.TWO, deepops_image_build=True)):
            self.assertTrue(holds("Check the request", values))
            self.assertFalse(runs("Make the filesystem", values, COMMON))
            self.assertFalse(runs("Read what is mounted at the job directories", values))
            self.assertFalse(
                runs("Mount it at the job directories", values), "a node's mount is its own (roles/warewulf)"
            )
            self.assertNotIn("mount:" + DEFAULTS["slurm_job_private_base"], values["job_scratch_items"])
            tools = render(
                task("Install the XFS tools, and mdadm for several disks")["repo_package"]["name"], values
            )
            self.assertIn("mdadm", tools, "the arrays of the image's nodes are assembled at boot")
        self.assertNotIn(
            "mdadm",
            render(
                task("Install the XFS tools, and mdadm for several disks")["repo_package"]["name"], reading()
            ),
        )


if __name__ == "__main__":
    unittest.main()
