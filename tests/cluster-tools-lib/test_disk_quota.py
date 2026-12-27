"""cluster_tools.disk_quota against a fake host: what it would run, and nothing twice.

A filesystem mounted with its quota options (host_baseline_mount_options writes them)
gets quotas on and every user's hard limits; the warn level never reaches the kernel
(soft stays 0: no grace period that later refuses writes), it is only exported. One
mounted without the options is refused, naming what to add. Project quotas (a tree's
total) work on ext4 and XFS, as deploy-time projects and as a library. A rerun on a host
that already matches does nothing; removal takes the quotas back. No real command runs.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import disk_quota as dq  # noqa: E402
from cluster_tools import prom  # noqa: E402

CSV_HEAD = "User,BlockStatus,FileStatus,BlockUsed,BlockSoftLimit,BlockHardLimit,BlockGrace,FileUsed,FileSoftLimit,FileHardLimit,FileGrace\n"
PCSV_HEAD = CSV_HEAD.replace("User,", "Project,", 1)
GB = 1024 * 1024  # KiB
TB = 1024 * GB


class FakeHost:
    def __init__(self, live="rw,noatime,usrjquota=aquota.user,jqfmt=vfsv1", feature=False, quota_file=False, on=False,
                 csv="", home=None, project_ids=None, pcsv="", xfs_report="", pon=True):  # fmt: skip
        table = f"/dev/sda4 / ext4 {live} 0 0\n"
        if home:
            table += f"/dev/sdb1 /home ext4 {home} 0 0\n"
        self.files = {"/proc/self/mounts": table}
        self.feature, self.on, self.csv, self.pcsv, self.xfs_report, self.pon = (
            feature,
            on,
            csv,
            pcsv,
            xfs_report,
            pon,
        )
        self.project_ids = dict(project_ids or {})
        self.exist = {"/aquota.user"} if quota_file else set()
        self.ran, self.removed, self.scanned = [], [], []

    # The directory's accounts, as getpwuid answers them (FakeHost.names).
    names = {1035: "dana"}

    def owner(self, uid):
        return self.names.get(uid, str(uid)) if self.directory else str(uid)

    # Whether the account database answers (sssd up): Host.has_login.
    directory = True

    def has_login(self, login):
        return self.directory

    def read(self, path):
        return self.files[path]

    def exists(self, path):
        return path in self.exist

    def remove(self, path):
        self.removed.append(path)

    def xfs_quota(self, mount, cmd):
        self.ran.append(["xfs_quota", "-x", "-c", cmd, mount])
        return self.xfs_report if cmd.startswith("quota ") else ""

    def xfs_project(self, mount, path, pid):
        self.ran.append(["project", mount, pid, path])

    def scan(self, argv):
        self.scanned.append(argv)
        return self.run(argv)

    def run(self, argv, check=True, timeout=None):
        self.ran.append(argv)
        if argv[0] == "tune2fs":
            return (
                "Filesystem features:      has_journal ext_attr"
                + (" quota" if self.feature else "")
                + " extent\n"
            )
        if argv[:2] == ["quotaon", "-pu"]:
            return f"user quota on / (/dev/sda4) is {'on' if self.on else 'off'}\n"
        if argv[:2] == ["quotaon", "-pP"]:
            return f"project quota on /home (/dev/sdb1) is {'on' if self.pon else 'off'}\n"
        if argv[:2] == ["repquota", "-P"]:
            return PCSV_HEAD + self.pcsv
        if argv[:2] == ["repquota", "-u"]:
            # Asked for numbers (-n): a row's user comes back as #uid, which the tool names.
            assert "-n" in argv, (
                "repquota names users by enumerating passwd; SSSD answers that with local accounts only"
            )
            return CSV_HEAD + self.csv
        if argv[:2] == ["lsattr", "-pd"]:
            return f"{self.project_ids.get(argv[2], 0)} --------------e------- {argv[2]}\n"
        return ""


NOW = 1_800_000_000


def plan(host, cfg, action="apply", now=NOW):
    return [text for text, _ in dq.steps_for(host, cfg, action, now)]


def run(host, cfg, action="apply"):
    for _, act in dq.steps_for(host, cfg, action, NOW):
        act()


ALICE = {"block_hard": "20G", "inode_hard": "500k"}
LEVELS = {"warn_fraction": 0.9, "inodes_per_tib": 0, "unreported": [], "increase": {}, "scan_folders": [],
          "scan_textfile_kept": ""}  # fmt: skip
CFG = {"filesystems": {"/": {"alice": ALICE}}, "release": ["alice", "bob"], **LEVELS}
PROJECT = {"/home/shared/datasets": {"filesystem": "/home", "id": 101, "block_hard": "20T"}}


class Sizes(unittest.TestCase):
    def test_sizes_and_counts(self):
        self.assertEqual(dq.kib("20G"), 20 * GB)
        self.assertEqual(dq.kib("512M"), 512 * 1024)
        self.assertEqual(dq.kib(1024), 1024)
        self.assertEqual(dq.inodes("500k"), 500000)
        for bad in ("20GB", "-1", "1.5G", ""):
            with self.subTest(size=bad), self.assertRaises(dq.Error):
                dq.kib(bad)

    def test_a_warn_level_of_its_own_is_refused(self):
        with self.assertRaisesRegex(dq.Error, "warn_fraction"):
            dq.wanted({"a": {"block_warn": "10G", "block_hard": "20G"}}, LEVELS)

    def test_each_warn_level_is_the_fraction_of_its_hard_limit(self):
        self.assertEqual(dq.levels("a", ALICE, LEVELS), (int(20 * GB * 0.9), 20 * GB, 450000, 500000))

    def test_the_file_count_follows_the_space_unless_named(self):
        ratio = {**LEVELS, "inodes_per_tib": 3000000}
        self.assertEqual(dq.levels("a", {"block_hard": "10T"}, ratio)[2:], (27000000, 30000000))
        self.assertEqual(dq.levels("a", {"block_hard": "5T"}, ratio)[3], 15000000)
        self.assertEqual(dq.levels("a", ALICE, ratio)[3], 500000, "an inode_hard of its own wins")
        self.assertEqual(dq.levels("a", {"block_hard": "10T"}, LEVELS)[3], 0, "0 per TiB: no file limit")

    def test_a_derived_file_count_is_a_figure_people_can_read(self):
        """2026-12-09: 50G at 5000000 a TiB was announced as 244,140 files."""
        ratio = {**LEVELS, "inodes_per_tib": 5000000}
        self.assertEqual(dq.levels("a", {"block_hard": "50G"}, ratio)[2:], (216000, 240000))
        self.assertEqual(dq.levels("a", {"block_hard": "100G"}, ratio)[3], 490000)
        self.assertEqual([dq.figure(n) for n in (0, 7, 99, 995, 1234)], [0, 7, 99, 1000, 1200])

    def test_the_kernel_gets_the_hard_limits_only(self):
        self.assertEqual(dq.kernel(dq.levels("a", ALICE, LEVELS)), (0, 20 * GB, 0, 500000))


class Parse(unittest.TestCase):
    def test_report(self):
        csv = (
            CSV_HEAD
            + "root,ok,ok,1000,0,0,,10,0,0,\nalice,ok,ok,2048,0,20971520,,5,0,500000,\n#1234,ok,ok,1,0,0,,1,0,0,\n"
        )
        got = dq.report(csv)
        self.assertEqual(got["alice"], (2048, 0, 20971520, 5, 0, 500000))
        self.assertIn("1234", got)
        self.assertEqual(dq.report(PCSV_HEAD + "#101,ok,ok,5,0,9,,1,0,0,\n")["101"][:3], (5, 0, 9))

    def test_a_row_cut_short_is_an_error_never_a_limit_of_none(self):
        """A repquota that was killed, or whose pipe closed, leaves half a line: read as 0, a
        limit would be set again, or shown as none."""
        whole = "alice,ok,ok,2048,0,20971520,,5,0,500000,"
        self.assertEqual(dq.report(CSV_HEAD + whole + "\n")["alice"][5], 500000)
        for cut in (whole[:-1], whole[:-2], "alice,ok,ok,2048,0,", "alice,ok,ok", "alice",
                    "alice,ok,ok,2048,0,,,5,0,500000,"):  # fmt: skip
            with self.subTest(row=cut), self.assertRaisesRegex(dq.Error, "cut short: alice"):
                dq.report(CSV_HEAD + cut)

    def test_feature_and_mounts(self):
        self.assertTrue(dq.has_feature("Filesystem features:      has_journal quota extent\n"))
        self.assertFalse(dq.has_feature("Filesystem features:      has_journal extent\n"))
        self.assertEqual(
            dq.mounts("/dev/sda4 / ext4 rw,usrjquota=aquota.user 0 0\n")["/"][2][1], "usrjquota=aquota.user"
        )


class Apply(unittest.TestCase):
    def test_a_fresh_host_gets_quotacheck_quotaon_and_hard_limits(self):
        host = FakeHost()
        self.assertEqual(
            plan(host, CFG),
            ["quotacheck -cum /", "quotaon -u /", f"setquota -u alice 0 {20 * GB} 0 500000 /"],
        )
        self.assertFalse([a for a in host.ran if a[:2] == ["setquota", "-t"]], "no grace period is ever set")
        run(host, CFG)
        self.assertEqual(host.scanned, [["quotacheck", "-cum", "/"]], "the whole-filesystem read")

    def test_a_scan_runs_at_low_priority_for_up_to_a_day(self):
        with mock.patch.object(dq.proc, "run") as run:
            run.return_value.stdout = ""
            dq.Host().scan(["quotacheck", "-cum", "/home"])
        argv, kwargs = run.call_args
        self.assertEqual(argv[0], dq.LOW + ["quotacheck", "-cum", "/home"])
        self.assertEqual(dq.LOW, ["nice", "-n", "10"], "no I/O priority: the schedulers read only its class")
        self.assertEqual(kwargs["timeout"], dq.SCAN_TIMEOUT)

    def test_an_old_count_is_redone_before_quotas_go_on(self):
        # A quota file from an earlier quotacheck, quotas off since: writes in between are
        # not in it, so it is counted again before quotaon; once on, nothing is redone.
        steps = plan(FakeHost(quota_file=True, on=False), {"filesystems": {"/": {}}, "release": [], **LEVELS})
        self.assertEqual(steps, ["quotacheck -cum /", "quotaon -u /"])
        self.assertEqual(
            plan(FakeHost(quota_file=True, on=True), {"filesystems": {"/": {}}, "release": [], **LEVELS}), []
        )

    def test_a_mount_without_its_quota_options_is_refused_naming_them(self):
        with self.assertRaisesRegex(
            dq.Error,
            "usrjquota=aquota.user,jqfmt=vfsv1.*host_baseline_mount_options.*playbooks/generic/host-baseline.yml",
        ):
            plan(FakeHost(live="rw,noatime"), CFG)
        with self.assertRaisesRegex(dq.Error, "without usrquota"):
            plan(FakeHost(feature=True), CFG)

    def test_the_quota_feature_needs_no_quota_file(self):
        steps = plan(FakeHost(live="rw,usrquota", feature=True), CFG)
        self.assertNotIn("quotacheck -cum /", steps)
        self.assertIn("quotaon -u /", steps)

    def test_a_host_that_matches_needs_nothing(self):
        csv = f"alice,ok,ok,10,0,{20 * GB},,1,0,500000,\nbob,ok,ok,10,0,0,,1,0,0,\n"
        self.assertEqual(plan(FakeHost(quota_file=True, on=True, csv=csv), CFG), [])

    def test_a_soft_limit_left_from_before_goes_and_released_users_lose_theirs(self):
        csv = (
            f"alice,ok,ok,10,{10 * GB},{20 * GB},,1,200000,500000,\n"
            f"bob,ok,ok,10,{GB},{2 * GB},,1,0,0,\ncarol,ok,ok,10,{GB},{2 * GB},,1,0,0,\n"
        )
        self.assertEqual(
            plan(FakeHost(quota_file=True, on=True, csv=csv), CFG),
            [f"setquota -u alice 0 {20 * GB} 0 500000 /", "setquota -u bob 0 0 0 0 /"],
            "carol is no one's to release: limits set by hand stay",
        )

    def test_an_account_that_is_not_a_person_is_named_once_and_left_as_it_is(self):
        csv = f"alice,ok,ok,10,0,{20 * GB},,1,0,500000,\ncarol,ok,ok,10,{GB},{2 * GB},,1,0,0,\n"
        host = FakeHost(quota_file=True, on=True, csv=csv)
        self.assertEqual(plan(host, CFG), [])
        self.assertEqual(
            plan(host, CFG, "remove"),
            ["setquota -u alice 0 0 0 0 /", "quotaoff -u /", "remove /aquota.user"],
        )
        values = prom.parse(dq.metrics(host, CFG, NOW))
        self.assertEqual(values[prom.key("disk_quota_left_as_is", filesystem="/", user="carol")], "1")
        self.assertNotIn(prom.key("disk_quota_left_as_is", filesystem="/", user="alice"), values)
        self.assertEqual(dq.left_as_is_lines(host, CFG), ["/: not a person, left as it is: carol"])

    def test_a_filesystem_not_on_yet_has_no_one_left_as_is(self):
        # The preview of a first apply: no quota file, quotas off; repquota would fail.
        host = FakeHost()
        self.assertEqual(dq.left_as_is_lines(host, CFG), [])
        self.assertFalse([a for a in host.ran if a[0] == "repquota"])

    def test_accounting_only_sets_no_limit(self):
        steps = plan(FakeHost(), {"filesystems": {"/": {}}, "release": ["alice"], **LEVELS})
        self.assertFalse([s for s in steps if s.startswith("setquota -u ")])
        self.assertIn("quotaon -u /", steps)

    def test_only_ext4_and_xfs_and_only_mounted(self):
        host = FakeHost()
        host.files["/proc/self/mounts"] = "/dev/sda4 / btrfs rw 0 0\n"
        with self.assertRaises(dq.Error):
            plan(host, CFG)
        with self.assertRaises(dq.Error):
            plan(FakeHost(), {**CFG, "filesystems": {"/srv": {}}})

    def test_xfs_quotas_come_with_the_mount_only_limits_are_set(self):
        host = FakeHost()
        host.files["/proc/self/mounts"] = "/dev/md0 / xfs rw,noatime 0 0\n"
        with self.assertRaisesRegex(dq.Error, "usrquota"):
            plan(host, CFG)
        host.files["/proc/self/mounts"] = "/dev/md0 / xfs rw,relatime,usrquota 0 0\n"
        self.assertEqual(plan(host, CFG), [f"setquota -u alice 0 {20 * GB} 0 500000 /"])
        csv = f"alice,ok,ok,10,0,{20 * GB},,1,0,0,\n"
        host.csv = csv
        self.assertEqual(plan(host, CFG, "remove"), ["setquota -u alice 0 0 0 0 /"], "no quotaoff, no file")

    def test_each_filesystem_its_own_limits(self):
        host = FakeHost(quota_file=True, on=True, home="rw,usrjquota=aquota.user,jqfmt=vfsv1")
        host.exist.add("/home/aquota.user")
        cfg = {
            "filesystems": {"/": {}, "/home": {"alice": {"block_hard": "10T"}}},
            "release": ["alice"],
            **LEVELS,
        }
        self.assertEqual(plan(host, cfg), [f"setquota -u alice 0 {10 * TB} 0 0 /home"])


class Refused(unittest.TestCase):
    """A step that fails: a limit is one person's, what turns the quotas on or off everyone's."""

    def run_main(self, failing, action="apply", **host):
        """(exit status, what ran, stderr) where the commands FAILING starts with fail."""

        class Fails(FakeHost):
            def run(self, argv, check=True, timeout=None):
                out = super().run(argv, check, timeout)
                if " ".join(argv).startswith(failing):
                    raise dq.proc.CalledProcessError(1, argv)
                return out

        fake = Fails(quota_file=True, **host)
        people = {name: {"block_hard": "20G"} for name in ("alice", "bob", "carol")}
        cfg = {**CFG, "filesystems": {"/": people}, "release": ["dana"]}
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(dq, "load_config", lambda _: cfg), mock.patch.object(dq, "Host", lambda: fake), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):  # fmt: skip
            status = dq.main(["disk-quota", "c.json", action])
        changed = ("setquota", "quotaon", "quotaoff", "quotacheck")
        ran = [" ".join(a) for a in fake.ran if a[0] in changed and "-pu" not in a]
        return status, ran, err.getvalue(), fake.removed

    def test_one_persons_refused_limit_leaves_nobody_else_without_theirs(self):
        csv = f"dana,ok,ok,1,0,{GB},,1,0,0,\n"
        status, ran, said, _ = self.run_main("setquota -u bob", on=True, csv=csv)
        limit = f"0 {20 * GB} 0 0 /"
        self.assertEqual(ran, [f"setquota -u {name} {limit}" for name in ("alice", "bob", "carol")]
                         + ["setquota -u dana 0 0 0 0 /"])  # fmt: skip
        self.assertEqual(status, 1, "the deploy sees it")
        self.assertIn(f"disk-quota: setquota -u bob {limit}: Command", said)

    def test_no_limit_is_set_on_quotas_that_could_not_be_counted_or_turned_on(self):
        for failing, last in (("quotacheck", "quotacheck -cum /"), ("quotaon -u", "quotaon -u /")):
            with self.subTest(failing=failing):
                status, ran, _, _ = self.run_main(failing, on=False)
                self.assertEqual((status, ran[-1]), (1, last))

    def test_the_quota_file_stays_while_the_quotas_could_not_be_turned_off(self):
        status, ran, _, removed = self.run_main("quotaoff", "remove", on=True)
        self.assertEqual((status, ran[-1], removed), (1, "quotaoff -u /", []))


class Projects(unittest.TestCase):
    def test_one_id_over_several_trees_is_one_limit_and_one_series(self):
        shared = {
            "/home/shared/datasets": {"filesystem": "/home", "id": 300, "block_hard": "20T"},
            "/home/shared/models": {"filesystem": "/home", "id": 300, "block_hard": "20T"},
        }
        host = FakeHost(home="rw,prjquota")
        steps = plan(host, {"projects": shared, **LEVELS})
        self.assertEqual(sum(s.startswith("limit project 300") for s in steps), 1, steps)
        self.assertEqual(sum(s.startswith("make /home/shared/") for s in steps), 2, steps)
        values = prom.parse(
            dq.metrics(host, {"filesystems": {}, "release": [], "projects": shared, **LEVELS}, 1)
        )
        series = [k for k in values if k[0] == "disk_quota_project_used_bytes"]
        self.assertEqual(len(series), 1, series)
        self.assertIn("/home/shared/datasets, /home/shared/models", str(series[0]))

    def test_one_id_with_two_limits_is_refused(self):
        bad = {
            "/a": {"filesystem": "/home", "id": 300, "block_hard": "20T"},
            "/b": {"filesystem": "/home", "id": 300, "block_hard": "10T"},
        }
        with self.assertRaisesRegex(dq.Error, "different limits"):
            plan(FakeHost(home="rw,prjquota"), {"projects": bad, **LEVELS})

    def test_an_ext4_project_gets_its_tree_and_hard_limit(self):
        host = FakeHost(home="rw,prjquota", pon=False)
        self.assertEqual(
            plan(host, {"projects": PROJECT, **LEVELS}),
            [
                "quotaon -P /home",
                "make /home/shared/datasets project 101",
                f"limit project 101 (/home/shared/datasets) to {20 * TB} KiB",
            ],
        )
        run(host, {"projects": PROJECT, **LEVELS})
        self.assertIn(["chattr", "-R", "-p", "101", "+P", "/home/shared/datasets"], host.scanned)
        self.assertIn(["setquota", "-P", "101", "0", str(20 * TB), "0", "0", "/home"], host.ran)

    def test_a_project_that_matches_needs_nothing(self):
        host = FakeHost(
            home="rw,prjquota",
            project_ids={"/home/shared/datasets": 101},
            pcsv=f"#101,ok,ok,5,0,{20 * TB},,1,0,0,\n",
        )
        self.assertEqual(plan(host, {"projects": PROJECT, **LEVELS}), [])

    def test_a_filesystem_without_project_quotas_is_refused(self):
        with self.assertRaisesRegex(dq.Error, "without prjquota"):
            plan(FakeHost(home="rw,usrquota"), {"projects": PROJECT, **LEVELS})

    def test_xfs_quota_takes_a_path_whole(self):
        """xfs_quota cuts a command at its spaces (libxcmd breakline): stood in for here, with
        its projects file read as projects(5) has it."""
        with tempfile.TemporaryDirectory() as tmp:
            for path in ("/scratch/a b", "/scratch/c:d", "/scratch/plain"):
                with self.subTest(path):
                    Path(tmp, "xfs_quota").write_text(
                        f"#!{sys.executable}\n"
                        "import json, sys\n"
                        "args = sys.argv[1:]\n"
                        "words = args[args.index('-c') + 1].split(' ')\n"
                        "of = [words[words.index('-p') + 1]] if '-p' in words else [\n"
                        "    line.rstrip('\\n').split(':', 1)[1] for line in open(args[args.index('-D') + 1])\n"
                        "    if line.split(':', 1)[0] == words[-1]]\n"
                        f"json.dump([of, args[-1]], open({tmp + '/said'!r}, 'w'))\n"
                    )
                    os.chmod(Path(tmp, "xfs_quota"), 0o755)
                    with (
                        mock.patch.dict(os.environ, {"PATH": f"{tmp}:{os.environ['PATH']}"}),
                        mock.patch.object(dq, "require_project_quota", return_value="xfs"),
                    ):
                        dq.project_set(dq.Host(), "/scratch", path, 77)
                    self.assertEqual(json.loads(Path(tmp, "said").read_text()), [[path], "/scratch"])

    def test_xfs_projects_go_through_xfs_quota(self):
        host = FakeHost()
        host.files["/proc/self/mounts"] = "/dev/sda4 / ext4 rw 0 0\n/dev/sdc1 /scratch xfs rw,pquota 0 0\n"
        dq.project_set(host, "/scratch", "/scratch/alice-1", 1000)
        dq.project_limit(host, "/scratch", 1000, 5 * 1024**4, warn_bytes=4 * 1024**4)
        self.assertEqual(
            [a[-1] if a[0] == "project" else a[3] for a in host.ran if a[0] in ("project", "xfs_quota")],
            ["/scratch/alice-1", f"limit -p bsoft=0 bhard={5 * TB}k 1000"],
            "the warn level never reaches the kernel",
        )
        host.xfs_report = f"/dev/sdc1 2048 0 {5 * TB} 00 [--------] /scratch\n"
        self.assertEqual(dq.project_used(host, "/scratch", 1000), 2048 * 1024)
        # A device name past its 19-character column puts the figures on a line of their
        # own (xfs_quota quota.c), here as `quota -p -N -b` prints them.
        host.files["/proc/self/mounts"] = (
            "/dev/sda4 / ext4 rw 0 0\n/dev/mapper/vg0-scratch /scratch xfs rw,pquota 0 0\n"
        )
        host.xfs_report = (
            "/dev/mapper/vg0-scratch\n"
            + " " * 19
            + f"       2048          0 {5 * TB:10d}   00 [--------] /scratch\n"
        )
        self.assertEqual(dq.project_used(host, "/scratch", 1000), 2048 * 1024)
        self.assertEqual(dq._project_report(host, "/scratch", "xfs", 1000), (2048, 0, 5 * TB))

    def test_removal_lifts_a_project_limit_and_keeps_its_tree(self):
        host = FakeHost(
            home="rw,prjquota",
            project_ids={"/home/shared/datasets": 101},
            pcsv=f"#101,ok,ok,5,0,{20 * TB},,1,0,0,\n",
        )
        self.assertEqual(
            plan(host, {"projects": PROJECT}, "remove"),
            ["lift the limit of project 101 (/home/shared/datasets)"],
        )
        run(host, {"projects": PROJECT}, "remove")
        self.assertIn(["setquota", "-P", "101", "0", "0", "0", "0", "/home"], host.ran)
        self.assertFalse(host.scanned)


class Remove(unittest.TestCase):
    def test_removal_releases_turns_off_and_removes_the_quota_file(self):
        csv = f"alice,ok,ok,10,0,{20 * GB},,1,0,0,\n"
        host = FakeHost(quota_file=True, on=True, csv=csv)
        self.assertEqual(
            plan(host, CFG, "remove"), ["setquota -u alice 0 0 0 0 /", "quotaoff -u /", "remove /aquota.user"]
        )
        run(host, CFG, "remove")
        self.assertEqual(host.removed, ["/aquota.user"])

    def test_nothing_to_remove_where_there_were_none(self):
        self.assertEqual(plan(FakeHost(), CFG, "remove"), [])


class Metrics(unittest.TestCase):
    def test_a_directory_user_is_named_by_uid_not_by_repquotas_enumeration(self):
        # SSSD does not enumerate: repquota's own naming left every directory user a
        # bare number (2026-11-24). Each uid is named one by one; one no account has
        # keeps its number.
        csv = "#1035,ok,ok,4096,0,0,,7,0,0,\n#4242,ok,ok,8,0,0,,1,0,0,\n"
        values = prom.parse(dq.metrics(FakeHost(csv=csv), CFG, 1700000000))
        users = {dict(labels)["user"] for name, labels in values if name == "disk_quota_used_bytes"}
        self.assertEqual(users, {"dana", "4242"})

    def test_an_account_database_that_does_not_answer_exports_no_one_under_a_number(self):
        """sssd down (at boot): every directory uid unresolved. Exported under its number,
        the person's levels vanished and a uid stood with the kernel's limits; and the
        limits were judged against a report missing them. The run fails instead (the
        textfile keeps the last good one; the next run tries again)."""
        csv = "#1035,ok,ok,4096,0,0,,7,0,0,\n"
        host = FakeHost(csv=csv, on=True)
        host.directory = False
        with self.assertRaises(dq.DirectoryDown) as e:
            dq.metrics(host, CFG, 1700000000)
        self.assertIn("1035", str(e.exception))
        with self.assertRaises(dq.DirectoryDown):
            dq.limit_steps(host, "/", CFG, 1700000000)
        host.directory = True
        values = prom.parse(dq.metrics(host, CFG, 1700000000))
        users = {dict(labels)["user"] for name, labels in values if name == "disk_quota_used_bytes"}
        self.assertEqual(users, {"dana"}, "named once it answers")

    def test_usage_hard_from_the_kernel_warn_from_the_configuration(self):
        csv = f"root,ok,ok,1000,0,0,,10,0,0,\nalice,ok,ok,2048,0,{20 * GB},,5,0,500000,\n"
        host = FakeHost(csv=csv, home="rw,prjquota", pcsv=f"#101,ok,ok,7,0,{20 * TB},,1,0,0,\n")
        values = prom.parse(dq.metrics(host, {**CFG, "projects": PROJECT}, 1700000000))

        def get(name, **labels):
            return values.get(prom.key(name, **labels))

        self.assertEqual(get("disk_quota_used_bytes", filesystem="/", user="alice"), str(2048 * 1024))
        self.assertEqual(
            get("disk_quota_limit_bytes", filesystem="/", kind="hard", user="alice"), str(20 * GB * 1024)
        )
        self.assertEqual(
            get("disk_quota_limit_bytes", filesystem="/", kind="warn", user="alice"),
            str(int(20 * GB * 0.9) * 1024),
        )
        self.assertIsNone(get("disk_quota_limit_bytes", filesystem="/", kind="hard", user="root"))
        labels = {"filesystem": "/home", "project": "/home/shared/datasets", "project_id": "101"}
        self.assertEqual(get("disk_quota_project_used_bytes", **labels), str(7 * 1024))
        self.assertEqual(
            get("disk_quota_project_limit_bytes", kind="warn", **labels), str(int(20 * TB * 0.9) * 1024)
        )
        self.assertEqual(get("disk_quota_last_success_timestamp_seconds"), "1700000000")


class Announced(unittest.TestCase):
    """A limit with "from" is told before it is enforced: its levels and
    its date are exported at once, the kernel gets it only from then, and the metrics run
    sets it on the day by itself."""

    LATER = {"filesystems": {"/": {"alice": {**ALICE, "from": NOW + 86400}}}, "release": ["alice"], **LEVELS}
    CSV = "alice,ok,ok,2048,0,0,,5,0,0,\n"

    def values(self, host, now=NOW):
        return prom.parse(dq.metrics(host, self.LATER, now))

    def test_before_its_day_it_is_shown_with_the_day_and_never_set(self):
        host = FakeHost(quota_file=True, on=True, csv=self.CSV)
        self.assertEqual(plan(host, self.LATER), [], "a deploy sets nothing yet")
        self.assertEqual(dq.due_steps(host, self.LATER, NOW), [])
        values = self.values(host)
        labels = {"filesystem": "/", "user": "alice"}
        self.assertEqual(
            values[prom.key("disk_quota_limit_bytes", kind="hard", **labels)], str(20 * GB * 1024)
        )
        self.assertEqual(values[prom.key("disk_quota_limit_bytes", kind="warn", **labels)],
                         str(int(20 * GB * 0.9) * 1024))  # fmt: skip
        self.assertEqual(
            values[prom.key("disk_quota_limit_from_timestamp_seconds", **labels)], str(NOW + 86400)
        )

    def test_on_its_day_the_metrics_run_sets_it_and_the_date_goes(self):
        host = FakeHost(quota_file=True, on=True, csv=self.CSV)
        later = NOW + 86400
        self.assertEqual([t for t, _ in dq.due_steps(host, self.LATER, later)],
                         [f"setquota -u alice 0 {20 * GB} 0 500000 /"])  # fmt: skip
        self.assertEqual(plan(host, self.LATER, now=later), [f"setquota -u alice 0 {20 * GB} 0 500000 /"])
        set_ = FakeHost(quota_file=True, on=True, csv=f"alice,ok,ok,2048,0,{20 * GB},,5,0,500000,\n")
        self.assertNotIn(prom.key("disk_quota_limit_from_timestamp_seconds", filesystem="/", user="alice"),
                         self.values(set_, later), "enforced: no date left")  # fmt: skip

    def test_each_filesystem_says_whether_the_daily_report_shows_it(self):
        """A guard on a host's own disk (unreported) is exported 0; every other one 1, and
        every one when the config predates the key."""
        host = FakeHost(quota_file=True, on=True, csv=self.CSV)
        series = prom.key("disk_quota_filesystem_reported", filesystem="/")
        self.assertEqual(self.values(host)[series], "1")
        self.assertEqual(prom.parse(dq.metrics(host, {**self.LATER, "unreported": ["/"]}, NOW))[series], "0")

    def test_the_metrics_run_never_turns_quotas_on(self):
        for host in (FakeHost(on=False), FakeHost(live="rw,noatime", on=False)):
            with self.subTest(host=host.files["/proc/self/mounts"]):
                self.assertEqual(dq.due_steps(host, self.LATER, NOW), [], "nothing due: left to the deploy")
                [(text, act)] = dq.due_steps(host, self.LATER, NOW + 86400)
                self.assertEqual(text, "set the limits due on /")
                with self.assertRaisesRegex(dq.Error, "disk-quota.yml"):
                    act()
                self.assertFalse(
                    [a for a in host.ran if a[0] in ("setquota", "quotacheck") or a[:2] == ["quotaon", "-u"]]
                )

    def test_a_limit_that_cannot_be_set_fails_the_run_once_the_usage_is_written(self):
        """2026-12-07: it was printed and the run ended well, so no alert said that nobody
        was held to the limit."""

        class Refuses(FakeHost):
            def run(self, argv, check=True, timeout=None):
                if argv[0] == "setquota":
                    raise OSError("setquota: cannot find user")
                return super().run(argv, check, timeout)

        with tempfile.TemporaryDirectory() as tmp:
            cfg = {**self.LATER, "textfile": f"{tmp}/q.prom"}
            for host, now, status in (
                (Refuses, NOW, 0),
                (Refuses, NOW + 86400, 1),
                (FakeHost, NOW + 86400, 0),
            ):
                with self.subTest(host=host, now=now), mock.patch.object(dq, "load_config", lambda _: cfg), \
                        mock.patch.object(dq, "Host", lambda: host(quota_file=True, on=True, csv=self.CSV)), \
                        mock.patch.object(dq.time, "time", lambda: now):  # fmt: skip
                    Path(cfg["textfile"]).unlink(missing_ok=True)
                    self.assertEqual(dq.main(["disk-quota", "c.json", "metrics"]), status)
                    self.assertIn("disk_quota_used_bytes", Path(cfg["textfile"]).read_text())

    def test_a_from_is_not_a_level(self):
        self.assertEqual(dq.levels("x", {"block_hard": "1T", "from": 5}, LEVELS)[1], TB)


class Exceptions(unittest.TestCase):
    """A person's temporary larger limit (people.yml disk_quota_exceptions): FACTOR times
    their limit from its from to its until, set by the metrics run on both days with no
    deploy, and exported while it is configured, so `usage storage` shows its end and an
    alert names one past it."""

    START, END = NOW, NOW + 60 * 86400
    EXC = {"factor": 1.5, "from": NOW, "until": NOW + 60 * 86400}
    CFG = {
        "filesystems": {"/": {"alice": {"block_hard": "40T", "exception": EXC}}},
        "release": ["alice"],
        **LEVELS,
    }
    CSV = f"alice,ok,ok,2048,0,{40 * TB},,5,0,0,\n"

    def test_the_factor_holds_from_its_from_until_its_until(self):
        for now, hard in (
            (self.START - 1, 40 * TB),
            (self.START, 60 * TB),
            (self.END - 1, 60 * TB),
            (self.END, 40 * TB),
        ):
            with self.subTest(now=now):
                self.assertEqual(
                    dq.levels("alice", self.CFG["filesystems"]["/"]["alice"], LEVELS, now)[1], hard
                )
        self.assertEqual(dq.levels("alice", {"block_hard": "40T", "exception": self.EXC}, LEVELS)[1], 40 * TB,
                         "no time: no exception")  # fmt: skip

    def test_the_metrics_run_sets_it_on_its_day_and_takes_it_back_on_its_end(self):
        host = FakeHost(quota_file=True, on=True, csv=self.CSV)
        self.assertEqual([t for t, _ in dq.due_steps(host, self.CFG, self.START)],
                         [f"setquota -u alice 0 {60 * TB} 0 0 /"])  # fmt: skip
        raised = FakeHost(quota_file=True, on=True, csv=f"alice,ok,ok,2048,0,{60 * TB},,5,0,0,\n")
        self.assertEqual(dq.due_steps(raised, self.CFG, self.START + 86400), [])
        self.assertEqual([t for t, _ in dq.due_steps(raised, self.CFG, self.END)],
                         [f"setquota -u alice 0 {40 * TB} 0 0 /"])  # fmt: skip

    def test_it_is_exported_with_its_days_ended_or_not(self):
        raised = FakeHost(quota_file=True, on=True, csv=f"alice,ok,ok,2048,0,{60 * TB},,5,0,0,\n")
        labels = {"filesystem": "/", "user": "alice"}
        for now in (self.START, self.END + 86400):
            with self.subTest(now=now):
                values = prom.parse(dq.metrics(raised, self.CFG, now))
                self.assertEqual(values[prom.key("disk_quota_exception_factor", **labels)], "1.5")
                self.assertEqual(values[prom.key("disk_quota_exception_from_timestamp_seconds", **labels)],
                                 str(self.START))  # fmt: skip
                self.assertEqual(values[prom.key("disk_quota_exception_until_timestamp_seconds", **labels)],
                                 str(self.END))  # fmt: skip
        values = prom.parse(dq.metrics(raised, self.CFG, self.START))
        self.assertEqual(
            values[prom.key("disk_quota_limit_bytes", kind="hard", **labels)], str(60 * TB * 1024)
        )
        self.assertNotIn(prom.key("disk_quota_limit_from_timestamp_seconds", **labels), values, "in force")


# mmlsfs and mmrepquota -Y as Storage Scale 5.2.3 prints them (names changed).
MMLSFS = """mmlsfs::HEADER:version:reserved:reserved:deviceName:fieldName:data:remarks:
mmlsfs::0:1:::fs1:quotasAccountingEnabled:user;group;fileset::
mmlsfs::0:1:::fs1:quotasEnforced:{enforced}::
mmlsfs::0:1:::fs1:defaultQuotasEnabled:user;group;fileset::
mmlsfs::0:1:::fs1:blockSize:16777216::
mmlsfs::0:1:::fs1:perfilesetQuotas:{perfileset}::
mmlsfs::0:1:::fs1:defaultMountPoint:%2Fdata::
"""
MMREPQUOTA_HEAD = (
    "mmrepquota::HEADER:version:reserved:reserved:filesystemName:quotaType:id:name:blockUsage:blockQuota:"
    "blockLimit:blockInDoubt:blockGrace:filesUsage:filesQuota:filesLimit:filesInDoubt:filesGrace:remarks:"
    "quota:defQuota:fid:filesetname:\n"
)


def mmrepquota_row(uid, used, soft, hard, remarks="e"):
    return (
        f"mmrepquota::0:1:::fs1:USR:{uid}:{uid}:{used}:{soft}:{hard}:0:none:7:0:0:0:none:{remarks}:on:on:::\n"
    )


class FakeScale(FakeHost):
    """A node of a Storage Scale cluster: fs1 mounted at /data, and IBM's commands."""

    names = {1035: "dana", 1036: "eve", 1037: "finn"}

    def __init__(self, rows="", enforced="user;group;fileset", perfileset="no", mount="/data"):
        super().__init__()
        self.files["/proc/self/mounts"] = f"/dev/sda4 / ext4 rw 0 0\nfs1 {mount} gpfs rw,relatime 0 0\n"
        self.rows, self.attrs = rows, MMLSFS.format(enforced=enforced, perfileset=perfileset)

    def run(self, argv, check=True, timeout=None):
        if argv[0].startswith(dq.MMFS_BIN):
            self.ran.append(argv)
            command = argv[0].rsplit("/", 1)[1]
            if command == "mmlsfs":
                return self.attrs
            if command == "mmrepquota":
                assert "-n" in argv, "uids named here, as with repquota"
                return MMREPQUOTA_HEAD + self.rows
            return ""
        return super().run(argv, check, timeout)


SCALE = {"filesystems": {"/data": {u: {"block_hard": "40T"} for u in ("dana", "eve")}},
         "release": ["dana", "eve", "finn"], **LEVELS}  # fmt: skip


class StorageScale(unittest.TestCase):
    """IBM Storage Scale: the file system's own user quotas, read with mmrepquota and set
    with mmsetquota from the node that administers them; never turned on here."""

    def test_users_with_the_same_limit_are_set_in_one_command_soft_zero(self):
        host = FakeScale(
            mmrepquota_row(1035, 100, 40 * TB, 40 * TB) + mmrepquota_row(1036, 5, 0, 0, "d_fsys")
        )
        self.assertEqual(plan(host, SCALE), [
            f"{dq.MMFS_BIN}/mmsetquota fs1 --user dana,eve --block 0:{40 * TB}K --files 0:0"])  # fmt: skip
        self.assertFalse([a for a in host.ran if a[0] in ("setquota", "quotaon", "quotacheck", "repquota")])

    def test_a_host_that_matches_needs_nothing(self):
        rows = mmrepquota_row(1035, 1, 0, 40 * TB) + mmrepquota_row(1036, 1, 0, 40 * TB)
        self.assertEqual(plan(FakeScale(rows), SCALE), [])
        self.assertEqual(dq.due_steps(FakeScale(rows), SCALE, NOW), [])

    def test_the_hard_limit_is_rounded_up_to_the_block_size_as_scale_does(self):
        cfg = {**SCALE, "filesystems": {"/data": {"dana": {"block_hard": "1000M"}}}}
        block = 16 * 1024  # KiB: 16 MiB
        rounded = -(-1000 * 1024 // block) * block
        self.assertEqual(plan(FakeScale(mmrepquota_row(1035, 1, 0, rounded)), cfg), [], "reads back as set")
        values = prom.parse(dq.metrics(FakeScale(mmrepquota_row(1035, 1, 0, rounded)), cfg, NOW))
        self.assertEqual(values[prom.key("disk_quota_limit_bytes", kind="hard", filesystem="/data", user="dana")],
                         str(rounded * 1024))  # fmt: skip
        self.assertNotIn(
            prom.key("disk_quota_limit_from_timestamp_seconds", filesystem="/data", user="dana"), values
        )

    def test_a_released_user_goes_back_to_the_default_quota_never_to_none(self):
        rows = (mmrepquota_row(1035, 1, 0, 40 * TB) + mmrepquota_row(1036, 1, 0, 40 * TB)
                + mmrepquota_row(1037, 1, 40 * TB, 40 * TB) + mmrepquota_row(1038, 1, 0, 0))  # fmt: skip
        self.assertEqual(plan(FakeScale(rows), {**SCALE, "release": ["dana", "eve", "finn", "1038"]}),
                         [f"{dq.MMFS_BIN}/mmedquota -d -u finn fs1"])  # fmt: skip
        defaults = mmrepquota_row(1035, 1, 0, 40 * TB) + mmrepquota_row(1036, 1, 0, 40 * TB) \
            + mmrepquota_row(1037, 1, 40 * TB, 40 * TB, "d_fsys")  # fmt: skip
        self.assertEqual(plan(FakeScale(defaults), SCALE), [], "already the file system's default")

    def test_accounts_that_are_not_people_keep_what_scale_holds_for_them(self):
        """A service's account (svc) and a uid no roster names (1038) with limits of
        their own are never given mmsetquota or mmedquota -d, whatever the run; one on
        the default (1040) is not named either."""
        rows = (mmrepquota_row(1035, 1, 0, 40 * TB) + mmrepquota_row(1036, 1, 0, 0)
                + mmrepquota_row(1039, 9, 3 * TB, 3 * TB) + mmrepquota_row(1038, 9, 0, 0)
                + mmrepquota_row(1040, 9, 40 * TB, 40 * TB, "d_fsys"))  # fmt: skip
        host = FakeScale(rows)
        host.names = {**FakeScale.names, 1039: "svc"}
        self.assertEqual(plan(host, SCALE), [
            f"{dq.MMFS_BIN}/mmsetquota fs1 --user eve --block 0:{40 * TB}K --files 0:0"])  # fmt: skip
        self.assertEqual(plan(host, SCALE, "remove"), [f"{dq.MMFS_BIN}/mmedquota -d -u dana fs1"])
        self.assertEqual(
            [t for t, _ in dq.due_steps(host, SCALE, NOW)], plan(host, SCALE), "the metrics run alike"
        )
        values, left = dq.measure(host, SCALE, NOW)
        self.assertEqual(left, {"/data": ["svc", "1038"]})
        for user in ("svc", "1038"):
            self.assertEqual(values[prom.key("disk_quota_left_as_is", filesystem="/data", user=user)], 1)
        self.assertEqual(
            values[prom.key("disk_quota_limit_bytes", kind="hard", filesystem="/data", user="svc")],
            3 * TB * 1024,
        )
        self.assertNotIn(prom.key("disk_quota_left_as_is", filesystem="/data", user="1040"), values)
        self.assertEqual(dq.left_as_is_lines(host, SCALE), ["/data: not a person, left as it is: svc, 1038"])
        self.assertFalse([a for a in host.ran if "svc" in " ".join(a) or "1038" in " ".join(a)])

    def test_quotas_not_enforced_are_refused_and_never_turned_on(self):
        for host, said in (
            (FakeScale(enforced="none"), "not enforced"),
            (FakeScale(enforced="group;fileset"), "not enforced"),
            (FakeScale(perfileset="yes"), "per fileset"),
            (FakeScale(mount="/srv/data"), "not fs1's mount point /data"),
        ):
            with self.subTest(said=said):
                cfg = {
                    **SCALE,
                    "filesystems": {
                        host.files["/proc/self/mounts"].split()[-5]: {"dana": {"block_hard": "1T"}}
                    },
                }
                with self.assertRaisesRegex(dq.Error, said):
                    plan(host, cfg)
                [(text, act)] = dq.due_steps(host, cfg, NOW)
                with self.assertRaisesRegex(dq.Error, "disk-quota.yml"):
                    act()
                self.assertFalse([a for a in host.ran if "mmchfs" in a[0] or "mmsetquota" in a[0]])

    def test_usage_and_limits_by_login_a_negative_usage_as_zero(self):
        rows = mmrepquota_row(1035, 2048, 0, 40 * TB) + mmrepquota_row(1036, -5, 0, 40 * TB)
        values = prom.parse(dq.metrics(FakeScale(rows), SCALE, NOW))
        self.assertEqual(
            values[prom.key("disk_quota_used_bytes", filesystem="/data", user="dana")], str(2048 * 1024)
        )
        self.assertEqual(values[prom.key("disk_quota_used_bytes", filesystem="/data", user="eve")], "0")
        self.assertEqual(values[prom.key("disk_quota_limit_bytes", kind="warn", filesystem="/data", user="dana")],
                         str(int(40 * TB * 0.9) * 1024))  # fmt: skip

    def test_a_person_without_an_account_yet_waits_and_the_rest_are_set(self):
        rows = ""

        class New(FakeScale):
            def has_login(self, login):
                return login != "dana"

        steps = plan(New(rows), SCALE, "apply")
        self.assertIn(f"{dq.MMFS_BIN}/mmsetquota fs1 --user eve --block 0:{40 * TB}K --files 0:0", steps)
        self.assertFalse([s for s in steps if "dana" in s])
        self.assertTrue([s for s in steps if "1 without an account here yet" in s])

    def test_an_exception_is_set_with_mmsetquota_on_its_day(self):
        exc = {"factor": 1.5, "from": NOW, "until": NOW + 86400}
        cfg = {**SCALE, "filesystems": {"/data": {"dana": {"block_hard": "40T", "exception": exc}}}}
        host = FakeScale(mmrepquota_row(1035, 1, 0, 40 * TB))
        self.assertEqual([t for t, _ in dq.due_steps(host, cfg, NOW)],
                         [f"{dq.MMFS_BIN}/mmsetquota fs1 --user dana --block 0:{60 * TB}K --files 0:0"])  # fmt: skip
        self.assertEqual(dq.due_steps(host, cfg, NOW + 86400), [], "ended: 40T again, as set")

    def test_removal_gives_back_the_default_and_leaves_quotas_on(self):
        rows = mmrepquota_row(1035, 1, 0, 40 * TB) + mmrepquota_row(1036, 1, 0, 0, "i")
        self.assertEqual(plan(FakeScale(rows), SCALE, "remove"), [f"{dq.MMFS_BIN}/mmedquota -d -u dana fs1"])

    def test_a_listing_without_a_figure_is_an_error_never_a_zero(self):
        host = FakeScale()
        host.rows = ""
        head = MMREPQUOTA_HEAD.replace("blockLimit:", "")
        host.run = lambda argv, check=True, timeout=None: (
            head + "mmrepquota::0:1:::fs1:USR:1035:1035:1:0:0:none:7:0:0:0:none:e:on:on:::\n"
            if argv[0].endswith("mmrepquota") else FakeScale.run(host, argv, check, timeout))  # fmt: skip
        with self.assertRaisesRegex(dq.Error, "blockLimit"):
            dq.metrics(host, SCALE, NOW)


class Cli(unittest.TestCase):
    def test_usage(self):
        for argv in (["x"], ["x", "c.json"], ["x", "c.json", "metrics", "--check"], ["x", "c.json", "nope"]):
            with self.subTest(argv=argv):
                self.assertEqual(dq.main(argv), 2)


class Scan(unittest.TestCase):
    """The weekly scan weighs each base's folders (cluster_tools.cleanup) and writes them."""

    def test_old_large_folders_are_named_recent_ones_never(self):
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            now = 2_000_000_000
            for rel, days in (("alice/old/a.bin", 200), ("alice/live/b.bin", 2), ("bob/stuff/c.bin", 90)):
                path = os.path.join(tmp, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as f:
                    f.write(b"x" * 10)
                os.utime(path, (now - days * 86400, now - days * 86400))

            class Real(dq.Host):
                def owner(self, uid):
                    return "someone"

            cfg = {
                "scan": {tmp: [os.path.join(tmp, "*")]},
                "scan_top": 5,
                "scan_max_entries": 1000,
                "stale_days": 60,
            }
            text = prom.render(dq.scan(Real(), cfg, now))
            named = [line for line in text.splitlines() if line.startswith("disk_cleanup_candidate_bytes")]
            self.assertEqual(len(named), 2)
            self.assertTrue(any("/alice/old" in n for n in named) and any("/bob/stuff" in n for n in named))
            self.assertFalse([n for n in named if "/alice/live" in n], "recent: never a candidate")
            sized = [line for line in text.splitlines() if line.startswith("disk_folder_bytes")]
            self.assertEqual(len(sized), 3, "every folder is sized, the recent one too, from the one walk")
            self.assertTrue(any("/alice/live" in n for n in sized))

    def test_the_kept_collaboration_folders_last_use_comes_from_the_same_walk(self):
        """2026-12-17: the shared space's collaboration folders are never removed, and one
        unused past the stale time is told to the administrators (ProjectFolderUnused);
        a walk cut short says nothing of them (it would miss their latest use)."""
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            now = 2_000_000_000
            for rel, days in (("shared/projects/old/a/x.bin", 90), ("shared/projects/live/y.bin", 2),
                              ("alice/z.bin", 1)):  # fmt: skip
                path = os.path.join(tmp, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                Path(path).write_bytes(b"x")
                os.utime(path, (now - days * 86400, now - days * 86400))

            class Real(dq.Host):
                def owner(self, uid):
                    return "someone"

            projects = os.path.join(tmp, "shared/projects")
            cfg = {"scan": {tmp: [os.path.join(tmp, "*"), os.path.join(projects, "*")]}, "scan_top": 5,
                   "scan_max_entries": 1000, "stale_days": 60, "scan_folders": [projects, "/nowhere"]}  # fmt: skip

            def uses():
                text = prom.render(dq.scan(Real(), cfg, now))
                return sorted(line for line in text.splitlines() if line.startswith("project_folder"))

            self.assertEqual(uses(), [
                f'project_folder_last_used_timestamp_seconds{{filesystem="{tmp}",project="live"}} {now - 2 * 86400}',
                f'project_folder_last_used_timestamp_seconds{{filesystem="{tmp}",project="old"}} {now - 90 * 86400}',
                f'project_folder_stale_seconds{{filesystem="{tmp}"}} {60 * 86400}',
            ])  # fmt: skip
            cfg["scan_max_entries"] = 2
            self.assertEqual(uses(), [], "a walk cut short")


class Accounting(unittest.TestCase):
    """The weekly walk adds up each limited person's blocks and inodes and compares them
    with the kernel's accounting before and after it: a drift no unmount is needed to see."""

    def tree(self, tmp):
        import os

        os.makedirs(os.path.join(tmp, "home", "me", "d"))
        for name in ("a", "b"):
            with open(os.path.join(tmp, "home", "me", "d", name), "wb") as f:
                f.write(b"x" * 100000)
        os.link(os.path.join(tmp, "home", "me", "d", "a"), os.path.join(tmp, "home", "me", "hard"))
        # A base inside another: walked once, as itself.
        os.makedirs(os.path.join(tmp, "home", "shared", "projects", "p"))
        with open(os.path.join(tmp, "home", "shared", "projects", "p", "c"), "wb") as f:
            f.write(b"y" * 100000)

    def run_scan(self, tmp, kernel_kib, kernel_files, max_entries=1000):
        import os

        home = os.path.join(tmp, "home")
        reads = []

        class Real(dq.Host):
            def owner(self, uid):
                return "me" if uid == os.getuid() else str(uid)

            def run(self, argv, check=True, timeout=None):
                reads.append(argv)
                k = kernel_kib[min(len(reads) - 1, len(kernel_kib) - 1)]
                return CSV_HEAD + f"#{os.getuid()},--,--,{k},0,0,,{kernel_files},0,0,\n"

        cfg = {"scan": {home: [os.path.join(home, "*"), os.path.join(home, "shared", "projects", "*")]},
               "filesystems": {home: {"me": {"block_hard": "1T"}}},
               "scan_top": 5, "scan_max_entries": max_entries, "stale_days": 60}  # fmt: skip
        return dq.scan(Real(), cfg, NOW), reads

    def blocks(self, tmp):
        import os

        seen, total, files = set(), 0, 0
        for d, dirs, names in os.walk(os.path.join(tmp, "home")):
            for n in [*dirs, *names]:
                st = os.lstat(os.path.join(d, n))
                if (st.st_dev, st.st_ino) in seen:
                    continue
                seen.add((st.st_dev, st.st_ino))
                total, files = total + st.st_blocks * 512, files + 1
        return total, files

    def test_a_count_between_the_kernels_two_is_no_drift_and_one_outside_is(self):
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            self.tree(tmp)
            found, files = self.blocks(tmp)  # every directory and file below home, the link once
            labels = {"filesystem": os.path.join(tmp, "home"), "user": "me"}
            values, reads = self.run_scan(tmp, [found // 1024, found // 1024], files)
            self.assertEqual(
                [r[0] for r in reads], ["repquota", "repquota"], "read before and after the walk"
            )
            self.assertEqual(values[prom.key("disk_quota_scan_used_bytes", **labels)], found,
                             "a hard link once, a nested base once, the directories too")  # fmt: skip
            self.assertEqual(values[prom.key("disk_quota_scan_used_inodes", **labels)], files)
            self.assertEqual(values[prom.key("disk_quota_accounting_drift_bytes", **labels)], 0)
            self.assertEqual(values[prom.key("disk_quota_accounting_drift_inodes", **labels)], 0)
            # The kernel says 1 GiB more than there is, before and after: drift.
            values, _ = self.run_scan(tmp, [found // 1024 + 1048576] * 2, files + 7)
            self.assertEqual(values[prom.key("disk_quota_accounting_drift_bytes", **labels)], -(1 << 30))
            self.assertEqual(values[prom.key("disk_quota_accounting_drift_inodes", **labels)], -7)
            # It grew during the walk from below to above the count: between, no drift.
            values, _ = self.run_scan(tmp, [found // 1024 - 100, found // 1024 + 100], files)
            self.assertEqual(values[prom.key("disk_quota_accounting_drift_bytes", **labels)], 0)

    def test_a_walk_cut_short_compares_nothing(self):
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            self.tree(tmp)
            values, _ = self.run_scan(tmp, [1, 1], 1, max_entries=2)
            home = os.path.join(tmp, "home")
            self.assertEqual(values[prom.key("disk_quota_scan_complete", filesystem=home)], 0)
            self.assertFalse([k for k in values if "accounting_drift" in k])

    def test_a_repquota_without_a_column_is_an_error_never_a_zero(self):
        with self.assertRaisesRegex(dq.Error, "BlockHardLimit"):
            dq.report("User,BlockUsed,BlockSoftLimit,FileUsed,FileSoftLimit,FileHardLimit\n#1000,5,0,1,0,0\n")

    def test_drift_is_the_distance_to_the_kernels_two_counts(self):
        self.assertEqual(dq.drift(5, 4, 6), 0)
        self.assertEqual(dq.drift(10, 4, 6), 4)
        self.assertEqual(dq.drift(1, 6, 4), -3)


class Increases(unittest.TestCase):
    """The temporary increases (cluster_tools.disk_increase) as the tool sets them."""

    def test_the_bots_request_is_in_the_kernel_at_once_and_giving_back_too(self):
        with tempfile.TemporaryDirectory() as scratch:
            rule = {"amount": 10 * 1024**3, "places": 5, "guaranteed_days": 30, "max_days": 90,
                    "notice_days": 3, "fill": 0.8}  # fmt: skip
            cfg = {**CFG, "increase": {"filesystem": "/", "state": f"{scratch}/i.json", "rule": rule}}
            host = FakeHost(quota_file=True, on=True, csv=f"alice,ok,ok,{GB},0,{20 * GB},,10,0,500000,\n")
            host.space = lambda mount: (100 * 1024**4, 1024**4)

            def limits():
                return [r for r in host.ran if r[0] == "setquota"]

            said = dq.serve(host, cfg, "ask alice 'a dataset'", NOW)
            self.assertEqual([r["user"] for r in said["running"]], ["alice"])
            self.assertEqual(limits(), [["setquota", "-u", "alice", "0", str(30 * GB), "0", "750000", "/"]])
            values = dq.measure(host, dq.with_increases(cfg, NOW), NOW)[0]
            self.assertEqual(
                values[prom.key("disk_quota_increase_bytes", filesystem="/", user="alice")], rule["amount"]
            )
            host.csv = f"alice,ok,ok,{GB},0,{30 * GB},,10,0,750000,\n"
            dq.serve(host, cfg, "back alice", NOW + 60)
            self.assertEqual(limits()[-1], ["setquota", "-u", "alice", "0", str(20 * GB), "0", "500000", "/"])

    def test_a_host_that_gives_none_refuses_the_request(self):
        with self.assertRaisesRegex(dq.Error, "no increases"):
            dq.serve(FakeHost(), CFG, "list", NOW)


if __name__ == "__main__":
    unittest.main()
