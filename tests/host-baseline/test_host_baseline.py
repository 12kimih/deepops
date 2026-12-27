"""Packages leave a host one way: host_baseline's absent tasks, then nothing keeps running.

A NIS server removed with a bare package task left its rc package (init scripts kept)
and its daemons running from the deleted binaries, still answering on the network.
Every removal now goes through roles/host_baseline/tasks/absent.yml, which purges and
then stops each system service whose main process runs a removed program
(files/orphan-services). Only the main process counts: a session inside ssh.service
or a job inside slurmd running a deleted file must never stop those.
"""

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("packages_filter", ROOT / "plugins" / "filter" / "packages.py")
_packages = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_packages)
packages_protected_taken = _packages.packages_protected_taken
packages_recorded = _packages.packages_recorded
packages_manual_plan = _packages.packages_manual_plan

sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
from ansible_yaml import condition, render  # noqa: E402
from repo_scan import ansible_files, tracked  # noqa: E402

SCRIPT = ROOT / "roles" / "host_baseline" / "files" / "orphan-services"
ABSENT = ROOT / "roles" / "host_baseline" / "tasks" / "absent_remove.yml"
PACKAGE_MODULES = {
    f"{prefix}{m}" for prefix in ("", "ansible.builtin.") for m in ("apt", "dnf", "yum", "package")
}


def walk(tasks):
    for task in tasks or []:
        if not isinstance(task, dict):
            continue
        yield task
        for key in ("block", "rescue", "always"):
            yield from walk(task.get(key))


class OrphanServices(unittest.TestCase):
    def proc(self, entries, main=None):
        """A fake /proc of (exe, cgroup[, parent pid]) entries from pid 100 on (parent 1
        unless given), and a fake systemctl that reports `main` ({unit: pid}) as each
        unit's MainPID (default: pid 100)."""
        root = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(root)])
        for pid, (exe, cgroup, *parent) in enumerate(entries, start=100):
            d = root / str(pid)
            d.mkdir()
            os.symlink(exe, d / "exe")
            (d / "cgroup").write_text(cgroup + "\n")
            (d / "status").write_text(f"Name:\tx\nPPid:\t{parent[0] if parent else 1}\n")
        cases = "".join(f"  {unit}) echo {pid} ;;\n" for unit, pid in (main or {}).items())
        stub = root / "systemctl"
        stub.write_text(f'#!/bin/sh\ncase "$4" in\n{cases}  *) echo 100 ;;\nesac\n')
        stub.chmod(0o755)
        return root

    def run_script(self, root):
        env = {**os.environ, "SYSTEMCTL": str(root / "systemctl")}
        return subprocess.run(
            [str(SCRIPT), str(root)], capture_output=True, text=True, check=True, env=env
        ).stdout

    def test_reports_a_service_whose_program_is_gone(self):
        root = self.proc([("/nonexistent/sbin/rpc.ypxfrd (deleted)", "0::/system.slice/ypxfrd.service")])
        self.assertEqual(self.run_script(root), "ypxfrd.service /nonexistent/sbin/rpc.ypxfrd\n")

    def test_cgroup_v1_layout(self):
        root = self.proc([("/nonexistent/x (deleted)", "1:name=systemd:/system.slice/x.service")])
        self.assertEqual(self.run_script(root), "x.service /nonexistent/x\n")

    def test_leaves_an_upgraded_daemon(self):
        # The file was replaced, not removed: the path exists again.
        root = self.proc([(f"{SCRIPT} (deleted)", "0::/system.slice/upgraded.service")])
        self.assertEqual(self.run_script(root), "")

    def test_never_touches_users_or_jobs(self):
        root = self.proc(
            [
                ("/nonexistent/a.out (deleted)", "0::/user.slice/user-1000.slice/session-1.scope"),
                ("/nonexistent/train (deleted)", "0::/system.slice/slurmstepd.scope/job_1/step_0"),
                ("/nonexistent/c (deleted)", "0::/system.slice/docker-abc.scope"),
            ]
        )
        self.assertEqual(self.run_script(root), "")

    def test_a_session_process_never_stops_its_service(self):
        # An admin's process in ssh.service (no pam_systemd) or a job in slurmd.service
        # (cgroup v1) runs a deleted file; the daemon itself (pid 100) is fine.
        root = self.proc(
            [
                ("/usr/sbin/sshd", "0::/system.slice/ssh.service"),
                ("/nonexistent/tool (deleted)", "0::/system.slice/ssh.service"),
            ],
            main={"ssh.service": 100},
        )
        self.assertEqual(self.run_script(root), "")

    def test_a_forked_daemon_systemd_has_no_main_pid_for(self):
        # slapd from its init script: MainPID 0; the daemon's parent is init.
        root = self.proc(
            [("/nonexistent/slapd (deleted)", "0::/system.slice/slapd.service")], main={"slapd.service": 0}
        )
        self.assertEqual(self.run_script(root), "slapd.service /nonexistent/slapd\n")

    def test_without_a_main_pid_a_child_never_counts(self):
        root = self.proc(
            [("/nonexistent/tool (deleted)", "0::/system.slice/ssh.service", 4242)], main={"ssh.service": 0}
        )
        self.assertEqual(self.run_script(root), "")

    def test_a_systemd_inside_a_container_cgroup(self):
        # cgroupns=host: the host's services sit under the container's scope.
        root = self.proc(
            [("/nonexistent/x (deleted)", "0::/system.slice/docker-1.scope/system.slice/x.service")]
        )
        self.assertEqual(self.run_script(root), "x.service /nonexistent/x\n")

    def test_leaves_running_programs(self):
        root = self.proc([("/usr/sbin/sshd", "0::/system.slice/ssh.service")])
        self.assertEqual(self.run_script(root), "")

    def test_only_the_scripts_own_lines_name_a_unit_to_stop(self):
        # A shell startup file's error that reaches the script's output, colored and
        # wrapped, is never read as units to stop.
        stop = next(t for t in walk(yaml.safe_load((ABSENT.parent / "removed_programs.yml").read_text()))
                    if t.get("name") == "Stop the services still running a removed program" and "loop" in t)  # fmt: skip
        noise = [
            "\x1b[1;31mLmod has detected the",
            "following error: \x1b[0m These",
            'requested: "ohpc"',
            '   Try: "module spider ohpc" to see how to load the module(s).',
            "",
        ]
        lines = [*noise, "ypxfrd.service /nonexistent/sbin/rpc.ypxfrd\r", "a\\x2db.service /nonexistent/a"]
        units = render(stop["loop"], {"host_baseline_still_running": {"stdout_lines": lines}})
        self.assertEqual([u.split()[0] for u in units], ["ypxfrd.service", "a\\x2db.service"])


POLICY = """\
libssl1.0.0:
  Installed: 1.0.2n-1ubuntu5.13
  Candidate: 1.0.2n-1ubuntu5.13
  Version table:
 *** 1.0.2n-1ubuntu5.13 100
        100 /var/lib/dpkg/status
rclone:
  Installed: 1.69.0-beta.8455
  Candidate: 1.69.0-beta.8455
  Version table:
 *** 1.69.0-beta.8455 100
        100 /var/lib/dpkg/status
     1.60.1+dfsg-3ubuntu0.24.04.6 500
        500 http://archive.ubuntu.com/ubuntu noble-updates/universe amd64 Packages
libc6:
  Installed: 2.39-0ubuntu8.12
  Candidate: 2.39-0ubuntu8.13
  Version table:
     2.39-0ubuntu8.13 500
        500 http://security.ubuntu.com/ubuntu noble-security/main amd64 Packages
 *** 2.39-0ubuntu8.12 100
        100 /var/lib/dpkg/status
tmux:
  Installed: 3.4-1ubuntu0.3
  Candidate: 3.4-1ubuntu0.3
  Version table:
 *** 3.4-1ubuntu0.3 500
        500 http://archive.ubuntu.com/ubuntu noble-updates/main amd64 Packages
        100 /var/lib/dpkg/status
libfoo:i386:
  Installed: 1.0
  Candidate: 1.0
  Version table:
 *** 1.0 100
        100 /var/lib/dpkg/status
"""


class UnsourcedPackages(unittest.TestCase):
    """tasks_from unsourced_packages: what no repository supplies is purged, an update not
    yet taken is not."""

    def test_in_no_repository_or_beyond_every_one(self):
        self.assertEqual(_packages.apt_policy_unsourced(POLICY), ["libfoo:i386", "libssl1.0.0", "rclone"])
        self.assertEqual(_packages.apt_policy_unsourced(""), [])

    def test_dnf_judges_the_newest_installed_version_alone(self):
        latest = [
            "MegaRAID_Storage_Manager noarch 17.05.00-02",
            "kernel-devel x86_64 5.14.0-611.55.1.el9_7",
            "nvidia-docker2 noarch 2.13.0-1",
            "curl x86_64 7.76.1-31.el9",
            "gpfs.base x86_64 5.2.3-6.5",
        ]
        extras = [
            "MegaRAID_Storage_Manager noarch 17.05.00-02",
            "kernel-devel x86_64 5.14.0-611.30.1.el9_7",  # an older kernel kept beside the newest
            "nvidia-docker2 noarch 2.13.0-1",
            "curl x86_64 7.76.1-31.el9",
            "gpfs.base x86_64 5.2.3-6.5",
        ]
        upgrades = ["curl x86_64 7.76.1-34.el9"]  # an update not yet taken
        self.assertEqual(_packages.dnf_unsourced(latest, extras, upgrades),
                         ["MegaRAID_Storage_Manager", "gpfs.base", "nvidia-docker2"])  # fmt: skip
        self.assertEqual(_packages.dnf_unsourced([], extras, upgrades), [])

    def test_off_by_default_on_both_families_and_never_without_a_record(self):
        defaults = yaml.safe_load((ROOT / "roles/host_baseline/defaults/main.yml").read_text())
        self.assertIsNone(defaults["host_baseline_unsourced_packages_keep"])
        for family in ("debian", "redhat"):
            read = (ROOT / f"roles/host_baseline/tasks/unsourced_packages_{family}.yml").read_text()
            self.assertIn("host_baseline_unsourced_found", read)
            self.assertIn("host_baseline_unsourced_base", read)
        self.assertIn("skip_if_unavailable=False", (ROOT / "roles/host_baseline/tasks/unsourced_packages_redhat.yml").read_text(),
                      "a repository dnf cannot read would make all its packages extras")  # fmt: skip
        tasks = (ROOT / "roles/host_baseline/tasks/unsourced_packages.yml").read_text()
        self.assertIn("if component_record_read | length > 0 else []", tasks)
        self.assertIn("absent.yml", tasks, "removed the one way packages are removed")


class FilesKeptByRecord(unittest.TestCase):
    def test_a_file_a_staying_component_claims_is_put_back_whatever_the_removal_did(self):
        # nvidia-docker2 shipped /etc/docker/daemon.json, which roles/docker writes: its
        # removal moved the file aside, from Docker, which stays (2026-12-21).
        record = {
            "components": {"docker": {"state": "present"}, "dnf_automatic": {"state": "removing"}},
            "items": {
                "file:/etc/docker/daemon.json": ["docker"],
                "edit:/etc/dnf/automatic.conf": ["dnf_automatic"],
            },
        }
        self.assertEqual(_packages.record_kept_files(record), {"/etc/docker/daemon.json": ["docker"]})
        self.assertEqual(_packages.record_kept_files({}), {})
        absent = (ROOT / "roles/host_baseline/tasks/absent_remove.yml").read_text()
        always = absent.split("      always:\n", 1)[1]
        self.assertIn("loop: \"{{ host_baseline_rpm_kept }}\"", always.split("Refuse a removal that left")[0],
                      "put back also when a package's script failed the removal midway")  # fmt: skip
        self.assertIn("reject('in', host_baseline_rpm_kept)", absent, "a copy put back is never removed")


class KeptByPattern(unittest.TestCase):
    """A removal keeps what a pattern protects that it would free, but not one kernel's."""

    def test_the_kernel_metapackage_stays_its_kernels_go(self):
        freed = ["linux-generic", "linux-image-6.8.0-90-generic", "linux-headers-6.8.0-90:amd64",
                 "linux-modules-nvidia-580-server-open-6.8.0-151-generic", "libssl1.0.0:amd64"]  # fmt: skip
        protected = ["linux-generic*", "linux-image-*", "linux-headers-*", "linux-modules-*"]
        self.assertEqual(_packages.packages_kept_by_pattern(freed, protected), ["linux-generic"])
        self.assertEqual(_packages.packages_kept_by_pattern(freed, []), [])

    def test_the_removal_marks_them_before_its_plan(self):
        tasks = (ROOT / "roles/host_baseline/tasks/absent_remove.yml").read_text()
        self.assertLess(
            tasks.index("packages_kept_by_pattern"),
            tasks.index("Work out what removing them would take with them (Debian)"),
        )


class VersionedPackages(unittest.TestCase):
    """One kernel's or one driver release's packages: what apt keeps or lets go as a whole,
    purged by os_updates once apt calls them unneeded (2026-12-20: a host kept four kernels)."""

    def test_one_release_s_packages(self):
        names = ["linux-image-6.8.0-106-generic", "linux-headers-6.8.0-106", "linux-tools-6.8.0-106:amd64",
                 "linux-modules-nvidia-580-server-6.8.0-90-generic", "nvidia-firmware-580-server-580.159.03",
                 "linux-generic", "linux-image-generic-hwe-24.04", "linux-libc-dev", "nvidia-firmware-580-server",
                 "slirp4netns"]  # fmt: skip
        self.assertEqual(_packages.packages_versioned(names), [
            "linux-headers-6.8.0-106", "linux-image-6.8.0-106-generic",
            "linux-modules-nvidia-580-server-6.8.0-90-generic", "linux-tools-6.8.0-106",
            "nvidia-firmware-580-server-580.159.03"])  # fmt: skip

    def test_os_updates_purges_only_those_apt_calls_unneeded(self):
        tasks = (ROOT / "roles/os_updates/tasks/debian.yml").read_text()
        self.assertIn("argv: [apt-get, -s, -q, autoremove]", tasks)
        self.assertIn("regex_findall('(?m)^Remv (\\S+)') | packages_versioned", tasks)
        self.assertIn("tasks_from: absent", tasks)


class ManualPackages(unittest.TestCase):
    """tasks_from manual_packages: what nothing claims is marked automatic, a week later
    removed when nothing needs it; a run removes nothing it marked itself."""

    def test_only_names_no_pattern_claims_are_marked(self):
        manual = ["libmunge-dev:amd64", "sshpass", "jq", "nvidia-driver-580-open", "grub-efi-amd64-signed"]
        claimed = ["jq", "nvidia-driver-*", "grub-*"]
        plan = packages_manual_plan(manual, [], {}, claimed, "2026-12-08")
        self.assertEqual(plan["mark_auto"], ["libmunge-dev", "sshpass"])
        self.assertEqual(packages_manual_plan([], [], {}, claimed, "2026-12-08")["mark_auto"], [])

    def test_what_a_roles_install_names_is_claimed(self):
        record = {
            "items": {},
            "named": {"nfs": ["nfs-kernel-server"], "slurm": ["munge", "nfs-kernel-server"]},
        }
        named = _packages.packages_named(record)
        self.assertEqual(named, ["munge", "nfs-kernel-server"])
        self.assertIsNone(_packages.packages_named({}), "no record yet")
        self.assertIsNone(_packages.packages_named(None))
        self.assertEqual(_packages.packages_named({"named": {}}), [], "recorded: no role names one")
        plan = packages_manual_plan(["nfs-kernel-server", "sshpass"], [], {}, named, "2026-12-08")
        self.assertEqual(plan["mark_auto"], ["sshpass"])

    def test_only_this_runs_note_of_installs_is_read(self):
        fact = {"run": _packages.run_id(), "names": {"slurm": ["slurmd", "munge"]}}
        self.assertEqual(_packages.packages_named_now(fact), {"slurm": ["munge", "slurmd"]})
        self.assertEqual(_packages.packages_named_now({**fact, "run": "an earlier run"}), {},
                         "what the fact cache kept of another run")  # fmt: skip
        self.assertEqual(_packages.packages_named_now({}), {})

    def test_the_boot_loader_is_protected_by_default(self):
        defaults = yaml.safe_load((ROOT / "roles/host_baseline/defaults/main.yml").read_text())
        protected = defaults["host_baseline_protected_packages"]
        boot = ["grub-efi-amd64-signed", "shim-signed", "efibootmgr"]
        self.assertEqual(packages_manual_plan(boot, [], {}, protected, "2026-12-08")["mark_auto"], [])
        self.assertIsNone(defaults["host_baseline_manual_packages_keep"], "off unless a site keeps a list")

    def test_a_run_removes_only_what_an_earlier_one_marked_after_the_grace(self):
        tasks = (ROOT / "roles/host_baseline/tasks/manual_packages.yml").read_text()
        order = [
            tasks.index(t)
            for t in ("Remove what an earlier run marked", "Mark the packages nothing claims automatic")
        ]
        self.assertEqual(
            order, sorted(order), "the removal works out its list before this run marks anything"
        )
        self.assertIn("host_baseline_manual_packages_grace_days", tasks)
        self.assertIn("intersect(host_baseline_manual_plan.ripe)", tasks)
        self.assertNotIn("strftime", tasks, "days are the host's, never the controller's")
        self.assertIn(
            "host_baseline_manual_due if host_baseline_manual_packages_remove | bool else []", tasks
        )

    RECORD = {"marked": {"jq": "2026-12-01", "sshpass": "2026-12-01", "gone": "2026-12-01"}, "named": {}}

    def test_a_marked_package_named_again_is_kept_and_never_marked_again(self):
        # A role's install task named jq again (the apt module marks what a task names).
        plan = packages_manual_plan(
            ["jq", "libmunge-dev:amd64"], ["sshpass"], self.RECORD, ["grub-*"], "2026-12-08"
        )
        self.assertEqual(plan["named"], ["jq"])
        self.assertEqual(plan["mark_auto"], ["libmunge-dev"])
        self.assertEqual(plan["mark_manual"], [])
        self.assertEqual(
            plan["record"],
            {
                "marked": {"libmunge-dev": "2026-12-08", "sshpass": "2026-12-01"},
                "named": {"jq": "2026-12-08"},
            },
        )
        again = packages_manual_plan(
            ["jq"], ["sshpass", "libmunge-dev"], plan["record"], ["grub-*"], "2026-12-09"
        )
        self.assertEqual((again["mark_auto"], again["named"], again["mark_manual"]), ([], [], []))
        self.assertEqual(again["record"], plan["record"], "a converged run changes nothing")

    def test_a_marked_package_claimed_since_is_marked_by_name_and_forgotten(self):
        plan = packages_manual_plan([], ["jq", "sshpass"], self.RECORD, ["jq"], "2026-12-08")
        self.assertEqual(plan["mark_manual"], ["jq"])
        self.assertEqual(plan["record"], {"marked": {"sshpass": "2026-12-01"}, "named": {}})
        # Claimed and already by name: nothing to do, and not learnt either.
        plan = packages_manual_plan(["jq"], ["sshpass"], self.RECORD, ["jq"], "2026-12-08")
        self.assertEqual((plan["mark_manual"], plan["named"]), ([], []))

    def test_a_named_package_no_longer_installed_leaves_the_record(self):
        record = {"marked": {}, "named": {"jq": "2026-12-01"}}
        self.assertEqual(
            packages_manual_plan([], [], record, [], "2026-12-08")["record"], {"marked": {}, "named": {}}
        )
        self.assertEqual(packages_manual_plan([], [], None, [], "2026-12-08")["mark_auto"], [])

    def test_no_record_marks_and_ripens_nothing(self):
        # A host no play has recorded: no record is not "no role installs anything".
        manual = ["nfs-kernel-server", "sshpass"]
        plan = packages_manual_plan(manual, ["jq"], {"marked": {"jq": "2026-11-01"}}, [], "2026-12-08",
                                    installs=None, grace=7)  # fmt: skip
        self.assertEqual((plan["mark_auto"], plan["ripe"], plan["unread"]), ([], [], True))
        self.assertEqual(plan["left"], manual)
        self.assertEqual(plan["record"]["marked"], {"jq": "2026-11-01"}, "kept for a later run")
        known = packages_manual_plan(manual, ["jq"], {"marked": {"jq": "2026-11-01"}}, [], "2026-12-08",
                                     installs=["nfs-kernel-server"], grace=7)  # fmt: skip
        self.assertEqual((known["mark_auto"], known["ripe"], known["unread"]), (["sshpass"], ["jq"], False))

    def test_ripe_counts_the_hosts_days(self):
        record = {"marked": {"a": "2026-12-01", "b": "2026-12-02"}}
        plan = packages_manual_plan([], ["a", "b"], record, [], "2026-12-08", installs=[], grace=7)
        self.assertEqual(plan["ripe"], ["a"])
        plan = packages_manual_plan(["c"], ["a", "b"], record, [], "2026-12-08", installs=[], grace=0)
        self.assertEqual(plan["ripe"], ["a", "b"], "never what this run marks (c)")
        self.assertEqual(packages_manual_plan([], ["a"], record, [], "2026-12-08")["ripe"], [])

    def test_a_site_may_name_what_it_lets_go(self):
        manual = ["libmunge-dev", "nfs-kernel-server", "sshpass"]
        plan = packages_manual_plan(manual, [], {}, [], "2026-12-08", only=["lib*-dev"])
        self.assertEqual(plan["mark_auto"], ["libmunge-dev"])
        self.assertEqual(plan["left"], ["nfs-kernel-server", "sshpass"])
        self.assertEqual(packages_manual_plan(manual, [], {}, [], "2026-12-08", only=[])["mark_auto"], [])
        self.assertEqual(packages_manual_plan(manual, [], {}, [], "2026-12-08")["mark_auto"], manual)

    def test_what_the_site_declares_installed_is_claimed_without_a_second_list(self):
        claimed = yaml.safe_load((ROOT / "roles/host_baseline/vars/main.yml").read_text())[
            "_host_baseline_manual_claimed"
        ]
        self.assertIn("software_declared_packages", claimed)

    def test_every_host_with_disks_has_what_reads_their_health(self):
        """The alert of a failing disk says to run smartctl, and neither node image had it (2026-12-28)."""
        role = ROOT / "roles/deploy_defaults"
        tools = yaml.safe_load((role / "defaults/main.yml").read_text())["software_disk_tools"]
        declared = yaml.safe_load((role / "vars/main.yml").read_text())["software_declared_packages"]

        def on(virtualization, image=False, tools=tools):
            facts = {"virtualization_role": virtualization}
            return render(declared, {"ansible_facts": facts, "deepops_image_build": image,
                                     "software_disk_tools": tools, "software_extra_packages": ["tmux"]})  # fmt: skip

        self.assertEqual(on("host"), ["smartmontools", "nvme-cli", "tmux"])
        self.assertEqual(on("guest"), ["tmux"], "a virtual machine has no disk of its own")
        self.assertEqual(
            on("guest", image=True), on("host"), "an image is built for nodes, wherever it is built"
        )
        self.assertEqual(on("host", tools=[]), ["tmux"])


class NeededPackagesStay(unittest.TestCase):
    """What the host needs is marked installed by name before a removal is planned, so a
    desktop's purge cannot autoremove libopengl0 whichever role ran first (2026-11-22)."""

    TASKS = {t.get("name"): t for t in walk(yaml.safe_load(ABSENT.read_text()))}
    NAMES = list(TASKS)
    MARK = "Mark them installed by name (Debian)"
    UNMARKED = "Note the needed packages still marked automatic (Debian)"
    PLAN = "Work out what removing them would take with them (Debian)"

    FREED = {"host_baseline_plan_freed": {"stdout": ""}, "host_baseline_unneeded_bare": {"stdout": ""},
             "host_baseline_installed": [], "host_baseline_protected_packages": [], "_host_baseline_recorded": [],
             "host_baseline_server_kept_packages": []}  # fmt: skip

    def facts(self, needed, auto, **more):
        return {"ansible_facts": {"os_family": "Debian"}, **self.FREED, **more,
                "host_baseline_needed": {"stdout_lines": needed}, "host_baseline_auto": {"stdout_lines": auto}}  # fmt: skip

    def unmarked(self, needed, auto, **more):
        return render(self.TASKS[self.UNMARKED]["ansible.builtin.set_fact"]["host_baseline_unmarked"],
                      self.facts(needed, auto, **more))  # fmt: skip

    def test_what_a_pattern_protects_the_removal_alone_frees_is_marked(self):
        # linux-signed-generic alone held linux-generic; the old kernel stays automatic.
        freed = (
            "Remv linux-signed-generic [6.8.0-155.155]\nRemv linux-generic [6.8.0-155.155]\nRemv zip [3]\n"
        )
        got = self.unmarked([], ["linux-generic", "zip", "linux-image-6.8.0-90-generic"],
                            host_baseline_plan_freed={"stdout": freed + "Remv linux-image-6.8.0-90-generic [1]\n"},
                            host_baseline_unneeded_bare={"stdout": "Remv zip [3]\n"},
                            host_baseline_installed=["linux-signed-generic"],
                            host_baseline_protected_packages=["linux-generic*", "linux-image-*", "zip"])  # fmt: skip
        self.assertEqual(got, ["linux-generic"], "what was unneeded already is not this removal's")

    def test_what_a_kept_server_set_holds_is_marked_as_a_protected_pattern_is(self):
        """The refusal holds a kept set too: a bare Ubuntu with its desktop set kept could not
        lose fwupd, which had brought udisks2 (2026-12-26)."""
        got = self.unmarked([], ["udisks2", "libatasmart4"],
                            host_baseline_plan_freed={"stdout": "Remv fwupd [2]\nRemv udisks2 [2]\nRemv libatasmart4 [0]\n"},
                            host_baseline_installed=["fwupd"],
                            host_baseline_server_kept_packages=["udisks2", "bluez*"])  # fmt: skip
        self.assertEqual(got, ["udisks2"])

    def test_the_mark_comes_before_the_plan(self):
        self.assertLess(
            self.NAMES.index(self.MARK), self.NAMES.index("Note what was already unneeded (Debian)")
        )
        self.assertLess(self.NAMES.index(self.MARK), self.NAMES.index(self.PLAN))
        self.assertIn("change_command", self.TASKS[self.MARK], "a preview shows the mark")

    def test_only_installed_automatic_needed_packages_are_marked(self):
        needed = ["ii  libopengl0:amd64", "ii  libc6:amd64", "un  libgl1", "rc  linux-image-6.8.0-1-generic"]
        self.assertEqual(self.unmarked(needed, ["libopengl0", "libgl1", "zlib1g"]), ["libopengl0"])

    def test_only_names_given_whole_are_read_for_marking(self):
        # linux-image-* also matches old kernels, which must stay automatic for apt.
        read = "Read which packages the host needs are installed (Debian)"
        values = {"host_baseline_protected_packages": ["libopengl0", "linux-image-*", "slurm-smd*", "munge"],
                  "_host_baseline_recorded": ["podman", "nvidia-driver-*"]}  # fmt: skip
        hb_vars = yaml.safe_load((ROOT / "roles/host_baseline/vars/main.yml").read_text())
        needed = render(hb_vars["_host_baseline_needed"], values)
        argv = render(self.TASKS[read]["ansible.builtin.command"]["argv"], {"_host_baseline_needed": needed})
        self.assertEqual(argv[4:], ["libopengl0", "munge", "podman"])

    def test_no_needed_name_reads_nothing(self):
        # dpkg-query given no name lists every package: all were marked manual.
        read = self.TASKS["Read which packages the host needs are installed (Debian)"]
        self.assertFalse(condition(read["when"], {"_host_baseline_needed": []}))
        self.assertEqual(render(self.TASKS[self.UNMARKED]["ansible.builtin.set_fact"]["host_baseline_unmarked"],
                                {"host_baseline_needed": {"skipped": True}, "host_baseline_auto": {"stdout_lines": ["zip"]},
                                 "ansible_facts": {"os_family": "Debian"}, **self.FREED}), [])  # fmt: skip

    def test_on_the_rhel_family_needed_packages_dnf_holds_as_dependencies_are_marked(self):
        task = self.TASKS["Note the needed packages held only as dependencies (RHEL family)"]
        got = render(task["ansible.builtin.set_fact"]["host_baseline_unmarked"],
                     {"host_baseline_rpm": {"stdout_lines": ["apr", "apr-util", "bash", "munge"]},
                      "_host_baseline_needed": ["apr", "munge", "podman"],
                      "host_baseline_userinstalled": {"stdout_lines": ["munge", "bash"]}})  # fmt: skip
        self.assertEqual(got, ["apr"])
        mark = self.TASKS["Mark them installed by request (RHEL family)"]["change_command"]["argv"]
        self.assertEqual(
            render(mark, {"host_baseline_unmarked": ["apr"], "deepops_package_mark": "DeepOps::Run"}),
            ["dnf", "--comment=DeepOps::Run=host_baseline", "-q", "mark", "install", "apr"],
        )

    def test_rpm_names_are_matched_by_the_absent_patterns(self):
        installed = ["httpd", "httpd-tools", "telnet", "bash", "mariadb-server"]
        self.assertEqual(_packages.packages_matching(installed, ["httpd*", "mariadb-server", "nosuch"]),
                         ["httpd", "httpd-tools", "mariadb-server"])  # fmt: skip
        self.assertEqual(_packages.packages_matching({"bash": [{}]}, ["telnet*"]), [])

    def test_a_recorded_pattern_protects_what_it_matches(self):
        # Removing xserver-xorg-core takes the NVIDIA driver, which a component records as
        # nvidia-driver-*: compared by exact name it went unrefused.
        removal = ["xserver-xorg-core:amd64", "nvidia-driver-580-server-open:amd64", "libfoo1:amd64"]
        self.assertEqual(packages_protected_taken(removal, ["xserver-xorg-core"], ["sudo", "nvidia-driver-*"]),
                         ["nvidia-driver-580-server-open"])  # fmt: skip

    def test_an_absent_pattern_matching_a_protected_package_is_refused(self):
        self.assertEqual(packages_protected_taken(["linux-image-6.8.0-1-generic"], ["linux-image-*"],
                                                  ["linux-image-*"]), ["linux-image-6.8.0-1-generic"])  # fmt: skip

    def test_a_protected_package_named_whole_goes(self):
        # A component's own removal names its package: a decision, not an accident.
        self.assertEqual(packages_protected_taken(["systemd-coredump:amd64"], ["systemd-coredump"],
                                                  ["systemd-coredump"]), [])  # fmt: skip

    def test_a_package_one_that_stays_needs_is_left_to_it(self):
        """disk_quota's removal listed quota, which nfs-utils needs on Rocky Linux: refused, and
        the NFS server's deploy ended there (2026-12-26)."""
        needed = _packages.packages_needed_by_kept
        dnf = {"quota": ["nfs-utils"], "lua": [], "a": ["b"], "b": ["other"]}
        self.assertEqual(needed(dnf, ["nfs-utils", "b"]), ["quota"], "b itself goes")
        apt = {
            "libx": ["libx", "Reverse Depends:", "  tool", " |other:amd64"],
            "liby": ["liby", "Reverse Depends:"],
        }
        self.assertEqual(needed(apt, ["oth*"]), ["libx"])
        self.assertEqual(needed(apt, ["Reverse*", "liby"]), [])

    def test_components_retired_together_free_the_package_they_share(self):
        # nis-client.yml on a host with the NIS client and server, both retired: yp-tools,
        # recorded by both, was refused whichever went first (ARA 256, 2026-11-23).
        items = {"package:yp-tools": ["nis_client", "nis_server"], "package:ypbind-mt": ["nis_client"],
                 "package:munge": ["munge"], "unit:ypbind": ["nis_client"]}  # fmt: skip
        both = {"nis_client": "absent", "nis_server": "absent", "munge": "present"}
        self.assertEqual(packages_recorded(items, both), ["munge"])
        one = {**both, "nis_server": "kept"}
        self.assertEqual(packages_recorded(items, one), ["munge", "yp-tools"])
        self.assertEqual(
            packages_recorded(items, {}), ["munge", "yp-tools", "ypbind-mt"], "unknown: all stay"
        )
        removal = ["ypbind-mt:amd64", "yp-tools:amd64"]
        self.assertEqual(packages_protected_taken(removal, ["ypbind-mt"], packages_recorded(items, both)), [])
        self.assertEqual(
            packages_protected_taken(removal, ["ypbind-mt"], packages_recorded(items, one)), ["yp-tools"]
        )

    def test_a_component_that_goes_releases_its_own_packages(self):
        # DCGM records a pattern; its own removal named the same pattern, so every DCGM
        # package was protected from it (nvidia_dcgm's absent scenario, 2026-12-10).
        items = {"package:datacenter-gpu-manager*": ["dcgm"], "package:munge": ["munge"]}
        removal = ["datacenter-gpu-manager-4-core", "datacenter-gpu-manager-4-cuda13"]
        pattern = ["datacenter-gpu-manager*"]
        self.assertEqual(packages_protected_taken(removal, pattern, packages_recorded(items, {})), removal)
        self.assertEqual(packages_recorded(items, {}, ["dcgm"]), ["munge"])
        self.assertEqual(
            packages_protected_taken(removal, pattern, packages_recorded(items, {}, ["dcgm"])), []
        )
        # Released by one owner, kept by another that stays: still protected.
        shared = {"package:yp-tools": ["nis_client", "nis_server"]}
        self.assertEqual(packages_recorded(shared, {}, ["nis_client"]), ["yp-tools"])

    def test_component_record_needs_no_library_of_the_host(self):
        """It runs on every host, and community.docker's modules want a Python library there: a
        component that went from twenty nodes could not take its container along (2026-12-27)."""
        used = set()
        for path in tracked("roles/component_record/tasks/*.yml"):
            used |= {key for task in walk(yaml.safe_load(path.read_text())) for key in task if "." in key}
        self.assertIn("ansible.builtin.command", used)
        others = {name for name in used if not name.startswith("ansible.builtin.")}
        self.assertLessEqual(others, {"ansible.posix.mount"}, "the host's own commands, or a library it has")

    def test_component_record_removes_the_containers_that_are_there(self):
        """Docker lists what there is, and only what is there of the unwanted is removed."""
        tasks = yaml.safe_load((ROOT / "roles/component_record/tasks/orphans.yml").read_text())
        named = {t["name"]: t for t in tasks}
        listing = named["List the host's containers"]
        self.assertEqual(render(listing["ansible.builtin.command"]["argv"][-1], {}), "{{.Names}}")
        removal = named["Remove containers"]
        for shown, want in ((["a", "b", "ours"], ["ours"]), ([], []), (None, [])):
            docker = {"rc": 127} if shown is None else {"rc": 0, "stdout_lines": shown}
            values = {
                "component_record_orphans": {"container": ["gone", "ours"]},
                "component_record_docker": docker,
            }
            self.assertEqual(render(removal["loop"], values), want, shown)

    def test_component_record_releases_the_component_it_removes(self):
        text = (ROOT / "roles/component_record/tasks/orphans.yml").read_text()
        task = next(t for t in walk(yaml.safe_load(text)) if t.get("name") == "Remove packages")
        self.assertIn("component_record_action == 'absent'", task["vars"]["host_baseline_released_by"])
        self.assertIn("host_baseline_released_by", (ROOT / "roles/host_baseline/vars/main.yml").read_text())

    def test_the_refusal_goes_through_the_filter(self):
        task = next(t for t in walk(yaml.safe_load(ABSENT.read_text()))
                    if t.get("name") == "Refuse a removal that takes a protected package with it")  # fmt: skip
        self.assertIn(
            "packages_protected_taken(host_baseline_absent_packages,", task["vars"]["host_baseline_taken"]
        )
        self.assertIn(
            "host_baseline_protected_packages + _host_baseline_recorded", task["vars"]["host_baseline_taken"]
        )

    def test_nothing_is_marked_or_installed_when_all_are_manual(self):
        values = {**self.facts(["ii  libc6:amd64"], []), "host_baseline_present": ["gdm3"],
                  "host_baseline_installed": ["gdm3"],
                  "host_baseline_unmarked": self.unmarked(["ii  libc6:amd64"], [])}  # fmt: skip
        self.assertFalse(condition(self.TASKS[self.MARK]["when"], values))

    def test_the_plan_sees_what_was_marked_without_upgrading_it(self):
        # A preview marked nothing: both simulations read apt's extended_states without
        # the marked packages' paragraphs (absent = manual). "<name>+" upgraded them.
        hb_vars = yaml.safe_load((ROOT / "roles/host_baseline/vars/main.yml").read_text())
        awk = (ROOT / "plugins/apt/paragraphs-without.awk").read_text()
        values = {"host_baseline_present": ["gdm3"], "host_baseline_installed": ["gdm3"],
                  "host_baseline_unmarked": ["libopengl0", "libgl1"],
                  "_host_baseline_simulate": hb_vars["_host_baseline_simulate"], "_host_baseline_without_awk": awk,
                  "_host_baseline_simulation": hb_vars["_host_baseline_simulation"]}  # fmt: skip
        for name, tail in ((self.PLAN, ["remove", "--autoremove", "gdm3"]),
                           ("Note what was already unneeded (Debian)", ["autoremove"])):  # fmt: skip
            argv = render(self.TASKS[name]["ansible.builtin.command"]["argv"], values)
            self.assertEqual(argv[:2], ["sh", "-c"], name)
            self.assertEqual(argv[3:6], ["simulate", "libopengl0 libgl1", awk], name)
            self.assertEqual(argv[6:], tail, name)
            self.assertNotIn("+", " ".join(argv[6:]), name)
        self.assertIn("Dir::State::extended_states=", hb_vars["_host_baseline_simulate"])

    def test_the_awk_drops_exactly_the_named_paragraphs(self):
        states = "Package: libopengl0\nArchitecture: amd64\nAuto-Installed: 1\n\n" \
                 "Package: zlib1g\nArchitecture: amd64\nAuto-Installed: 1\n\n" \
                 "Package: libgl1\nArchitecture: i386\nAuto-Installed: 1\n"  # fmt: skip
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "extended_states").write_text(states)
            # The program asks dpkg for the native architecture: a Debian host's, here a
            # stand-in's, whatever the host the check runs on is.
            Path(tmp, "dpkg").write_text("#!/bin/sh\necho amd64\n")
            Path(tmp, "dpkg").chmod(0o755)
            out = subprocess.run(
                ["awk", "-v", "drop=libopengl0 libgl1", (ROOT / "plugins/apt/paragraphs-without.awk").read_text(),
                 str(Path(tmp, "extended_states"))],
                capture_output=True, text=True, check=True, timeout=bounds.CHILD,
                env={**os.environ, "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"},
            ).stdout  # fmt: skip
        self.assertNotIn("libopengl0", out)
        self.assertIn("zlib1g", out)
        self.assertIn("libgl1", out, "an i386 copy stays unless named name:i386")


class SnapsBeforeSnapd(unittest.TestCase):
    """snapd's purge failed on a snap mount it could not take down and left snapd half
    removed (2026-11-22): the snaps go through snapd first, then any mount left."""

    SNAPS = ROOT / "roles" / "host_baseline" / "tasks" / "snaps.yml"
    TASKS = {t.get("name"): t for t in walk(yaml.safe_load(SNAPS.read_text()))}
    LISTED = [
        "bare      1.0       5     latest/stable  canonical**  base",
        "core24    20260824  2124  latest/stable  canonical**  base",
        "firefox   146.0     9171  latest/stable  mozilla**    -",
        "snapd     2.78      25935 latest/stable  canonical**  snapd",
        "htop      3.4       6664  latest/stable  maxiberta    -",
    ]

    def test_applications_go_first_then_bases_then_snapd(self):
        task = self.TASKS["Remove each snap through snapd, applications first"]
        order = render(task["loop"], {**task["vars"], "host_baseline_snaps": {"stdout_lines": self.LISTED}})
        self.assertEqual(order, ["firefox", "htop", "bare", "core24", "snapd"])
        # What runs is each snap's name, never its whole line (2026-11-23: every removal
        # failed with "not found", the line given as the name).
        argv = [render(task["change_command"]["argv"], {"item": name}) for name in order]
        self.assertEqual(argv[0], ["snap", "remove", "--purge", "firefox"])

    def test_it_runs_before_the_removal_and_only_for_snapd(self):
        # The block and its removal task share the name: the task is the last of them.
        names = [t.get("name") for t in walk(yaml.safe_load(ABSENT.read_text()))]
        removal = len(names) - 1 - names[::-1].index("Remove the packages declared absent")
        self.assertLess(names.index("Take the snaps out before snapd"), removal)
        when = NeededPackagesStay.TASKS["Take the snaps out before snapd"]["when"]
        self.assertTrue(condition(when, {"host_baseline_removal": ["gdm3", "snapd"]}))
        self.assertTrue(condition(when, {"host_baseline_removal": ["snapd:amd64"]}))
        self.assertFalse(condition(when, {"host_baseline_removal": ["gdm3", "snapd-glib"]}))

    def test_only_snap_mounts_are_unmounted_deepest_first(self):
        task = self.TASKS["Unmount what is still mounted from /snap or /var/snap"]
        mounts = [
            "/",
            "/snap/firefox/9171",
            "/var/snap/firefox/common/host-hunspell",
            "/snapshots",
            "/var/snap",
            "/home",
        ]
        got = render(task["loop"], {"host_baseline_snap_mounts": {"stdout_lines": mounts}})
        self.assertEqual(got, ["/var/snap/firefox/common/host-hunspell", "/var/snap", "/snap/firefox/9171"])


class MaskedUnits(unittest.TestCase):
    def test_a_server_that_keeps_a_desktop_still_has_no_power_daemon(self):
        """The hub's desktop is not deepops' to remove, so its set stays; the power daemon a
        session there starts stops tuned all the same (2026-12-23)."""
        defaults = yaml.safe_load((ROOT / "roles/host_baseline/defaults/main.yml").read_text())

        def masked(kept):
            return render(
                defaults["host_baseline_masked_units"],
                {
                    "host_baseline_server_units": defaults["host_baseline_server_units"],
                    "host_baseline_site_masked_units": ["x.service"],
                    "_host_baseline_server_sets_kept": kept,
                },
            )

        kept = masked(["vnc", "desktop"])
        self.assertIn("power-profiles-daemon.service", kept)
        self.assertIn("x.service", kept)
        self.assertNotIn("gpu-manager.service", kept)
        self.assertIn("gpu-manager.service", masked([]))


class AbsentStaysOut(unittest.TestCase):
    """The site's absent list is pinned out after the removal, every architecture."""

    MAIN = ROOT / "roles" / "host_baseline" / "tasks" / "main.yml"
    TASKS = [t for t in walk(yaml.safe_load(MAIN.read_text()))]

    def test_the_pin_follows_the_removal_and_names_every_architecture(self):
        names = [t.get("name") for t in self.TASKS]
        pin = "Keep the packages declared absent out (Debian)"
        self.assertLess(names.index("Remove the packages declared absent"), names.index(pin))
        content = next(t for t in self.TASKS if t.get("name") == pin)["ansible.builtin.copy"]["content"]
        got = render(content, {"host_baseline_absent_packages": ["snapd", "gnome-*", "apache2*"]})
        self.assertIn("Package: snapd:any gnome-*:any apache2*:any\n", got)
        self.assertIn("Pin-Priority: -1", got)


class OneRemovalPath(unittest.TestCase):
    def test_only_host_baseline_removes_packages(self):
        offenders = []
        for path in ansible_files():
            if path.parts[-3:-1] == ("host_baseline", "tasks"):
                continue
            data = yaml.safe_load(path.read_text())
            if not isinstance(data, list):
                continue
            plays = [p for p in data if isinstance(p, dict) and "hosts" in p]
            lists = (
                [p.get(k) for p in plays for k in ("pre_tasks", "tasks", "post_tasks")] if plays else [data]
            )
            for tasks in lists:
                for task in walk(tasks):
                    for module in PACKAGE_MODULES & task.keys():
                        args = task[module]
                        if isinstance(args, dict) and args.get("state") == "absent":
                            offenders.append(f"{path.relative_to(ROOT)}: {task.get('name')}")
        self.assertEqual(offenders, [], "remove packages with include_role host_baseline, tasks_from: absent")


class RemovalJudged(unittest.TestCase):
    """absent.yml judges what removing the packages would do (library/purge_plan) before
    anything goes: a removal acting on what a staying package has fails, naming it; one
    whose scripts run what is not known goes on, said in the report."""

    TASKS = {t.get("name"): t for t in walk(yaml.safe_load(ABSENT.read_text()))}
    REFUSE = "Refuse a removal that would act on what stays (Debian)"
    REPORT = "Report the packages that will be removed or installed in their place"

    def values(self, refused=None, unjudged=None):
        return {"ansible_facts": {"os_family": "Debian"}, "inventory_hostname": "node1",
                "host_baseline_present": ["portal"], "host_baseline_removal": ["portal", "tool"],
                "host_baseline_plan": {"stdout": "Remv portal [1]\nRemv tool [1]\n"},
                "host_baseline_judged": {"refused": refused or {}, "unjudged": unjudged or {}}}  # fmt: skip

    def test_the_judgment_comes_after_the_protected_refusal_and_before_the_removal(self):
        names = list(self.TASKS)
        self.assertLess(names.index("Refuse a removal that takes a protected package with it"),
                        names.index("Judge what removing them would do (Debian)"))  # fmt: skip
        self.assertLess(names.index(self.REFUSE), names.index("Remove them, holding the host's units"))

    def test_a_refused_removal_fails_naming_the_package_and_the_reason(self):
        task = self.TASKS[self.REFUSE]["ansible.builtin.assert"]
        values = self.values(
            refused={"portal": ["its postrm: `systemctl try-restart web.service` acts on web.service"]}
        )
        self.assertFalse(condition(task["that"], values))
        said = render(task["fail_msg"], values)
        self.assertIn("portal (its postrm: `systemctl try-restart web.service` acts on web.service)", said)
        self.assertIn("host_baseline_purge_reviewed", said)
        self.assertTrue(condition(task["that"], self.values()))

    def say(self, values):
        task = self.TASKS[self.REPORT]
        gained = render(task["vars"]["_gained"], values)
        return render(task["ansible.builtin.debug"]["msg"], {**values, "_gained": gained})

    def test_the_report_says_what_runs_unjudged(self):
        said = self.say(self.values(unjudged={"tool": ["its prerm: `/opt/tool/cleanup` is not known"]}))
        self.assertIn("node1 will lose: portal, tool", said)
        self.assertIn("tool (its prerm: `/opt/tool/cleanup` is not known)", said)
        self.assertNotIn("not known to stay", self.say(self.values()))

    def test_dnf_s_plan_takes_what_the_removal_frees_not_what_was_unneeded_already(self):
        task = self.TASKS["Note what the removal takes"]["ansible.builtin.set_fact"]
        values = {"ansible_facts": {"os_family": "RedHat"}, "host_baseline_installed": ["httpd-tools"],
                  "host_baseline_present": ["httpd-tools"],
                  "host_baseline_plan": {"skipped": True}, "host_baseline_unneeded_before": {"skipped": True},
                  "host_baseline_dnf_plan": {"results": ["Removed: httpd-tools-2.4.62-1.el9.x86_64",
                                                         "Removed: apr-util-1.6.1-23.el9.x86_64",
                                                         "Removed: zip-3.0-35.el9.x86_64"]},
                  "host_baseline_dnf_unneeded_before": {"results": ["Removed: zip-3.0-35.el9.x86_64"]}}  # fmt: skip
        self.assertEqual(render(task["host_baseline_removal"], values), ["httpd-tools", "apr-util"])

    def test_the_report_says_what_dnf_would_install_in_their_place(self):
        values = {**self.values(), "ansible_facts": {"os_family": "RedHat"}, "host_baseline_judged": {"skipped": True},
                  "host_baseline_dnf_plan": {"results": ["Installed: lynx-2.9.0-1.el9.x86_64",
                                                         "Removed: portal-1.0-1.el9.noarch"]}}  # fmt: skip
        said = self.say(values)
        self.assertIn("node1 will lose: portal, tool", said)
        self.assertIn("will gain: lynx", said)


_dnf_spec = importlib.util.spec_from_file_location("dnf_filter", ROOT / "plugins" / "filter" / "dnf.py")
_dnf = importlib.util.module_from_spec(_dnf_spec)
_dnf_spec.loader.exec_module(_dnf)


class DnfAbsentPin(unittest.TestCase):
    """The RHEL family's absent pin: a block of dnf.conf's [main] (tasks/main.yml)."""

    MARKER = "deepops host_baseline_absent_packages"

    def test_an_exclude_of_main_outside_the_block_is_named(self):
        conf = (
            "[main]\ngpgcheck=1\n# BEGIN deepops host_baseline_absent_packages\nexcludepkgs=snapd\n"
            "# END deepops host_baseline_absent_packages\nExclude = kernel*\n#excludepkgs=x\n"
            "[updates]\nexcludepkgs=y\n"
        )
        self.assertEqual(_dnf.dnf_main_excludes(conf, self.MARKER), ["Exclude = kernel*"])
        self.assertEqual(_dnf.dnf_main_excludes("[main]\ngpgcheck=1\n", self.MARKER), [])

    def test_the_block_follows_main_and_the_removal_sees_past_it(self):
        tasks = yaml.safe_load((ROOT / "roles/host_baseline/tasks/main.yml").read_text())
        [pin] = [t for t in tasks if t["name"] == "Keep the packages declared absent out (RHEL family)"]
        [write] = [
            t["ansible.builtin.blockinfile"] for t in pin["block"] if "ansible.builtin.blockinfile" in t
        ]
        self.assertIn("main", write["insertafter"])
        self.assertIn("_host_baseline_dnf_marker", write["marker"])
        [removal] = [b for b in yaml.safe_load(ABSENT.read_text()) if b.get("name") == "Remove what is there"]
        self.assertEqual(removal["module_defaults"], {"ansible.builtin.dnf": {"disable_excludes": "main"}})


if __name__ == "__main__":
    unittest.main()
