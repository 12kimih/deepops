#!/usr/bin/env python3
"""Every short service a calendar timer (OnCalendar=) starts runs again after a failure.

Such a run (a day's report, a backup, a purge) that failed waited for its next time: the
disk report of a day whose Slack post was answered late stood unposted and unpinned
until the next day. Each one restarts on failure, at most a few times within a window,
then stays failed, which the failed-unit alert reports, until its timer starts it again
(systemd.unit: a unit past its start limit "may still be restarted ... from a timer ...
after the interval has passed"). Without a start limit of its own a unit that keeps
failing restarts forever and never shows as failed. The figures are one setting,
deepops_calendar_retry (roles/deepops_paths): every attempt of a run of at most
MAX_RUN fits in its window, so one that keeps failing ends failed. A service that runs
for hours, or whose timer comes every hour or more often, is named below with why.
"""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import Scan, tracked  # noqa: E402

UNIT_LINES = ["StartLimitIntervalSec={{ deepops_calendar_retry.window }}",
              "StartLimitBurst={{ deepops_calendar_retry.starts }}"]  # fmt: skip
SERVICE_LINES = ["Restart=on-failure", "RestartSec={{ deepops_calendar_retry.delay }}"]
# A retried run's longest time limit: starts x (MAX_RUN + delay) within the window.
MAX_RUN = 20 * 60
# service file -> why it does not run again after a failure
NO_RETRY = {
    "roles/container_storage_gc/templates/container-storage-gc.service.j2": "runs for hours: a failure stays failed (HostSystemdUnitFailed)",
    "roles/disk_quota/templates/disk-quota-scan.service.j2": "runs for hours: a failure stays failed (HostSystemdUnitFailed)",
    "roles/energy_ledger/templates/energy-ledger.service.j2": "runs up to an hour: a failure stays failed (HostSystemdUnitFailed)",
    "roles/gpu_diag_idle/templates/gpu-diag-idle.service.j2": "runs for hours: a failure stays failed (HostSystemdUnitFailed)",
    "roles/ldap_server/templates/ldap-backup@.service.j2": "runs for hours: a failure stays failed (HostSystemdUnitFailed)",
    "roles/ldap_server/templates/slapd-backup.service.j2": "runs up to an hour: a failure stays failed (HostSystemdUnitFailed)",
    "roles/package_mirror/templates/package-mirror.service.j2": "runs for hours: a failure stays failed (HostSystemdUnitFailed)",
    "roles/record_archive/templates/record-archive.service.j2": "runs for hours: a failure stays failed (HostSystemdUnitFailed)",
    "roles/rolling_updates/templates/rolling-updates.service.j2": "hourly: its next step is the retry",
    "roles/scratch_space/templates/scratch-space-purge.service.j2": "runs for hours: a failure stays failed (HostSystemdUnitFailed)",
    "roles/shared_space/templates/shared-data-metrics.service.j2": "hourly: its next run is the retry",
    "roles/slurm_backup/templates/slurm-backup@.service.j2": "runs for hours: a failure stays failed (HostSystemdUnitFailed)",
    "roles/user_path_check/templates/user-path-check.service.j2": "hourly: its next run is the retry",
}
UNITS = {"s": 1, "sec": 1, "min": 60, "m": 60, "h": 3600}


def seconds(value):
    """A systemd time span of one figure (20min, 1h, 90), else None."""
    m = re.fullmatch(r"(\d+)\s*(s|sec|min|m|h)?", value.strip())
    return int(m[1]) * UNITS[m[2] or "s"] if m else None


def sections(text):
    """{section: [its lines, stripped]} of a unit file (comments left out)."""
    out, current = {}, None
    for raw in text.splitlines():
        line = raw.strip()
        if re.fullmatch(r"\[[A-Za-z]+\]", line):
            current = out.setdefault(line[1:-1], [])
        elif current is not None and line and line[0] not in "#;":
            current.append(line)
    return out


def service_of(timer):
    """The service file a timer template starts: its Unit= (an instance's template), else
    the one of the same name, beside it."""
    unit = next((line.split("=", 1)[1] for line in sections(timer.read_text()).get("Timer", [])
                 if line.startswith("Unit=")), None)  # fmt: skip
    stem = timer.name.split(".timer")[0]
    if unit:
        stem = re.sub(r"@.*", "@", unit.removesuffix(".service"))
    for name in (f"{stem}.service.j2", f"{stem}.service"):
        if (timer.parent / name).exists():
            return timer.parent / name
    return None


class CalendarRetry(unittest.TestCase):
    def test_every_calendar_service_runs_again_after_a_failure(self):
        scan, missing, wrong, long = Scan(NO_RETRY, minimum=15), [], [], []
        timers = [p for p in tracked("roles") if re.search(r"\.timer(\.j2)?$", p.name)]
        for timer in timers:
            if not any(
                line.startswith("OnCalendar=") for line in sections(timer.read_text()).get("Timer", [])
            ):
                continue
            service = service_of(scan.seen(timer))
            if service is None:
                missing.append(timer.relative_to(ROOT).as_posix())
                continue
            rel, got = service.relative_to(ROOT).as_posix(), sections(service.read_text())
            if scan.excuse(rel):
                continue
            if not (
                set(UNIT_LINES) <= set(got.get("Unit", []))
                and set(SERVICE_LINES) <= set(got.get("Service", []))
            ):
                wrong.append(rel)
            limit = next(
                (
                    line.split("=", 1)[1]
                    for line in got.get("Service", [])
                    if line.startswith("TimeoutStartSec=")
                ),
                "",
            )
            if (seconds(limit) or MAX_RUN + 1) > MAX_RUN:
                long.append(f"{rel}: TimeoutStartSec={limit}")
        self.assertEqual(missing, [], "a calendar timer whose service is not beside it")
        self.assertEqual(
            wrong, [], f"[Unit] {UNIT_LINES} and [Service] {SERVICE_LINES}, or a reason in NO_RETRY"
        )
        self.assertEqual(
            long, [], f"a retried run's time limit is at most {MAX_RUN // 60}min, or a reason in NO_RETRY"
        )
        scan.check(self)

    def test_the_window_holds_every_attempt(self):
        import yaml

        retry = yaml.safe_load((ROOT / "roles/deepops_paths/defaults/main.yml").read_text())[
            "deepops_calendar_retry"
        ]
        delay, window = seconds(retry["delay"]), seconds(retry["window"])
        self.assertLess(retry["starts"] * (MAX_RUN + delay), window, "the last attempt inside the window")

    def test_the_usage_report_retries_only_its_daily_and_rarer_runs(self):
        """One template serves every run of the report; a start limit on one that runs every
        five minutes would refuse its own timer within the hour."""
        from ansible_yaml import render, role_variables

        template = (ROOT / "roles/slurm_usage_report/templates/slurm-usage-report.service.j2").read_text()
        values = {
            **role_variables("deepops_paths"),
            **role_variables("slurm_usage_report"),
            "ansible_managed": "",
        }
        retried = {}
        for item in render("{{ _slurm_usage_report_all_runs }}", values):
            unit = sections(render(template, {**values, "item": item}))
            retried[item["run"]] = "Restart=on-failure" in unit["Service"]
            self.assertEqual("StartLimitBurst=4" in unit["Unit"], retried[item["run"]], item["run"])
        self.assertEqual(sorted(r for r, on in retried.items() if on), ["bill", "disk", "monthly", "weekly"])

    def test_the_check_reads_sections_as_systemd_does(self):
        got = sections("[Unit]\n#StartLimitBurst=4\nStartLimitBurst=1\n[Service]\n Restart=on-failure\n")
        self.assertEqual(got, {"Unit": ["StartLimitBurst=1"], "Service": ["Restart=on-failure"]})
        self.assertEqual(
            [seconds(v) for v in ("20min", "1h", "90", "5 min", "{{ x }}")], [1200, 3600, 90, 300, None]
        )


if __name__ == "__main__":
    unittest.main()
