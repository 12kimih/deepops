"""scripts/deepops/slurm_snapshot.py: export, compare and config drafts, against a fake
Slurm that answers as the real commands do (synthetic data only).

The fake keeps sacctmgr's quirks: an option or format field it does not take exits 0 with
an error and no rows; `show event all` is refused; privileged queries print an error.
"""

import contextlib
import copy
import io
import os
import stat
import subprocess
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
import slurm_snapshot as snap  # noqa: E402

CLUSTER = "testcluster"
CONFIG = f"""Configuration data as of 2026-02-15T00:00:00
AccountingStorageTRES   = cpu,mem,energy,node,billing,fs/disk,vmem,pages,gres/gpu
ClusterName             = {CLUSTER}
KillWait                = 30 sec
SLURM_CONF              = /etc/slurm/slurm.conf
"""
# Headers as sacctmgr prints them for a format field, where they differ (sacctmgr's
# _get_print_field, 26.05).
HEADER = {
    "Fairshare": "Share",
    "GrpSubmitJobs": "GrpSubmit",
    "MaxSubmitJobs": "MaxSubmit",
    "MaxSubmitJobsPA": "MaxSubmitPA",
    "MaxSubmitJobsPU": "MaxSubmitPU",
    "MinPrioThresh": "MinPrioThres",
    "DefaultQOS": "Def QOS",
    "DefaultAccount": "Def Acct",
    "DefaultWCKey": "Def WCKey",
    "AdminLevel": "Admin",
    "UsageThreshold": "UsageThres",
    "MinPrioThreshold": "MinPrioThres",
    "Description": "Descr",
    "NodeNames": "NodeName",
    "ClusterNodes": "Cluster Nodes",
    "Start": "TimeStart",
    "End": "TimeEnd",
}
ASSOC_FIELDS = set(snap.ASSOC_FORMAT.split(","))

QOS = [
    {"Name": "normal", "ID": "1", "UsageFactor": "1.000000", "PreemptMode": "cluster", "MaxSubmitPU": "200",
     "Descr": "normal qos"},
    {"Name": "low", "ID": "2", "UsageFactor": "1.000000", "PreemptMode": "cluster", "MaxWall": "1-00:00:00",
     "MaxTRESPU": "cpu=64,mem=256G", "Descr": "default tier"},
    {"Name": "high", "ID": "3", "Priority": "10000", "Preempt": "low", "UsageFactor": "1.000000",
     "PreemptMode": "cluster", "GrpTRES": "gres/gpu=8", "MaxTRES": "gres/gpu=4", "MinTRES": "gres/gpu=1",
     "Descr": "team tier"},
]  # fmt: skip
# Associations: their own values (wopl) and what Slurm resolves (inherited from parents).
OWN = [
    {"Account": "root", "Share": "1", "QOS": "normal", "Def QOS": "", "ID": "1"},
    {"Account": "root", "User": "root", "Share": "1", "QOS": "normal", "ID": "2"},
    {"Account": "lab", "ParentName": "root", "Share": "parent", "QOS": "low", "Def QOS": "low", "MaxSubmit": "500",
     "ID": "3"},
    {"Account": "team-a", "ParentName": "lab", "Share": "1", "QOS": "high,low", "ID": "4"},
    {"Account": "team-b", "ParentName": "lab", "Share": "1", "MaxJobs": "5", "ID": "5"},
    {"Account": "team-a", "User": "alice", "Share": "1", "MaxJobs": "2", "ID": "6"},
    {"Account": "team-b", "User": "alice", "Share": "1", "QOS": "low", "ID": "7"},
    {"Account": "team-a", "User": "bob", "Share": "1", "QOS": "high", "ID": "8"},
    {"Account": "team-a", "User": "bob", "Partition": "gpu", "Share": "1", "QOS": "high", "ID": "9"},
    {"Account": "team-b", "User": "carol", "Share": "1", "GrpJobs": "4", "Comment": "moved", "ID": "10"},
    {"Account": "team-b", "User": "grace.h", "Share": "1", "ID": "11"},
    {"Account": "team-a", "User": "root", "Share": "1", "ID": "12"},
]  # fmt: skip


def effective(own):
    """OWN with each association's unset QoS, default QoS and MaxSubmit from its parent."""
    rows = copy.deepcopy(own)
    accounts = {r["Account"]: r for r in rows if not r.get("User")}
    for r in rows:
        parent = accounts.get(r["Account"]) if r.get("User") else accounts.get(r.get("ParentName"))
        seen = set()
        while parent and parent["Account"] not in seen:
            seen.add(parent["Account"])
            for key in ("QOS", "Def QOS", "MaxSubmit"):
                if not r.get(key) and parent.get(key):
                    r[key] = parent[key]
            parent = accounts.get(parent.get("ParentName"))
    return rows


ACCOUNTS = {"root": "default root account", "lab": "all teams", "team-a": "team a", "team-b": "team b"}
USERS = {"root": "root", "alice": "team-a", "bob": "team-a", "carol": "team-b", "grace.h": "team-b"}
FIELDS = ["Account", "AllocTRES", "Cluster", "DBIndex", "Elapsed", "ElapsedRaw", "End", "GID", "Group", "JobID",
          "JobIDRaw", "JobName", "Partition", "QOS", "Start", "State", "Submit", "SubmitLine", "UID", "User",
          "WorkDir"]  # fmt: skip


def job(jid, db, user, uid, months, state="COMPLETED", step=None, **extra):
    rec = {
        "Account": "team-a", "AllocTRES": "cpu=2,gres/gpu=1", "Cluster": CLUSTER, "DBIndex": str(db),
        "Elapsed": "00:10:00", "ElapsedRaw": "600", "End": f"{months[-1]}-20T10:10:00", "GID": str(uid),
        "Group": user, "JobID": jid if step is None else f"{jid}.{step}", "JobIDRaw": jid if step is None else f"{jid}.{step}",
        "JobName": "train", "Partition": "batch", "QOS": "low", "Start": f"{months[0]}-05T10:00:00",
        "State": state, "Submit": f"{months[0]}-05T09:00:00", "SubmitLine": "sbatch run.sh", "UID": str(uid),
        "User": user, "WorkDir": f"/home/{user}",
    }  # fmt: skip
    if state == "RUNNING":
        rec["End"] = "Unknown"
    rec.update(extra)
    return {"months": months, "rec": rec}


def jobs():
    return [
        job("101", 1001, "alice", 1001, ["2026-01"], SubmitLine="sbatch --wrap='sort a | uniq'"),
        job("101", 1001, "alice", 1001, ["2026-01"], step="batch"),
        job("102", 1002, "bob", 1002, ["2026-01", "2026-02"]),
        job("103", 1003, "alice", 1001, ["2026-01"], SubmitLine="sbatch --wrap='echo a\necho b | cat'"),
        job("104", 1004, "bob", 1002, ["2026-01"], state="REQUEUED"),
        job("104", 1005, "bob", 1002, ["2026-02"]),
        job("105", 1006, "alice", 1001, ["2026-02"], state="RUNNING"),
    ]


class FakeSlurm:
    """The read-only commands an export runs, answered from data; every call recorded."""

    def __init__(self):
        self.qos = copy.deepcopy(QOS)
        self.own = copy.deepcopy(OWN)
        self.jobs = jobs()
        self.fields = list(FIELDS)
        self.extra_expected = []
        self.listing = (0, "")  # sacct -X: its exit code and error, after what it printed
        self.broken = {}  # entity -> (rc, stderr): answers with no rows
        self.sshare_usage = {"alice": "1000", "bob": "500"}
        self.cluster_row = {"Cluster": CLUSTER, "ControlHost": "10.0.0.1", "RPC": "9984"}
        self.calls = []
        self.version = "23.11.0"

    def table(self, fmt, rows):
        names = [HEADER.get(f, f) for f in fmt.split(",")]
        return "\n".join(["|".join(names)] + ["|".join(r.get(n, "") for n in names) for r in rows]) + "\n"

    def sacctmgr(self, args):
        fmt = next((a.split("=", 1)[1] for a in args if a.startswith("format=")), "")
        if "event" in args and not any(a in ("event=cluster", "event=node") for a in args):
            return 1, "", " Unknown event type: 'all'  Valid events are Cluster and Node.\n"
        for field in fmt.split(","):
            if field.lower() == "lft":
                return 0, "", f"Unknown field '{field}'\n"
        kind = args[1]
        if kind == "assoc":
            kind = "assoc-own" if "wopl" in args else "assoc"
        if kind in self.broken:
            rc, err = self.broken[kind]
            return rc, "", err
        own = [
            {**r, "Cluster": CLUSTER, "User": r.get("User", ""), "Partition": r.get("Partition", "")}
            for r in self.own
        ]
        if kind == "assoc":
            return 0, self.table(fmt, effective(own)), ""
        if kind == "assoc-own":
            return 0, self.table(fmt, own), ""
        if kind == "qos":
            return 0, self.table(fmt, self.qos), ""
        if kind == "tres":
            return (
                0,
                self.table(fmt, [{"Type": "cpu", "ID": "1"}, {"Type": "gres", "Name": "gpu", "ID": "1001"}]),
                "",
            )
        if kind == "cluster":
            return 0, self.table(fmt, [self.cluster_row]), ""
        if kind == "account":
            rows = [{**r, "Descr": ACCOUNTS[r["Account"]], "Org": "org"} for r in effective(own)]
            return 0, self.table(fmt, rows), ""
        if kind == "user":
            rows = [{**r, "Def Acct": USERS[r["User"]], "Admin": "None"} for r in effective(own) if r["User"]]
            return 0, self.table(fmt, rows), ""
        if kind in ("problem", "wckey"):
            return 1, "", "sacctmgr: error: Access/permission denied\n"
        if kind == "dump":
            return 1, "", " Your user does not have sufficient privileges to dump clusters.\n"
        return 0, self.table(fmt, []), ""

    def sacct(self, args):
        if args == ["-e"]:
            return 0, "  ".join(self.fields) + "\n", ""
        opt = {args[i]: args[i + 1] for i in range(len(args) - 1) if args[i] in ("-S", "-E", "-o", "-j")}
        if "-X" in args:
            rows = {
                (j["rec"]["JobIDRaw"], j["rec"]["Submit"])
                for j in self.jobs
                if "." not in j["rec"]["JobIDRaw"]
            }
            rows |= {(jid, "2026-01-01T00:00:00") for jid in self.extra_expected}
            return self.listing[0], "".join(f"{a}|{b}\n" for a, b in sorted(rows)), self.listing[1]
        delimiter = next(a.split("=", 1)[1] for a in args if a.startswith("--delimiter="))
        fields = opt["-o"].split(",")
        if "-j" in opt:
            named = opt["-j"].split(",")
            rows = [j["rec"] for j in self.jobs if j["rec"]["JobIDRaw"].split(".")[0] in named]
        else:
            rows = [j["rec"] for j in self.jobs if opt["-S"][:7] in j["months"]]
        lines = [delimiter.join(fields)] + [delimiter.join(r.get(f, "") for f in fields) for r in rows]
        return 0, "\n".join(lines) + "\n", ""

    def __call__(self, argv):
        self.calls.append(argv)
        cmd, args = argv[0], argv[1:]
        if args == ["--version"]:
            return 0, f"slurm {self.version}\n", ""
        if cmd == "scontrol":
            return 0, CONFIG if args == ["show", "config"] else "", ""
        if cmd == "sacctmgr":
            if args[:2] == ["-n", "dump"]:
                return self.sacctmgr(["show", "dump"])
            return self.sacctmgr(args[1:])
        if cmd == "sshare":
            rows = [
                "Account|User|RawShares|NormShares|RawUsage|NormUsage|EffectvUsage|FairShare|LevelFS|GrpTRESMins|TRESRunMins"
            ]
            rows += [f" team-a|{u}|1|0.5|{n}|||||" for u, n in sorted(self.sshare_usage.items())]
            return 0, "\n".join(rows) + "\n", ""
        if cmd == "sacct":
            return self.sacct(args)
        return 127, "", f"{cmd}: not found\n"


def export(directory, fake, conf=None):
    return snap.export(directory, run=fake, conf_dirs=conf or {}, pause=0, today=date(2026, 2, 15))


class Export(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "snap"

    def test_a_whole_export_is_private_and_checksummed(self):
        fake = FakeSlurm()
        ok, summary = export(self.dir, fake)
        self.assertTrue(ok, summary["problems"])
        self.assertEqual(stat.S_IMODE(self.dir.stat().st_mode), 0o700)
        for path in self.dir.rglob("*"):
            mode = stat.S_IMODE(path.stat().st_mode)
            self.assertEqual(mode, 0o700 if path.is_dir() else 0o600, path)
        self.assertEqual(snap.snapshot_state(self.dir), [])
        self.assertEqual(summary["jobs"], {"exported": 5, "expected": 5, "missing": 0})
        self.assertEqual((self.dir / "STATUS").read_text(), "ok\n")

    def test_events_are_asked_per_kind_and_never_with_lft(self):
        fake = FakeSlurm()
        export(self.dir, fake)
        events = [c for c in fake.calls if "event" in c]
        self.assertEqual(
            sorted(a for c in events for a in c if a.startswith("event=")), ["event=cluster", "event=node"]
        )
        # A path is the test's own temporary directory, whose random name may hold "lft".
        self.assertFalse([c for c in fake.calls if any("lft" in a.lower() for a in c if "/" not in a)])
        self.assertFalse([c for c in fake.calls if "runawayjobs" in c])
        months = [c for c in fake.calls if c[0] == "sacct" and "-D" in c]
        self.assertEqual([c[c.index("-S") + 1][:7] for c in months], ["2026-01", "2026-02"])
        for c in months:
            self.assertIn("--noconvert", c)
            self.assertEqual(c[c.index("-o") + 1], ",".join(FIELDS))

    def test_an_entity_without_rows_fails_whatever_the_exit_code(self):
        fake = FakeSlurm()
        fake.broken["assoc"] = (0, "Unknown field 'lft'\n")
        ok, summary = export(self.dir, fake)
        self.assertFalse(ok)
        self.assertIn("sacctmgr show assoc: no rows (Unknown field 'lft')", (self.dir / "STATUS").read_text())

    def test_a_privileged_query_is_recorded_not_a_failure(self):
        ok, summary = export(self.dir, FakeSlurm())
        self.assertTrue(ok, summary["problems"])
        privileged = (self.dir / "PRIVILEGED").read_text()
        self.assertIn("show problem", privileged)
        self.assertIn("dump", privileged)

    def test_a_job_in_no_month_fails_the_export(self):
        fake = FakeSlurm()
        fake.extra_expected = ["99"]
        ok, summary = export(self.dir, fake)
        self.assertFalse(ok)
        self.assertEqual((self.dir / "COVERAGE").read_text(), "jobs: 6 expected, 5 exported, 1 missing\n")
        self.assertEqual((self.dir / "sacct" / "jobids-missing.txt").read_text(), "99\n")
        self.assertTrue(snap.snapshot_state(self.dir))

    def test_a_job_between_two_months_is_asked_for_by_name(self):
        """One cancelled before its --begin, with the turn of the month between the two."""
        fake = FakeSlurm()
        job = next(j for j in fake.jobs if "." not in j["rec"]["JobIDRaw"])
        job["months"] = []
        ok, summary = export(self.dir, fake)
        self.assertTrue(ok, summary)
        self.assertIn(" 0 missing", (self.dir / "COVERAGE").read_text())
        named = [c[c.index("-j") + 1] for c in fake.calls if c[0] == "sacct" and "-j" in c]
        self.assertEqual(named, [job["rec"]["JobIDRaw"]])
        header, records = snap.sacct_records(
            (self.dir / "sacct" / "no-month-1.psv").read_text(), snap.SACCT_DELIMITER
        )
        self.assertIn(job["rec"]["JobIDRaw"], [of[header.index("JobIDRaw")] for of, _ in records])

    def test_a_job_list_cut_short_fails_the_export(self):
        """The jobs it did print were taken for all, and none was missing."""
        fake = FakeSlurm()
        fake.listing = (1, "sacct: error: slurmdbd: the connection was lost\n")
        ok, summary = export(self.dir, fake)
        self.assertFalse(ok)
        self.assertIn("sacct -X stopped after 5 jobs", (self.dir / "STATUS").read_text())

    def test_records_with_the_delimiter_or_newlines_inside_parse(self):
        ok, _ = export(self.dir, FakeSlurm())
        text = (self.dir / "sacct" / "2026-01.psv").read_text()
        header, records = snap.sacct_records(text, snap.SACCT_DELIMITER)
        lines = [dict(zip(header, f)) for f, _ in records]
        self.assertEqual(lines[3]["SubmitLine"], "sbatch --wrap='echo a\necho b | cat'")
        # The same records with "|" between fields, as an older export wrote them.
        legacy = text.replace(snap.SACCT_DELIMITER, "|")
        header, records = snap.sacct_records(legacy, "|")
        parsed = [f for f, _ in records]
        self.assertNotIn(None, parsed)
        self.assertEqual(dict(zip(header, parsed[0]))["SubmitLine"], "sbatch --wrap='sort a | uniq'")
        self.assertEqual(dict(zip(header, parsed[3]))["JobIDRaw"], "103")

    def test_config_files_are_copied_and_unreadable_ones_recorded(self):
        conf = Path(self.tmp.name) / "etc"
        conf.mkdir()
        (conf / "slurm.conf").write_text("ClusterName=testcluster\n")
        secret = conf / "slurmdbd.conf"
        secret.write_text("StoragePass=x\n")
        secret.chmod(0)
        if os.access(secret, os.R_OK):
            self.skipTest("running as root: every file is readable")
        ok, _ = export(self.dir, FakeSlurm(), {"etc": conf})
        self.assertEqual((self.dir / "conf" / "etc" / "slurm.conf").read_text(), "ClusterName=testcluster\n")
        self.assertFalse((self.dir / "conf" / "etc" / "slurmdbd.conf").exists())
        self.assertIn("slurmdbd.conf: not readable", (self.dir / "PRIVILEGED").read_text())

    def test_an_export_never_writes_into_a_directory_with_files(self):
        self.dir.mkdir()
        (self.dir / "x").write_text("")
        with self.assertRaises(SystemExit):
            export(self.dir, FakeSlurm())


class Compare(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old = Path(self.tmp.name) / "old"
        self.assertTrue(export(self.old, FakeSlurm())[0])

    def new(self, change=None):
        fake = FakeSlurm()
        # Since OLD: the running job finished, and a new one ran.
        for j in fake.jobs:
            if j["rec"]["JobIDRaw"] == "105":
                j["rec"].update(State="COMPLETED", End="2026-02-14T00:00:00", Elapsed="1-00:00:00")
        fake.jobs.append(job("106", 1007, "bob", 1002, ["2026-02"]))
        if change:
            change(fake)
        path = Path(self.tmp.name) / "new"
        shutil.rmtree(path, ignore_errors=True)  # each call's export is a new one
        self.assertTrue(export(path, fake)[0])
        return snap.compare(self.old, path)

    def test_only_new_jobs_is_no_loss(self):
        report = self.new()
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["jobs"]["new_jobs_since"], 1)
        self.assertEqual(report["jobs"]["missing"], 0)
        self.assertEqual(report["entities"]["qos"]["missing"], [])
        # What neither export was allowed to read is no part of "nothing lost".
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            snap.print_compare(report)
        self.assertRegex(said.getvalue(), r"not read in OLD, so not compared: .*show wckey")
        self.assertIn("result: nothing lost of what both could read", said.getvalue())

    def test_a_lost_job_is_a_loss(self):
        report = self.new(lambda f: setattr(f, "jobs", [j for j in f.jobs if j["rec"]["JobIDRaw"] != "103"]))
        self.assertFalse(report["ok"])
        self.assertEqual(report["jobs"]["missing"], 1)
        self.assertEqual(report["jobs"]["examples"]["missing"], ["103@1003"])

    def test_a_changed_job_field_is_a_loss_named_by_field(self):
        def change(f):
            f.jobs[2]["rec"]["Partition"] = "other"

        report = self.new(change)
        self.assertFalse(report["ok"])
        self.assertEqual(report["jobs"]["changed_by_field"], {"Partition": 1})
        report = snap.compare(self.old, Path(self.tmp.name) / "new", ["Partition"])
        self.assertTrue(report["ok"], report)

    def test_a_field_only_one_release_lists_is_not_compared(self):
        def change(f):
            f.fields.append("QOSReq")

        report = self.new(change)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["jobs"]["fields_not_compared"]["only_new"], ["QOSReq"])

    def test_a_release_that_shows_a_value_differently_compares_it_as_the_older_shows_it(self):
        # sacct before 25.11 showed an exit code of 128 or more less 128 (print.c); the
        # database kept it whole, and 25.11 shows it so.
        def exits(shown):
            def change(f):
                f.fields.append("ExitCode")
                for j, code in zip(f.jobs, shown):
                    j["rec"]["ExitCode"] = code

            return change

        older = ["7:0", "0:0", "126:0", "1:0", "0:9", "0:0", "0:0"]
        self.old = Path(self.tmp.name) / "old-exits"
        fake = FakeSlurm()
        exits(older)(fake)
        self.assertTrue(export(self.old, fake)[0])

        def newer(f, shown):
            f.version = "26.05.6"
            exits(shown)(f)

        report = self.new(lambda f: newer(f, ["135:0", "128:0", "254:0", "1:0", "0:9", "0:0", "0:0"]))
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["jobs"]["shown_as_old"], ["ExitCode (sacct 25.11)"])
        # A code that differs in what both would show is still a change.
        report = self.new(lambda f: newer(f, ["135:0", "0:0", "254:0", "2:0", "0:9", "0:0", "0:0"]))
        self.assertEqual((report["ok"], report["jobs"]["changed_by_field"]), (False, {"ExitCode": 1}))
        # Both before 25.11: compared as shown.
        report = self.new(lambda f: exits(["135:0", "0:0", "126:0", "1:0", "0:9", "0:0", "0:0"])(f))
        self.assertEqual((report["ok"], report["jobs"]["shown_as_old"]), (False, []))

    def test_a_canceller_shown_by_name_since_26_11_is_no_change(self):
        """sacct shows who cancelled a job by name from 26.11 on, by uid before it."""
        shown = snap._canceller_before_26_11
        self.assertEqual(shown("CANCELLED by root"), "CANCELLED by 0")
        for same in ("CANCELLED by 1035", "CANCELLED", "COMPLETED", "CANCELLED by no-such-person"):
            self.assertEqual(shown(same), same)
        self.assertIn(((26, 11), "State", shown), snap.SACCT_DISPLAY)

    def test_a_name_resolved_differently_is_reported_not_lost(self):
        def change(f):
            for j in f.jobs:
                if j["rec"]["User"] == "bob":
                    j["rec"]["User"] = "1002"

        report = self.new(change)
        self.assertTrue(report["ok"], report)
        self.assertGreater(report["jobs"]["names_resolved_differently"], 0)

    def test_a_changed_qos_limit_or_a_lost_association_is_a_loss(self):
        def change(f):
            f.qos[1]["MaxWall"] = "2-00:00:00"
            f.own = [r for r in f.own if r.get("User") != "carol"]

        report = self.new(change)
        self.assertFalse(report["ok"])
        self.assertEqual(report["entities"]["qos"]["changed"], [{"row": "low", "columns": ["MaxWall"]}])
        self.assertIn(f"{CLUSTER}/team-b/carol", report["entities"]["assoc"]["missing"])

    def test_the_controller_registering_elsewhere_is_no_loss(self):
        def change(f):
            f.cluster_row = {"Cluster": CLUSTER, "ControlHost": "10.0.0.2", "RPC": "10752"}

        report = self.new(change)
        self.assertTrue(report["ok"], report)
        self.assertIn("RPC", report["entities"]["cluster"]["ignored"])

    def test_sshare_usage_is_reported_never_a_loss(self):
        def change(f):
            f.sshare_usage = {"alice": "400", "bob": "900"}

        report = self.new(change)
        self.assertTrue(report["ok"], report)
        self.assertEqual((report["sshare"]["decayed"], report["sshare"]["grown"]), (1, 1))

    def test_an_incomplete_snapshot_is_refused(self):
        (self.old / "STATUS").write_text("1 job(s) sacct -X knows are in no file of the export\n")
        path = Path(self.tmp.name) / "new"
        export(path, FakeSlurm())
        report = snap.compare(self.old, path)
        self.assertFalse(report["ok"])
        self.assertTrue(report["incomplete"])

    def test_the_command_line_exits_by_the_result(self):
        path = Path(self.tmp.name) / "new"
        export(path, FakeSlurm())
        script = ROOT / "scripts" / "deepops" / "slurm_snapshot.py"
        done = subprocess.run(
            [sys.executable, str(script), "compare", str(self.old), str(path), "--json"],
            capture_output=True, text=True, timeout=bounds.CHILD, check=False,
        )  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        (path / "sacct" / "2026-01.psv").write_text("damaged\n")
        done = subprocess.run(
            [sys.executable, str(script), "compare", str(self.old), str(path)],
            capture_output=True, text=True, timeout=bounds.CHILD, check=False,
        )  # fmt: skip
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)


SLURM_CONF = """\
ClusterName=testcluster
SlurmctldHost=head01
SlurmctldPort=6817
SlurmUser=slurm
SlurmctldPidFile=/run/old/slurmctld.pid
StateSaveLocation=/var/spool/slurm/ctld
SlurmctldLogFile=/var/log/slurmctld.log
ReturnToService=1
TaskPlugin=task/affinity,task/cgroup
SelectType=select/cons_tres
SelectTypeParameters=CR_Core_Memory
PriorityType=priority/multifactor
PriorityWeightQOS=1000
JobSubmitPlugins=lua
Epilog=/etc/slurm/epilog.sh
NodeName=DEFAULT State=UNKNOWN
NodeName=node[01-02] Sockets=2 CoresPerSocket=16 ThreadsPerCore=2 RealMemory=500000 Gres=gpu:a100:4
NodeName=node03 Sockets=2 CoresPerSocket=8 ThreadsPerCore=1 RealMemory=100000 Weight=10
PartitionName=DEFAULT State=UP
PartitionName=gpu Nodes=node[01-02] Default=YES MaxTime=7-00:00:00 \\
   AllowQos=low,high QoS=low
PartitionName=gpu.cpu Nodes=node[01-02] MaxTime=7-00:00:00 MaxCPUsPerNode=8
PartitionName=cpu Nodes=node03 MaxTime=1-00:00:00
"""
GRES_CONF = "AutoDetect=nvml\nNodeName=node[01-02] Name=gpu Type=a100 File=/dev/nvidia[0-3]\n"
CGROUP_CONF = "CgroupAutomount=yes\nConstrainCores=yes\nConstrainRAMSpace=yes\nConstrainDevices=yes\nConstrainSwapSpace=yes\n"
PASSWD = """\
root:x:0:0:root:/root:/bin/bash
slurm:x:202:202::/var/lib/slurm:/sbin/nologin
alice:x:1001:1001:Alice Example,,,:/home/alice:/bin/bash
bob:x:1002:1002::/home/bob:/bin/zsh
dave:x:1004:1004::/home/dave:/bin/bash
frank:x:1005:1005::/home/frank:/bin/bash
Grace.H:x:1006:1006::/home/Grace.H:/bin/bash
nobody:x:65534:65534::/:/sbin/nologin
"""
HOMES = {"/home/alice", "/home/bob", "/home/dave"}
# Grace.H, held as grace.h: slurmdbd lowered it (no PreserveCaseUser); the roster keeps
# the login as it is, a dot and a capital included (plugins/filter/logins.py).


class Config(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        conf = base / "etc"
        conf.mkdir()
        (conf / "slurm.conf").write_text(SLURM_CONF)
        (conf / "gres.conf").write_text(GRES_CONF)
        (conf / "cgroup.conf").write_text(CGROUP_CONF)
        cls.snapshot = base / "snap"
        assert export(cls.snapshot, FakeSlurm(), {"etc": conf})[0]
        cls.out = base / "draft"
        cls.summary = snap.config(cls.snapshot, PASSWD, cls.out, homes_exist=HOMES.__contains__)
        cls.roster = yaml.safe_load((cls.out / "people.yml").read_text())
        cls.spec = yaml.safe_load((cls.out / "files" / "slurm" / "accounting.yml").read_text())
        cls.group = yaml.safe_load((cls.out / "group_vars" / "slurm-cluster.yml").read_text())
        cls.report = (cls.out / "NOT-EXPRESSED.txt").read_text()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_the_roster_passes_the_roster_check(self):
        done = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "deepops" / "people.py"), "check", str(self.out / "people.yml")],
            capture_output=True, text=True, timeout=bounds.CHILD, check=False,
        )  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(self.summary["ok"], self.summary)

    def test_the_roster_holds_people_with_an_association_or_a_home(self):
        people = self.roster["people"]
        self.assertEqual(sorted(people), ["Grace.H", "alice", "bob", "dave"])
        self.assertEqual(people["Grace.H"]["accounts"], {"team-b": {}})
        self.assertEqual(people["alice"]["uid"], 1001)
        self.assertEqual(people["alice"]["name"], "Alice Example")
        # A member's own limit is the roster's, as its QoS is (people_accounting).
        self.assertEqual(people["alice"]["accounts"], {"team-a": {"max_jobs": 2}, "team-b": {}})
        self.assertEqual(people["alice"]["default_account"], "team-a")
        self.assertEqual(people["bob"]["accounts"], {"team-a": {"qos": ["high"]}})
        self.assertEqual(people["bob"]["shell"], "/bin/zsh")
        self.assertNotIn("accounts", people["dave"])
        self.assertEqual(self.summary["passwd_logins_skipped"], 1)
        self.assertFalse(any("gid" in p for p in people.values()), "each group has its person's UID")

    def test_a_persons_own_group_is_drafted_as_the_host_has_it(self):
        """As people.py import drafts it (draft_people): alice's own group is 1101, not
        her UID; bob and dave share a primary group, which the roster cannot say."""
        passwd = (PASSWD.replace("alice:x:1001:1001:", "alice:x:1001:1101:")
                  .replace("bob:x:1002:1002:", "bob:x:1002:100:").replace("dave:x:1004:1004:", "dave:x:1004:100:"))  # fmt: skip
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "draft"
            snap.config(self.snapshot, passwd, out, homes_exist=HOMES.__contains__,
                        group_text="users:x:100:\nalice:x:1101:\n")  # fmt: skip
            people = yaml.safe_load((out / "people.yml").read_text())["people"]
            report = (out / "NOT-EXPRESSED.txt").read_text()
        self.assertEqual(people["alice"]["gid"], 1101)
        self.assertNotIn("gid", people["bob"])
        self.assertIn("bob: primary group GID 100 is also the primary group of dave", report)

    def test_the_accounting_file_reproduces_the_database(self):
        # Only Grace.H's association, added with the login's case: slurmdbd holds grace.h.
        self.assertEqual(self.summary["accounting_commands"], 3, self.report)
        self.assertIn("sacctmgr -i add user Grace.H account=team-b", self.report)
        # The QoS and default QoS Slurm resolves from the account above, the module declares
        # on each (alice twice, bob's default QoS, both teams): nothing changes for jobs.
        self.assertEqual(self.summary["accounting_explicit_only"], 5, self.report)
        self.assertEqual(self.spec["qos"]["high"], {"priority": 10000, "preempt": ["low"],
                                                    "grp_tres": {"gres/gpu": 8}, "max_tres_per_job": {"gres/gpu": 4},
                                                    "min_tres_per_job": {"gres/gpu": 1}, "description": "team tier"})  # fmt: skip
        self.assertEqual(self.spec["qos"]["normal"]["max_submit_jobs_per_user"], 200)
        self.assertEqual(self.spec["qos"]["low"]["max_wall"], "1-00:00:00")
        self.assertEqual(self.spec["qos"]["low"]["max_tres_per_user"], {"cpu": 64, "mem": "256G"})
        self.assertEqual(self.spec["accounts"]["team-b"]["max_jobs"], 5)
        self.assertEqual(self.spec["accounts"]["lab"]["fairshare"], "parent")
        self.assertEqual(self.spec["accounts"]["lab"]["max_submit_jobs"], 500)
        self.assertNotIn("qos", self.spec["accounts"]["team-b"])

    def test_the_accounting_file_passes_the_modules_own_checks(self):
        acct = snap.accounting_module()
        full = {
            **self.spec,
            "users": snap._load("plugins/filter/people.py", "p").people_accounting(self.roster),
        }
        self.assertEqual(acct.check_tres_limits(full, ["gres/gpu"], False), [])
        acct.desired_users(full, acct.desired_accounts(full), {})

    def test_what_deepops_cannot_say_is_listed(self):
        for line in (
            "bob@team-a on partition gpu",
            "carol@team-b: Comment=moved",
            "1 Slurm user(s) with associations and no passwd entry",
            "login Grace.H (uid 1006): slurmdbd holds it as grace.h, lowered, a name no login has",
            "root: UID below 1000, not a person, with association(s) in team-a",
            "SlurmctldHost=head01: the role works it out",
            "Epilog=/etc/slurm/epilog.sh",
            "SlurmctldPidFile=/run/old/slurmctld.pid: the old packaging's path",
            "cgroup.conf: CgroupAutomount=yes: cgroup.conf: CgroupAutomount is defunct",
            "KillWait: deepops sets 120; the old file left it to Slurm (running: 30 sec)",
        ):
            self.assertIn(line, self.report)
        self.assertEqual(self.summary["unmanaged"]["associations"], 3)
        # Every QoS and association limit sacctmgr has is a key of the accounting file.
        self.assertEqual(self.summary["not_expressed"]["accounting"], 2, self.report)

    def test_the_slurm_settings_keep_what_differs(self):
        g = self.group
        self.assertEqual(g["slurm_cluster_name"], CLUSTER)
        self.assertEqual(g["slurm_return_to_service"], 1)
        self.assertEqual(g["slurm_state_save_location"], "/var/spool/slurm/ctld")
        # The defaults of the roles slurm depends on (slurm_paths: the ports, SlurmUser).
        self.assertFalse({"slurm_slurmctld_port", "slurm_username"} & set(g), "equal to their defaults")
        self.assertEqual(g["slurm_conf"]["PriorityWeightQOS"], 1000)
        self.assertNotIn("TaskPlugin", g["slurm_conf"])  # deepops' default, spelt otherwise
        self.assertNotIn("SelectType", g["slurm_conf"])
        # deepops' cgroup defaults the live file does not have: null keeps Slurm's.
        self.assertEqual(g["slurm_cgroup_conf"], {"CgroupPlugin": None, "SignalChildrenProcesses": None})
        self.assertEqual(
            g["slurm_node_policy"],
            {"State": "UNKNOWN", "CoreSpecCount": None, "Weight": None},
            "none there, so not auto",
        )
        # deepops' DefaultTime and sizes are not on the fixture's lines: null keeps them out.
        self.assertEqual(
            g["slurm_partition_conf"],
            {"State": "UP", "DefaultTime": None, "DefMemPerCPU": None, "DefCpuPerGPU": None},
        )
        gpu = next(p for p in g["slurm_partitions"] if p["PartitionName"] == "gpu")
        self.assertEqual(gpu["Nodes"], "node[01-02]")
        self.assertEqual(gpu["AllowQos"], "low,high")
        # A partition's twin for its CPU jobs is the role's to derive, never a site's to list.
        self.assertFalse([p for p in g["slurm_partitions"] if p["PartitionName"].endswith(".cpu")])
        self.assertEqual(
            g["slurm_accounting_users"], "{{ people_roster | people_accounting(hosts=slurm_cluster_hosts) }}"
        )
        node = yaml.safe_load((self.out / "host_vars" / "node01.yml").read_text())
        self.assertEqual(node["slurm_node_conf"]["SocketsPerBoard"], 2)
        self.assertNotIn("Sockets", node["slurm_node_conf"])
        self.assertEqual(node["slurm_gres"], [{"Name": "gpu", "Type": "a100", "File": "/dev/nvidia[0-3]"}])
        self.assertEqual(stat.S_IMODE(self.out.stat().st_mode), 0o700)

    def test_the_slurm_settings_render_with_the_roles_filters(self):
        conf = snap._load("plugins/filter/slurm_conf.py", "slurm_conf_check")
        g = self.group
        conf.slurm_settings([g["slurm_conf"]], "slurm.conf")
        for p in g["slurm_partitions"]:
            conf.slurm_record(conf.slurm_settings([g["slurm_partition_conf"], p], "slurm.conf", "partition"),
                              "slurm.conf", "partition")  # fmt: skip
        node = yaml.safe_load((self.out / "host_vars" / "node03.yml").read_text())
        host = {"slurm_node_policy": g["slurm_node_policy"], **node}
        record = conf.slurm_node_settings(host, "node03")
        self.assertEqual(record["CPUs"], 16)
        self.assertEqual(record["RealMemory"], 100000)


class Included(unittest.TestCase):
    """slurm.conf(5): an Include line's file is read in its place (%c the cluster name,
    a relative name from slurm.conf's directory); one the snapshot lacks is reported."""

    def test_an_included_file_is_drafted_and_a_missing_one_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            conf = base / "etc"
            conf.mkdir()
            (conf / "slurm.conf").write_text(
                SLURM_CONF
                + "include %c-urgent.conf\nInclude /etc/slurm/extra.conf\nInclude /opt/elsewhere.conf\n"
            )
            (conf / f"{CLUSTER}-urgent.conf").write_text("PartitionName=urgent Nodes=ALL PriorityTier=900\n")
            (conf / "extra.conf").write_text("PartitionName=extra Nodes=ALL\n")
            for name, text in (("gres.conf", GRES_CONF), ("cgroup.conf", CGROUP_CONF)):
                (conf / name).write_text(text)
            snapshot, out = base / "snap", base / "draft"
            self.assertTrue(export(snapshot, FakeSlurm(), {"etc": conf})[0])
            snap.config(snapshot, PASSWD, out, homes_exist=HOMES.__contains__)
            group = yaml.safe_load((out / "group_vars" / "slurm-cluster.yml").read_text())
            names = [p["PartitionName"] for p in group["slurm_partitions"]]
            self.assertIn("urgent", names)
            self.assertIn("extra", names)
            report = (out / "NOT-EXPRESSED.txt").read_text()
            self.assertIn("Include /opt/elsewhere.conf: not in the snapshot", report)
            self.assertNotIn("include is not", report)


class Drafted(unittest.TestCase):
    def test_a_login_either_yaml_misreads_is_written_quoted(self):
        """PyYAML quotes what YAML 1.1 misreads (no, on); 1e3 it leaves bare, a number to
        the roster editor's YAML 1.2."""
        from ruamel.yaml import YAML

        logins = ["no", "on", "1e3", "2024-01-01", "a.b", "Ab"]
        text = snap.dump_yaml({"people": {n: {"uid": 1001 + i} for i, n in enumerate(logins)}})
        self.assertEqual(list(yaml.safe_load(text)["people"]), logins)
        self.assertEqual(list(YAML(typ="safe", pure=True).load(text)["people"]), logins)
        self.assertIn("\n  a.b:", text)


if __name__ == "__main__":
    unittest.main()
