"""roles/maintenance's upgrade and reboot of a host that serves the cluster: the ready
step (refuse a host not fit for it), the stateful databases backed up, stopped and
started again around the upgrade, and the proof after a reboot done by hand (booted).

The filters are tested directly; each task file is also run by Ansible on localhost
(unrecorded, as the account running the test, never as root): ready.yml as it is, the
stateful steps under --check with apt-get and systemctl replaced by stand-ins, booted.yml
on notes made for it against this host's own systemd."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import tracked  # noqa: E402


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


raid = _load("raid", "plugins/filter/raid.py")
kernel = _load("kernel", "plugins/filter/kernel.py")
maintenance = _load("maintenance_filters", "plugins/filter/maintenance.py")

MDSTAT_OK = """Personalities : [raid1] [raid6] [raid5] [raid4]
md0 : active raid1 sdb1[1] sda1[0]
      1046528 blocks super 1.2 [2/2] [UU]

md1 : active raid5 sdc[0] sdd[1] sde[2]
      2097152 blocks super 1.2 level 5, 512k chunk, algorithm 2 [3/3] [UUU]
      [==>..................]  check = 12.6% (132352/1048576) finish=0.1min speed=33088K/sec

unused devices: <none>
"""
MDSTAT_BAD = """Personalities : [raid1]
md0 : active raid1 sdb1[1] sda1[0](F)
      1046528 blocks super 1.2 [2/1] [U_]

md1 : active raid1 sdd1[2] sdc1[0]
      1046528 blocks super 1.2 [2/1] [U_]
      [=>...................]  recovery =  8.1% (85120/1046528) finish=0.5min speed=28373K/sec

md2 : active raid1 sdf1[1] sde1[0]
      1046528 blocks super 1.2 [2/2] [UU]
        resync=DELAYED

md3 : inactive sdg1[0](S)
      1046528 blocks super 1.2

unused devices: <none>
"""

SIMULATION = textwrap.dedent("""\
    Inst mariadb-server [1:10.11.14-0ubuntu0.24.04.1] (1:10.11.15-0ubuntu0.24.04.1 Ubuntu:24.04/noble-updates [amd64])
    Inst mariadb-common [1:10.11.14-0ubuntu0.24.04.1] (1:10.11.15-0ubuntu0.24.04.1 Ubuntu:24.04/noble-updates [all])
    Inst slapd-contrib (2.6.10 Ubuntu:24.04/noble-updates [amd64])
    Inst linux-image-generic [6.8.0-151.151] (6.8.0-155.155 Ubuntu:24.04/noble-updates [amd64])
    Conf mariadb-server (1:10.11.15-0ubuntu0.24.04.1 Ubuntu:24.04/noble-updates [amd64])
    """)
STATEFUL = {
    "mariadb-*": {
        "units": ["slurmdbd.service", "mariadb.service"],
        "backups": ["slurm-backup@backup.service"],
    },
    "slapd*": {"units": ["slapd.service"], "backups": ["slapd-backup.service"]},
}


def flat(text):
    """TEXT with its line breaks and indents as single spaces: Ansible wraps long messages."""
    return " ".join(text.split())


def prom(lines):
    return "".join(line + "\n" for line in lines)


class Mdstat(unittest.TestCase):
    def test_healthy_arrays_and_a_scrub_are_fit(self):
        self.assertEqual(raid.mdstat_problems(MDSTAT_OK), [])

    def test_no_md_driver_is_fit(self):
        self.assertEqual(raid.mdstat_problems(""), [])

    def test_degraded_rebuilding_delayed_and_inactive_are_named(self):
        got = raid.mdstat_problems(MDSTAT_BAD)
        self.assertIn("md0 is degraded [U_]", got)
        self.assertIn("md1 is degraded [U_]", got)
        self.assertTrue(any(p.startswith("md1 runs a recovery") for p in got), got)
        self.assertTrue(any(p.startswith("md2 runs a resync") for p in got), got)
        self.assertIn("md3 is inactive", got)
        self.assertEqual(len(got), 5, got)


class RaidMetrics(unittest.TestCase):
    NOW = 1_800_000_000

    def fit(self, *extra, measured=None):
        return prom([
            'raid_controller_optimal{controller="0"} 1',
            'raid_vd_optimal{controller="0",vd="0"} 1',
            'raid_pd_failed{controller="0",slot="250:0"} 0',
            'raid_pd_rebuilding{controller="0",slot="250:0"} 0',
            'raid_cache_protected{controller="0"} 0',
            'raid_vd_operation_active{controller="0",vd="0",operation="cc"} 1',
            f"raid_metrics_last_success_timestamp_seconds{{}} {self.NOW - 60 if measured is None else measured}",
            *extra,
        ])  # fmt: skip

    def test_an_optimal_controller_is_fit_without_cache_protection_and_during_a_check(self):
        self.assertEqual(raid.raid_metrics_problems(self.fit(), self.NOW, 3600), [])

    def test_a_stale_or_missing_reading_is_not_trusted(self):
        self.assertEqual(
            raid.raid_metrics_problems(self.fit(measured=self.NOW - 7200), self.NOW, 3600),
            ["the controller was last read 7200 s ago (more than 3600 s)"],
        )
        got = raid.raid_metrics_problems('raid_controller_optimal{controller="0"} 1\n', self.NOW, 3600)
        self.assertEqual(len(got), 1)
        self.assertIn("missing", got[0])

    def test_each_fault_is_named(self):
        text = self.fit(
            'raid_controller_optimal{controller="1"} 0',
            'raid_vd_optimal{controller="0",vd="2"} 0',
            'raid_pd_failed{controller="0",slot="250:4"} 1',
            'raid_pd_rebuilding{controller="0",slot="250:5"} 1',
            'raid_metrics_part_unread{controller="0",part="/vall show cc"} 1',
        )
        self.assertEqual(sorted(raid.raid_metrics_problems(text, self.NOW, 3600)), sorted([
            "controller 1 is not optimal",
            "controller 0 virtual drive 2 is not optimal",
            "controller 0 drive 250:4 has failed",
            "controller 0 drive 250:5 is rebuilding",
            "controller 0: storcli's /vall show cc was not understood, so its state is unknown",
        ]))  # fmt: skip


class KernelDefault(unittest.TestCase):
    def test_the_newest_by_version_not_by_text(self):
        paths = [
            "/boot/vmlinuz-6.8.0-99-generic",
            "/boot/vmlinuz-6.8.0-155-generic",
            "/boot/vmlinuz-6.8.0-151-generic",
        ]
        self.assertEqual(kernel.kernel_default(paths), "6.8.0-155-generic")

    def test_rescue_images_and_other_files_are_not_kernels(self):
        paths = [
            "/boot/vmlinuz-0-rescue-0123",
            "/boot/vmlinuz-5.14.0-503.el9.x86_64",
            "/boot/vmlinuz",
            "/boot/vmlinuz.old",
        ]
        self.assertEqual(kernel.kernel_default(paths), "5.14.0-503.el9.x86_64")

    def test_a_node_image_boots_its_newest_as_warewulf_picks_it(self):
        paths = [
            "/lib/modules/5.14.0-611.5.1.el9_7.x86_64/vmlinuz",
            "/lib/modules/5.14.0-611.55.1.el9_7.x86_64/vmlinuz",
            "/lib/modules/5.14.0-611.55.1.el9_7.x86_64/vmlinuz",
            "/lib/modules/5.14.0-687.1.1.el9_8.x86_64+debug/vmlinuz",
            "/boot/vmlinuz-0-rescue-0123",
            "/usr/lib/modules/5.14.0-1.el9.x86_64/initramfs.img",
        ]
        self.assertEqual(kernel.kernel_default(paths), "5.14.0-611.55.1.el9_7.x86_64")

    def test_no_kernel_is_an_error(self):
        with self.assertRaises(ValueError):
            kernel.kernel_default(["/boot/initrd.img"])


class DkmsMissing(unittest.TestCase):
    IMAGE = "5.14.0-611.55.1.el9_7.x86_64"

    def test_the_newest_version_not_installed_for_the_kernel(self):
        lines = [
            "nvidia/620.70.06, 5.14.0-427.24.1.el9_4.x86_64, x86_64: installed",
            "nvidia/620.70.10: added",
        ]
        self.assertEqual(kernel.dkms_missing(lines, "nvidia", self.IMAGE), "620.70.10")

    def test_installed_for_the_kernel_or_held_not_at_all_is_nothing(self):
        self.assertEqual(
            kernel.dkms_missing([f"nvidia/620.70.10, {self.IMAGE}, x86_64: installed"], "nvidia", self.IMAGE),
            "",
        )
        self.assertEqual(kernel.dkms_missing([], "nvidia", self.IMAGE), "")
        self.assertEqual(kernel.dkms_missing(["nvidia-fs/2.20.5: added"], "nvidia", self.IMAGE), "")


class Stateful(unittest.TestCase):
    def test_upgrades_and_removals_count_new_installs_do_not(self):
        got = maintenance.maintenance_stateful_changed(STATEFUL, SIMULATION)
        self.assertEqual([g["glob"] for g in got], ["mariadb-*"])
        self.assertEqual(got[0]["packages"], ["mariadb-server", "mariadb-common"])
        removal = maintenance.maintenance_stateful_changed(STATEFUL, "Remv slapd [2.6.10]\n")
        self.assertEqual([g["glob"] for g in removal], ["slapd*"])
        self.assertEqual(
            maintenance.maintenance_stateful_changed(STATEFUL, "Inst jq [1] (2 x [amd64])\n"), []
        )

    def test_dnf_s_transaction_is_read_as_apt_s_simulation_is(self):
        results = [
            "Installed: MariaDB-server-12.3.4-1.el9.x86_64",
            "Removed: mariadb-server-3:10.5.29-3.el9.x86_64",
        ]
        got = maintenance.maintenance_stateful_changed(STATEFUL, results)
        self.assertEqual([(g["glob"], g["packages"]) for g in got], [("mariadb-*", ["mariadb-server"])])
        self.assertEqual(maintenance.maintenance_stateful_changed(STATEFUL, results[:1]), [], "a new install")

    def test_the_plan_backs_up_what_the_host_has_and_stops_what_runs(self):
        changed = maintenance.maintenance_stateful_changed(STATEFUL, SIMULATION + "Remv slapd [2.6.10]\n")
        states = {
            "slurm-backup@backup.service": ["loaded", "inactive"],
            "slapd-backup.service": ["not-found", "inactive"],
            "slurmdbd.service": ["loaded", "active"],
            "mariadb.service": ["loaded", "active"],
            "slapd.service": ["loaded", "failed"],
        }
        self.assertEqual(maintenance.maintenance_stateful_plan(changed, states), {
            "backups": ["slurm-backup@backup.service"],
            "stop": ["slurmdbd.service", "mariadb.service"],
            "unbacked": ["slapd*"],
        })  # fmt: skip

    def test_nothing_changed_is_nothing_to_do(self):
        self.assertEqual(
            maintenance.maintenance_stateful_plan([], {}), {"backups": [], "stop": [], "unbacked": []}
        )


APT_GET = """#!/bin/sh
# apt-get: the lists refresh, a simulation prints $SIM.
case " $* " in
  *" update "*) echo "Reading package lists..." ;;
  *" -s "*) echo "apt-get $*" >> "$CALLS"; cat "$SIM" ;;
  *) echo "unexpected apt-get $*" >&2; exit 2 ;;
esac
"""
SYSTEMCTL = """#!/bin/sh
# systemctl: `show --property=... --value -- UNITS` and `show UNIT` from $STATES (lines
# "unit load active"); every call is logged to $CALLS.
echo "systemctl $*" >> "$CALLS"
if [ "$1" = show ] && [ "$3" = --value ]; then
  shift 4
  for u; do
    line=$(grep "^$u " "$STATES") || line="$u not-found inactive"
    set -- $line; printf '%s\\n%s\\n\\n' "$2" "$3"
  done
  exit 0
fi
if [ "$1" = show ]; then
  u=$(echo "$*" | awk '{print $NF}')
  line=$(grep "^$u " "$STATES") || line="$u not-found inactive"
  set -- $line
  printf 'Id=%s\\nNames=%s\\nLoadState=%s\\nActiveState=%s\\nSubState=dead\\nUnitFileState=enabled\\nType=oneshot\\n' "$1" "$1" "$2" "$3"
fi
exit 0
"""


class Plays(unittest.TestCase):
    """The task files, run by Ansible."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def play(self, text, *args, check=False):
        play = self.dir / "play.yml"
        play.write_text(text)
        env = unrecorded.env(ANSIBLE_STDOUT_CALLBACK="default", ANSIBLE_LOCALHOST_WARNING="false",
                             ANSIBLE_INVENTORY_UNPARSED_WARNING="false")  # fmt: skip
        argv = [
            str(Path(sys.executable).parent / "ansible-playbook"),
            "-i",
            "localhost,",
            "-c",
            "local",
            str(play),
        ]
        argv += (["--check"] if check else []) + list(args)
        return subprocess.run(
            argv, cwd=ROOT, env=env, capture_output=True, text=True, timeout=unrecorded.TIMEOUT
        )

    def write(self, name, text, mode=0o644):
        path = self.dir / name
        path.write_text(text)
        path.chmod(mode)
        return path

    # ready.yml

    READY = textwrap.dedent("""\
        - hosts: localhost
          gather_facts: true
          tasks:
            - ansible.builtin.include_role:
                name: maintenance
                tasks_from: ready
        """)

    @unittest.skipUnless(
        Path("/run/systemd/system").is_dir() and shutil.which("dpkg"), "needs systemd and dpkg"
    )
    def test_ready_passes_a_fit_host_and_names_every_problem_of_an_unfit_one(self):
        now = int(time.time())
        fit = self.write("fit.prom", prom(['raid_vd_optimal{controller="0",vd="0"} 1',
                                           f"raid_metrics_last_success_timestamp_seconds{{}} {now}"]))  # fmt: skip
        unfit = self.write("unfit.prom", prom(['raid_pd_rebuilding{controller="0",slot="250:3"} 1',
                                               f"raid_metrics_last_success_timestamp_seconds{{}} {now - 7200}"]))  # fmt: skip
        idle = '{"maintenance_ready_busy_units": ["deepops-test-no-such.service"]}'
        done = self.play(
            self.READY, "-e", f"raid_metrics_textfile={fit}", "-e", idle, "-e", "maintenance_ready_free_gib=0"
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

        busy = (
            '{"maintenance_ready_busy_units": ["deepops-test-no-such.service", "systemd-journald.service"]}'
        )
        refused = self.play(
            self.READY,
            "-e",
            f"raid_metrics_textfile={unfit}",
            "-e",
            busy,
            "-e",
            "maintenance_ready_free_gib=0",
        )
        self.assertNotEqual(refused.returncode, 0)
        for said in ("not fit for an upgrade and reboot", "drive 250:3 is rebuilding", "last read",
                     "systemd-journald.service is running"):  # fmt: skip
            self.assertIn(said, flat(refused.stdout))
        self.assertNotIn("deepops-test-no-such.service is running", flat(refused.stdout))

        no_room = self.play(
            self.READY,
            "-e",
            f"raid_metrics_textfile={fit}",
            "-e",
            idle,
            "-e",
            "maintenance_ready_free_gib=100000000",
        )
        self.assertNotEqual(no_room.returncode, 0)
        self.assertIn("the upgrade needs 102400000000 MiB free", flat(no_room.stdout))

    # stateful_before.yml and stateful_after.yml

    STATEFUL_PLAY = textwrap.dedent("""\
        - hosts: localhost
          gather_facts: false
          environment:
            PATH: "{{ shim }}:{{ lookup('env', 'PATH') }}"
            SIM: "{{ sim }}"
            STATES: "{{ states }}"
            CALLS: "{{ calls }}"
          tasks:
            - ansible.builtin.include_role:
                name: maintenance
                tasks_from: stateful_before
              vars:
                ansible_facts: {os_family: Debian}  # the shim is apt's, whatever host runs this
                proxy_env: {}
                maintenance_upgrade_packages: "{{ only | default([]) }}"
            - ansible.builtin.debug:
                msg: "STOPPED={{ maintenance_stateful_stopped | join(',') }}"
            - ansible.builtin.include_role:
                name: maintenance
                tasks_from: stateful_after
        """)

    def stateful(self, simulation, states, *extra):
        shim = self.dir / "bin"
        shim.mkdir(exist_ok=True)
        (shim / "apt-get").write_text(APT_GET)
        (shim / "systemctl").write_text(SYSTEMCTL)
        for f in shim.iterdir():
            f.chmod(0o755)
        calls = self.dir / "calls"
        calls.write_text("")
        sim = self.write("sim.txt", simulation)
        state_file = self.write(
            "states.txt", "".join(f"{u} {load} {act}\n" for u, (load, act) in states.items())
        )
        done = self.play(self.STATEFUL_PLAY, "-e", f"shim={shim}", "-e", f"sim={sim}", "-e", f"states={state_file}",
                         "-e", f"calls={calls}", *extra, check=True)  # fmt: skip
        return done, calls.read_text().splitlines()

    def test_a_changed_database_is_backed_up_stopped_users_first_and_started_again_database_first(self):
        done, calls = self.stateful(SIMULATION, {
            "slurm-backup@backup.service": ("loaded", "inactive"),
            "slurmdbd.service": ("loaded", "active"),
            "mariadb.service": ("loaded", "active"),
        })  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("STOPPED=slurmdbd.service,mariadb.service", flat(done.stdout))
        self.assertIn("backing up with slurm-backup@backup.service", flat(done.stdout))
        shown = [c.split()[-1] for c in calls if c.startswith("systemctl show ") and "--value" not in c]
        # backup, stop (users first), then start (database first)
        self.assertEqual(shown, ["slurm-backup@backup.service", "slurmdbd.service", "mariadb.service",
                                 "mariadb.service", "slurmdbd.service"])  # fmt: skip

    def test_the_upgrade_simulated_is_the_one_the_caller_makes(self):
        """roles/mariadb upgrades its own packages alone: the others' changes are not its."""
        for extra, last in (
            ((), "dist-upgrade"),
            (("-e", '{"only": ["mariadb-server"]}'), "install mariadb-server"),
        ):
            _, calls = self.stateful("", {}, *extra)
            asked = [c for c in calls if c.startswith("apt-get ")]
            self.assertEqual(len(asked), 1)
            self.assertTrue(asked[0].endswith(last), asked)

    def test_a_changed_database_without_a_backup_unit_is_refused(self):
        done, _ = self.stateful(
            SIMULATION, {"slurmdbd.service": ("loaded", "active"), "mariadb.service": ("loaded", "active")}
        )
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("none of their backup units (slurm-backup@backup.service)", flat(done.stdout))
        self.assertNotIn("STOPPED=", flat(done.stdout))

    def test_an_upgrade_that_changes_no_database_stops_nothing(self):
        done, calls = self.stateful(
            "Inst linux-image-generic [1] (2 x [amd64])\n", {"mariadb.service": ("loaded", "active")}
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertRegex(done.stdout, r"(?m)STOPPED=['\"]?$")
        self.assertEqual([c for c in calls if c.startswith("systemctl ")], [])

    # booted.yml

    BOOTED = textwrap.dedent("""\
        - hosts: localhost
          gather_facts: false
          tasks:
            - ansible.builtin.include_role:
                name: maintenance
                tasks_from: booted
              vars:
                units_kept_snapshot: "{{ note }}"
                units_kept_program: "{{ program }}"
        """)

    def booted(self, units, boot_id="00000000-0000-0000-0000-000000000000"):
        package = self.dir / "pkg"
        if not package.exists():
            package.mkdir()
            (package / "cluster_tools").mkdir()
            for f in tracked("roles/cluster_tools_lib/files/cluster_tools/*.py"):
                os.symlink(f, package / "cluster_tools" / f.name)
            # shipped into the package at install (roles/cluster_tools_lib)
            os.symlink(
                ROOT / "plugins/module_utils/unit_guard.py", package / "cluster_tools" / "unit_guard.py"
            )
        program = self.write(
            "units-kept",
            f'#!/bin/sh\nexec env PYTHONPATH={package} {sys.executable} -m cluster_tools.units_kept "$@"\n',
            0o755,
        )
        note = self.dir / "note.json"
        for old in (note, Path(f"{note}.verified")):
            if old.exists():
                old.unlink()
        if units is not None:
            record = {name: {"enabled": "static", "invocation": "x", "boot": True} for name in units}
            note.write_text(json.dumps({"boot_id": boot_id, "taken": 0, "units": record}))
        return self.play(self.BOOTED, "-e", f"note={note}", "-e", f"program={program}")

    @unittest.skipUnless(
        Path("/run/systemd/system").is_dir() and Path("/boot").is_dir(), "needs systemd and /boot"
    )
    def test_booted_passes_a_host_whose_units_run_and_refuses_the_rest(self):
        if not list(Path("/boot").glob("vmlinuz-*")):
            self.skipTest("no kernel image in /boot")
        done = self.booted(["systemd-journald.service"])
        if "but its newest kernel" in flat(done.stdout):
            self.skipTest("this host itself runs another kernel than its newest")
        if "asks for a reboot again" in flat(done.stdout):
            self.skipTest("this host itself waits for a reboot (/var/run/reboot-required)")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(Path(f"{self.dir}/note.json.verified").exists())

        down = self.booted(["systemd-journald.service", "systemd-poweroff.service"])
        self.assertNotEqual(down.returncode, 0)
        self.assertIn("not now: systemd-poweroff.service", flat(down.stdout))

        same = self.booted([], boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip())
        self.assertNotEqual(same.returncode, 0)
        self.assertIn("has not rebooted since its note was written", flat(same.stdout))

        none = self.booted(None)
        self.assertNotEqual(none.returncode, 0)
        self.assertIn("has no note of the units it kept up", flat(none.stdout))


if __name__ == "__main__":
    unittest.main()
