"""roles/journald: the system journal sized so its size decides how far back it reaches,
never journald's 100-file default (a file per user evicted the system journal after 11
hours on a login host, 2026-11-27), and cluster_tools.journald, which measures
how far back it reaches for JournalRetentionShort."""

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
from ansible_yaml import load, render, role_defaults  # noqa: E402

from cluster_tools import journald, prom  # noqa: E402

# As journalctl --header prints two files (systemd 255), the older one first or not.
HEADER = """File path: /var/log/journal/m/system.journal
Head sequential number: 29546867 (1c2d973)
Head realtime timestamp: Fri 2026-11-27 21:24:40 KST (6614124e775da)
Tail realtime timestamp: Fri 2026-11-27 22:01:13 KST (66141a79caeb9)
File path: /var/log/journal/m/system@x-0000000001bdff6b-0006613d18c8c343.journal
Head sequential number: 29228907 (1bdff6b)
Head realtime timestamp: Fri 2026-11-27 16:34:56 KST (6613d18c8c343)
Tail realtime timestamp: Fri 2026-11-27 18:09:26 KST (6613e6abdbfd3)
"""
DEFAULTS = role_defaults("journald")
VARS = load("roles/journald/vars/main.yml")
TASKS = load("roles/journald/tasks/main.yml")
HANDLERS = load("roles/journald/handlers/main.yml")
MAIN_CONFIGS = [
    Path(d, "journald.conf")
    for d in ("/etc/systemd", "/run/systemd", "/usr/local/lib/systemd", "/usr/lib/systemd")
]
# systemd's own tmpfiles.d file, which sets the journal directory's owner, mode and ACLs.
SYSTEMD_TMPFILES = Path("/usr/lib/tmpfiles.d/systemd.conf")


# A host whose /var/log sits on a 100G root, /home elsewhere.
MOUNTS = [
    {"mount": "/", "fstype": "xfs", "size_total": 100 * 2**30},
    {"mount": "/home", "fstype": "nfs", "size_total": 2000 * 2**30},
]
# A diskless node's: its root a tmpfs; and a node image's, as roles/facts gives its nodes'
# (the kernel's rootfs, no size).
MEMORY_ROOT = [{"mount": "/", "fstype": "tmpfs", "size_total": 252 * 2**30}]
NODE_IMAGE = [{"mount": "/", "fstype": "rootfs"}, {"mount": "/opt/apps", "fstype": "nfs"}]


def dropin(mounts=MOUNTS, **overrides):
    """The drop-in on a host with MOUNTS, as ansible_facts.mount_points has them."""
    text = (ROOT / "roles/journald/templates/journald.conf.j2").read_text()
    facts = {"mount_points": {m["mount"]: m for m in mounts}}
    values = {
        **DEFAULTS, **VARS, "ansible_facts": facts, "ansible_managed": "Ansible managed",
        **overrides,
    }  # fmt: skip
    return render(text, values)


class Retention(unittest.TestCase):
    def test_the_oldest_head_entry_and_its_number(self):
        self.assertEqual(int(journald.oldest(HEADER)), 0x6613D18C8C343 // 10**6)
        self.assertIsNone(journald.oldest("No journal files were found.\n"))

    def test_the_textfile_names_the_target_and_this_run(self):
        values = prom.parse(journald.textfile(1700000000.5, 14, 1700100000))
        self.assertEqual(values, {
            prom.key("journald_entries_since_seconds"): "1700000000",
            prom.key("journald_retention_target_seconds"): "1209600",
            prom.key("journald_retention_last_success_timestamp_seconds"): "1700100000",
        })  # fmt: skip

    def test_days_of_no_number_are_told_before_the_journal_is_read(self):
        for days in ("nan", "inf", "-1", "0", "soon"):
            with self.subTest(days=days), mock.patch.object(journald.proc, "outcome") as asked:
                with contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(journald.main(["/nonexistent/x.prom", days]), 2)
                self.assertIn("usage: journal-retention", err.getvalue())
                asked.assert_not_called()

    def test_the_command_reads_journalctl_and_writes_atomically(self):
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d, "journalctl")
            fake.write_text(f"#!/bin/sh\ncat <<'X'\n{HEADER}X\n")
            fake.chmod(0o755)
            out = Path(d, "journal-retention.prom")
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}"}
            code = f"import sys; sys.path.insert(0, {str(ROOT / 'roles/cluster_tools_lib/files')!r}); from cluster_tools import journald as j; sys.exit(j.main())"
            done = subprocess.run(
                [sys.executable, "-c", code, str(out), "14"], env=env, capture_output=True, text=True
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn(f"journald_entries_since_seconds{{}} {0x6613D18C8C343 // 10**6}", out.read_text())
            bad = subprocess.run(
                [sys.executable, "-c", code, str(out), "0"], env=env, capture_output=True, text=True
            )
            self.assertEqual(bad.returncode, 2)


class DropIn(unittest.TestCase):
    def test_a_journal_in_memory_stays_volatile_at_journalds_own_sizes(self):
        """A persistent journal on a tmpfs root holds up to 32G of the node's memory and is
        gone at the next boot anyway."""
        for text in (dropin(MEMORY_ROOT), dropin(NODE_IMAGE)):
            self.assertIn("Storage=volatile", text)
            self.assertNotIn("Storage=persistent", text)
            self.assertNotIn("SystemMaxUse", text)
            self.assertNotIn("SystemKeepFree", text)

    def test_nothing_measures_the_retention_of_a_volatile_journal(self):
        """journal-retention would report a reach short of journald_retention_days, and
        JournalRetentionShort fire, on every host that keeps none."""
        facts = {"mount_points": {m["mount"]: m for m in MEMORY_ROOT}}
        items = render(VARS["journald_items"], {**DEFAULTS, **VARS, "ansible_facts": facts})
        self.assertEqual(items, ["file:" + VARS["_journald_dropin"]])

    def test_the_size_decides_never_the_file_count_or_an_age(self):
        text = dropin()
        self.assertIn("SystemMaxFiles=10000", text)
        self.assertIn(f"SystemMaxUse={DEFAULTS['journald_system_max_use']}", text)
        self.assertNotIn("MaxRetentionSec", text)
        self.assertTrue(
            Path(VARS["_journald_dropin"]).name.startswith("zz-deepops-"), "sorts after a package's"
        )

    def test_journald_keeps_a_share_of_the_journals_filesystem_free_past_4g(self):
        """journald's own KeepFree, 15%, "is capped to 4G" (journald.conf(5)): on a
        100G root the 32G journal could have taken all but 4G."""
        self.assertIn("SystemKeepFree=15360M", dropin())
        self.assertIn(
            "SystemKeepFree=",
            dropin(
                [
                    {"mount": "/", "fstype": "xfs", "size_total": 2**30},
                    {"mount": "/var/log", "fstype": "xfs", "size_total": 50 * 2**30},
                ]
            ),
        )
        self.assertIn(
            "SystemKeepFree=7680M",
            dropin(
                [
                    {"mount": "/", "fstype": "xfs", "size_total": 2**30},
                    {"mount": "/var/log", "fstype": "xfs", "size_total": 50 * 2**30},
                ]
            ),
        )

    def test_it_keeps_free_no_more_than_the_journal_may_take(self):
        """2026-12-22: 15% of a 1.6T root was 249G, so people filling it to 95% left the
        journal a week."""
        large = [{"mount": "/", "fstype": "ext4", "size_total": 1600 * 2**30}]
        self.assertIn("SystemKeepFree=32768M", dropin(large))

    def test_without_the_size_or_a_share_journald_keeps_its_own(self):
        """A filesystem that did not answer in time has no size (roles/facts mounts)."""
        self.assertNotIn("SystemKeepFree", dropin([{"mount": "/", "fstype": "xfs"}]))
        self.assertNotIn("SystemKeepFree", dropin(journald_system_keep_free_share=0))

    @unittest.skipUnless(shutil.which("systemd-analyze"), "no systemd-analyze here")
    def test_systemd_reads_it_last_and_knows_every_key(self):
        with tempfile.TemporaryDirectory() as root:
            dropins = Path(root, "etc/systemd/journald.conf.d")
            dropins.mkdir(parents=True)
            Path(root, "etc/systemd/journald.conf.d/00-package.conf").write_text(
                "[Journal]\nSystemMaxFiles=100\n"
            )
            Path(root, VARS["_journald_dropin"].lstrip("/")).write_text(dropin())
            done = subprocess.run(["systemd-analyze", f"--root={root}", "cat-config", "systemd/journald.conf"],
                                  capture_output=True, text=True)  # fmt: skip
            self.assertEqual(done.returncode, 0, done.stderr)
            files = [line[2:] for line in done.stdout.splitlines() if line.startswith("# /")]
            self.assertTrue(files[-1].endswith(Path(VARS["_journald_dropin"]).name), files)
        # The package lists every key it takes, commented, in the main file: /etc's up to
        # systemd 255, /usr/lib's on the RHEL family's 257 (the first found is read,
        # journald.conf(5) of 257).
        shipped = next((p for p in MAIN_CONFIGS if p.exists()), None)
        if shipped:
            known = {
                line[1:].split("=")[0]
                for line in shipped.read_text().splitlines()
                if line.startswith("#") and "=" in line
            }
            for line in dropin().splitlines():
                if "=" in line and not line.startswith("#"):
                    self.assertIn(line.split("=")[0], known, line)


def task(name, where=TASKS):
    return next(t for t in where if t.get("name") == name)


class OnDisk(unittest.TestCase):
    """The RHEL family's systemd ships no /var/log/journal, so its journal is a ring
    buffer in /run until the role makes the directory as systemd-journald.service(8)
    says, and journald then stays in /run until it is asked to flush."""

    def test_the_directory_is_made_then_given_systemds_access_rules(self):
        made = task("Create the journal's directory on disk")
        self.assertEqual(made["file"]["path"], "{{ _journald_dir }}")
        self.assertEqual(made["file"]["state"], "directory")
        rules = task("Give the journal's directory systemd's own access rules")
        self.assertEqual(
            rules["change_command"]["argv"],
            ["systemd-tmpfiles", "--create", "--prefix", "{{ _journald_dir }}"],
        )
        self.assertEqual(rules["when"], f"{made['register']} is changed")
        names = [t.get("name") for t in TASKS]
        self.assertLess(names.index(made["name"]), names.index("Size the system journal"))
        self.assertEqual(VARS["_journald_dir"], "/var/log/journal")

    @unittest.skipUnless(SYSTEMD_TMPFILES.exists(), "no systemd tmpfiles.d here")
    def test_the_directory_is_as_systemds_tmpfiles_d_has_it(self):
        """The role's owner and mode are systemd's own, so neither the tmpfiles run it
        follows nor one at boot changes them back."""
        lines = [line.split() for line in SYSTEMD_TMPFILES.read_text().splitlines()]
        rule = next(f for f in lines if f[:2] == ["z", VARS["_journald_dir"]])
        self.assertEqual(rule[2:5], [VARS["_journald_dir_mode"], "root", VARS["_journald_dir_group"]])
        made = task("Create the journal's directory on disk")["file"]
        self.assertEqual(
            (made["owner"], made["group"], made["mode"]),
            ("root", "{{ _journald_dir_group }}", "{{ _journald_dir_mode }}"),
        )

    def test_every_restart_is_followed_by_a_flush(self):
        restart = task("Restart journald", HANDLERS)
        flush = task("Move the journal to disk", HANDLERS)
        self.assertEqual(flush["change_command"]["argv"], ["journalctl", "--flush"])
        self.assertEqual(flush["listen"], restart["name"])
        self.assertLess(HANDLERS.index(restart), HANDLERS.index(flush), "handlers run in the order written")


class LogClients(unittest.TestCase):
    """The log server's tree, <client>/<day>/syslog.log: when each host's last line came."""

    def test_each_host_by_its_newest_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree, rule = Path(tmp, "hosts"), Path(tmp, journald.LOG_SERVER_RULES)
            for name, when in (("n1/2026-01-01", 100), ("n1/2026-01-02", 300), ("n1/2026-01-03", 200),
                               ("10.0.0.7/2026-01-01", 50)):  # fmt: skip
                day = tree / name
                day.mkdir(parents=True)
                (day / "syslog.log").write_text("x\n")
                os.utime(day / "syslog.log", (when, when))
            (tree / "n2" / "2026-01-01").mkdir(parents=True)  # its file already removed by age
            (tree / "n3" / "notes").mkdir(parents=True)
            rule.write_text(f"e {tree} - - - mM:90d\n")
            other = Path(tmp, "deepops-other.conf")
            other.write_text(f"e {tree}/n1 - - - mM:90d\n")
            name = "rsyslog_server_client_last_line_timestamp_seconds"
            self.assertEqual(
                journald.clients([str(rule), str(other)]),
                {prom.key(name, client="n1"): 300, prom.key(name, client="10.0.0.7"): 50},
            )
            self.assertEqual(journald.clients([str(other)]), {}, "no log server here")

    def test_the_rule_file_is_the_log_servers(self):
        tasks = load("roles/rsyslog_server/tasks/present.yml")
        (expire,) = [t for t in tasks if t["name"] == "Expire old client logs"]
        self.assertEqual(expire["copy"]["dest"], f"/etc/tmpfiles.d/{journald.LOG_SERVER_RULES}")


if __name__ == "__main__":
    unittest.main()
