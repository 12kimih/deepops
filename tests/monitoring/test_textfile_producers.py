"""Every textfile a role has a program write is watched: that it is there, and that it is
still written.

An alert reads a file's series and says nothing when there are none. Twenty-seven files
could be missing for good unseen (a program failing since a boot emptied the textfile
directory: the runs that enforce the GPU and I/O rules among them), and six had no alert
on their age (2026-12-26). rules/textfiles.yml holds a table of the programs
without rules of their own; each textfile a role names is in it, has a ...NeverReported
alert and one on its age of its own (OWN), or is one no program must keep writing (EXEMPT,
with why). A role that gains a textfile fails here until it is one of them."""

import re
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "validation"))
from validate_monitoring import repo_rules  # noqa: E402

sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import tracked  # noqa: E402
import yaml_load  # noqa: E402

TABLE = "deepops:textfile_producer:"
# A textfile's name as a role writes it: its own variables, a program's {run}.
NAME = re.compile(r"((?:\{\{[^{}]*\}\}|\{run\}|[\w$-])+)\.prom\b")
RUNS = ("hourly", "weekly", "monthly", "disk", "io", "fs", "ssh", "alerts", "bill")
# {textfile: its alert that it never came}: the unit is in that alert's expression.
OWN = {
    "container-storage-gc": "ContainerStorageCleanupNeverReported",
    "disk-metrics": "DiskMetricsNeverReported",
    "disk-quota": "DiskQuotaMetricsNeverReported",
    "egress-policy": "EgressPolicyMetricsNeverReported",
    "energy-ledger": "EnergyLedgerNeverReported",
    "fs-usage": "FsUsageNeverReported",
    "host-drift": "HostDriftNeverReported",
    "host-evidence": "HostEvidenceNeverReported",
    "io-usage": "IoUsageNeverReported",
    "neighbours": "IngressNeighbourMetricsNeverReported",
    "nfsd-usage": "NfsdUsageNeverReported",
    "os-updates": "OsUpdatesMetricsNeverReported",
    "package-mirror-sync": "PackageMirrorNeverReported",
    "raid-metrics": "RaidMetricsNeverReported",
    "scratch-space": "ScratchSpaceCleanupNeverReported",
    "shared-data": "SharedDataUsageNeverReported",
    "shared-data-watch": "SharedDataWatchNeverReported",
    "slurm-gpu": "SlurmGpuMetricsNeverReported",
    "user-path-check": "UserPathCheckNeverReported",
}
# {textfile: the series of its own time an alert reads}, for the programs of the table that
# have no max_age_seconds there; {} of OWN's, whose NeverReported alert names the series.
TIMED = {
    "alert-acknowledged": "deepops_alert_acknowledged_last_success_timestamp_seconds",
    "bmc-reachability": "bmc_reachability_last_success_timestamp_seconds",
    "cluster-bot-scopes": "cluster_bot_scopes_last_success_timestamp_seconds",
    "failover_lease": "deepops_failover_lease_last_success_timestamp_seconds",
    "gpu-diag-idle": "gpu_diag_idle_last_success_timestamp_seconds",
    "journal-retention": "journald_retention_last_success_timestamp_seconds",
    "ldap-backup": "ldap_backup_last_success_timestamp_seconds",
    "ldap-replication": "ldap_replication_last_success_timestamp_seconds",
    "maintenance_window": "maintenance_window_last_success_timestamp_seconds",
    "node-recovery": "node_recovery_last_success_timestamp_seconds",
    "power-policy": "power_policy_last_success_timestamp_seconds",
    "rolling-updates": "rolling_updates_last_success_timestamp_seconds",
    "slack-apps": "slack_apps_last_success_timestamp_seconds",
    "slurm-backup": "slurm_backup_last_success_timestamp_seconds",
    "slurm-usage-report-alerts": "slurm_usage_report_last_success_timestamp_seconds",
    "slurm-usage-report-fs": "slurm_usage_report_last_success_timestamp_seconds",
    "slurm-usage-report-hourly": "slurm_usage_report_last_success_timestamp_seconds",
    "slurm-usage-report-io": "slurm_usage_report_last_success_timestamp_seconds",
    "slurm-usage-report-ssh": "slurm_usage_report_last_success_timestamp_seconds",
    "ssh-rate": "ssh_rate_last_success_timestamp_seconds",
    "submit-holds": "submit_holds_last_success_timestamp_seconds",
}
ONCE_A_PERIOD = "a run a day or less, retried; one that fails leaves its unit failed (HostSystemdUnitFailed)"
EXEMPT = {
    "break-glass-$PAM_USER": "written when a last-resort account logs in",
    "break-glass-$PAM_USER-traced": "written when a last-resort account logs in",
    "break-glass-hook": "BreakGlassHookStale judges it against the hosts that should have it",
    "cluster-bot-requests": "written at the first request the bot does not answer as asked",
    "cluster-bot-rounds": "ClusterBotRoundStale, a series a round; kept over a boot",
    "component-expected": "written by a move of the checkouts and a deploy, by an administrator",
    "disk-quota-scan": "a weekly walk, kept over a boot; its unit fails with it",
    "io-fairness": "written at boot by a unit that fails with it; read by a dashboard alone",
    "metrics": "a rehearsal's own directory (roles/maintenance_window tasks/rehearse.yml)",
    "os-updates-components": "deepops:component_record_unreported:info says a host exports none",
    "slack-dm-cluster-bot": "written at the bot's first DM",
    "slack-dm-job-notice": "written at the first DM",
    "slack-dm-slurm-usage-report": "SlackDmSenderStale; kept over a boot",
    "slurm-usage-report-actions": "written when a rule acts",
    "slurm-usage-report-bill": ONCE_A_PERIOD,
    "slurm-usage-report-disk": ONCE_A_PERIOD,
    "slurm-usage-report-monthly": ONCE_A_PERIOD,
    "slurm-usage-report-purge-told": "written when a notice of a removal is delivered",
    "slurm-usage-report-rejudged": "written when a job is judged anew",
    "slurm-usage-report-weekly": ONCE_A_PERIOD,
}


def role_files(role):
    return tracked(*(f"roles/{role}/{part}/**" for part in ("defaults", "vars", "tasks", "templates")))


def variables(role):
    """The role's own plain values, by name."""
    out = {}
    for path in tracked(f"roles/{role}/defaults/main.yml", f"roles/{role}/vars/main.yml"):
        values = yaml_load.load(path.read_text()) or {}
        out.update({k: str(v) for k, v in values.items() if isinstance(v, (str, int))})
    return out


def textfiles():
    """({textfile without .prom: the files of the roles that name it}, the ones a role writes
    whole itself through roles/textfile_keep, which no program must keep writing)."""
    named, by_role = {}, set()
    for role in sorted({p.relative_to(ROOT).parts[1] for p in tracked("roles/*/*/**")}):
        if role == "textfile_keep":
            continue  # the mechanism's own examples
        values = variables(role)
        for path in role_files(role):
            text = "\n".join(line.partition(" # ")[0] for line in path.read_text().splitlines()
                             if not line.lstrip().startswith("#"))  # fmt: skip
            for name in NAME.findall(text):
                name = re.sub(r"\{\{ *(\w+) *\}\}", lambda m: values.get(m[1], m[0]), name)
                for one in [name.replace("{run}", run) for run in RUNS] if "{run}" in name else [name]:
                    named.setdefault(one, set()).add(path.relative_to(ROOT).as_posix())
            if path.suffix == ".yml":
                by_role |= set(
                    re.findall(r"textfile_keep_name: ([\w-]+)\n(?= +textfile_keep_content:)", text)
                )
    return named, by_role


def table():
    """({textfile: unit}, {textfile: the age it may reach}, {textfile: one_host}) of rules/textfiles.yml."""
    info, ages, one = {}, {}, {}
    for _, rule in repo_rules():
        labels = rule.get("labels") or {}
        name = str(labels.get("textfile", "")).removesuffix(".prom")
        if rule.get("record") == TABLE + "info":
            info[name] = labels["name"]
        elif rule.get("record") == TABLE + "max_age_seconds":
            ages[name] = int(re.fullmatch(r"vector\((\d+)\)", rule["expr"])[1])
        else:
            continue
        one.setdefault(name, set()).add(labels["one_host"])
    return info, ages, one


class TextfileProducers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.named, cls.by_role = textfiles()
        cls.info, cls.ages, cls.one = table()
        cls.alerts = {r["alert"]: r["expr"] for _, r in repo_rules() if "alert" in r}

    def test_the_names_are_found(self):
        self.assertLessEqual(
            {"io-usage", "tls-expiry", "slurm-gpu", "nfs-client", "slurm-usage-report-io", "warewulf-images"},
            set(self.named),
        )
        self.assertLessEqual({"nfs-client-slow", "thanos-endpoints"}, self.by_role)
        self.assertEqual([n for n in self.named if "{" in n], [], "a name this cannot read")

    def test_every_textfile_is_watched_one_way(self):
        ways = (set(self.info), set(OWN), set(EXEMPT), self.by_role)
        for name, where in sorted(self.named.items()):
            with self.subTest(textfile=name, where=sorted(where)):
                self.assertEqual(
                    sum(name in way for way in ways),
                    1,
                    "a line in rules/textfiles.yml, its own NeverReported alert (OWN), or a reason (EXEMPT)",
                )

    def test_nothing_is_listed_that_no_role_names(self):
        for way in (self.info, self.ages, OWN, EXEMPT):
            self.assertEqual(sorted(set(way) - set(self.named)), [])

    def test_an_own_alert_reads_the_unit_and_its_series(self):
        for name, alert in OWN.items():
            with self.subTest(textfile=name):
                self.assertRegex(self.alerts[alert], r'node_systemd_unit_state\{name="[\w-]+\.service"\}')
                series = re.search(r"unless on \(instance\) (\w+)", self.alerts[alert])[1]
                self.assertTrue(self.aged(series), f"no alert on the age of {series}")

    def test_every_file_of_the_table_has_an_age(self):
        """One way each: its time judged by an alert of its own, or its file's age here."""
        self.assertLessEqual(set(self.ages), set(self.info))
        for name in self.info:
            with self.subTest(textfile=name):
                self.assertEqual(sum(name in way for way in (self.ages, TIMED)), 1)
        for name, series in TIMED.items():
            with self.subTest(textfile=name):
                self.assertTrue(self.aged(series), f"no alert on the age of {series}")
        self.assertEqual([n for n, said in self.one.items() if len(said) > 1], [], "one_host, said two ways")

    def aged(self, series):
        """Whether an alert fires past an age of SERIES."""
        return any(
            re.search(rf"time\(\) - \(?(?:max by \(\w+\) \()?{series}\b[^<]*?>", expr)
            for expr in self.alerts.values()
        )

    def test_each_unit_of_the_table_is_one_a_role_installs(self):
        """The unit's name is a label's text here: one renamed in its role would never be
        there, and its file never missed."""
        templates = {p.name.removesuffix(".j2") for p in tracked("roles/*/templates/*.service*")}
        for name, unit in self.info.items():
            with self.subTest(textfile=name):
                self.assertIn(
                    unit if not unit.startswith("slurm-usage-report-") else "slurm-usage-report.service",
                    templates | {re.sub("@", "@backup", t) for t in templates if "@" in t},
                )


if __name__ == "__main__":
    unittest.main()
