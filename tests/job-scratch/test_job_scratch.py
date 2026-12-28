"""roles/job_scratch's decisions, evaluated as the tasks state them against made-up
readings of a host: the image's size (job_scratch_size at most, what the filesystem
has room for beyond the reserve, never less than the image has), when it may be
created or grown, when the first mount must wait for the node's jobs to end, and on
a node's own disks (roles/local_disk, tested in tests/local-disk) which entry mounts
them and what a node image gets. No host is contacted."""

import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import bounds  # noqa: E402
import host_guard  # noqa: E402
from ansible_yaml import ROOT, condition, load, render, role_defaults, same_name  # noqa: E402


def flat(tasks):
    for item in tasks:
        yield item
        yield from flat(item.get("block", []))


COMMON = load("roles/job_scratch/tasks/present.yml")
TASKS = [*flat(COMMON), *flat(load("roles/job_scratch/tasks/present-image.yml"))]
DEFAULTS = role_defaults("job_scratch")
# The shared role's vars first (local_disk_uses), then the role's own over them.
VARS = {**load("roles/local_disk/vars/main.yml"), **load("roles/job_scratch/vars/main.yml")}
VARS.pop("local_disk_claims")  # reads deepops_components, which these readings leave out
VARS.pop("_local_disk_array")  # reads local_disk_use, set by the including task
GIB = 1024**3
TB2 = 2 * 1000**4  # a "2 TB" disk


def task(name, tasks=TASKS):
    found = [t for t in tasks if same_name(t.get("name"), name)]
    assert len(found) == 1, name
    return found[0]


def reading(
    size=TB2,
    avail=TB2 - 30 * GIB,
    image=0,
    mounted="- -",
    occupied="",
    fstype="ext4",
    held=None,
    space=None,
    **settings,
):
    """The decisions for a host whose filesystem, image and job directories read so."""
    values = {
        **DEFAULTS,
        "deepops_image_build": False,
        **settings,
        "job_scratch_host_fs": {"stdout": f"{size} {avail}"},
        "job_scratch_found": {
            "stdout_lines": [
                str(image),
                str((image if held is None else held) if mounted != "- -" else 0),
                str(image if space is None else space),
            ]
        },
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
        for bad in (
            {"job_scratch_size": "90%"},  # with the 15% reserve, over 100%
            {"job_scratch_size": "70"},
            {"job_scratch_size": "0%"},
            {"job_scratch_reserve": "15"},
            {"job_scratch_file": "/var/spool/slurmd-private/scratch.img"},
            {"slurm_job_private_dirs": []},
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

    def test_a_filesystem_smaller_than_its_image_is_grown(self):
        """A run cut short between the two steps, or one on a host that had it unmounted, left
        the image grown and its filesystem as it was; no later run looked."""
        image = TB2 * 70 // 100 // GIB * GIB
        host = {"image": image, "avail": TB2 - image - 30 * GIB, "mounted": "/dev/loop3 xfs"}
        self.assertTrue(runs("Grow the image and its filesystem", reading(**host, held=image - 100 * GIB)))
        self.assertFalse(
            runs("Grow the image and its filesystem", reading(**host, held=image - 16 * 1024**2))
        )

    def test_an_image_a_trim_made_holes_in_is_filled_again_where_there_is_room(self):
        """The weekly fstrim.timer gave an image's free space back to the root filesystem."""
        grow, lost = "Grow the image and its filesystem", "Say what of its space the image has lost"
        image = TB2 * 70 // 100 // GIB * GIB
        host = {"image": image, "mounted": "/dev/loop3 xfs"}
        whole = reading(**host, avail=TB2 - image - 30 * GIB)
        hollow = reading(**host, space=GIB, avail=TB2 - 31 * GIB)
        self.assertEqual([runs(grow, whole), runs(lost, whole)], [False, False])
        self.assertEqual([runs(grow, hollow), runs(lost, hollow)], [True, False])
        self.assertEqual(int(hollow["_job_scratch"]["wanted"]), image)
        # The root filesystem took the space meanwhile: it is said, the reserve not eaten.
        taken = reading(**host, space=GIB, avail=image // 2)
        self.assertEqual([runs(grow, taken), runs(lost, taken)], [False, True])
        self.assertIn("free ", render(task(lost)["warn"]["msg"], taken))

    def test_the_image_is_mounted_so_that_no_trim_reaches_it(self):
        self.assertIn("X-fstrim.notrim", reading()["_job_scratch_entry"]["mntops"].split(","))

    def script(self, name, folder, stubs=None):
        """The task's shell command, STUBS standing in for the commands they name."""
        argv = next(v["argv"] for v in task(name).values() if isinstance(v, dict) and "argv" in v)[:3]
        for command, body in (stubs or {}).items():
            path = Path(folder, command)
            path.write_text("#!/bin/sh\n" + body + "\n")
            path.chmod(0o755)
        path = f"{folder}:{os.environ['PATH']}:/usr/sbin:/sbin"
        return lambda *args: subprocess.run(
            [*argv, "x", *args], env={**os.environ, "PATH": path}, capture_output=True, text=True, check=False
        )

    def test_an_image_has_its_name_once_it_holds_a_filesystem(self):
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder, "scratch.img")
            cut = self.script("Create the image", folder, {"mkfs.xfs": "exit 1"})
            self.assertNotEqual(cut(str(image), str(1 << 20)).returncode, 0)
            self.assertFalse(image.exists())
            whole = self.script("Create the image", folder, {"mkfs.xfs": "exit 0"})
            done = whole(str(image), str(1 << 20))
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            self.assertEqual(image.stat().st_size, 1 << 20)
            self.assertEqual([p.name for p in Path(folder).glob("scratch*")], ["scratch.img"])

    def test_the_sizes_read(self):
        lines = (
            "meta-data=/dev/loop3 isize=512 agcount=4, agsize=65536 blks",
            "data     =            bsize=4096   blocks=262144, imaxpct=25",
            "log      =internal log bsize=4096   blocks=16384, version=2",
        )
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder, "scratch.img")
            info = "printf '%s\\n' " + " ".join(f"'{line}'" for line in lines)
            read = self.script("Read the image's size", folder, {"xfs_info": info})
            self.assertEqual(read(str(image), "-", "/x").stdout.split(), ["0", "0", "0"])
            image.write_bytes(b"x" * 10)
            os.truncate(image, 10 * 1024**2)  # the rest of it a hole
            size, filesystem, space = map(int, read(str(image), "/dev/loop3", "/x").stdout.split())
            self.assertEqual((size, filesystem), (10 * 1024**2, GIB))
            self.assertLess(space, 1024**2, "the space it holds, not its size")
            self.assertEqual(read(str(image), "-", "/x").stdout.split()[1], "0")

    @unittest.skipUnless(shutil.which("mkfs.xfs", path=os.environ["PATH"] + ":/usr/sbin"), "no mkfs.xfs")
    def test_a_real_filesystem_reads_as_large_as_its_image(self):
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder, "scratch.img")
            made = self.script("Create the image", folder)(str(image), str(GIB))
            self.assertEqual((made.returncode, made.stderr), (0, ""))
            read = self.script("Read the image's size", folder)
            self.assertEqual(read(str(image), "/dev/loop3", str(image)).stdout.split()[:2], [str(GIB)] * 2)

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
            reading(local_disk_devices=["/dev/disk/by-id/x"], fstype="tmpfs")["_job_scratch_kind"], "disks"
        )
        self.assertEqual(reading(deepops_image_build=True)["_job_scratch_kind"], "none")
        for fstype in ("tmpfs", "rootfs", "ramfs"):
            values = reading(fstype=fstype)
            self.assertEqual(values["_job_scratch_kind"], "none", fstype)
            self.assertFalse(runs("Make the filesystem on the host's own disks", values, COMMON))
            self.assertFalse(runs("Make the filesystem in an image file", values, COMMON))
            self.assertFalse(runs("Mount it at the job directories", values))
            self.assertFalse(
                runs("Check the job directories are on it", {**values, "ansible_check_mode": False})
            )
            self.assertTrue(runs("Say a host in memory without disks keeps its job directories", values))


class OwnDisks(unittest.TestCase):
    """local_disk_devices: the filesystem on the node's own disks (roles/local_disk), by
    its label."""

    TWO = ["/dev/nvme0n1", "/dev/nvme1n1"]

    def disks(self, devices, **settings):
        return reading(local_disk_devices=devices, **settings)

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

    def test_the_entry_is_the_one_a_booted_node_had(self):
        # The mount nodes already have: a changed entry would wait for a reboot.
        self.assertEqual(
            self.disks(self.TWO)["_job_scratch_entry"]["mntops"],
            "noatime,nodev,nosuid,prjquota,nofail,x-systemd.device-timeout=60s",
        )

    def test_the_way_follows_the_setting(self):
        on_disks = "Make the filesystem on the host's own disks"
        in_file = "Make the filesystem in an image file"
        self.assertTrue(runs(on_disks, self.disks(self.TWO), COMMON))
        self.assertFalse(runs(in_file, self.disks(self.TWO), COMMON))
        self.assertEqual(render(task(on_disks, COMMON)["vars"]["local_disk_use"], {}), "job_scratch")
        self.assertTrue(runs(in_file, reading(), COMMON))
        self.assertFalse(runs(on_disks, reading(), COMMON))

    def test_a_node_image_gets_the_tools_and_the_ordering_alone(self):
        for values in (reading(deepops_image_build=True), self.disks(self.TWO, deepops_image_build=True)):
            self.assertTrue(holds("Check the request", values))
            self.assertFalse(runs("Make the filesystem on the host's own disks", values, COMMON))
            self.assertFalse(runs("Read what is mounted at the job directories", values))
            self.assertFalse(
                runs("Mount it at the job directories", values), "a node's mount is its own (roles/warewulf)"
            )
            self.assertNotIn("mount:" + DEFAULTS["slurm_job_private_base"], values["job_scratch_items"])
        self.assertEqual(
            task("Install the tools the filesystem is made with")["include_role"]["tasks_from"], "tools"
        )


class SlurmdAfterTheMount(unittest.TestCase):
    """slurmd measures the filesystem only as it starts: one older than the mount restarts,
    whichever run mounted it. It restarted only in the run that did, so one that stopped in
    between left a node the controller drained (Low TmpDisk)."""

    def said(self, mounted, began, active=True):
        with tempfile.TemporaryDirectory() as tmp:
            for name, body in {
                "systemctl": f"""case "$*" in
  is-active*) exit {0 if active else 3} ;;
  *slurmd.service) echo {began} ;;
  *var-spool.mount) echo {mounted} ;;
esac""",
                "systemd-escape": 'echo "var-spool.mount"',
            }.items():
                Path(tmp, name).write_text(f"#!/bin/sh\n{body}\n")
                Path(tmp, name).chmod(0o755)
            env = {"PATH": f"{tmp}:{host_guard.path('/usr/bin:/bin')}"}
            argv = ["sh", "-c", VARS["_job_scratch_slurmd_older"], "sh", "/var/spool"]
            done = subprocess.run(
                argv, env=env, capture_output=True, text=True, timeout=bounds.CHILD, check=True
            )
            return done.stdout.strip()

    def test_which_slurmd_measures_again(self):
        self.assertEqual(self.said(mounted=900, began=100), "older")
        self.assertEqual(self.said(mounted=100, began=900), "runs")
        self.assertEqual(self.said(mounted=0, began=900), "runs", "nothing is mounted yet")
        self.assertEqual(self.said(mounted=900, began=100, active=False), "")

    def test_a_preview_says_the_restart_the_first_mount_brings(self):
        when = task("Let slurmd measure the new filesystem")["when"]
        for stdout, check, source, restarts in (
            ("older", False, "/dev/loop3", True),
            ("runs", False, "/dev/loop3", False),
            ("runs", True, "-", True),
            ("runs", True, "/dev/loop3", False),
            ("", True, "-", False),
        ):
            values = {"job_scratch_slurmd": {"stdout": stdout}, "ansible_check_mode": check,
                      "_job_scratch_mount": {"source": source}}  # fmt: skip
            self.assertEqual(condition(when, values), restarts, (stdout, check, source))


class DirectIO(unittest.TestCase):
    """The loop device passes the page cache by: at the deploy and at every boot, one script."""

    def run_it(self, argv, dio, can=True):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp, "dio")
            state.write_text(dio)
            tools = {
                "findmnt": "echo /dev/loop3",
                "losetup": f'case "$1" in --noheadings) echo " $(cat {state})";; '
                f"--direct-io=on) [ $2 = /dev/loop3 ] && {'echo 1 >' + str(state) if can else 'false'};; esac",
            }
            for name, body in tools.items():
                Path(tmp, name).write_text(f"#!/bin/sh\n{body}\n")
                Path(tmp, name).chmod(0o755)
            env = {"PATH": f"{tmp}:{host_guard.path('/usr/bin:/bin')}"}
            done = subprocess.run(
                argv, env=env, capture_output=True, text=True, timeout=bounds.CHILD, check=True
            )
            return done.stdout.strip(), state.read_text().strip()

    def test_it_is_turned_on_once(self):
        argv = ["sh", "-c", VARS["_job_scratch_direct_io"], "sh", "/var/spool"]
        self.assertEqual(self.run_it(argv, "0"), ("set", "1"))
        self.assertEqual(self.run_it(argv, "1"), ("direct", "1"))
        self.assertEqual(self.run_it(argv, "0", can=False), ("refused", "0"))

    def test_the_boot_runs_the_same_script(self):
        template = Path(ROOT, "roles/job_scratch/templates/job-scratch.conf.j2")
        unit = {
            kind: render(
                template.read_text(),
                {
                    **DEFAULTS,
                    **VARS,
                    "ansible_managed": "",
                    "_job_scratch_kind": kind,
                    "slurm_job_private_base": "/var/spool",
                },
            )
            for kind in ("image", "disks", "none")
        }
        self.assertNotIn("ExecStartPre", unit["disks"] + unit["none"])
        line = next(x for x in unit["image"].splitlines() if x.startswith("ExecStartPre=-"))
        script = shlex.split(line.removeprefix("ExecStartPre=-").replace("$$", "$"))
        self.assertEqual(script[2], VARS["_job_scratch_direct_io"].strip())
        self.assertEqual(self.run_it(["sh", *script[1:]], "0"), ("set", "1"))


if __name__ == "__main__":
    unittest.main()
